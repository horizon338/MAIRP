PY := uv run
COMPOSE := docker compose

.PHONY: dev db wait migrate bootstrap run test lint fmt down

db:
	$(COMPOSE) up -d db

wait:
	@echo "等待 PostgreSQL 就绪..."
	@until $(COMPOSE) exec -T db pg_isready -U mairp -d mairp >/dev/null 2>&1; do sleep 1; done

migrate:
	$(PY) alembic upgrade head

bootstrap:
	$(PY) python -m src.db.bootstrap

run:
	$(PY) uvicorn src.api.main:app --reload --port 8000

dev: db wait migrate bootstrap run

test: migrate bootstrap
	$(PY) alembic check
	$(PY) pytest -q

lint:
	$(PY) ruff check .
	$(PY) ruff format --check .

fmt:
	$(PY) ruff format .
	$(PY) ruff check --fix .

down:
	$(COMPOSE) down
