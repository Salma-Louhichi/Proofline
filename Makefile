.DEFAULT_GOAL := help
SHELL := /bin/bash

help: ## Show this help
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-14s %s\n", $$1, $$2}'

install: ## Create the virtualenv and install pre-commit hooks
	uv sync
	uv run pre-commit install

lint: ## Ruff (lint + format check) and mypy --strict
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

fmt: ## Format and autofix
	uv run ruff format .
	uv run ruff check --fix .

test: ## Unit tests with coverage, then ShopLite's own tests
	uv run pytest -m "not docker" --cov
	cd benchmark/shoplite && uv run --project ../.. pytest

test-docker: up ## Integration tests against real containers
	uv run pytest -m docker

openapi: ## Regenerate ShopLite's openapi.json
	cd benchmark/shoplite && uv run --project ../.. python export_openapi.py

bench-check: ## Prove every seeded bug is detectable
	uv run proofline bench check

bug-branches: ## Create or refresh the bug/* branches from the patches
	uv run proofline bench branches

build: ## Build ShopLite and the runner image
	docker compose build
	docker compose --profile build-only build runner

up: build ## Start ShopLite on http://localhost:8000
	docker compose up -d --wait shoplite

down: ## Stop everything
	docker compose down

smoke: up ## Run the example suite in the sandbox against ShopLite
	uv run proofline sandbox run examples/shoplite_smoke --target shoplite

audit: ## Known-vulnerability scan of every dependency set
	uv run pip-audit --skip-editable
	uv run pip-audit --strict -r runner/requirements.txt -r benchmark/shoplite/requirements.txt

.PHONY: help install lint fmt test test-docker openapi bench-check bug-branches build up down smoke audit
