.PHONY: up down db install migrate api web worker backfill test eval kill rearm fmt

PY ?= python
BACKEND = cd backend &&

up:            ## full stack on paper + free model
	docker compose up --build

db:            ## just Postgres
	docker compose up -d db

install:
	$(BACKEND) $(PY) -m pip install -e '.[dev]'
	cd web && pnpm install

migrate:
	$(BACKEND) $(PY) -m desk.db

api:
	$(BACKEND) uvicorn desk.api.main:app --reload --port 8000

worker:
	$(BACKEND) $(PY) -m desk.cli.worker

web:
	cd web && pnpm dev

backfill:      ## idempotent + resumable, 30 days candles + funding for BTC/ETH/SOL
	$(BACKEND) $(PY) -m desk.cli.backfill --days 30

test:
	$(BACKEND) $(PY) -m pytest -q

eval:          ## chat copilot eval suite on free and paid tiers
	$(BACKEND) $(PY) -m evals.run --profiles free,paid

kill:          ## kill switch from the command line (works with LLM provider down)
	$(BACKEND) $(PY) -m desk.cli.kill $(ARGS)

rearm:
	$(BACKEND) $(PY) -m desk.cli.kill --rearm

fmt:
	$(BACKEND) ruff check --fix . && ruff format .
