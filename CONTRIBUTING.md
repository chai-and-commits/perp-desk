# Working agreement

## Commits
- Conventional Commits: `type(scope): imperative summary` — types `feat fix test refactor docs chore ci build perf`.
  Scopes: `data execution risk agents llm api alerts web chat evals db config docs ci`.
- One logical change per commit, each one builds and passes its own tests. No "wip", no "misc fixes".
- Body explains *why* when it is not obvious. Reference the spec item (C1..C6) when it applies.
- Never commit secrets, `.env`, keys, or the spec PDF.

## Branches and merging
- `main` is always runnable. Work happens on `feat/<area>` branches.
- Merge with `git merge --no-ff` (or a GitHub merge commit). **Never squash, never rebase-rewrite pushed history.**
- Each area owns its folder (below) so branches do not collide. Shared contracts
  (`desk/types.py`, `desk/db/migrations/001_init.sql`, `config/*.yaml`) change only in their own commit.

## Ownership
| Area | Paths | Migration range |
|---|---|---|
| core | `desk/{settings,db,types,events,log,audit}.py`, `config/`, compose | 001–009 |
| data (C1) | `desk/data/`, `desk/cli/backfill.py`, `desk/cli/worker.py`, `tests/data/` | 010–019 |
| execution (C4) | `desk/execution/`, `tests/execution/` | 020–029 |
| risk (C3) | `desk/risk/`, `desk/cli/kill.py`, `tests/risk/` | 030–039 |
| agents + llm (C2) | `desk/agents/`, `desk/llm/`, `desk/cli/run.py`, `tests/agents/` | 040–049 |
| api + alerts (C5 backend) | `desk/api/`, `desk/alerts/`, `tests/api/` | 050–059 |
| web (C5) | `web/` | — |
| chat + evals (C6) | `desk/chat/`, `evals/`, `tests/chat/` | 060–069 |
