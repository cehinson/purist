# purist

A Python linter for code with a pure, immutable core and all I/O at the edges.

- Checks that core code has no side effects.
- Checks that data is immutable.
- Checks that every case of a closed type is handled.
- Checks that dependencies are passed in, not created.
- No runtime dependencies. Uses mypy, if installed, for the rules that need types.

More detail:

- Design: [docs/DESIGN.md](https://github.com/cehinson/purist/blob/main/docs/DESIGN.md)
- Rules: [docs/RULES.md](https://github.com/cehinson/purist/blob/main/docs/RULES.md)
- Changes: [CHANGELOG.md](https://github.com/cehinson/purist/blob/main/CHANGELOG.md)

## Install

Add purist to the project as a development dependency, from PyPI:

```sh
uv add --dev "purist[types]"
```

Or with pip, in the project's virtual environment:

```sh
pip install "purist[types]"
```

- The `types` extra installs mypy.
- The `lsp` extra installs pygls, for the language server that editors use (see [Editors](https://github.com/cehinson/purist#editors)).
- Without mypy, only the rules that don't need types run.
- Needs Python 3.12 or newer. Code that uses newer syntax needs purist run on that newer Python.

### As a tool, for any project

To check projects without adding purist to them, install it once as a tool:

```sh
uv tool install "purist[types,lsp]"
```

purist checks each project against the project's own environment: `--python PATH` (an
interpreter or a virtual environment), else the active virtual environment
(`$VIRTUAL_ENV`), else `.venv` in the project, else purist's own. mypy plugins are the
exception: mypy loads them into purist's process, so install the ones the project uses
next to purist, e.g. `uv tool install "purist[types]" --with pydantic`. purist says which
plugin is missing; without it, the rest of the types still work.

## Getting started

1. Run the check:

   ```sh
   uv run purist check
   ```

   It first says what it couldn't check, and ends with a summary by rule and a count.
   Where a rule's findings sit in one folder, the summary says so: often test data to add
   to `exclude`.

   ```text
   purist: types for 75% of calls. mypy can't find 3 imported packages: click, jinja2,
   yaml. Install the project's dependencies where purist runs to check the rest.
   ...
     MOD002     120  Module-level constants are Final          all fixable
     MOD003      64  No side effects at import time            47 in tests/scripts/
     ...

   Found 412 problems in 57 files. [*] 120 fixable with `purist check --fix`.
   ```

2. Name the packages that hold your domain logic as `core`, and the entry point as the
   composition root, in `pyproject.toml`. The next check shows what the core rules ask
   of them.

   ```toml
   [tool.purist]
   core = ["myapp.domain"]
   composition_root = ["myapp.main"]
   ```

3. On an existing codebase, set `baseline = "purist-baseline.json"` and record current problems with `purist baseline`. After that, only new problems fail.

## Zones

Each module is in one zone. The zone decides which rules apply.

- **core**: domain logic. Pure functions and immutable data.
- **kernel**: fast numeric code. Pure from the outside; may change its own local buffers.
- **shell**: I/O, adapters and services. Modules not listed in the config are shell.
- **composition root**: the entry point that builds services and starts the program.

## Commands

```sh
purist check                     # check the project
purist check src/app/core.py     # check some files
purist check --fast              # skip mypy and the rules that need it
purist check --diff origin/main  # only lines changed since a branch
purist check --fix               # apply safe fixes, then report the rest
purist check --select EFF,MOD002 # only some rules (IDs or prefixes); also --ignore
purist check --exit-zero         # report, but exit 0
purist check --format concise    # one line per problem
purist check --format json       # also: text, hook, sarif
purist baseline                  # record current problems
purist baseline --add            # also accept new problems
purist baseline --fast           # faster; keeps the problems of the rules it skips
purist zones                     # show each module's zone
purist rules                     # list the rules
purist explain EFF002            # explain one rule
purist server                    # the language server, for editors
```

Exit status:

- 0: no problems
- 1: problems found
- 2: usage or configuration error

## Settings

Settings go in `[tool.purist]` in `pyproject.toml`.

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
| `source_roots` | `["src", "."]` | Where module names start. A folder with an `__init__.py` is a package, not a root. |
| `exclude` | `[]` | Paths never checked. |
| `enable` | `[]` | Rules that are off by default, to turn on. |
| `disable` | `[]` | Rules to turn off. |
| `baseline` | none | The baseline file. |
| `suppression_budget` | `0` | New suppressions allowed by `--diff`. |

FastAPI, SQLAlchemy, pydantic, Flask, Typer, Click, Celery and Hypothesis work without extra settings.

## Suppressions

Allow one rule on one line, with a reason:

```python
x = vendor.f(y)  # purist: allow[EFF002] reason="vendored, pure, not annotated"
```

- A suppression must name one rule and give a reason.
- An unused suppression is reported.

## mypy

- purist uses mypy's internals, so it is tested with specific mypy versions (see `backends/support.py`).
- With another version, purist prints a warning and tries anyway. If that fails, it runs the other rules.
- mypy runs with the project's own mypy settings, found as mypy finds them: `mypy.ini`, `.mypy.ini`, `[tool.mypy]` in `pyproject.toml`, or `[mypy]` in `setup.cfg`.
- If the project configures mypy, mypy's type errors are reported as `MYPY`. If not, mypy is only where purist gets its types, and its errors aren't reported.
- purist names the imported packages mypy can't find once, at the start of the run, and says when many calls have no types.

## pre-commit

The shipped hook runs the rules that don't need types:

```yaml
repos:
  - repo: https://github.com/cehinson/purist
    rev: v0.10.0
    hooks:
      - id: purist-fast
```

pre-commit installs hooks in a separate environment where mypy can't see your packages. For the full check, add a local hook:

```yaml
  - repo: local
    hooks:
      - id: purist
        name: purist
        entry: uv run purist check
        language: system
        types: [python]
        pass_filenames: false
```

## Editors

`purist server` is a language server. Editors that speak the Language Server Protocol
show its findings as you work, and offer its fixes as quick fixes. Install the extra:

```sh
uv add --dev "purist[types,lsp]"
```

Run the server from the project's environment (`.venv/bin/purist`), or install purist as
a tool and run `purist` from `PATH`: either way, each project is checked against its
active virtual environment, else its `.venv`.

- The rules that need types run when the server starts and each time you save, over the
  whole project, so a change in one file updates the findings in the files that use it.
- The other rules run as you type, a moment after you stop.
- Quick fixes: one per fixable finding, and "fix all" (`source.fixAll.purist`).

### VS Code

VS Code can't start a language server by itself. Install the
[Generic LSP Client](https://marketplace.visualstudio.com/items?itemName=llllvvuu.llllvvuu-glspc)
extension and set, in `.vscode/settings.json`:

```json
{
  "glspc.serverCommand": "/path/to/project/.venv/bin/purist",
  "glspc.serverCommandArguments": ["server"],
  "glspc.languageId": "python"
}
```

That extension runs one server at a time.

### IntelliJ IDEA and PyCharm

JetBrains IDEs have a built-in language server client. In Settings → Languages &
Frameworks → Language Servers, click **Add LSP Server** and set:

- **Executable**: the path to `purist` only, such as `$PROJECT_DIR$/.venv/bin/purist`.
- **Arguments**: `server`.
- **File name patterns**: `*.py`.

Keep the default stdio connection. On older IDEs without the built-in client, the
[LSP4IJ](https://plugins.jetbrains.com/plugin/23257-lsp4ij) plugin works the same way.

### Neovim

Neovim 0.11 or newer. With the project's environment active, so `purist` is on `PATH`:

```lua
vim.lsp.config("purist", {
  cmd = { "purist", "server" },
  filetypes = { "python" },
  root_markers = { "pyproject.toml" },
})
vim.lsp.enable("purist")
```

Quick fixes are `vim.lsp.buf.code_action()`. To fix everything in the file:

```lua
vim.lsp.buf.code_action({ context = { only = { "source.fixAll.purist" } }, apply = true })
```

The type check takes a few seconds on a mid-sized project (about 4 s for purist's own
23,000 lines), so its findings appear a moment after you save.

## Development

```sh
make install   # set up .venv
make hooks     # git hooks: format, lint, types on commit; tests on push
make check     # lint, tests with full coverage, and purist on itself
make versions  # tests on every supported Python
make release   # build the package and test it in a fresh environment
make tag       # run release, then tag the version and push it to publish
```

## License

Apache License 2.0. See [LICENSE](https://github.com/cehinson/purist/blob/main/LICENSE) and [NOTICE](https://github.com/cehinson/purist/blob/main/NOTICE).
