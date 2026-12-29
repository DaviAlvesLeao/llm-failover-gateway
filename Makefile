PYTHON ?= python3.12
BIN := .venv/bin

.PHONY: install run up down test lint

install: .venv/installed

.venv/installed: pyproject.toml
	$(PYTHON) -m venv .venv
	$(BIN)/pip install -q -e ".[dev]"
	touch $@

run: install
	@test -f .env || { echo "No .env yet. Copy .env.example and fill it in."; exit 1; }
	set -a; . ./.env; set +a; $(BIN)/python -m llm_gateway

up:
	docker compose up --build --detach --wait

down:
	docker compose down

test: install
	$(BIN)/pytest -q

lint: install
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
