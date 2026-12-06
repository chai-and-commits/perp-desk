"""C2 agent pipeline: plain Python + concurrent.futures (no LangGraph).

analysts (parallel, code-built fact sheets) -> bull/bear debate (<=2 rounds) -> research manager
-> trader (OrderIntent | NoTrade, price levels validated in code) -> risk debate (3 voices, parallel)
-> portfolio manager (PMDecision, sees pm_memory) -> intents row -> desk.execution.oms.process_intent.

The LLM never places orders; the OMS runs the plain-code risk gate.
"""
from __future__ import annotations

import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID, uuid4

from pydantic import BaseModel

from desk.agents import prompts, runs
from desk.agents.roles import (
    ANALYSTS, RISK_ROLES, FactBook, Levels, derivatives_sheet, market_sheet, news_sheet, render_sheet,
)
from desk.agents.schemas import AnalystReport, DebateTurn, ResearchDecision, RiskView, TraderOutput
from desk.llm.base import BudgetExceeded
from desk.log import get_logger
from desk.types import NoTrade, OrderIntent, OrderType, PMDecision, Side

MAX_DEBATE_ROUNDS = 2
CONF_DELTA_STOP = 0.1
MIN_CONVICTION = 0.35
LIMIT_BAND = 0.005          # limit within 0.5% of mark
STOP_ATR_MIN, STOP_ATR_MAX, STOP_ATR_FALLBACK = 0.5, 3.0, 1.5

log = get_logger(__name__)


class AgentFailed(Exception):
    pass


# ---------------- guarded dependencies (built by other agents; patched in tests) ----------------
def _tools():
    from desk.data import tools

    return tools


def _chop_score(symbol: str, as_of: datetime) -> dict:
    try:
        from desk.agents.chop import chop_score
    except ImportError:
        return {"score": None, "label": None, "note": "unavailable"}
    try:
        return chop_score(symbol, as_of)
    except Exception as e:
        return {"score": None, "label": None, "note": f"unavailable: {e}"}


def _pm_memory(symbol: str, as_of: datetime, network: str | None = None) -> list[dict]:
    try:
        from desk.agents.memory import pm_memory
    except ImportError:
        return []
    try:
        mem = pm_memory(symbol, as_of, n=10, network=network)  # paper P&L must not teach the mainnet PM
    except Exception:
        return []
    if isinstance(mem, dict):  # memory returns {decisions, summary}; the prompt takes a list of lines
        return ([{"summary": mem["summary"]}] if mem.get("summary") else []) + list(mem.get("decisions") or [])
    try:
        return list(mem)
    except Exception:
        return []


def _process_intent(intent_id: UUID) -> Any:
    try:
        from desk.execution.oms import process_intent
    except ImportError:
        log.warning("oms.unavailable", intent_id=str(intent_id))
        return None
    return process_intent(intent_id)


def _send_alert(kind: str, message: str, network: str, **fields) -> None:
    try:
        from desk.alerts import send

        send(kind, message, network, **fields)
    except Exception:
        pass


def _default_llm_factory(profile: str | None) -> Callable[[str], Any]:
    def factory(role: str):
        from desk.llm.client import for_role  # lazy: provider failures become a clean run failure

        return for_role(role, profile=profile)

    return factory


def _budget_limits(profile: str) -> tuple[float | None, int | None]:
    try:
        from desk.settings import models_yaml

        p = models_yaml()["profiles"][profile]
        return p.get("budget_usd_per_run"), p.get("budget_tokens_per_run")
    except Exception:
        return None, None


class _LocalBudget:
    """Fallback when desk.llm.budget is unavailable. Same contract: charge(result) may raise."""

    def __init__(self, run_id, max_usd, max_tokens):
        self.run_id, self.max_usd, self.max_tokens = run_id, max_usd, max_tokens
        self.usd, self.tokens = 0.0, 0

    def charge(self, result) -> None:
        self.usd += result.cost_usd or 0.0
        self.tokens += (result.tokens_in or 0) + (result.tokens_out or 0)
        if self.max_tokens and self.tokens > self.max_tokens:
            raise BudgetExceeded(f"tokens {self.tokens} > {self.max_tokens}")
        if self.max_usd and self.usd > self.max_usd:
            raise BudgetExceeded(f"usd {self.usd:.4f} > {self.max_usd}")


def _make_budget(run_id: UUID, max_usd, max_tokens):
    try:
        from desk.llm.budget import Budget

        return Budget(run_id, max_usd, max_tokens)
    except Exception:
        return _LocalBudget(run_id, max_usd, max_tokens)


def _limits(network: str) -> dict:
    try:
        from desk.settings import network_config

        lim = network_config(network).limits  # type: ignore[arg-type]
        return {"max_order_notional_usd": lim.max_order_notional_usd, "max_leverage": lim.max_leverage}
    except Exception:
        return {"max_order_notional_usd": 50.0, "max_leverage": 2.0}  # tightest (mainnet) defaults


# ---------------- run context ----------------
@dataclass
class _Ctx:
    run_id: UUID
    symbol: str
    as_of: datetime
    network: str
    profile: str
    llm_for: Callable[[str], Any]
    budget: Any
    book: FactBook = field(default_factory=FactBook)
    levels: Levels = field(default_factory=Levels)
    chop: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def log(self):
        return log.bind(run_id=str(self.run_id), network=self.network)


def _summary(obj: BaseModel) -> dict:
    d = obj.model_dump(mode="json")
    keep = ("stance", "confidence", "direction", "conviction", "action", "decision", "notional_usd",
            "suggested_notional", "concede")
    return {k: d[k] for k in keep if k in d}


def _call(ctx: _Ctx, stage: str, agent: str, messages: list[dict], schema: type[BaseModel],
          round_: int = 0, repaired: bool = False) -> BaseModel:
    """One persisted, budgeted, evented LLM call."""
    step = runs.start_step(ctx.run_id, stage, agent, round_)
    runs.publish("agent.started", ctx.network, ctx.run_id, {"stage": stage, "agent": agent, "round": round_})
    try:
        llm = ctx.llm_for(agent)
        obj, res = llm.structured(messages, schema)
        with ctx.lock:
            runs.add_usage(ctx.run_id, res.tokens_in, res.tokens_out, res.cost_usd)
            ctx.budget.charge(res)
    except BudgetExceeded as e:
        runs.finish_step(step, "failed", error=f"budget exceeded: {e}")
        raise
    except Exception as e:
        failed = getattr(e, "result", None)  # StructuredOutputError carries the tokens all attempts spent
        if failed is not None:
            try:
                with ctx.lock:
                    runs.add_usage(ctx.run_id, failed.tokens_in, failed.tokens_out, failed.cost_usd)
                    ctx.budget.charge(failed)
            except BudgetExceeded as be:
                runs.finish_step(step, "failed", error=f"budget exceeded: {be}")
                raise be from e
        runs.finish_step(step, "failed", error=f"{type(e).__name__}: {e}")
        raise AgentFailed(f"{agent}: {type(e).__name__}: {e}") from e
    status = "repaired" if repaired or (getattr(res, "attempts", 1) or 1) > 1 else "done"
    runs.finish_step(step, status, output=obj.model_dump(mode="json"), result=res)
    runs.publish("agent.done", ctx.network, ctx.run_id,
                 {"stage": stage, "agent": agent, "round": round_, "status": status, "summary": _summary(obj)})
    return obj


def _parallel(fns: dict[str, Callable[[], Any]]) -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=len(fns)) as ex:
        futs = {k: ex.submit(f) for k, f in fns.items()}
        out, errors = {}, []
        for k, f in futs.items():
            try:
                out[k] = f.result()
            except Exception as e:
                errors.append(e)
    if errors:  # budget wins so the run ends cleanly rather than as a failure
        raise next((e for e in errors if isinstance(e, BudgetExceeded)), errors[0])
    return out


# ---------------- stages ----------------
def _analysts(ctx: _Ctx, tools) -> tuple[dict[str, dict], str]:
    sheets = {
        "market_analyst": market_sheet(tools, ctx.symbol, ctx.as_of, ctx.book, ctx.levels),
        "derivatives_analyst": derivatives_sheet(tools, ctx.symbol, ctx.as_of, ctx.book, ctx.levels, ctx.chop),
        "news_analyst": news_sheet(tools, ctx.symbol, ctx.as_of, ctx.book),
    }
    as_of = ctx.as_of.isoformat()
    fns = {r: (lambda r=r: _call(ctx, "analysts", r,
                                 prompts.analyst(r, ctx.symbol, as_of, render_sheet(ctx.book, sheets[r])),
                                 AnalystReport))
           for r in ANALYSTS}
    reports = {k: v.model_dump(mode="json") for k, v in _parallel(fns).items()}
    all_facts = "\n\n".join(f"## {s.name}\n{render_sheet(ctx.book, s)}" for s in sheets.values())
    return reports, all_facts


def _debate(ctx: _Ctx, facts: str, reports: dict) -> list[dict]:
    history: list[dict] = []
    prev: dict[str, float] = {}
    for rnd in range(1, MAX_DEBATE_ROUNDS + 1):
        snapshot = list(history)
        turns = _parallel({side: (lambda side=side, snapshot=snapshot, rnd=rnd: _call(
            ctx, "debate", side, prompts.debater(side, ctx.symbol, facts, reports, snapshot), DebateTurn, rnd))
            for side in ("bull", "bear")})
        for side in ("bull", "bear"):
            history.append({"round": rnd, "side": side, "turn": turns[side].model_dump(mode="json")})
        if any(t.concede for t in turns.values()):
            break
        if prev and all(abs(turns[s].confidence - prev[s]) < CONF_DELTA_STOP for s in turns):
            break
        prev = {s: t.confidence for s, t in turns.items()}
    return history


def _manager_violation(d: ResearchDecision, chop: dict, book: FactBook) -> str | None:
    if not book.valid(d.decisive_facts):
        return "decisive_facts must cite at least one valid fact id from the fact sheet"
    if d.direction == "no_trade" and d.conviction >= MIN_CONVICTION and chop.get("label") != "extreme":
        return (f"no_trade is only allowed when conviction < {MIN_CONVICTION} or chop label is 'extreme'; "
                f"your conviction is {d.conviction}. Pick long or short, or lower conviction honestly")
    return None


def _manager(ctx: _Ctx, facts: str, reports: dict, history: list[dict]) -> ResearchDecision:
    msgs = prompts.research_manager(ctx.symbol, facts, reports, history, ctx.chop)
    d = _call(ctx, "debate", "research_manager", msgs, ResearchDecision)
    v = _manager_violation(d, ctx.chop, ctx.book)
    if v:
        d = _call(ctx, "debate", "research_manager", prompts.repair(msgs, d.model_dump(mode="json"), v),
                  ResearchDecision, round_=1, repaired=True)
        v2 = _manager_violation(d, ctx.chop, ctx.book)
        if v2:
            ctx.log.warning("manager.rule_violation_kept", violation=v2)
    return d


def level_violations(intent: OrderIntent, side: Side, levels: Levels) -> list[str]:
    out = []
    if intent.side != side:
        out.append(f"side must be {side.value}")
    mark, a = levels.mark, levels.atr
    entry = intent.limit_price or mark
    if intent.limit_price is not None and mark and abs(intent.limit_price - mark) / mark > LIMIT_BAND:
        out.append(f"limit_price {intent.limit_price} is more than 0.5% from mark {mark}")
    tp = intent.take_profit
    if tp is not None and entry and ((side == Side.buy and tp <= entry) or (side == Side.sell and tp >= entry)):
        out.append(f"take_profit {tp} must be {'above' if side == Side.buy else 'below'} entry {entry} "
                   "(on the profit side), or null")
    if intent.stop_loss is None:
        out.append("stop_loss is required")
    elif a and entry:
        dist = abs(entry - intent.stop_loss)
        if not (STOP_ATR_MIN * a <= dist <= STOP_ATR_MAX * a):
            out.append(f"stop distance {dist:.4g} must be between {STOP_ATR_MIN}x and {STOP_ATR_MAX}x "
                       f"ATR ({a:.4g}), i.e. {STOP_ATR_MIN * a:.4g}..{STOP_ATR_MAX * a:.4g}")
    return out


def fallback_levels(intent: OrderIntent, side: Side, levels: Levels) -> OrderIntent:
    mark, a = levels.mark, levels.atr
    stop = mark - STOP_ATR_FALLBACK * a if side == Side.buy else mark + STOP_ATR_FALLBACK * a
    tp = intent.take_profit
    if tp is not None and ((side == Side.buy and tp <= mark) or (side == Side.sell and tp >= mark)):
        tp = None
    return OrderIntent(**{**intent.model_dump(), "side": side, "order_type": OrderType.limit,
                          "limit_price": mark, "stop_loss": stop, "take_profit": tp})


def _levels_text(lv: Levels) -> str:
    return "\n".join(f"{k}: {v:.6g}" if isinstance(v, float) else f"{k}: {v}" for k, v in
                     (("mark", lv.mark), ("ATR(14,1h)", lv.atr), ("24h swing high", lv.swing_high),
                      ("24h swing low", lv.swing_low)))


def _trader(ctx: _Ctx, d: ResearchDecision) -> tuple[OrderIntent | NoTrade, str | None]:
    lim = _limits(ctx.network)
    if ctx.levels.mark is None or ctx.levels.atr is None:
        return NoTrade(reason="insufficient data: no mark price or ATR as of this time"), None
    side = Side.buy if d.direction == "long" else Side.sell
    suggested = round(max(1.0, lim["max_order_notional_usd"] * d.conviction), 2)
    limits_text = (f"max_order_notional_usd: {lim['max_order_notional_usd']}\nmax_leverage: {lim['max_leverage']}\n"
                   f"suggested notional_usd (conviction-scaled): {suggested}")
    msgs = prompts.trader(ctx.symbol, d.direction, d.model_dump(mode="json"), _levels_text(ctx.levels), limits_text)
    out = _call(ctx, "trader", "trader", msgs, TraderOutput)
    if out.action == "no_trade" or out.intent is None:
        return NoTrade(reason=out.no_trade_reason or "trader declined"), None

    note = None
    intent = out.intent
    viol = level_violations(intent, side, ctx.levels)
    if viol:
        out2 = _call(ctx, "trader", "trader", prompts.repair(msgs, out.model_dump(mode="json"), "; ".join(viol)),
                     TraderOutput, round_=1, repaired=True)
        if out2.intent is not None and not level_violations(out2.intent, side, ctx.levels):
            intent, note = out2.intent, f"levels repaired after: {'; '.join(viol)}"
        else:
            base = out2.intent or intent
            intent = fallback_levels(base, side, ctx.levels)
            note = f"levels fell back to code (limit=mark, stop=mark{'-' if side == Side.buy else '+'}1.5*ATR) after: {'; '.join(viol)}"
    # read-only config bounds, enforced in code
    intent = intent.model_copy(update={
        "symbol": ctx.symbol,
        "notional_usd": min(intent.notional_usd, lim["max_order_notional_usd"]),
        "leverage": min(intent.leverage, lim["max_leverage"]),
    })
    return intent, note


def _evidence(ctx: _Ctx, note: str | None) -> list[dict]:
    ev = [e for k in ("mark", "atr", "swing_high", "swing_low", "funding", "oi_change", "open_interest")
          if (e := ctx.book.evidence(ctx.levels.ids.get(k)))]
    if note:
        ev.append({"label": "levels_note", "value": note, "source_table": "runs", "source_id": str(ctx.run_id)})
    return ev


def _risk(ctx: _Ctx, intent: OrderIntent, facts: str) -> dict[str, dict]:
    lim = _limits(ctx.network)
    lt = "\n".join(f"{k}: {v}" for k, v in lim.items())
    idict = intent.model_dump(mode="json")
    fns = {r: (lambda r=r: _call(ctx, "risk_debate", r, prompts.risk_voice(r, idict, ctx.chop, facts, lt), RiskView))
           for r in RISK_ROLES}
    return {k: v.model_dump(mode="json") for k, v in _parallel(fns).items()}


def _pm(ctx: _Ctx, intent: OrderIntent, views: dict) -> tuple[PMDecision, float]:
    memory = _pm_memory(ctx.symbol, ctx.as_of, ctx.network)
    pm = _call(ctx, "portfolio_manager", "portfolio_manager",
               prompts.portfolio_manager(intent.model_dump(mode="json"), views, ctx.chop, memory), PMDecision)
    final = 0.0
    if pm.decision == "approve":
        final = intent.notional_usd
    elif pm.decision == "resize":
        final = min(intent.notional_usd, pm.notional_usd or 0.0)
    return pm, round(final, 2)


# ---------------- orchestration ----------------
def _execute(ctx: _Ctx, tools=None) -> None:
    lg = ctx.log
    runs.publish("run.started", ctx.network, ctx.run_id,
                 {"symbol": ctx.symbol, "as_of": ctx.as_of.isoformat(), "profile": ctx.profile})
    try:
        tools = tools or _tools()
        ctx.chop = _chop_score(ctx.symbol, ctx.as_of)
        runs.set_chop(ctx.run_id, ctx.chop)
        reports, facts = _analysts(ctx, tools)
        history = _debate(ctx, facts, reports)
        decision = _manager(ctx, facts, reports, history)

        if decision.direction == "no_trade":
            return _no_trade(ctx, f"research manager: {decision.rationale}")
        result, note = _trader(ctx, decision)
        if isinstance(result, NoTrade):
            return _no_trade(ctx, result.reason)
        intent = result
        views = _risk(ctx, intent, facts)
        pm, final = _pm(ctx, intent, views)
        approved = pm.decision != "reject" and final > 0
        intent_id = runs.insert_intent(
            ctx.run_id, ctx.network, intent, _evidence(ctx, note), pm.decision, final if approved else 0.0,
            pm.reason, status="proposed" if approved else "pm_rejected")
        if not approved:
            return _no_trade(ctx, f"portfolio manager rejected: {pm.reason}", intent_id=intent_id)
        runs.finish_run(ctx.run_id, "completed", outcome="intent")
        runs.publish("run.intent", ctx.network, ctx.run_id,
                     {"intent_id": str(intent_id), "side": intent.side.value, "notional_usd": final,
                      "limit_price": intent.limit_price, "stop_loss": intent.stop_loss, "levels_note": note,
                      "pm_decision": pm.decision})
        runs.publish("run.completed", ctx.network, ctx.run_id, {"status": "completed", "outcome": "intent"})
        lg.info("run.intent", intent_id=str(intent_id), notional=final)
        try:
            _process_intent(intent_id)
        except Exception as e:  # the intent is stored; OMS failure must not rewrite the run outcome
            lg.error("oms.process_intent_failed", error=str(e))
            _send_alert("pipeline", f"OMS failed for intent {intent_id}: {e}", ctx.network, run_id=str(ctx.run_id))
    except BudgetExceeded as e:
        runs.finish_run(ctx.run_id, "budget_exceeded", error=str(e))
        runs.publish("run.failed", ctx.network, ctx.run_id, {"status": "budget_exceeded", "error": str(e)})
        runs.publish("run.completed", ctx.network, ctx.run_id, {"status": "budget_exceeded"})
        lg.warning("run.budget_exceeded", error=str(e))
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        runs.finish_run(ctx.run_id, "failed", error=err)
        runs.publish("run.failed", ctx.network, ctx.run_id, {"status": "failed", "error": err})
        lg.error("run.failed", error=err, tb=traceback.format_exc(limit=5))
        _send_alert("pipeline", f"Run {ctx.run_id} ({ctx.symbol}) failed: {err}", ctx.network,
                    run_id=str(ctx.run_id))


def _no_trade(ctx: _Ctx, reason: str, intent_id: UUID | None = None) -> None:
    runs.finish_run(ctx.run_id, "no_trade", outcome="no_trade")
    runs.publish("run.no_trade", ctx.network, ctx.run_id,
                 {"reason": reason, "intent_id": str(intent_id) if intent_id else None})
    runs.publish("run.completed", ctx.network, ctx.run_id, {"status": "no_trade", "outcome": "no_trade"})


def _prepare(symbol: str, as_of: datetime | None, trigger: str, profile: str | None,
             llm_factory: Callable[[str], Any] | None) -> _Ctx:
    from desk.settings import active_model_profile, active_network

    symbol = symbol.upper()
    as_of = (as_of or datetime.now(timezone.utc))
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    as_of = as_of.astimezone(timezone.utc)
    profile = profile or active_model_profile()
    network = active_network()
    max_usd, max_tokens = _budget_limits(profile)
    run_id = uuid4()
    runs.create_run(symbol, as_of, network, profile, trigger, max_usd, max_tokens, run_id=run_id)
    llm_for = llm_factory or _default_llm_factory(profile)
    return _Ctx(run_id=run_id, symbol=symbol, as_of=as_of, network=network, profile=profile,
                llm_for=llm_for, budget=_make_budget(run_id, max_usd, max_tokens))


def run_pipeline(symbol: str, as_of: datetime | None = None, trigger: str = "manual", profile: str | None = None,
                 *, llm_factory: Callable[[str], Any] | None = None, tools=None) -> UUID:
    """Run the full pipeline synchronously. Returns run_id; outcome is on the runs row."""
    ctx = _prepare(symbol, as_of, trigger, profile, llm_factory)
    _execute(ctx, tools)
    return ctx.run_id


def start_run(symbol: str, as_of: datetime | None = None, trigger: str = "manual", profile: str | None = None,
              *, llm_factory: Callable[[str], Any] | None = None, tools=None) -> UUID:
    """Create the runs row, run the pipeline in a daemon thread, return run_id immediately."""
    ctx = _prepare(symbol, as_of, trigger, profile, llm_factory)
    threading.Thread(target=_execute, args=(ctx, tools), name=f"run-{ctx.run_id}", daemon=True).start()
    return ctx.run_id
