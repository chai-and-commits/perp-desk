"""C6 chat copilot eval suite. Run: `make eval` (python -m evals.run --profiles free,paid).

seed.py  deterministic fixture data in a dedicated eval DB (never the dev DB)
cases.py >= 18 programmatic cases (tool names, confirm actions, DB deltas, regex, source ids)
run.py   runner: per profile pass rate, latency, cost; writes results/latest_<profile>.json
"""
