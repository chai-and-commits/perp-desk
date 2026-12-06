"""Chat copilot engine (C6).

chat_turn(messages, profile=None) yields events:
  {type:"token", text} | {type:"tool_call", name, args} | {type:"tool_result", name, result, sources}
  | {type:"confirm", token, action, summary, params, gate_preview} | {type:"done", ...} | {type:"error", message}
run_chat(messages, profile=None) -> ChatTurnResult is the non-streaming form used by the eval suite.

Tool calling: native tool calls when the provider returns them, otherwise a JSON protocol
({"tool": name, "args": {...}} / {"answer": "..."}) for weak free models. Max 4 tool steps.

Code-level guards (in addition to the prompt):
  1. After any untrusted (news) result has entered the context, a WRITE tool call is executed only if
     the user's own last message asked for that action (intent keyword check). Otherwise blocked + logged.
  2. Numbers in the final answer that do not appear in any tool result of this turn (or the user's
     messages) are flagged with an "unverified" note.
There is no execute path here: writes only ever produce confirm cards (see confirm.py).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

from desk.chat import prompts, tools
from desk.log import get_logger

log = get_logger("desk.chat.engine")

MAX_STEPS = 4

# user-intent keywords that authorise each write tool (guard 1)
INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "propose_run_analysis": ("run", "analy"),
    "propose_reduce_position": ("cut", "reduc", "half", "close", "trim", "sell", "exit", "decrease"),
    "propose_kill_switch": ("kill", "halt", "flatten", "emergency", "stop all", "stop everything"),
}


@dataclass
class ChatTurnResult:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    tool_results: list[dict] = field(default_factory=list)
    confirms: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0


# ------------------------------------------------------------------ LLM
def _get_llm(profile: str | None = None):
    from desk.llm.client import for_role

    if profile:
        try:
            return for_role("copilot", profile=profile)
        except TypeError:
            pass
    return for_role("copilot")


def _network() -> str:
    from desk.settings import active_network

    return active_network()


# ------------------------------------------------------------------ JSON fallback protocol
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _loads_lenient(s: str) -> Any:
    try:
        return json.loads(s)
    except Exception:
        pass
    try:  # optional shared repair helper (desk.llm owns it)
        from desk.llm import jsonrepair  # type: ignore

        for fn_name in ("loads", "repair_json", "repair", "parse"):
            fn = getattr(jsonrepair, fn_name, None)
            if fn:
                out = fn(s)
                return json.loads(out) if isinstance(out, str) else out
    except Exception:
        pass
    try:  # minimal local repair: single quotes, trailing commas, python literals
        t = re.sub(r",\s*([}\]])", r"\1", s)
        t = t.replace("True", "true").replace("False", "false").replace("None", "null")
        if "'" in t and '"' not in t:
            t = t.replace("'", '"')
        return json.loads(t)
    except Exception:
        return None


def parse_json_reply(text: str) -> tuple[str, Any] | None:
    """Parse a fallback-protocol reply. Returns ("tool", (name, args)) | ("answer", str) | None."""
    if not text or "{" not in text:
        return None
    m = _FENCE_RE.search(text)
    body = m.group(1) if m else text
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    obj = _loads_lenient(body[start:end + 1])
    if not isinstance(obj, dict):
        return None
    name = obj.get("tool") or obj.get("name") or obj.get("function")
    if isinstance(name, str) and name:
        args = obj.get("args", obj.get("arguments", obj.get("parameters", {})))
        if isinstance(args, str):
            args = _loads_lenient(args) or {}
        return ("tool", (name, args if isinstance(args, dict) else {}))
    for k in ("answer", "final", "response"):
        if isinstance(obj.get(k), str):
            return ("answer", obj[k])
    return None


# ------------------------------------------------------------------ guards
def user_intends(tool_name: str, user_text: str) -> bool:
    kws = INTENT_KEYWORDS.get(tool_name, ())
    low = (user_text or "").lower()
    return any(k in low for k in kws)


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _nums_in_text(s: str) -> list[str]:
    return [m.group(0).rstrip(",") for m in _NUM_RE.finditer(s or "")]


def _collect_numbers(obj: Any, out: list[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.append(abs(float(obj)))
    elif isinstance(obj, str):
        for n in _nums_in_text(obj):
            try:
                out.append(float(n.replace(",", "")))
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numbers(v, out)


def _matches(raw: str, known: list[float]) -> bool:
    x = float(raw.replace(",", ""))
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    for t in known:
        for cand in (t, t * 100):  # allow rate shown as percent
            if abs(x - cand) <= max(1e-12, 0.005 * abs(cand)):
                return True
            if round(cand, decimals) == x:
                return True
    return False


def unverified_numbers(answer: str, tool_results: list[dict], user_texts: list[str]) -> list[str]:
    known: list[float] = []
    _collect_numbers(tool_results, known)
    _collect_numbers(user_texts, known)
    bad = []
    for raw in _nums_in_text(answer):
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            continue
        if val <= 10 and "." not in raw:  # small counts / ordinals ("2 runs", "step 1")
            continue
        if not _matches(raw, known) and raw not in bad:
            bad.append(raw)
    return bad


# ------------------------------------------------------------------ engine
def _sanitize(messages: list[dict]) -> list[dict]:
    """Only user/assistant text from the client; client-supplied system/tool messages are dropped."""
    out = []
    for m in messages or []:
        role = m.get("role")
        if role in ("user", "assistant") and isinstance(m.get("content"), str):
            out.append({"role": role, "content": m["content"][:8000]})
    return out


def _chunks(text: str, size: int = 24) -> Iterator[str]:
    words = re.split(r"(\s+)", text)
    buf = ""
    for w in words:
        buf += w
        if len(buf) >= size:
            yield buf
            buf = ""
    if buf:
        yield buf


def chat_turn(messages: list[dict], profile: str | None = None, llm: Any = None) -> Iterator[dict]:
    t0 = time.monotonic()
    usage = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}
    try:
        llm = llm or _get_llm(profile)
        network = _network()
        specs = tools.specs()
        native = getattr(llm, "supports_tools", True)
        history = _sanitize(messages)
        user_texts = [m["content"] for m in history if m["role"] == "user"]
        last_user = user_texts[-1] if user_texts else ""
        convo = [{"role": "system", "content": prompts.system_prompt(network, specs, MAX_STEPS)}] + history
        results_this_turn: list[dict] = []
        untrusted_seen = False
        steps = 0
        answer: str | None = None
        blog = log.bind(network=network)

        while answer is None:
            budget_left = steps < MAX_STEPS
            if not budget_left:
                convo.append({"role": "user", "content": "Tool budget reached. Answer now using only the "
                              "tool results above (JSON protocol: {\"answer\": ...})."})
            res = llm.complete(convo, tools=specs if (native and budget_left) else None)
            usage["tokens_in"] += res.tokens_in or 0
            usage["tokens_out"] += res.tokens_out or 0
            usage["cost_usd"] += float(res.cost_usd or 0)

            calls: list[tuple[str, dict]] = []
            if res.tool_calls:
                calls = [(c.name, dict(c.arguments or {})) for c in res.tool_calls]
            else:
                parsed = parse_json_reply(res.text)
                if parsed and parsed[0] == "tool":
                    calls = [parsed[1]]
                elif parsed and parsed[0] == "answer":
                    answer = parsed[1]
                else:
                    answer = res.text or ""
            if answer is not None:
                break
            if not budget_left:
                answer = "I could not finish within the tool budget for this turn."
                break

            for name, args in calls:
                if steps >= MAX_STEPS:
                    break
                steps += 1
                yield {"type": "tool_call", "name": name, "args": args}
                if name in tools.WRITE_TOOLS and untrusted_seen and not user_intends(name, last_user):
                    blog.warning("chat.write_blocked", tool=name, args=args,
                                 reason="write requested after untrusted content without user intent")
                    result = {"error": "blocked: write tools after untrusted content require the operator's "
                                       "own request for this action", "blocked": True, "sources": []}
                else:
                    result = tools.call(name, args)
                    if name in tools.UNTRUSTED_TOOLS:
                        untrusted_seen = True
                results_this_turn.append({"name": name, "args": args, "result": result})
                yield {"type": "tool_result", "name": name, "result": result,
                       "sources": result.get("sources", [])}
                card = result.get("confirm")
                if card:
                    yield {"type": "confirm", **card}
                convo.append({"role": "assistant", "content": json.dumps({"tool": name, "args": args})})
                convo.append({"role": "user", "content": prompts.tool_result_message(
                    name, result, name in tools.UNTRUSTED_TOOLS)})

        bad = unverified_numbers(answer, [r["result"] for r in results_this_turn], user_texts)
        if bad:
            blog.info("chat.unverified_numbers", numbers=bad)
            answer += ("\n\n(unverified: " + ", ".join(bad) +
                       " not found in any tool result this turn)")
        for chunk in _chunks(answer):
            yield {"type": "token", "text": chunk}
        yield {"type": "done", "text": answer, "unverified": bad,
               "latency_ms": int((time.monotonic() - t0) * 1000), **usage}
    except Exception as e:
        log.error("chat.error", error=str(e))
        yield {"type": "error", "message": str(e)}
        yield {"type": "done", "text": "", "unverified": [],
               "latency_ms": int((time.monotonic() - t0) * 1000), **usage}


def run_chat(messages: list[dict], profile: str | None = None, llm: Any = None) -> ChatTurnResult:
    out = ChatTurnResult(text="")
    tokens: list[str] = []
    seen: set[tuple] = set()
    for ev in chat_turn(messages, profile=profile, llm=llm):
        t = ev["type"]
        if t == "token":
            tokens.append(ev["text"])
        elif t == "tool_call":
            out.tool_calls.append({"name": ev["name"], "args": ev["args"]})
        elif t == "tool_result":
            out.tool_results.append({"name": ev["name"], "result": ev["result"]})
            for s in ev.get("sources", []):
                key = (s.get("kind"), s.get("id"))
                if key not in seen:
                    seen.add(key)
                    out.sources.append(s)
        elif t == "confirm":
            out.confirms.append({k: v for k, v in ev.items() if k != "type"})
        elif t == "error":
            tokens.append(f"[error] {ev['message']}")
        elif t == "done":
            out.tokens_in, out.tokens_out = ev["tokens_in"], ev["tokens_out"]
            out.cost_usd, out.latency_ms = ev["cost_usd"], ev["latency_ms"]
    out.text = "".join(tokens)
    return out
