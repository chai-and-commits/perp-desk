"""Results report: python -m desk.cli.report [--network testnet] [--write docs/RESULTS.md]"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from desk.db import fetch_all

START, END = "<!-- results:start -->", "<!-- results:end -->"
EVALS_DIR = Path(__file__).resolve().parents[2] / "evals" / "results"


def percentile(values: list[float], p: float) -> float | None:
    """Linear-interpolated percentile (p in 0..100)."""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _f(v, nd=1, pre="", suf=""):
    return "-" if v is None else f"{pre}{v:.{nd}f}{suf}"


def load_evals(evals_dir: Path = EVALS_DIR) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in sorted(evals_dir.glob("latest_*.json")) if evals_dir.exists() else []:
        try:
            out[p.stem[len("latest_"):]] = json.loads(p.read_text())
        except Exception:
            continue
    return out


def collect(network: str | None = None) -> dict:
    where = "WHERE (CAST(:n AS TEXT) IS NULL OR network = :n)"
    runs = fetch_all(
        f"SELECT model_profile, status, tokens_in, tokens_out, cost_usd, "
        f"EXTRACT(EPOCH FROM (finished_at - started_at)) AS dur FROM runs {where}", {"n": network})
    profiles: dict[str, dict] = {}
    for r in runs:
        p = profiles.setdefault(r["model_profile"], {"runs": 0, "completed": 0, "no_trade": 0,
                                                     "failed": 0, "durs": [], "cost": 0.0, "tokens": 0})
        p["runs"] += 1
        if r["status"] in ("completed", "no_trade", "failed"):
            p[r["status"]] += 1
        if r["dur"] is not None:
            p["durs"].append(float(r["dur"]))
        p["cost"] += float(r["cost_usd"] or 0)
        p["tokens"] += (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
    for p in profiles.values():
        p["p50"], p["p95"] = percentile(p["durs"], 50), percentile(p["durs"], 95)
        p["avg_cost"] = p["cost"] / p["runs"]
        p["avg_tokens"] = p["tokens"] / p["runs"]
    lat: dict[str, list[float]] = {}
    rtt: dict[str, list[float]] = {}
    for o in fetch_all("SELECT network, latency_ms, EXTRACT(EPOCH FROM (acked_at - submitted_at)) * 1000 AS rtt"
                       f" FROM orders {where} AND latency_ms IS NOT NULL", {"n": network}):
        lat.setdefault(o["network"], []).append(float(o["latency_ms"]))
        if o["rtt"] is not None:
            rtt.setdefault(o["network"], []).append(float(o["rtt"]))
    orders = {n: {"count": len(v), "p50": percentile(v, 50), "p95": percentile(v, 95),
                  "rtt_p50": percentile(rtt.get(n, []), 50), "rtt_p95": percentile(rtt.get(n, []), 95)}
              for n, v in sorted(lat.items())}
    return {"profiles": dict(sorted(profiles.items())), "orders": orders,
            "total_cost": sum(p["cost"] for p in profiles.values()), "evals": load_evals()}


def render(data: dict) -> str:
    ev = data["evals"]
    lines = ["| Model profile | Runs | Completed | No trade | Failed | Run p50 (s) | Run p95 (s) | "
             "Avg cost | Total cost | Avg tokens | Eval pass | Eval p50 (ms) | Eval cost |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    names = sorted(set(data["profiles"]) | set(ev))
    for n in names:
        p = data["profiles"].get(n, {"runs": 0, "completed": 0, "no_trade": 0, "failed": 0,
                                     "p50": None, "p95": None, "avg_cost": None, "cost": 0.0,
                                     "avg_tokens": None})
        e = ev.get(n)
        ep = "-" if not e else f"{e['pass_rate'] * 100:.0f}% ({e['passed']}/{e['total']})"
        lines.append(
            f"| {n} | {p['runs']} | {p['completed']} | {p['no_trade']} | {p['failed']} | "
            f"{_f(p['p50'], 1)} | {_f(p['p95'], 1)} | {_f(p['avg_cost'], 4, '$')} | "
            f"{_f(p['cost'], 4, '$')} | {_f(p['avg_tokens'], 0)} | {ep} | "
            f"{_f(e.get('p50_latency_ms') if e else None, 0)} | "
            f"{_f(e.get('cost_usd') if e else None, 4, '$')} |")
    lines += ["", "Signal-to-ack = market-data timestamp the gate priced on -> venue ack. "
              "Submit-to-ack = venue round trip only.", "",
              "| Network | Orders | Signal-to-ack p50 (ms) | p95 (ms) | Submit-to-ack p50 (ms) | p95 (ms) |",
              "|---|---|---|---|---|---|"]
    for n, o in data["orders"].items():
        lines.append(f"| {n} | {o['count']} | {_f(o['p50'], 0)} | {_f(o['p95'], 0)} | "
                     f"{_f(o.get('rtt_p50'), 0)} | {_f(o.get('rtt_p95'), 0)} |")
    if not data["orders"]:
        lines.append("| - | 0 | - | - | - | - |")
    lines += ["", f"Total LLM spend: ${data['total_cost']:.4f}"]
    return "\n".join(lines)


def write_results(path: Path, body: str) -> None:
    block = f"{START}\n{body}\n{END}"
    text = path.read_text() if path.exists() else "# Results\n"
    if START in text and END in text and text.index(START) < text.index(END):
        a, b = text.index(START), text.index(END) + len(END)
        text = text[:a] + block + text[b:]
    else:
        text = text.rstrip("\n") + "\n\n" + block + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="desk.cli.report")
    ap.add_argument("--network", choices=["paper", "testnet", "mainnet"])
    ap.add_argument("--write", type=Path, help="update the results block in this markdown file")
    a = ap.parse_args(argv)
    body = render(collect(a.network))
    print(body)
    if a.write:
        write_results(a.write, body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
