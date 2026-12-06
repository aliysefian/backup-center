SHELL := /bin/bash
DC      := docker compose
DEMO    := docker compose -f docker-compose.yml -f docker-compose.demo.yml
PY      ?= python3
VENV    ?= .venv

.PHONY: help init up down logs ps demo demo-down demo-reset venv test lint typecheck integration frontend-test frontend-build openapi lock

help:
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

init: ## create BACKUP_ROOT layout + generate secrets (idempotent)
	./infrastructure/scripts/init-storage.sh

up: init ## start the production stack
	$(DC) up -d --build

down: ## stop the stack (data stays under BACKUP_ROOT)
	$(DC) down

logs: ## follow logs
	$(DC) logs -f --tail=100

ps: ## container status
	$(DC) ps

demo: init ## start the TEST-ONLY demo (simulated production server)
	./infrastructure/demo/setup-demo.sh
	$(DEMO) up -d --build

demo-down: ## stop the demo
	$(DEMO) down

demo-reset: ## stop the demo AND delete the demo stack's data under BACKUP_ROOT (asks first)
	@read -p "Delete ALL data under BACKUP_ROOT (demo only)? [y/N] " a && [ "$$a" = "y" ]
	$(DEMO) down
	@. ./.env && rm -rf "$$BACKUP_ROOT"/{data,staging,verified,quarantine,repositories,recovery,logs}/* "$$BACKUP_ROOT"/*/.backup-center-marker
	./infrastructure/scripts/init-storage.sh

venv: ## python virtualenv with dev dependencies
	$(PY) -m venv $(VENV) && $(VENV)/bin/pip install -q -r backend/requirements.lock && $(VENV)/bin/pip install -q --no-deps -e backend && $(VENV)/bin/pip install -q pytest==9.2.0 ruff==0.17.6 mypy==2.4.1 types-PyYAML==6.0.12.20261122 "moto[s3]==5.2.6"

test: ## backend unit tests
	cd backend && ../$(VENV)/bin/pytest

lint: ## ruff + mypy
	cd backend && ../$(VENV)/bin/ruff check src tests && ../$(VENV)/bin/mypy src

typecheck: lint

integration: ## real-stack integration tests (demo stack must be running)
	DEMO_STACK=1 $(VENV)/bin/pytest tests/integration -p no:cacheprovider

frontend-test: ## lint + typecheck + unit tests via docker (no local node needed)
	docker run --rm -v $$PWD/frontend:/app -w /app node:22.12-alpine sh -c "npm ci --no-audit --no-fund && npm run lint && npm run typecheck && npm test"

frontend-build:
	$(DC) build frontend

openapi: ## regenerate docs/openapi.json
	cd backend && ../$(VENV)/bin/python -c "import json; from backup_center.api.app import app; json.dump(app.openapi(), open('../docs/openapi.json','w'), indent=1)"

lock: ## refresh pinned backend requirements
	$(VENV)/bin/pip freeze --exclude-editable | grep -vi -E '^(pytest|ruff|mypy|types-|iniconfig|pluggy|packaging|librt|pathspec|mypy-extensions)' > backend/requirements.lock
