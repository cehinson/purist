.DEFAULT_GOAL := help
.PHONY: help install format lint test versions mypy-latest corpus selfcheck check release

# strictpy supports Python 3.12 and newer. `make versions` runs the tests on each one.
PYTHONS := 3.12 3.13 3.14 3.15
# What the tests need besides strictpy and mypy (the dev group, without its mypy pin).
TEST_TOOLS := --with hypothesis --with pydantic --with pytest --with pytest-xdist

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

mypy-latest: ## Run the tests against the newest mypy, before widening the supported range
	@uv run -q --isolated --no-project --with-editable . --with mypy $(TEST_TOOLS) \
		python -c "import mypy.version; print('--- mypy', mypy.version.__version__)"
	uv run -q --isolated --no-project --with-editable . --with mypy $(TEST_TOOLS) \
		pytest -q -n auto -p no:cacheprovider

CORPUS := /tmp/strictpy-corpus
BASE ?= main
corpus: ## Check 25 pinned open-source projects with BASE (default main) and this tree; diff
	uv run -q python scripts/corpus.py fetch
	rm -rf $(CORPUS)/base && mkdir -p $(CORPUS)/base && git archive $(BASE) src | tar -x -C $(CORPUS)/base
	uv run -q python scripts/corpus.py run --src $(CORPUS)/base/src --out $(CORPUS)/out-base
	uv run -q python scripts/corpus.py run --src src --out $(CORPUS)/out-head
	uv run -q python scripts/corpus.py diff $(CORPUS)/out-base $(CORPUS)/out-head > corpus-diff.txt
	uv run -q python scripts/corpus.py clean
	@head -n 40 corpus-diff.txt; echo "(full report: corpus-diff.txt)"

selfcheck: ## Run strictpy on its own source and tests
	uv run strictpy check src tests

check: lint test selfcheck ## Run lint, tests and selfcheck

VERSION = $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
release: check ## Build the package, install it in a fresh environment and run it
	rm -rf dist
	uv build -q
	@tmp=$$(mktemp -d); \
	uv venv -q $$tmp/venv && \
	VIRTUAL_ENV=$$tmp/venv uv pip install -q dist/*.whl && \
	$$tmp/venv/bin/strictpy --version && \
	$$tmp/venv/bin/strictpy check --fast src > /dev/null; \
	status=$$?; rm -rf $$tmp; exit $$status
	@echo "Built dist/ for $(VERSION). To release: git tag v$(VERSION) && git push origin v$(VERSION)"
