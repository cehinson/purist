.DEFAULT_GOAL := help
.PHONY: help install format lint test selfcheck check

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install dev tools (ruff, mypy) into .venv
	uv sync

format: ## Format code and apply safe lint fixes
	uv run ruff format .
	uv run ruff check --fix .

lint: ## Run ruff and mypy
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy

test: ## Run the unit tests
	uv run python -m unittest discover -s tests -t . -q

selfcheck: ## Run strictpy on its own source
	uv run strictpy check src

check: lint test selfcheck ## Run everything CI runs
