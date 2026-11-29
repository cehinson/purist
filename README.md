# strictpy

An opinionated Python linter that enforces a **functional core, imperative shell** design:
pure, immutable, exhaustively typed domain logic, with all I/O and wiring at the edges.

- Design: [docs/DESIGN.md](docs/DESIGN.md)
- Rules: [docs/RULES.md](docs/RULES.md)

`strictpy` has no runtime dependencies. It uses only the Python standard library.

It runs on Python 3.12 and newer, and checks code written for the Python it runs on: it
parses with that Python's own `ast`. Code using newer syntax, such as 3.15's `lazy import`,
needs strictpy run on 3.15; an older Python reports those files as E999 syntax errors.

## Install

Add it to the project it checks, as a development dependency, with the `types` extra:

```sh
uv add --dev "strictpy[types] @ git+ssh://git@github.com/cehinson/strictpy"
uv run strictpy check
```

The `types` extra installs the supported mypy, which the type tier needs. mypy type-checks
your code against the packages installed in the environment strictpy runs in, so strictpy
belongs in the project's own environment: a global install (`uv tool install`) can't see
the project's dependencies. Without the extra, strictpy runs the syntax tier only.

strictpy's type tier uses mypy's internals, so the extra pins the mypy versions it is tested
with (currently `>=2.4.1,<2.5`). With another mypy installed, strictpy warns and tries it;
if the type tier fails, it says why and runs the syntax rules alone.

## Usage

Configure zones in `pyproject.toml`:

```toml
[tool.strictpy]
core             = ["myapp.domain"]          # pure, immutable, exhaustive
kernel           = ["myapp.numerics"]        # pure outside, may mutate locals
composition_root = ["myapp.main", "myapp.__main__"]
core_tests       = ["tests/domain"]
baseline         = ".strictpy-baseline.json"
```

Everything not listed is shell. Common libraries (FastAPI, SQLAlchemy, pydantic, Flask, Typer,
Click, Celery, Hypothesis) work without configuration: routers, apps and tables may be declared at
module level in the shell, and pydantic validation counts as pure. Exclude generated code such as
migrations with `exclude = ["src/myapp/migrations/versions"]`.

For a library, set `kind = "library"`. A library's users' code is its composition root, and
users extend it by subclassing. So outside core it may build and wire its own objects (DI001,
DI002), its classes may be subclassed (SUM004; only `@final` classes count as closed for
exhaustiveness), and an optional extra may be marked missing
(`except ImportError: brotli = None`, ERR003). It may also reject bad arguments with
`ValueError` and `TypeError` in core (ERR002). That last one can be set on its own:

```toml
raise_policy   = "preconditions"            # or "values", the default for applications
allowed_raises = ["mylib.errors.InvalidArgument"]   # extra exceptions core may raise
```

Then:

```sh
strictpy check                  # all files in the project
strictpy check --fast           # syntax rules only, no mypy
strictpy check --format hook F  # for agent hooks: stderr + exit 2 on problems
strictpy check --format sarif   # for GitHub code scanning
strictpy check --diff origin/main  # only changed lines; new suppressions fail (SUP004)
strictpy check --fix            # apply safe fixes (adds `Final`), then report the rest
strictpy check --fix --dry-run  # show the fixes as a diff; change nothing
strictpy baseline               # record existing problems; only new ones fail
strictpy baseline --dry-run     # show what would change, write nothing
strictpy zones                  # which zone each module is in
strictpy rules                  # list rules
strictpy explain EFF005         # explain one rule
```

Suppress one rule on one line, with a reason:

```python
x = vendor.f(y)  # strictpy: allow[EFF001] reason="vendored, prints only in debug"
```

Rules run in two tiers:

- **Syntax tier** (always; `--fast` runs only this): LAY001-004, EFF001/003/005/006/008,
  IMM001/002/006/007, MOD001-004, SUM004, ERR001-004, RES002, TST001, SUP001-003.
- **Type tier** (needs mypy in the same environment): IMM003-006, MOD001, SUM001-003/005,
  DI001-003, EFF004, PAR002, RES001/003, USE002, plus mypy's own errors as `MYPY`. mypy is not
  a dependency of strictpy: if it is not installed, strictpy says so and runs the syntax tier.
- **Purity** (with the type tier): EFF002, EFF007, MOD003's graph part, PAR001, USE001 and
  AIO001 use a call graph of every checked function. Library functions count as pure only if
  listed; add yours with `pure_functions = ["vendor.money.*"]`. Write names the way you import
  them: strictpy finds where each is defined, so `socket.htons` also covers `_socket.htons`,
  where typeshed defines it.
- **Opt-in** (off unless listed in `enable = ["ERR005"]`): ERR005 (hidden raises in core:
  `table[key]`, `next(it)`, `int(text)`) and EFF009 (core output that depends on set order).

The type tier can only judge code whose imports mypy can see. When a checked file imports a
package mypy can't find, strictpy says which ones, and whether each is not installed or
installed without type information: rules that need types say nothing about code using them,
which must not look like a clean result. Install them where strictpy runs.

Which library modules do I/O comes from two places: a built-in list of I/O libraries
(`requests`, `redis`, `sqlalchemy`, ...) plus `io_modules = [...]`, and, with the type tier,
the installed source of the libraries the project imports. A library module that itself
imports `socket`, `ssl`, `subprocess`, `sqlite3`, `http.client` (and a few more) counts as an
I/O module. Libraries are read, never imported. Compiled libraries have nothing to read, so
some I/O will always go unnoticed unless listed in `io_modules`.

Checking some files (`strictpy check tests/test_x.py`) type-checks them against the rest of
the project as source: mypy looks up first-party imports under `source_roots` (default
`["src", "."]`) and reports type errors only for the files you named.

See [docs/RULES.md](docs/RULES.md).

## Development

```sh
make install   # uv sync: ruff and mypy into .venv
make format    # ruff format + safe fixes
make check     # lint (ruff, mypy) + tests (100% line and branch coverage) + strictpy on itself and its tests
make versions  # the tests on every supported Python, 3.12 to 3.15
make mypy-latest  # the tests against the newest mypy, before widening the supported range
make corpus    # 25 pinned open-source projects, checked with main and this tree, diffed
make help      # all targets
```

`make corpus` (`BASE=<ref>` to compare with something other than `main`) is how a rule
change is judged: every finding that disappears should be a false positive, and every new
one a real problem. It downloads source tarballs into `/tmp/strictpy-corpus`, never runs
them, and deletes them at the end; the report is `corpus-diff.txt`.

Development uses Python 3.15 (`.python-version`). mypy checks strictpy's own code against 3.12, the oldest supported version.
