# Changelog

All notable changes to strictpy. Versions follow [semantic versioning](https://semver.org/);
before 1.0, a minor version may add rules or change what a rule reports.

## 0.5.0

### New rules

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

- Purity counts changes to shared state (module-level values, class attributes, imported
  modules) and calls to methods that change an object the function was given.
- Which libraries do I/O is also worked out from their installed source. The result is
  cached in `.strictpy_cache/`.
- strictpy warns when mypy can't see an imported package, so missing types don't look like
  a clean result.
- EFF002 reports repeated calls to the same function once per function, listing the other
  lines.
- EFF004, EFF002 and purity follow objects through aliases, loops, shallow copies,
  containers and what calls return (`store.find(key).name = "x"`), for project functions
  by their code and for library functions by their type signatures.
- Lines with non-ASCII characters get type information. Before, typed rules skipped them.

### Commands and settings

- `strictpy zones --suggest` lists modules that are already pure and could be core.
- New setting `enable` for rules that are off by default.
- A pre-commit hook, `strictpy-fast`.
- Files named on the command line are skipped if `exclude` covers them.

### Packaging

- Licensed under the Apache License 2.0.
- The `types` extra needs only `mypy>=2.4.1`, so projects that pin their own mypy can
  install strictpy. A mypy outside the tested range gets a warning.

### Speed

- Each function's scope is worked out once, every graph property spreads to callers in one
  pass, and library source is read once and cached. A check of strictpy itself takes about
  a third less time.

## 0.4.0 and earlier

The first versions: zones, the syntax and type tiers, purity inference, suppressions,
baseline, diff mode, autofix for MOD002, and the LAY, EFF, IMM, MOD, DI, SUM, ERR, PAR, RES
and TST rules.
