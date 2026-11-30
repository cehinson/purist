# strictpy — Design

This document explains the design behind strictpy: the programming model it enforces, the
bar a rule must clear, and how the checker works. It describes ideas, not inventories:

- the rules themselves are in [RULES.md](RULES.md), and `strictpy rules` / `strictpy explain`
  print them from the code;
- the settings are in the [README](../README.md#settings);
- what changed in each release is in the [CHANGELOG](../CHANGELOG.md).

---

## Contents

1. [Summary](#1-summary)
2. [Goals](#2-goals)
3. [The programming model](#3-the-programming-model)
4. [Rules](#4-rules)
5. [Architecture](#5-architecture)
6. [Adoption: suppressions and baseline](#6-adoption-suppressions-and-baseline)
7. [Running strictpy](#7-running-strictpy)
8. [Testing](#8-testing)
9. [Edge-case decisions](#9-edge-case-decisions)

---

## 1. Summary

`strictpy` is an opinionated Python linter. It enforces one design: a **pure, immutable, fully typed core** with all I/O and wiring in a thin **shell**.

It enforces five things:

1. **Dependency injection.** Services get their dependencies passed in.
2. **Pure functions.** Core code has no I/O, hidden state, or side effects.
3. **Immutable data.** Frozen dataclasses, tuples, and no mutable globals.
4. **Exhaustive matching.** Every state is handled. No wildcards on closed types.
5. **Sum types.** States are closed unions, not flags and optional fields.

`strictpy` has **no runtime dependencies**: it uses only the standard library. The syntax tier uses the stdlib `ast` module. The type tier uses **mypy from the environment strictpy runs in**, with **the project's own mypy configuration**, and reports mypy's own errors together with its own, so a project needs one command for all type and design checks. Without mypy, only the syntax tier runs. ruff stays a separate tool; we recommend settings for both (§4.4).

---

## 2. Goals

- **Readable, maintainable code over the long term.** Every rule must serve this.
- **Precise rules.** A rule only fires when the code really breaks it. A noisy rule is a bug in `strictpy`.
- **Fixable errors.** Every error says what is wrong, why, and what the fix looks like. Humans and AI agents should be able to act on it directly.
- **Opinionated.** Rules have no thresholds or tuning knobs. The coarse controls are zones, per-line suppressions, a baseline, and a few rules that are off by default.
- **Fast feedback.** The syntax tier is fast enough to run on every edit.
- **Honest silence.** When strictpy can't see something (no types, a missing package), it says so, so a clean result means something.

`strictpy` is **not** a style checker, formatter, or replacement type checker. Naming, comments, and function length are left to code review.

---

## 3. The programming model

### 3.1 Core and shell

The **core** makes decisions. The **shell** talks to the world. Data is parsed into frozen domain types once, at the edge. After that, the core trusts its types.

```mermaid
flowchart LR
    IN["Outside world<br/>HTTP, files, env, clock"] --> PARSE["Shell<br/>parse input into<br/>frozen domain types"]
    PARSE --> CORE["Core<br/>pure decision,<br/>returns a sum type"]
    CORE --> ACT["Shell<br/>match on the result,<br/>perform effects"]
    ACT --> OUT["Outside world"]
```

### 3.2 Zones

Every module belongs to one zone. The zone decides which rules apply.

| Zone | Holds | Guarantees |
|---|---|---|
| **Core** | Domain logic | Pure, deeply immutable, exhaustively matched |
| **Kernel** | Hot-path code (numeric loops, numpy) | Pure from the outside. May mutate local buffers and return freshly built mutable objects. |
| **Shell** | I/O, adapters, services, concurrency | No import-time effects. Dependencies injected. Work sent to threads is pure. |
| **Composition root** | Entry point and wiring | May build services, read env and argv, and catch all exceptions. |

Modules not listed in config are **shell**. `strictpy zones --suggest` lists modules that are already pure and could be core. Imports only go one way. An arrow means "may import":

```mermaid
flowchart LR
    ROOT["Composition root"] --> SHELL["Shell"]
    ROOT --> CORE["Core"]
    ROOT --> KERNEL["Kernel"]
    SHELL --> CORE
    SHELL --> KERNEL
    CORE <--> KERNEL
```

**Concurrency lives in the shell.** `async` exists to wait on effects (I/O, time, other tasks), so core and kernel are synchronous. The shell runs I/O concurrently and hands the results to the core. When logic needs more data partway through, the core returns a "need X" variant and the shell fetches it (the *sans-I/O* pattern).

**Parallelism also lives in the shell,** and this design makes it safe. The shell may send only pure functions and deeply immutable arguments to threads, processes, or interpreters. That rules out data races for that work, which matters on free-threaded Python.

### 3.3 Terms

| Term | Meaning |
|---|---|
| **Value class** | Frozen dataclass, `NamedTuple`, `Enum`, frozen attrs or pydantic model, or exception class. |
| **Service class** | A first-party plain class with evidence of collaborators: it holds, in an attribute that is never `None`, a resource, a first-party `Protocol`, another service, a third-party object, or an object from an effect module. A class whose public methods do I/O is also a service (found from the call graph; ORM entities excepted), and so is one implementing an interface that some service implements. Only evidence counts. Other plain classes are data with methods. Classification is structural. There is no marker. |
| **Interface** | A first-party `Protocol`, abstract class, or class whose public methods all just `raise NotImplementedError`. Services depend on these. |
| **Closed type** | `Enum`, `Literal[...]`, `bool`, a `@final` class, or a union of closed types. |
| **Deeply immutable** | Cannot change at any depth: `int`, `str`, `bytes`, `None`, `Enum`, `frozenset[T]`, `tuple[T, ...]`, `MappingProxyType`, or a frozen value class whose fields are all deeply immutable. Unknown third-party types are **mutable** unless listed in config. |
| **Pure function** | No direct effects, and calls only pure functions. Inferred for project code and allowlisted for libraries. **Unknown means impure.** |

### 3.4 Example

```python
# myapp/domain/checkout.py — CORE
type Decision = Approved | Rejected

@final
@dataclass(frozen=True, slots=True)
class Approved:
    order: Order

@final
@dataclass(frozen=True, slots=True)
class Rejected:
    reason: RejectReason

def checkout(cart: Cart, prices: PriceList, user: User, now: datetime) -> Decision:
    match user.status:
        case UserStatus.ACTIVE:
            return Approved(build_order(cart, prices, now))
        case UserStatus.SUSPENDED:
            return Rejected(RejectReason.ACCOUNT_SUSPENDED)
        case UserStatus.UNVERIFIED:
            return Rejected(RejectReason.NEEDS_VERIFICATION)
```

```python
# myapp/adapters/http.py — SHELL
async def handle_checkout(cart_id: CartId, deps: Deps) -> Response:
    cart, prices, user = await asyncio.gather(
        deps.carts.get(cart_id),
        deps.pricing.current(),
        deps.users.get_by_cart(cart_id),
    )
    decision = checkout(cart, prices, user, now=deps.clock.now())
    match decision:
        case Approved(order):
            await deps.orders.save(order)
            return ok(order)
        case Rejected(reason):
            return error(reason)
```

- The core gets `now` as a **value**. Only the shell holds the `Clock` service.
- Failures are a **domain union** (`Approved | Rejected`), not exceptions or a generic `Result`.
- Adding a `UserStatus` makes every `match` that does not handle it fail the check.

---

## 4. Rules

### 4.1 The bar for a rule

A rule ships only if it is:

1. **Decidable** from the syntax tree, or from the syntax tree plus types.
2. **Precise.** Almost no false positives.
3. **Fixable** in one obvious way.
4. **About a property** (purity, immutability, exhaustiveness, layering), not taste.
5. **Not redundant.** If another rule or an existing tool already catches it, it is not added.

Every rule is checked against a corpus of real projects before it ships (§8). A rule that is right but reports more than most projects will act on is **off by default**, and runs when listed in `enable`.

Each rule needs one level of analysis:

- **S**: syntax only. Runs per file and fast.
- **T**: needs types.
- **G**: needs the whole-program call graph.

### 4.2 Error messages

The message is the product. For AI agents, it is the instruction they follow. Every message has **what**, **why**, and **fix**:

```text
myapp/domain/pricing.py:42:15  EFF001  core function `score_order` calls `datetime.now()`
  why:  core code must be deterministic; time is an input, not a lookup.
  fix:  add a `now: datetime` parameter; the shell reads it from its Clock service.
```

For transitive purity errors, the message shows the **reason chain**:

```text
myapp/domain/pricing.py:18:1  EFF002  core function `total` is not pure
  why:  total → apply_discount (pricing.py:30) → log_event (events.py:12) → logging.info
  fix:  return the event as a value and let the shell log it.
```

One problem gives one report: when a function makes the same impure call in several places, the report is at the first, and says how many more there are.

### 4.3 Rule families

The rules come in families, one per property. [RULES.md](RULES.md) has each rule with its zones, level, and a bad/good example.

| Family | Property |
|---|---|
| **LAY** | Imports go one way: core never depends on the shell or on I/O modules. |
| **EFF** | Core functions have no effects, directly or through what they call. |
| **IMM** | Data is deeply immutable. |
| **MOD** | Importing a module does nothing, and module-level values are constants. |
| **DI** | Services get their dependencies passed in, typed as interfaces. |
| **SUM** | States are closed types, and every `match` on one handles every case. |
| **ERR** | Failures are values in core; catch-alls live only in the composition root. |
| **PAR** | Work sent to threads and processes is pure, and so are its arguments. |
| **RES** | Anything with a lifetime is managed by a context manager. |
| **USE** | Results are used: a pure call's result, and every returned outcome. |
| **AIO** | Async code doesn't block on I/O. |
| **TST** | Core tests use plain values, not mocks. |
| **SUP** | Suppressions are rare, specific, and explained. |

### 4.4 Existing tools

We don't rebuild what exists. We recommend two presets. Copy them into `pyproject.toml`; `strictpy` does not apply them for you.

**mypy** (run inside `strictpy` with the project's configuration, see §5.3):

```toml
[tool.mypy]
strict = true
disallow_any_explicit = true
disallow_any_expr = true
warn_unreachable = true
strict_equality = true
enable_error_code = [
    "exhaustive-match", "ignore-without-code", "redundant-expr",
    "truthy-bool", "possibly-undefined", "explicit-override",
]
```

**ruff:**

```toml
[tool.ruff.lint]
extend-select = [
    "B",                                # bugbear: likely bugs (mutable defaults, loop variables, ...)
    "DTZ",                              # naive datetimes
    "ASYNC",                            # blocking calls in async functions
    "E722", "BLE001", "S110", "S112",   # bare / blind / silent except
    "FBT",                              # boolean positional arguments
    "RUF006",                           # asyncio tasks that may be garbage-collected
    "RUF009", "RUF012",                 # call defaults in dataclasses, mutable class attrs
    "PLW0603", "PLW2901",               # global statement, loop variable overwritten
    "PGH003",                           # blanket type: ignore
    "T201", "T203",                     # print / pprint
    "ANN",                              # annotations
]
```

We picked **mypy over basedpyright** because `strictpy` already runs mypy for type information. One type checker means one source of truth and no disagreement between tools.

---

## 5. Architecture

### 5.1 Technology

| Choice | Decision |
|---|---|
| Language | **Python.** The same language as the users and the type checker. |
| Syntax trees | **Stdlib `ast`.** CPython's own parser: exact, current, and fast. |
| Type information | **mypy as a library**, hidden behind a `TypeBackend` interface. It is an optional extra (`strictpy[types]`); the backend imports whatever mypy is installed and falls back to the syntax tier if there is none, or if it fails. |
| Dependencies | **None at runtime.** Stdlib only. |
| Not used | ruff (no plugin API), mypy plugins (not a linting API), pyright (TypeScript, no plugins), tree-sitter (no types, and no speed gain where it matters), Rust (the slow part is type inference, which Rust has no library for). |

When ty or pyrefly offers a stable API, we add a backend behind `TypeBackend`. No rule changes.

### 5.2 Pipeline

```mermaid
flowchart LR
    CLI["CLI"] --> CFG["Load config"]
    CFG --> DISC["Find files,<br/>assign zones"]
    DISC --> SYN["Syntax pass<br/>(ast)"]
    DISC --> BACK["mypy backend"]
    BACK --> MYPYERR["mypy errors"]
    BACK --> FACTS["Type facts"]
    FACTS --> GRAPH["Call graph<br/>+ purity"]
    FACTS --> SEM["Typed rules"]
    GRAPH --> SEM
    SYN --> FILT["Suppressions<br/>+ baseline"]
    SEM --> FILT
    MYPYERR --> FILT
    FILT --> OUT["Output"]
```

1. Load `[tool.strictpy]` into a frozen `Config`.
2. Find files and assign each module a zone.
3. **Syntax pass:** parse each file with `ast` and run the S rules.
4. **mypy backend:** run mypy once. Collect its errors and lower its typed trees into **type facts**.
5. **Call graph:** build one node per function, then work out every graph property (purity, I/O, blocking, raising, changing `self`) in one step.
6. **Typed and graph rules** over the facts.
7. Apply suppressions and the baseline, then print.

`--fast` stops after step 3.

`strictpy` follows its own rules: everything is core except file access, mypy, git, and the CLI, and `[tool.strictpy]` in its own `pyproject.toml` says which modules are which.

Rules are pure functions. They **return** diagnostics rather than report them as a side effect. The engine walks each tree **once** and gives each node only to the rules registered for its type and active in the file's zone. Each file's context (parents, scopes, imports, and a summary of each function) is built once before the walk, so rules look things up instead of walking the tree again.

### 5.3 Types

Rules never see mypy's objects. The backend **lowers** mypy's results into small, frozen **type facts**. Typed rules are ordinary syntax rules that walk the stdlib `ast` tree and *look up* types in those facts.

**Why lookup by span, not walking mypy's trees.** mypy is compiled with mypyc, so its visitor classes can't be subclassed from Python. Walking mypy's trees by hand would mean maintaining a second walker over an unstable internal API. Instead, the facts key every expression's type by its source span `(line, col, end_line, end_col)`, which is exactly the span stdlib `ast` gives the same expression. When there is no type for a span, a rule does nothing, so a lookup miss can only cause a missed report, never a false one.

**Type judgments are `strictpy` logic, not backend logic.** A `TypeJudge` answers *deeply immutable?*, *read-only view?*, *mutable container?*, and *closed type?* by recursing over the lowered types and class facts. Backends only describe types.

**Getting the mypy backend right:**
- mypy runs with the project's `pyproject.toml` config, so its errors match what `mypy` itself reports.
- The incremental cache is used. On a warm cache mypy returns *no* tree for unchanged files, so the target files' text is passed in, which forces mypy to re-check just those while dependencies still come from the cache.
- The backend uses mypy internals, which can change in any release. strictpy knows which mypy versions it was tested with; with another, it warns and tries, and if the type tier fails it says why and runs the syntax rules alone.

**Limitation: non-ASCII lines.** On lines with non-ASCII characters, mypy's columns match neither `ast`'s byte offsets nor character offsets, so the backend drops type facts on those lines.

### 5.4 Purity inference

```mermaid
flowchart LR
    TYPED["Typed files"] --> NODES["Function nodes<br/>(effects + call edges)"]
    ALLOW["Allowlist<br/>(stdlib + pure_functions)"] --> INFER
    NODES --> INFER["Spread verdicts<br/>to callers"]
    INFER --> TABLE["Pure / Impure / Unknown"]
    TABLE --> RULES["Graph rules"]
```

**Function nodes.** Every module-level function and method in a typed file becomes a node with:
- **direct effects:** known effectful calls (`print`, `open`, `datetime.now`, ...), `global`/`nonlocal`, `await`/`async def`, changing a parameter, and changing an object that outlives the call (module-level values, class attributes, imported modules);
- **call edges:** each call's target, from the backend's definition facts (`repo.get` → `app.Repo.get`). Building a value class is pure and is not an edge. Other constructors are edges to `Class.__init__`. Each edge records whose object a method runs on: `self`, a parameter, or shared state.

Nested functions and lambdas fold into the function that defines them, except one that is only defined and returned or never referred to (a factory's product, a decorator's wrapper): it doesn't run when the outer function does. Calls to parameters, local functions, and `Callable`-typed values are higher-order and are not edges: the caller decides what runs.

**Verdicts.** Every node is **Pure**, **Impure** (with a reason and the callee it came through, for reason chains), or **Unknown**.

- A direct effect, or a library call that is not allowlisted, makes a function **Impure**.
- A call with no type information, or to a first-party function outside the files being checked, makes it **Unknown**.
- Verdicts spread from callees to callers until nothing changes. Impure beats Unknown beats Pure. This handles recursion without a separate pass.

Other graph properties (does I/O, blocks, raises, changes `self`) spread the same way, through one shared helper.

**Unknown is never reported.** Missing information can hide a problem but never invent one.

**One problem, one report.** Inside core and kernel, every effect is already reported where it happens. So EFF002 reports only calls that *leave* core and kernel. Reason chains appear where the chain crosses into the shell.

**Allowlist.** strictpy ships `data/pure_stdlib.toml`: full names or `prefix.*` patterns. A listed class also covers its constructor. Projects add names with `pure_functions`.

**Which libraries do I/O.** A shipped list, plus `io_modules`, plus inference: with the type tier, strictpy reads (never imports) the installed source of the libraries the project imports, and a module that itself imports an I/O primitive (`socket`, `subprocess`, ...) counts as an I/O module. The result is cached per installed distribution and version.

---

## 6. Adoption: suppressions and baseline

**Suppressions** are per line, name one rule, and require a reason. There are no file-wide or blanket disables. To relax a whole area, put it in a different zone.

```python
total = vendor.apply(rates)  # strictpy: allow[EFF002] reason="vendored, pure, not annotated"
```

**Baseline.** An existing project runs `strictpy baseline` once. Current violations are recorded, and only new ones fail. Entries are fingerprints of the rule, the file, the enclosing symbol, and the normalized line text, not line numbers, so they survive unrelated edits. The fingerprint format is pinned by a test: changing it would break every user's baseline.

The baseline can only shrink. Updating it removes fixed entries and never adds new ones.

**Diff mode** (`--diff origin/main`) reports only problems on changed lines (and in untracked files), and reports suppressions the change adds beyond `suppression_budget` (default 0) as `SUP004`. This stops agents from suppressing their way past rules.

---

## 7. Running strictpy

### 7.1 Output

**Formats:** `text`, `json`, `hook`, and `sarif`. **Exit codes:** `0` clean, `1` violations, `2` tool or config error. In `hook` format, results go to stderr and violations exit `2`.

**Autofix** (`--fix`) only makes edits that can't change behavior or break type checking. A fix must not create work in other tools. A fix is a set of edits on the original text, produced by the rule and applied by the core. Names that fixes need are imported once per file, after strictpy has chosen which fixes apply, so a suppressed or baselined finding never leaves an unused import. Overlapping fixes are left for the next run, and line endings are kept.

### 7.2 Integrations

| Where | Command |
|---|---|
| Agent hook (e.g. Claude Code `PostToolUse`) | `strictpy check --fast --format=hook <file>` |
| pre-commit | the `strictpy-fast` hook, or a local hook running `strictpy check` in the project environment |
| CI | `strictpy check --diff=origin/main --format=sarif` |

### 7.3 Performance

Two tiers: the syntax tier for every edit, the full tier (with mypy) before committing. The type tier leans on mypy's own incremental cache; strictpy's own work is linear in the size of the project, and walks each tree as few times as it can.

There is no result cache, daemon, or LSP server. We add them only if a real project turns out too slow.

---

## 8. Testing

`make test` runs pytest in parallel and **requires 100% line and branch coverage**, including the CLI's subprocesses. The only exclusions are code mypy proves unreachable and the Python version check.

| Layer | What it catches |
|---|---|
| **Rule tests** | Each rule against inline sources marked `# E: RULE`, with real mypy types for typed rules. |
| **Edge and shell paths** | Every error path: bad config, unreadable files, broken baselines, git missing, no mypy, Ctrl-C. Fakes are used only at real boundaries. |
| **Property tests** | Laws that hold for any input. For example: purity inference agrees with a plain reachability oracle on random call graphs, in any node order. |
| **Fuzzing** | Random programs built as syntax trees through every rule in every zone, and through the type tier. |
| **Crash corpus** | Files using as many constructs as possible, through every tier, zone, and output format; plus the whole standard library through the syntax tier. Every crash becomes a corpus entry. |
| **Docs** | Every rule is in RULES.md with its level, and every setting is in the README. |

**Rules can't hide dead guards.** Rules are registered through typed adapters (`on`, `on_typed`, `on_graph`) that hand each check its exact node type and, for typed rules, the types. The adapters hold the only guards, and they have their own tests.

**Self-hosting.** `make check` runs strictpy, with types, on its own source and its tests.

**Real projects.** A rule change is judged on real open-source projects: every finding that disappears should be a false positive, and every new one a real problem.

---

## 9. Edge-case decisions

| Case | Decision | Why |
|---|---|---|
| Iterators and generators returned from core | **Not allowed.** Return a tuple. Generators may be used inside a function. | Iterators get used up once and carry state. Large or streaming data goes in the kernel or shell. |
| `functools.cache` / `lru_cache` | **Allowed** in core. | The cache cannot be observed from outside, so results stay pure. |
| Exception objects | **Exempt** from immutability rules. | Python sets attributes on them, and core only raises programmer errors anyway. |
| `pathlib.Path` in core | **Allowed** as a value. I/O methods (`read_text`, `exists`, …) are effects. | Path manipulation is pure. Touching the disk is not. |
| Failure results | **Domain unions**, no shipped `Result` type. | `Rejected(reason)` reads better than `Err(...)` and keeps errors typed and specific. |
| Validation in `__post_init__` | **May raise `ValueError`.** | It protects class invariants. Parsing untrusted input returns a union and lives at the edge. |
| Value vs service | **Structural.** No `@service` marker. | One less thing to forget. The definition in 3.3 is unambiguous. |
| Libraries | **`kind = "library"`**, a preset: DI001 and DI002 only in core and kernel, no SUM004 and an open world for exhaustiveness, optional extras may be marked missing (ERR003), `raise_policy = "preconditions"`. | A library's users are its composition root and extend it by subclassing. Optional extras are how libraries depend on what may be installed. Python libraries reject bad arguments with `ValueError`; custom exceptions remain domain failures. |
| Built-in argument errors in core (ERR002) | **Reported by default** (`raise_policy = "values"`). | Only then does a core function's type show every way it can fail. A validated type is the strict alternative; `"preconditions"` is the Python-idiomatic one. |
| Protocols in core | **Allowed as value protocols.** Core parameters can't use Protocols defined in the shell (DI003). | Structural typing of values is useful. Services in core are not. |
| Kernel return values | Must not be a parameter or reachable from one (EFF006). Checked by syntax. | Simple, precise, and it covers the real danger: aliasing caller data. |
| Unknown third-party types | **Mutable** unless in `immutable_types`. | Sound default, cheap to override. |
| Library functions | **Impure** unless allowlisted. | Same reasoning as for types. Only missing type information makes a call Unknown, and Unknown is never reported. |
| Rule thresholds | **None.** | Thresholds are taste and fail the bar in 4.1. |
| `Any` | **Not mutable, not immutable: unknown.** Never reported. | A finding must be provable. `list[Any]` is still a `list`. |
| Framework objects at module level (routers, apps, tables, loggers) | **Allowed in the shell** (`framework_globals`). Not in core or kernel. | Frameworks require them there, and they are declarations: built at import, read afterwards. |
| Services built from a resource the function opens (`with engine.begin() as c: Repo(c)`) | **Allowed** (DI001). | The unit-of-work pattern: the root can't build what doesn't exist yet. |
| Catch-all in the shell that logs the traceback or re-raises | **Allowed** (ERR004). | Cleanup and per-item loops need it, and nothing is hidden. Core still may not catch everything. |
| Test code | **Checked**, except rules about object design (marked *not in tests* in RULES.md). `conftest.py` is the suite's composition root. | Shared mutable state and import-time effects make tests flaky, so those rules stay. Fakes with state, doubles that subclass, and concurrency tests are how tests work. |
| pydantic validators | **May raise `ValueError`** (ERR002), like `__post_init__`. | Same job: reject a value that breaks an invariant. |
| Context managers that release themselves (HTTP responses, database results, transactions) | **Not resources** (`not_resources`, shipped for common libraries). The nearest listed class in the MRO decides. | Their `close()` exists, but reading them releases them, and requiring `with` around every query would be noise. |
| A shared pydantic config (`STRICT = ConfigDict(frozen=True)`) | **A constant**, though `ConfigDict` is a `TypedDict`. Other `TypedDict`s are mutable `dict`s. | pydantic copies the config when it builds a model; nothing changes the shared one. |
| `with sqlite3.connect()` | **Reported** (RES001). | It commits but does not close. `contextlib.closing` does. |
| Strings compared against a fixed set of literals | **Reported** in typed code: use a `Literal` or an `Enum`. | Then a typo is a type error, and every `match` on it is checked for exhaustiveness. |
