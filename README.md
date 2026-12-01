# strictpy

A Python linter for code with a pure, immutable core and all I/O at the edges.

- Checks that core code has no side effects.
- Checks that data is immutable.
- Checks that every case of a closed type is handled.
- Checks that dependencies are passed in, not created.
- No runtime dependencies. Uses mypy, if installed, for the rules that need types.

More detail:

- Design: [docs/DESIGN.md](docs/DESIGN.md)
- Rules: [docs/RULES.md](docs/RULES.md)
- Changes: [CHANGELOG.md](CHANGELOG.md)

## Install

Add strictpy to the project as a development dependency:

```sh
uv add --dev "strictpy[types]"
```

Until strictpy is on PyPI, install it from Git:

```sh
uv add --dev "strictpy[types] @ git+ssh://git@github.com/cehinson/strictpy"
```

- The `types` extra installs mypy.
- The `lsp` extra installs pygls, for the language server that editors use (see [Editors](#editors)).
- Install strictpy in the project's own environment, not as a global tool. mypy can only see packages installed next to it.
- Without mypy, only the rules that don't need types run.
- Needs Python 3.12 or newer. Code that uses newer syntax needs strictpy run on that newer Python.

## Getting started

1. Run the check:

   ```sh
   uv run strictpy check
   ```

   It first says what it couldn't check, then ends with a summary by rule. Where a rule's
   findings sit in one folder, the summary says so: often test data to add to `exclude`.

   ```text
   strictpy: types for 75% of calls. mypy can't find 3 imported packages: click, jinja2,
   yaml. Install the project's dependencies where strictpy runs to check the rest.
   ...
   Found 412 problems in 57 files. [*] 120 fixable with `strictpy check --fix`.

     MOD002     120  Module-level constants are Final          all fixable
     MOD003      64  No side effects at import time            47 in tests/scripts/
     ...
   ```

2. List modules that are ready to be core: pure, and with nothing more the core rules
   would report. Modules that are close are listed with what to fix first.

   ```sh
   uv run strictpy zones --suggest
   ```

3. Add the ones you want to `pyproject.toml`:

   ```toml
   [tool.strictpy]
   core = ["myapp.domain"]
   composition_root = ["myapp.main"]
   ```

4. On an existing codebase, set `baseline = "strictpy-baseline.json"` and record current problems with `strictpy baseline`. After that, only new problems fail.

## Zones

Each module is in one zone. The zone decides which rules apply.

- **core**: domain logic. Pure functions and immutable data.
- **kernel**: fast numeric code. Pure from the outside; may change its own local buffers.
- **shell**: I/O, adapters and services. Modules not listed in the config are shell.
- **composition root**: the entry point that builds services and starts the program.

## Commands

```sh
strictpy check                     # check the project
strictpy check src/app/core.py     # check some files
strictpy check --fast              # skip mypy and the rules that need it
strictpy check --diff origin/main  # only lines changed since a branch
strictpy check --fix               # apply safe fixes, then report the rest
strictpy check --format concise    # one line per problem
strictpy check --format json       # also: text, hook, sarif
strictpy baseline                  # record current problems
strictpy zones                     # show each module's zone
strictpy zones --suggest           # list modules that could be core
strictpy rules                     # list the rules
strictpy explain EFF002            # explain one rule
strictpy server                    # the language server, for editors
```

Exit status:

- 0: no problems
- 1: problems found
- 2: usage or configuration error

## Settings

Settings go in `[tool.strictpy]` in `pyproject.toml`.

- Module settings take module names and include submodules.
- Path settings are relative to the project root.
- Unknown keys are an error.

| Setting | Default | Meaning |
|---|---|---|
| `core` | `[]` | Modules in the core zone. |
| `kernel` | `[]` | Modules in the kernel zone. |
| `composition_root` | `[]` | Entry-point modules. |
| `tests` | `["tests"]` | More test directories, besides `tests/`, `test/` and `test_*.py` files anywhere. Rules about production design skip tests. |
| `core_tests` | `[]` | Test directories for core code. These may not use mocks. |
| `kind` | `"application"` | Set to `"library"` for a library. |
| `raise_policy` | depends on `kind` | `"preconditions"` lets core raise `ValueError` and `TypeError` for bad arguments. |
| `allowed_raises` | `[]` | Other exceptions core may raise. |
| `immutable_types` | `[]` | Library classes to treat as immutable. |
| `pure_functions` | `[]` | Library functions to treat as pure, by name or `prefix.*`. |
| `io_modules` | `[]` | Library modules that do I/O, in addition to the built-in list. |
| `framework_globals` | `[]` | Library classes the shell may create at module level. |
| `not_resources` | `[]` | Classes with `close()` that don't need a `with` block. |
| `resources` | `[]` | Subclasses of those that do. |
| `source_roots` | `["src", "."]` | Where module names start. |
| `exclude` | `[]` | Paths never checked. |
| `enable` | `[]` | Rules that are off by default, to turn on. |
| `disable` | `[]` | Rules to turn off. |
| `baseline` | none | The baseline file. |
| `suppression_budget` | `0` | New suppressions allowed by `--diff`. |

FastAPI, SQLAlchemy, pydantic, Flask, Typer, Click, Celery and Hypothesis work without extra settings.

## Suppressions

Allow one rule on one line, with a reason:

```python
x = vendor.f(y)  # strictpy: allow[EFF002] reason="vendored, pure, not annotated"
```

- A suppression must name one rule and give a reason.
- An unused suppression is reported.

## mypy

- strictpy uses mypy's internals, so it is tested with specific mypy versions (see `backends/support.py`).
- With another version, strictpy prints a warning and tries anyway. If that fails, it runs the other rules.
- mypy runs with the project's own mypy settings. Its errors are reported as `MYPY`.
- strictpy warns when mypy can't find an imported package, or when many calls have no types.

## pre-commit

The shipped hook runs the rules that don't need types:

```yaml
repos:
  - repo: https://github.com/cehinson/strictpy
    rev: v0.5.0
    hooks:
      - id: strictpy-fast
```

pre-commit installs hooks in a separate environment where mypy can't see your packages. For the full check, add a local hook:

```yaml
  - repo: local
    hooks:
      - id: strictpy
        name: strictpy
        entry: uv run strictpy check
        language: system
        types: [python]
        pass_filenames: false
```

## Editors

`strictpy server` is a language server. Editors that speak the Language Server Protocol
show its findings as you work, and offer its fixes as quick fixes. Install the extra:

```sh
uv add --dev "strictpy[types,lsp]"
```

Run the server from **the project's own environment** (`.venv/bin/strictpy`), so mypy can
see the project's packages.

- The rules that need types run when the server starts and each time you save, over the
  whole project, so a change in one file updates the findings in the files that use it.
- The other rules run as you type, a moment after you stop.
- Quick fixes: one per fixable finding, and "fix all" (`source.fixAll.strictpy`).

### VS Code

VS Code can't start a language server by itself. Install the
[Generic LSP Client](https://marketplace.visualstudio.com/items?itemName=llllvvuu.llllvvuu-glspc)
extension and set, in `.vscode/settings.json`:

```json
{
  "glspc.serverCommand": "/path/to/project/.venv/bin/strictpy",
  "glspc.serverCommandArguments": ["server"],
  "glspc.languageId": "python"
}
```

That extension runs one server at a time.

### PyCharm

Install the [LSP4IJ](https://plugins.jetbrains.com/plugin/23257-lsp4ij) plugin. In the
language server settings (Languages & Frameworks → Language Servers), add a server with
`+`:

- **Server** tab: name `strictpy`, command `$PROJECT_DIR$/.venv/bin/strictpy server`.
- **Mappings** tab: the Python language, or the file name pattern `*.py`.

### Neovim

Neovim 0.11 or newer. With the project's environment active, so `strictpy` is on `PATH`:

```lua
vim.lsp.config("strictpy", {
  cmd = { "strictpy", "server" },
  filetypes = { "python" },
  root_markers = { "pyproject.toml" },
})
vim.lsp.enable("strictpy")
```

Quick fixes are `vim.lsp.buf.code_action()`. To fix everything in the file:

```lua
vim.lsp.buf.code_action({ context = { only = { "source.fixAll.strictpy" } }, apply = true })
```

The type check takes a few seconds on a mid-sized project (about 4 s for strictpy's own
23,000 lines), so its findings appear a moment after you save.

## Development

```sh
make install   # set up .venv
make check     # lint, tests with full coverage, and strictpy on itself
make versions  # tests on every supported Python
make release   # build the package and test it in a fresh environment
```

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
