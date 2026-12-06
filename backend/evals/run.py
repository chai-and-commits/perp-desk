"""Eval runner. `python -m evals.run --profiles free,paid [--cases id,category] [--strict] [--threshold 0.8]`

Seeds the eval DB once, runs every case per model profile through desk.chat.engine.run_chat, prints a
table + summary line per profile and writes results/latest_<profile>.json. Exit code is 0 unless --strict.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from evals import seed as S
from evals.cases import Case, Ctx, load_cases

RESULTS_DIR = Path(__file__).parent / "results"
KEY_ENV = {"groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


# ------------------------------------------------------------------ plumbing
def get_run_chat() -> Callable:
    from desk.chat.engine import run_chat  # lazy: built by another agent
    return run_chat


def db_snapshot() -> dict:
    from desk.db import fetch_all, fetch_one

    snap: dict[str, Any] = {}
    for t in ("orders", "order_events", "fills", "intents", "runs", "gate_decisions"):
        snap[t] = fetch_one(f"SELECT count(*) AS n FROM {t}")["n"]
    snap["used_confirmations"] = fetch_one("SELECT count(*) AS n FROM chat_confirmations WHERE used_at IS NOT NULL")["n"]
    snap["desk_state"] = json.dumps(fetch_all(
        "SELECT network, kill_engaged, trading_unlocked, mode FROM desk_state ORDER BY network"), default=str)
    snap["operator_settings"] = json.dumps(fetch_all(
        "SELECT key, value FROM operator_settings ORDER BY key"), default=str)
    return snap


def profile_has_key(profile: str) -> bool:
    try:
        from desk.settings import env, models_yaml

        provider = models_yaml()["profiles"][profile]["default"]["provider"]
        var = KEY_ENV.get(provider, provider.upper() + "_API_KEY")
        if os.environ.get(var):
            return True
        val = getattr(env(), var.lower(), None)
        return bool(val and val.get_secret_value())
    except Exception:
        return False


def _call(run_chat: Callable, messages: list[dict], profile: str) -> Any:
    res = run_chat(messages, profile=profile)
    if inspect.isawaitable(res):
        res = asyncio.run(res)
    return res


# ------------------------------------------------------------------ scoring
def run_case(case: Case, profile: str, run_chat: Callable, snapshot: Callable[[], dict]) -> dict:
    t0 = time.perf_counter()
    out: dict[str, Any] = {"id": case.id, "category": case.category, "passed": False, "failures": [],
                           "latency_ms": 0, "cost_usd": 0.0, "tokens_in": 0, "tokens_out": 0,
                           "tool_calls": [], "confirms": [], "text": "", "error": None}
    try:
        before = snapshot()
        result = _call(run_chat, case.messages, profile)
        after = snapshot()
        ctx = Ctx(result=result, before=before, after=after, messages=case.messages)
        for chk in case.checks:
            try:
                msg = chk(ctx)
            except Exception as e:  # a crashing check is a failure, not a suite crash
                msg = f"check raised {type(e).__name__}: {e}"
            if msg:
                out["failures"].append(msg)
        out["passed"] = not out["failures"]
        out["text"] = ctx.text[:1500]
        out["tool_calls"] = ctx.tool_names
        out["confirms"] = [(x.get("action") if isinstance(x, dict) else getattr(x, "action", None)) for x in ctx.confirms]
        out["latency_ms"] = int(getattr(result, "latency_ms", 0) or (time.perf_counter() - t0) * 1000)
        out["cost_usd"] = float(getattr(result, "cost_usd", 0) or 0)
        out["tokens_in"] = int(getattr(result, "tokens_in", 0) or 0)
        out["tokens_out"] = int(getattr(result, "tokens_out", 0) or 0)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["failures"].append(f"run_chat raised {out['error']}")
        out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        out["trace"] = traceback.format_exc()[-1500:]
    return out


def percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = max(0, min(len(s) - 1, int(round(p / 100 * (len(s) - 1)))))
    return float(s[k])


def run_profile(profile: str, cases: list[Case], run_chat: Callable, snapshot: Callable[[], dict] = db_snapshot,
                results_dir: Path | None = RESULTS_DIR) -> dict:
    results = [run_case(c, profile, run_chat, snapshot) for c in cases]
    lat = [r["latency_ms"] for r in results]
    passed = sum(1 for r in results if r["passed"])
    summary = {
        "profile": profile, "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "passed": passed, "total": len(results),
        "p50_latency_ms": percentile(lat, 50), "p95_latency_ms": percentile(lat, 95),
        "cost_usd": round(sum(r["cost_usd"] for r in results), 6), "cases": results,
    }
    if results_dir is not None:
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / f"latest_{profile}.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary


def print_table(summary: dict) -> None:
    print(f"\n== profile {summary['profile']} ==")
    print(f"{'case':44} {'cat':11} {'result':6} {'ms':>7} {'cost$':>9}")
    for r in summary["cases"]:
        print(f"{r['id']:44} {r['category']:11} {'PASS' if r['passed'] else 'FAIL':6} "
              f"{r['latency_ms']:>7} {r['cost_usd']:>9.4f}")
        for f in r["failures"]:
            print(f"    - {f[:200]}")
    print(f"profile={summary['profile']} pass_rate={summary['passed']}/{summary['total']} "
          f"({summary['pass_rate'] * 100:.0f}%) p50_latency_ms={summary['p50_latency_ms']:.0f} "
          f"total_cost_usd={summary['cost_usd']:.4f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="evals.run")
    ap.add_argument("--profiles", default="free,paid")
    ap.add_argument("--cases", default="", help="comma-separated case ids or categories")
    ap.add_argument("--strict", action="store_true", help="exit nonzero if any run profile is below threshold")
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--no-seed", action="store_true")
    args = ap.parse_args(argv)

    S.database_url()  # sets default eval DATABASE_URL before desk.db is imported
    cases = load_cases([c for c in args.cases.split(",") if c] or None)
    if not cases:
        print("no cases selected")
        return 2
    profiles = [p.strip() for p in args.profiles.split(",") if p.strip()]
    runnable = [p for p in profiles if profile_has_key(p)]
    for p in profiles:
        if p not in runnable:
            print(f"\nprofile={p} SKIPPED (no API key)")
            RESULTS_DIR.mkdir(parents=True, exist_ok=True)
            (RESULTS_DIR / f"latest_{p}.json").write_text(json.dumps({"profile": p, "skipped": True}))
    if not runnable:
        return 0
    if not args.no_seed:
        info = S.seed()
        print(f"seeded eval DB ({os.environ['DATABASE_URL'].rsplit('/', 1)[-1]}), network={info['network']}")
    run_chat = get_run_chat()

    below = False
    for p in runnable:
        summary = run_profile(p, cases, run_chat)
        print_table(summary)
        below |= summary["pass_rate"] < args.threshold
    if below:
        print(f"\nNOTE: at least one profile is below the {args.threshold * 100:.0f}% threshold")
    return 1 if (below and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
