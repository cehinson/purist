# Changelog

All notable changes to purist. Versions follow [semantic versioning](https://semver.org/);
before 1.0, a minor version may add rules or change what a rule reports.

## Unreleased

purist no longer repeats what ruff and mypy report. It keeps to what they can't see:
ownership, effects, state, layering and cases.

### Removed

- **ERR001** and **ERR004**, which reported catch-alls: ruff's `BLE001` and `E722` report
  them.
- **INH006**, which reported a class left with abstract methods: mypy's `abstract` error
  code reports one when it is created.
- A config that names one of these, `purist explain` for one, and a
  `# purist: allow[...]` comment for one now say what replaced it. `purist check --fix`
  deletes the comment.

### Changes

- **EFF003** reports only `nonlocal`. `global` is ruff's `PLW0602` and `PLW0603`, in every
  zone.
- **SUM005** checks only a `match` on a tuple of closed types, where it names each missing
  combination. A `match` on one closed type is mypy's `exhaustive-match`, which purist no
  longer turns on in its own mypy run.
- After a run, purist says when the project's ruff or mypy configuration leaves off one of
  the checks it leaves to them, and how to turn it on. It doesn't name one the
  configuration ignores or disables on purpose, and says nothing of it in the hook and
  machine formats.

### Fixes

- purist is tested with mypy 2.5 and no longer warns that it is untested.

## 0.11.1

### Fixes

- MOD002 now suggests `type Name = ...` for a type alias, and keeps `Name: TypeAlias = ...`
  for a library that reads the alias at runtime, such as FastAPI's `Depends`. ruff's UP040
  flags `TypeAlias` on Python 3.12 and later. IMM005 suggests `collections.abc.Set` instead
  of `AbstractSet`, which ruff's UP035 flags.

## 0.11.0

### Removed

- **`--fast`**, from `purist check` and `purist baseline`. Every run uses types.
- **The `types` extra**. mypy is now a dependency: install `purist`, not `purist[types]`.
  As with the extra, purist needs mypy 2.4.1 or newer, so it no longer installs next to an
  older one.
- **The `purist-fast` pre-commit hook**, which ran `check --fast`. Use a local hook, as
  in the README: it runs purist in your project's environment, where mypy sees your
  packages.
- **`MYPY` findings**. purist uses mypy for types and no longer repeats its errors; run
  mypy itself for those. Remove `MYPY` from `disable`, where it is now an error that says so.
  `purist baseline` drops the `MYPY` problems a baseline records. CAS001 now reports a
  dead branch under mypy's `warn_unreachable` too, where it used to give way to `MYPY`.

### Fixes

- MOD002 recognizes more type aliases, and `--fix` no longer adds `Final` to them, which
  stopped them working as types: `A | B`, `Mapping[str, int]`, `Box[int]`, `Path`, and
  aliases of aliases. Where purist can't tell an alias from a constant, as for a name from
  a package without types, it still reports the assignment but leaves the fix to you.
- `--fix` no longer adds `Final` where mypy would reject it: to a constant or class attribute
  another file sets, to a class attribute a protocol declares, or to
  `TypeAlias`, `ClassVar` and `TypeVar` imported through a module of the project. `--fix` on
  some paths reads the project's other files to find out.
- `--fix` no longer writes `typing.Final` or `pathlib.Path` where that module is imported only
  inside a function, under `TYPE_CHECKING` or further down.
- IMM006 no longer asks for `Final` on a class attribute that a library base class defines.

## 0.10.1

### Fixes

- A run on some paths, as a pre-commit hook runs purist on the changed files, no longer
  reports as unused (SUP003) a suppression of a rule that follows calls into other files,
  such as PAR001. Those files' code may be why it is needed, and the run can't see it;
  a run on the whole project still judges it.

## 0.10.0

### New rules

- **API001 to API004**, a new family on module boundaries:
  - **API001**: outside a package, import a name it lists in `__all__` from the package,
    not from its modules. `--fix` rewrites the import.
  - **API002**: inside a package, import a name from its module, not from the package's
    own `__init__`, which may import the importing module. `--fix` rewrites it.
  - **API003**: don't import another module's private names, nor modules private to
    another package. Unlike ruff's PLC2701, this holds between a project's own modules.
  - **API004**, off by default: a function, class or type alias no other module uses is
    private. It keeps types that public names show, and skips libraries, scripts and
    modules nothing imports. It runs only on the whole project.

## 0.9.0

### Changes

- Runs as a tool (`uv tool install "purist[types]"`) against any project: the type tier
  and library I/O inference use the project's environment, not purist's own. It is
  `--python PATH`, else `$VIRTUAL_ENV`, else the project's `.venv`. mypy checks for that
  environment's Python version unless the project's mypy configuration sets one.
- A mypy plugin purist can't import no longer stops the type tier: purist checks without
  it and says how to install it next to purist.

## 0.8.1

### Packaging

- Published on PyPI: `uv add --dev "purist[types]"` or `pip install "purist[types]"`.
  Releases are built and uploaded by GitHub Actions when a version tag is pushed.

## 0.8.0

### New rules

All off by default until more projects confirm them.

- **CAS001 to CAS006**, a new family: every state reaches a branch written for it, and
  every branch some state. purist reads each decision (a run of `if`s that return or
  raise, an `if`/`elif` chain, or a `match`) with what the code before it rules out, over
  the values each location can hold: bools, enums, `Literal`s and optionals, numbers cut
  at the thresholds the code tests, `len()` and `Annotated` bounds, and the values the
  project writes into a `str` or `int` field or passes to a parameter.
  - CAS001: a branch no value reaches, because earlier ones take them all (`score >= 50`
    before `score >= 90`) or a bound rules it out (`len(x) < 0`).
  - CAS002: a chain that lists combinations of flags, leaving some to its default, one
    finding per combination.
  - CAS003: a value or range between two thresholds that reaches no branch (`x < 50`,
    `x > 50`).
  - CAS004: a value the project writes into a field, or passes to a parameter, that a
    dispatch on it leaves to its default. The finding points at the write.
  - CAS005: a comparison with a value the project never writes into the field: usually
    a typo. Each `==`, `!=`, `in` and `case` is read on its own, even in a condition
    purist can't otherwise read.
  - CAS006: comparisons of one field with thresholds one apart in different places
    (`>= 400` and `> 400`).
- **SUM010**: flags that a check in core rejects in combination are one `Enum`.
- **SUM012**: core dispatches on a `str` field that is set from outside, unparsed; the
  finding points at where the value comes in.

### Better checks

- **SUM005 checks a `match` on a tuple** itself, and names each missing case (`(False,
  False)`). mypy named only the tuple's type, and reported some complete matches.
- **SUM001 reports `_` in one position of a tuple pattern** over an enum or a `Literal`,
  and a whole `case _:` on a tuple that holds one. `_` over a `bool` or `None` is fine.
- **SUM006 lists the values the project only writes** into a field next to those it
  compares, and reports an `int` field used only as a code, naming the constants that
  could be its `IntEnum`.
- **SUM009 reports a class whose constructions show one field deciding** which optional
  fields are set (`Payment("failed", None, reason)`).

### Output

- A finding can point at a second place, such as the line that writes a value: the text
  output adds `= note: see path:line`, JSON a `related` list, and SARIF
  `relatedLocations`. `--diff` keeps a finding when either place changed.
- Rules that need every file (CAS004, CAS005, CAS006, SUM012) don't run when `purist
  check` is given paths, and `purist baseline` keeps their entries.

## 0.7.0

### New rules

- **PAR003**: a lock, event or queue a function makes and keeps to itself. A new lock on
  each call guards nothing; make it once and pass it in.

### Fixes

- **MYPY reports only the files the project's mypy checks**: those in mypy's `files`
  setting, when set, and not matching its `exclude`. mypy still sees every file, so the
  other rules keep their types. On click, this removed 1,536 errors from outside `src`.
- **INH001** no longer reports an attribute the subclass defines itself, as a property,
  method or class attribute, or one read only by base methods that can't run on the
  subclass, because it overrides every method that calls them.
- **SUM004** no longer reports a TypedDict's subclass: it only adds keys.
- **SUM002** no longer reports `isinstance(x, kind)` where `kind` is a class chosen at
  run time (`kind: type[P]`): that checks a value, it doesn't dispatch on a variant.
- **SUM005** reports only matches on a union, an enum or `bool`. On a single class, mypy's
  complaint is about a pattern it can't check, such as `__match_args__` from a decorator
  it can't see, not a missing variant.
- **USE003** no longer reports `for b in it:` nested in `for a in it:`. The inner loop
  takes the rest of the same iterator on purpose, and the outer loop then ends.
- **USE001** no longer reports a pure call given an argument typed `Any`, which may be an
  iterator the call drains (`deque(iterator, maxlen=0)`).
- **DI001 says why a class is a service**: "it holds `repo`, typed as Protocol
  `OrderRepo`", "it implements `Clock`", or the I/O chain as before. A Protocol beside
  plain data in a union (`Renderable | str`) no longer makes a class a service, since a
  string can take its place.
- **Locks, events and queues are shared objects, not I/O.** Holding one no longer makes a
  class a service (DI001), and messages no longer say that creating one does I/O. They
  are still effects, so core can't use them.
- **alembic's `env.py` is an entry point.** A module that imports `alembic.context` is
  run by alembic as a script, so MOD003 and MOD004 don't report its module level.

## 0.6.0

### New rules

- **INH001 to INH006**: a subclass and its base that silently disagree.
  - INH001: `__init__` skips the base's, leaving an attribute an inherited method reads
    unset.
  - INH002: a dataclass's subclass isn't a dataclass, so its annotations aren't fields.
  - INH003: a method misspells the base method it means to override (`heder`, `setup`).
  - INH005: `@abstractmethod` in a class that isn't an `ABC`, which Python doesn't enforce.
  - Off by default: INH004 (a subclass replaces base logic that isn't abstract, a hook or
    `@final`) and INH006 (a class leaves abstract methods unimplemented and nothing
    subclasses it).
- **DI004**: a subclass that exists only to send a base method's effect elsewhere (a
  different log, file or output); pass the effect in from the composition root instead.

### Better checks

- **ABCs are interfaces**, as Protocols are: an ABC with an abstract method and no state of
  its own may be subclassed (SUM004) and used in core (IMM001). A frozen-dataclass ABC may
  be a base. `Final` constants and `ClassVar`s declared without a value aren't state.
- **A class without state is immutable** (IMM004, IMM005, MOD001). In an application, a
  parameter typed as a base class is immutable when every project subclass is; in a
  library, or for an ABC given virtual subclasses with `.register`, it is judged like a
  Protocol.
- **SUM004 reports only bases that hold state**, its title now "Subclasses don't inherit
  mutable state". Subclassing a class without state, a record or a frozen value is fine;
  the message names the class the state comes from.
- IMM006 no longer offers `Final` for annotations in a dataclass's undecorated subclass,
  which hid that they aren't fields (INH002 reports them).
- SUM003, SUM004, DI002 and IMM001 messages name ABCs next to Protocols.

## 0.5.0

Renamed from strictpy to **purist**: the package, the `purist` command, the
`[tool.purist]` settings table, `# purist: allow[...]` suppressions, the `.purist_cache/`
folder, the `purist-fast` pre-commit hook and the `source.fixAll.purist` code action.
Earlier entries use the new name.

### New rules

- Off by default: **SUM008** (`isinstance` dispatch over a class hierarchy), **SUM009**
  (a flag that says which fields are set) and **SUM011** (a dict dispatched on a tag
  key). They find values that should be sum types.
- **USE001**: the result of a pure call is used.
- **USE002**: a returned union of outcomes is handled.
- **AIO001**: async functions don't call blocking I/O, directly or through other functions.
- **SUM005**: a `match` on a closed type handles every case.
- **SUM006**: a `str` field that the code dispatches on as a fixed set of strings should be
  a `Literal` or an `Enum`.
- **SUM007**: optional fields that are checked to be set one at a time should be a union of
  classes.
- **EFF008**: core functions return a value.
- Off by default, turned on with `enable`: **ERR005** (hidden raises in core), **EFF007**
  (cached functions that do I/O), **EFF009** (core output that depends on set order).

### Better checks

- **The type tier no longer stops silently.** mypy stops for the whole project at one file
  it can't take, such as two scripts with one module name (`examples/a/handlers.py` and
  `examples/b/handlers.py`), a file it finds under two names, or a syntax error it can't
  skip. purist then had no types, and the rules that need them didn't run, without a
  word. Now modules are named from the source roots, as purist names them (which also
  gives types to namespace-package layouts such as `src/poetry/core/...`), and a file
  mypy stops on is left out with a note saying which.
- **Lines are numbered as Python numbers them.** A form feed, ` ` or another
  character that `str.splitlines` breaks at but Python doesn't (in a comment or a string)
  put `--fix` edits on the wrong line, dropped every suppression in the file, and gave
  baseline fingerprints and editor ranges the wrong line's text.
- **SUM002** also reports a single `isinstance` on a closed type that decides an `if`,
  `while` or conditional expression, naming the variants that fall through. When the check
  picks one variant and gives the rest a default, it suggests a helper function written as
  a full `match`, or names the project's existing one.
- Purity counts changes to shared state (module-level values, class attributes, imported
  modules) and calls to methods that change an object the function was given.
- Which libraries do I/O is also worked out from their installed source. The result is
  cached in `.purist_cache/`.
- One note says what the type tier couldn't see: the share of calls with types, and the
  imported packages mypy can't find. Missing types don't look like a clean result.
- Test files are found by convention too: any `tests` or `test` directory, `test_*.py`,
  `*_test.py`, `*_tests.py` and `conftest.py`. Rules about production design skip them,
  now including MOD001, MOD002, IMM006, ERR003, ERR004 and RES003.
- Fewer false positives: USE001 in `try` bodies and for calls given a function; IMM007 in
  a class's own dunder methods; RES002 in `__enter__`; SUM006 for punctuation; `super()`
  no longer blocks purity; reading `sys.getfilesystemencoding()` and similar is pure.
- Messages show literal values (`Literal['a', 'b', and 3 more]`), and the fix for a
  sqlite3 connection closed in `finally` is `contextlib.closing`.
- Decorators count as part of a call. Calling a decorated function runs the decorator's
  wrapper, so a pure body under `@retry` that sleeps or logs to a file is no longer
  called pure (USE001, PAR001), and EFF002 reports an impure decorator
  on a core function. Decorators that cache, make methods or properties, or only inform
  the type checker change nothing. Calls to `functools.cache` functions are now judged
  by the function itself; they were unknown before.
- `pathlib.Path` methods that touch the file system (`read_text`, `exists`, `glob`,
  `mkdir`, ...) count as I/O. Before, only the five that read or write a file counted, and
  only as blocking: a class reading its config with `path.read_text()` was not a service,
  and a cached function doing so was not reported by EFF007.
- New rules for common Python bugs:
  - EFF010: properties and dunder methods don't wait on I/O (N+1 queries behind
    attributes).
  - EFF011: no resizing a list, dict or set while looping over it.
  - EFF012 (off by default): methods don't hand out private mutable state.
  - RES005: threads and processes are joined, or handed to an executor.
  - RES006: async generators that clean up are closed with `aclosing` when a loop over
    them can stop early.
  - RES007: no `__del__` without a context manager.
  - AIO002: no `threading` lock held across `await`.
  - USE003: one-pass iterators (generators, `map`, `zip`, ...) are read once.
- New rule RES004: tasks are owned by a `TaskGroup`. A task started with
  `asyncio.create_task` and dropped, or held only by the function that started it, keeps
  running when that function fails.
- RES001 reports a resource opened in a `@contextmanager` or `@asynccontextmanager`
  function and not closed by `with`: what such a function yields is only lent to the
  caller's `with` block.
- EFF002 reports repeated calls to the same function once per function, listing the other
  lines.
- EFF004, EFF002 and purity follow objects through aliases, loops, shallow copies,
  containers and what calls return (`store.find(key).name = "x"`), for project functions
  by their code and for library functions by their type signatures.
- Lines with non-ASCII characters get type information. Before, typed rules skipped them.
- IMM006 no longer asks for `Final` on a class attribute that the file also sets on an
  instance (`self.limit = n`, `retry.limit = n`): it is the default for an instance
  attribute.
- SUP003 no longer reports a suppression of a rule that didn't run on the file: one turned
  off, or one that needs types under `--fast`. Before, `--fast` called every suppression of
  a typed rule unused.
- PAR001 no longer requires work handed to `asyncio.to_thread` or `loop.run_in_executor`
  to be pure. They are AIO001's fix for blocking I/O in async code, so the two rules
  contradicted each other. That work may now do I/O, but PAR001 still reports it when it
  changes shared state (module-level values, class attributes, `global`), and PAR002 still
  requires its arguments to be deeply immutable.
- PAR001 reports a bound method that changes its own object (`pool.submit(counter.add)`)
  handed to any worker. Before, it was called pure.

### Commands and settings

- `purist check --select` and `--ignore` take rule IDs or prefixes (`EFF,MOD002`), as in
  ruff; the most specific match wins, and `--fix` fixes only the selected rules.
  `--exit-zero` reports without failing.
- `purist` with no command prints the help. An unknown `--diff` ref says so plainly.
- `purist zones` says when no zones are set.
- A `src/` folder with an `__init__.py` is a package the project imports by name
  (`from src.app import x`), not a source root: its modules are named `src.app`, so
  zone entries and imports match them.
- Rule IDs in `disable` and `enable` that aren't rules are a configuration error, like
  unknown keys. A `core`, `kernel` or `composition_root` entry that matches no module is
  warned about when checking the whole project.
- The baseline file (version 2) lists each problem's rule, file and message next to its
  fingerprint, so a change to it can be reviewed. Version 1 files are still read, and
  rewritten as version 2 by `purist baseline`.
- `purist baseline` says what changed: problems written, fixed problems removed, or that
  the file is up to date. New problems are listed, with exit status 1, and added only
  with `--add`. It checks for the `baseline` setting before running mypy.
- `purist baseline` keeps the problems a run didn't look for, instead of dropping them as
  fixed: `--fast` (which skips the rules that need types), files mypy left out or a type
  tier that didn't run, and files outside the paths given. A version 1 file records no
  rules, so it is updated only by a run of every rule on the whole project.
- `purist check` ends with a summary by rule, showing what `--fix` handles and where a
  rule's findings cluster.
- New setting `enable` for rules that are off by default.
- `purist server`, a language server (install `purist[lsp]`). Editors show findings as
  you work and offer the fixes as quick fixes. The rules that need types run on save; the
  others as you type. The README shows the setup for VS Code, IntelliJ IDEA and
  PyCharm, and Neovim.
- Rule titles (`purist rules`, `purist explain`) now use the same words as the
  headings in `docs/RULES.md`.
- `--fix` does more, still only where the result is certain to mean the same: it adds
  `Final` to class constants (IMM006), removes unused suppressions (SUP003), and rewrites
  `open(path).read()` as `Path(path).read_text()` (RES001) when `Path` names the same file.
- A pre-commit hook, `purist-fast`.
- Files named on the command line are skipped if `exclude` covers them.

### Output

- Without a `composition_root`, the run says once what to set, naming the module where
  most DI001 findings are, instead of adding a hint about `kind = "library"` to each.
- When types were incomplete (packages mypy can't find, or few calls with types), the
  run ends by saying so, since the note at the start has scrolled away by then.
- mypy's type errors (`MYPY`) are reported only when the project configures mypy, and
  never for imports mypy can't find: the note at the start names those packages once.
  `purist explain MYPY` says how this works. A project's `mypy.ini` or `setup.cfg` is
  now read; before, only `pyproject.toml` was.
The text output changed. Scripts that read it should use `--format json` or
`--format concise`.

- Each finding shows its line of code with the problem underlined, then the fix. A rule's
  why is shown the first time it comes up in a run; `purist explain` gives it in full.
- The location ends with a colon (`path:line:col: RULE`), so editors and `errorformat` can
  read it.
- `[*]` marks the findings that `purist check --fix` fixes.
- `purist check --fix` ends by saying what it fixed and what remains: `Fixed 2 problems
  in 1 file: MOD002 (2). 2 problems remain.`, or that nothing can be fixed
  automatically. With `--format json` or `sarif`, that line goes to stderr.
- `--format concise` prints one line per finding.
- Color in a terminal. `NO_COLOR` turns it off; `FORCE_COLOR` turns it on anywhere else.
- One report per cause. A method called on what an effectful call returns
  (`open(path).read()`) is left to EFF001. A type that is mutable only because a project
  class is not frozen is reported at the class (IMM002), not at each field, parameter and
  return type that uses it (IMM003, IMM004, IMM005).
- EFF001's fix fits the call: the clock, randomness, I/O, output, the process, dynamic
  code or a debugger.
- mypy's errors no longer carry a made-up why and fix.
- `purist explain` shows an example for each rule, and says what the rule needs in
  words ("types from mypy; skipped by --fast") instead of a level letter.

### Packaging

- Licensed under the Apache License 2.0.
- The `types` extra needs only `mypy>=2.4.1`, so projects that pin their own mypy can
  install purist. A mypy outside the tested range gets a warning.

### Speed

- Each function's scope is worked out once, every graph property spreads to callers in one
  pass, and library source is read once and cached. A check of purist itself takes about
  a third less time.

## 0.4.0 and earlier

The first versions: zones, the syntax and type tiers, purity inference, suppressions,
baseline, diff mode, autofix for MOD002, and the LAY, EFF, IMM, MOD, DI, SUM, ERR, PAR, RES
and TST rules.
