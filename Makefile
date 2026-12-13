.DEFAULT_GOAL := help
.PHONY: help install hooks format lint test versions mypy-latest selfcheck check release tag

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
	@[ -n "$(FROM_TAG)$$CI" ] || echo "Built dist/ for $(VERSION). Nothing is published yet: run 'make tag' to tag v$(VERSION) and start the release workflow."

tag: ## Check main is clean and pushed, run release, then tag the version and push it to publish
	@test -z "$$(git status --porcelain)" || { echo "The working tree has changes: commit or stash them"; exit 1; }
	@test "$$(git branch --show-current)" = main || { echo "Not on main"; exit 1; }
	@git fetch -q origin main
	@test "$$(git rev-parse HEAD)" = "$$(git rev-parse origin/main)" || { echo "main and origin/main differ: push or pull first"; exit 1; }
	@! git rev-parse -q --verify "refs/tags/v$(VERSION)" > /dev/null || { echo "Tag v$(VERSION) already exists"; exit 1; }
	$(MAKE) release FROM_TAG=1
	git tag v$(VERSION)
	git push origin v$(VERSION)
	@echo "Pushed v$(VERSION). The release workflow publishes to PyPI, then creates the GitHub release:"
	@echo "  https://github.com/cehinson/purist/actions/workflows/release.yml"
	@command -v gh > /dev/null || { echo "Install gh to watch the workflow from here."; exit 0; }; \
	for i in 1 2 3 4 5 6; do \
		id=$$(gh run list --workflow release.yml --branch v$(VERSION) --limit 1 --json databaseId -q '.[0].databaseId'); \
		[ -n "$$id" ] && break; sleep 5; \
	done; \
	if [ -z "$$id" ]; then echo "The workflow run hasn't appeared yet: check the link above."; exit 1; fi; \
	gh run watch "$$id" --exit-status
