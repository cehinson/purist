.DEFAULT_GOAL := help
.PHONY: help install format lint test versions selfcheck check

# strictpy supports Python 3.12 and newer. `make versions` runs the tests on each one.
PYTHONS := 3.12 3.13 3.14 3.15

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install dev tools (ruff, mypy, pytest, hypothesis) into .venv
	uv sync

format: ## Format code and apply safe lint fixes
	uv run ruff format .
	uv run ruff check --fix .

lint: ## Run ruff and mypy
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy

test: ## Run the tests in parallel and require full line and branch coverage
	uv run pytest -q -n auto --cov

versions: ## Run the tests on every supported Python (3.12 to 3.15), each in .venv-3.X
	@for v in $(PYTHONS); do \
		echo "--- Python $$v"; \
		UV_PROJECT_ENVIRONMENT=.venv-$$v uv run -q --python $$v pytest -q -n auto -p no:cacheprovider || exit 1; \
	done

selfcheck: ## Run strictpy on its own source and tests
	uv run strictpy check src tests

check: lint test selfcheck ## Run everything CI runs
