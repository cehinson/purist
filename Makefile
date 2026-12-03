.DEFAULT_GOAL := help
.PHONY: help install hooks format lint test versions mypy-latest selfcheck check release

# purist supports Python 3.12 and newer. `make versions` runs the tests on each one.
PYTHONS := 3.12 3.13 3.14 3.15
# What the tests need besides purist and mypy (the dev group, without its mypy pin).
TEST_TOOLS := --with hypothesis --with pydantic --with pytest --with pytest-xdist

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install dev tools (ruff, mypy, pytest, hypothesis) into .venv
	uv sync

hooks: ## Install the git hooks: format, lint and types on commit, tests on push
	uv run pre-commit install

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

selfcheck: ## Run purist on its own source and tests
	uv run purist check src tests

check: lint test selfcheck ## Run lint, tests and selfcheck

VERSION = $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
release: check ## Build the package, install it in a fresh environment and run it
	@! grep -q '^## Unreleased' CHANGELOG.md || \
		{ echo "CHANGELOG.md has '## Unreleased': set the version in pyproject.toml and use it as that heading"; exit 1; }
	rm -rf dist
	uv build -q
	@tmp=$$(mktemp -d); \
	uv venv -q $$tmp/venv && \
	VIRTUAL_ENV=$$tmp/venv uv pip install -q dist/*.whl && \
	$$tmp/venv/bin/purist --version && \
	$$tmp/venv/bin/purist check --fast src > /dev/null; \
	status=$$?; rm -rf $$tmp; exit $$status
	@echo "Built dist/ for $(VERSION). To release: git tag v$(VERSION) && git push origin v$(VERSION)"
