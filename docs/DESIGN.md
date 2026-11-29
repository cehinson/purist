# strictpy — Design Document

| | |
|---|---|
| **Status** | Proposed |
| **Last updated** | 2026-11-27 |
| **Rule reference** | [RULES.md](RULES.md) |

`strictpy` is a working name.

---

## Table of Contents

1. [Summary](#1-summary)
2. [Goals](#2-goals)
3. [The programming model](#3-the-programming-model)
   - [3.1 Core and shell](#31-core-and-shell)
   - [3.2 Zones](#32-zones)
   - [3.3 Terms](#33-terms)
   - [3.4 Example](#34-example)
4. [Rules](#4-rules)
   - [4.1 The bar for a rule](#41-the-bar-for-a-rule)
   - [4.2 Error messages](#42-error-messages)
   - [4.3 Rule catalog](#43-rule-catalog)
   - [4.4 Existing tools](#44-existing-tools)
5. [Architecture](#5-architecture)
   - [5.1 Technology](#51-technology)
   - [5.2 Pipeline](#52-pipeline)
   - [5.3 Package layout](#53-package-layout)
   - [5.4 Core data types](#54-core-data-types)
   - [5.5 Syntax pass](#55-syntax-pass)
   - [5.6 Semantic pass](#56-semantic-pass)
   - [5.7 Purity inference](#57-purity-inference)
6. [Adoption: suppressions and baseline](#6-adoption-suppressions-and-baseline)
7. [Running strictpy](#7-running-strictpy)
   - [7.1 CLI](#71-cli)
   - [7.2 Integrations](#72-integrations)
   - [7.3 Performance](#73-performance)
8. [Configuration](#8-configuration)
9. [Testing](#9-testing)
10. [Delivery plan](#10-delivery-plan)
11. [Edge-case decisions](#11-edge-case-decisions)

---

## 1. Summary

`strictpy` is an opinionated Python linter. It enforces one design: a **pure, immutable, fully typed core** with all I/O and wiring in a thin **shell**.

It enforces five things:

1. **Dependency injection.** Services get their dependencies passed in.
2. **Pure functions.** Core code has no I/O, hidden state, or side effects.
3. **Immutable data.** Frozen dataclasses, tuples, and no mutable globals.
4. **Exhaustive matching.** Every state is handled. No wildcards on closed types.
5. **Sum types.** States are closed unions, not flags and optional fields.

`strictpy` is written in Python and has **no runtime dependencies**. It uses only the standard library. The syntax tier uses the stdlib `ast` module. The type tier uses **the project's own mypy**: it imports mypy from the environment it runs in. If mypy is not available, only the syntax tier runs. It runs mypy once, with **the project's own mypy configuration**, and reports mypy's own errors together with its own, so a project needs one command for all type and design checks. ruff stays a separate tool. We recommend settings for both (§4.4).

---

## 2. Goals

- **Readable, maintainable code over the long term.** Every rule must serve this.
- **Precise rules.** A rule only fires when the code really breaks it. A noisy rule is a bug in `strictpy`.
- **Fixable errors.** Every error says what is wrong, why, and what the fix looks like. Humans and AI agents should be able to act on it directly.
- **Opinionated.** Rules have no thresholds or tuning knobs. The only coarse controls are zones, per-line suppressions, and a baseline.
- **Fast feedback.** The syntax tier runs on every edit in well under a second.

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

Modules not listed in config are **shell**. Imports only go one way. An arrow means "may import":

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

**Parallelism also lives in the shell,** and this design makes it safe. The shell may send only pure functions and deeply immutable arguments to threads, processes, or interpreters (rules `PAR001` and `PAR002`). That rules out data races for that work, which matters on free-threaded Python.

### 3.3 Terms

| Term | Meaning |
|---|---|
| **Value class** | Frozen dataclass, `NamedTuple`, `Enum`, frozen attrs or pydantic model, or exception class. |
| **Service class** | A first-party plain class with evidence of collaborators: it holds, in an attribute that is never `None`, a resource, a first-party `Protocol`, another service, a third-party object, or an object from an effect module. A class whose public methods do I/O is also a service (found from the call graph; ORM entities excepted), and so is one implementing an interface that some service implements. Only evidence counts: implementing a value interface, or holding an optional back-reference, does not. Other plain classes are data with methods. Classification is structural. There is no marker. |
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

Every rule is checked against a corpus of real projects before it ships ([Section 9](#9-testing)). There are no opt-in rules in v1. Candidates such as "two optional fields should be a sum type" are added only if corpus data shows they meet the bar.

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

### 4.3 Rule catalog

[RULES.md](RULES.md) has a bad/good example for every rule.

#### LAY — Layering

| ID | Zones | Rule | Level |
|---|---|---|---|
| LAY001 | core, kernel | No imports of shell modules or the composition root. | S |
| LAY002 | all | Nothing imports the composition root. | S |
| LAY003 | core, kernel | No imports of effect-only modules (`os`, `sys`, `subprocess`, `socket`, `logging`, `random`, `time`, `threading`, `multiprocessing`, `asyncio`, HTTP and DB clients). | S |
| LAY004 | core, kernel | No `async def` or `await`. | S |

#### EFF — Effects

| ID | Zones | Rule | Level |
|---|---|---|---|
| EFF001 | core, kernel | No calls to known effectful functions (`print`, `open`, `datetime.now`, `uuid4`, `Path.read_text`, …). | S / T |
| EFF002 | core, kernel | Calls only functions that are known to be pure. | G |
| EFF003 | core, kernel | No `global` or `nonlocal`. | S |
| EFF004 | core, kernel | No mutating parameters. | T |
| EFF005 | core | Local mutable values must not escape (returned, yielded, stored, or captured). | S |
| EFF006 | kernel | Must not return a parameter or anything reachable from one. Returned mutable values must be freshly built. | S |

#### IMM — Immutability

| ID | Zones | Rule | Level |
|---|---|---|---|
| IMM001 | core | Classes are value classes, `Protocol`s, or exceptions. | S |
| IMM002 | all | Dataclasses, attrs, and pydantic models are frozen. | S |
| IMM003 | all | Value class fields are deeply immutable. | T |
| IMM004 | core | Return types are deeply immutable. | T |
| IMM005 | core | Parameter types are deeply immutable or read-only (`Sequence`, `Mapping`, `AbstractSet`, `Iterable`). | T |
| IMM006 | all | Class attributes are deeply immutable and `Final`. | T |
| IMM007 | all | `object.__setattr__` on `self` only inside `__post_init__`. | S |

#### MOD — Module level

| ID | Zones | Rule | Level |
|---|---|---|---|
| MOD001 | all | Module-level bindings are deeply immutable. | T |
| MOD002 | all | Module-level constants are annotated `Final`. | S |
| MOD003 | all but root | No side effects at import time. | S / G |
| MOD004 | all but root | `os.environ`, `os.getenv`, `sys.argv`, and config files are read only in the composition root. | S |

#### DI — Dependency injection

| ID | Zones | Rule | Level |
|---|---|---|---|
| DI001 | all but root and tests | Service classes are built only in the composition root. | T |
| DI002 | all | A service's dependencies are typed as `Protocol`s, not concrete classes. | T |
| DI003 | core, kernel | Parameters must not be service-typed. Pass values, not services. | T |

#### SUM — Sum types and matching

| ID | Zones | Rule | Level |
|---|---|---|---|
| SUM001 | all | No wildcard or catch-all capture on a closed subject, except `case _: assert_never(x)`. | T |
| SUM002 | all | No `if/elif` dispatch on a closed type. Use `match`. | T |
| SUM003 | core | Class patterns require a closed subject. | T |
| SUM004 | all | Concrete classes are final. Only `Protocol`, `Exception`, `Enum`, and fully abstract ABCs may be subclassed. | S |

#### ERR — Errors

| ID | Zones | Rule | Level |
|---|---|---|---|
| ERR001 | core, kernel | No `except Exception`, `except BaseException`, or bare `except`. | S |
| ERR002 | core, kernel | `raise` only for programmer errors (`AssertionError`, `assert_never`), plus `ValueError` in `__post_init__`. Domain failures are returned as a union. | S |
| ERR003 | all but root | No `try: import … except ImportError:` fallbacks. | S |
| ERR004 | shell | No `except Exception` or `BaseException`. Catch-alls belong in the composition root. | S |

#### PAR — Parallelism

| ID | Zones | Rule | Level |
|---|---|---|---|
| PAR001 | shell, root | Callables passed to threads, executors, pools, or interpreters must be pure. | G |
| PAR002 | shell, root | Arguments passed to them must be deeply immutable. | T |

#### RES — Resources

Anything with a lifetime is managed by a context manager. A **resource** is a context manager that also has `close()`, `aclose()`, `shutdown()`, `cleanup()`, or `terminate()`: files, sockets, clients, sessions, executors, temporary directories, subprocesses. Locks and `decimal` contexts are not resources: creating one starts no lifetime.

| ID | Zones | Rule | Level |
|---|---|---|---|
| RES001 | all | A resource a function creates is entered with `with` (or an `ExitStack`), or handed off: returned, yielded, stored, or passed on. In the composition root, passing it to a service doesn't count, because services borrow what the root owns. | T |
| RES002 | all | No `x.close()` in `finally` and no bare `lock.acquire()`: use `with`. | S |
| RES003 | all | A class with `close()`/`aclose()` is a context manager. | T |

#### TST — Tests

| ID | Zones | Rule | Level |
|---|---|---|---|
| TST001 | core tests | No `unittest.mock`, `mocker`, or `monkeypatch`. Core tests use plain values. | S |

#### SUP — Suppressions

| ID | Rule |
|---|---|
| SUP001 | A suppression names one rule and gives a reason. |
| SUP002 | Unknown rule IDs in suppressions are errors. |
| SUP003 | Unused suppressions are errors. |
| SUP004 | With `--diff`, a change may not add suppressions. |

### 4.4 Existing tools

We don't rebuild what exists. We recommend two presets. Copy them into `pyproject.toml`; `strictpy` does not apply them for you.

**mypy** (run inside `strictpy` with the project's configuration, see [5.6](#56-semantic-pass)):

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
    "E722", "BLE001", "S110", "S112",   # bare / blind / silent except
    "FBT",                              # boolean positional arguments
    "B006", "B008", "RUF009", "RUF012", # mutable or call defaults, mutable class attrs
    "PLW0603",                          # global statement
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
| Language | **Python.** Fast enough (measured in [7.3](#73-performance)), and the same language as the users and the type checker. |
| Syntax trees | **Stdlib `ast`.** CPython's own parser: exact, current, and fast. |
| Type information | **mypy as a library**, hidden behind a `TypeBackend` interface. mypy is not a declared dependency. The backend imports the project's mypy at runtime and falls back to the syntax tier if mypy is missing. |
| Dependencies | **None at runtime.** Stdlib only: `ast`, `tokenize`, `tomllib`, `hashlib`, `json`, `argparse`, `subprocess` (for `git` in diff mode), `importlib.resources` (shipped data). Development uses pytest, Hypothesis, coverage, ruff, and mypy (§9). |
| Not used | ruff (no plugin API), mypy plugins (not a linting API), pyright (TypeScript, no plugins), tree-sitter (no types, and no speed gain where it matters), Rust (the slow part is type inference, which Rust has no library for). |

When ty or pyrefly offers a stable API, we add a backend behind `TypeBackend`. No rule changes.

### 5.2 Pipeline

```mermaid
flowchart LR
    CLI["CLI"] --> CFG["Load config"]
    CFG --> DISC["Find files,<br/>assign zones"]
    DISC --> SYN["Syntax pass<br/>(ast, parallel)"]
    DISC --> BACK["mypy backend"]
    BACK --> MYPYERR["mypy errors"]
    BACK --> FACTS["Module facts"]
    FACTS --> PUR["Purity inference"]
    FACTS --> SEM["Semantic rules"]
    PUR --> SEM
    SYN --> FILT["Suppressions<br/>+ baseline"]
    SEM --> FILT
    MYPYERR --> FILT
    FILT --> OUT["Output"]
```

1. Load `[tool.strictpy]` into a frozen `Config`.
2. Find files and assign each module a zone.
3. **Syntax pass:** parse each file with `ast` and run the S rules. Files run in parallel.
4. **mypy backend:** run mypy once. Collect its errors and lower its typed trees into **module facts**.
5. **Purity inference** over the facts.
6. **Semantic rules** (T and G) over the facts.
7. Apply suppressions and the baseline, then print.

`--fast` stops after step 3.

### 5.3 Package layout

`strictpy` follows its own rules. Everything is core except file access, mypy, git, and the CLI.

```text
strictpy/
├── cli.py                  # composition root
├── config/
│   ├── model.py            # core:  Config, Zone, zone lookup
│   └── load.py             # shell: pyproject.toml → Config
├── model/
│   ├── diagnostics.py      # core:  Span, Diagnostic
│   ├── rules.py            # core:  RuleMeta, SyntaxRule, SemanticRule
│   └── facts.py            # core:  ModuleFacts, FunctionFacts, TypeRef
├── syntax/
│   ├── engine.py           # core:  single-pass dispatch
│   ├── context.py          # core:  FileContext (parents, scopes, imports)
│   └── rules/              # core:  lay.py, eff.py, imm.py, …
├── semantic/
│   ├── engine.py           # core
│   ├── immutability.py     # core:  is_deeply_immutable
│   ├── purity.py           # core:  call graph, SCCs, propagation
│   └── rules/              # core
├── backends/
│   ├── base.py             # core:  TypeBackend Protocol
│   └── mypy_backend.py     # shell: the only module that imports mypy
├── suppress/
│   ├── comments.py         # core:  parse suppressions from tokens
│   └── baseline.py         # core:  fingerprints
├── output/formats.py       # core:  text / JSON / hook / SARIF
├── data/pure_stdlib.toml   # allowlist of pure stdlib functions
└── io/                     # shell: files, cache, git
```

### 5.4 Core data types

```python
class Zone(Enum):
    CORE = "core"
    KERNEL = "kernel"
    SHELL = "shell"
    ROOT = "root"

class Level(Enum):
    SYNTAX = "S"
    TYPED = "T"
    GRAPH = "G"

@final
@dataclass(frozen=True, slots=True)
class Span:
    path: str
    line: int
    col: int
    end_line: int
    end_col: int

@final
@dataclass(frozen=True, slots=True)
class Diagnostic:
    rule_id: str
    span: Span
    what: str
    why: str
    fix: str

@final
@dataclass(frozen=True, slots=True)
class RuleMeta:
    id: str
    zones: frozenset[Zone]
    level: Level

@final
@dataclass(frozen=True, slots=True)
class SyntaxRule:
    meta: RuleMeta
    node_types: tuple[type[ast.AST], ...]
    check: Callable[[ast.AST, FileContext], tuple[Diagnostic, ...]]
```

Rules are pure functions. They **return** diagnostics rather than report them as a side effect.

### 5.5 Syntax pass

The engine walks each tree **once** and gives each node only to the rules registered for its type and active in the file's zone.

```python
def run_syntax_rules(tree: ast.Module, ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> tuple[Diagnostic, ...]:
    by_type = index_by_node_type(rules, ctx.zone)
    found: list[Diagnostic] = []          # local mutation, does not escape
    for node in ast.walk(tree):
        for rule in by_type.get(type(node), ()):
            found.extend(rule.check(node, ctx))
    return tuple(found)
```

`FileContext` is built once per file before the walk. It holds the zone, a parent map, a scope table (parameters, locals, and globals per function), and the import table.

Example rule:

```python
def _check_global(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.Global() | ast.Nonlocal():
            return (ctx.diagnostic(
                EFF003_META, node,
                what=f"`{type(node).__name__.lower()}` in {ctx.zone.value} code",
                why="hidden shared state makes results depend on call order.",
                fix="pass the value in and return the new value.",
            ),)
        case _:
            return ()

EFF003: Final = SyntaxRule(meta=EFF003_META, node_types=(ast.Global, ast.Nonlocal), check=_check_global)
```

### 5.6 Semantic pass

Rules never see mypy's objects. The backend **lowers** mypy's results into small, frozen **type facts**. Typed rules are ordinary syntax rules that walk the stdlib `ast` tree and *look up* types in those facts.

```mermaid
flowchart LR
    SRC["Source files"] --> MYPY["mypy build API<br/>(project's own config)"]
    MYPY --> ERR["mypy errors<br/>(reported as MYPY)"]
    MYPY --> LOWER["Lower to facts"]
    LOWER --> FACTS["Type facts"]
    AST["stdlib ast tree"] --> RULES["Typed rules"]
    FACTS --> RULES
```

**Why lookup by span, not walking mypy's trees.** mypy is compiled with mypyc, so its visitor classes can't be subclassed from Python. Walking mypy's trees by hand would mean maintaining a second walker over an unstable internal API. Instead, the facts key every expression's type by its source span `(line, col, end_line, end_col)`, which is exactly the span stdlib `ast` gives the same expression. Rules keep using the tree they already walk. When there is no type for a span, a rule does nothing, so a lookup miss can only cause a missed report, never a false one.

```python
class TypeBackend(Protocol):
    def analyze(self, files: tuple[Path, ...], root: Path) -> TypeFacts: ...

type TypeRef = (
    NamedT | TupleT | UnionT | LiteralT | CallableT | TypeObjT | NoneT | TypeVarT | AnyT | UnknownT
)

@final
@dataclass(frozen=True, slots=True)
class ModuleTypes:
    module: str
    expressions: MappingProxyType[SpanKey, TypeRef]          # by (line, col, end_line, end_col)
    functions: MappingProxyType[tuple[int, str], Signature]  # by (def line, name)
    variables: MappingProxyType[str, Variable]               # module-level

@final
@dataclass(frozen=True, slots=True)
class TypeFacts:
    modules: MappingProxyType[str, ModuleTypes]
    classes: MappingProxyType[str, ClassFacts]    # every class a lowered type mentions
    type_errors: tuple[Diagnostic, ...]           # mypy's own errors
```

`ClassFacts` records what rules need to know about any class: its ancestors, whether it is a protocol, enum, exception, NamedTuple, or NewType, whether it is a frozen or mutable record (dataclass or attrs metadata), and its fields and class attributes with their types.

A rule gets a `SemanticView` on its `FileContext`: `type_of(expr)`, `signature(func)`, `variable(name)`, `class_facts(fullname)`, and a `TypeJudge`.

**Type judgments are `strictpy` logic, not backend logic.** `TypeJudge` answers *deeply immutable?*, *read-only view?*, *mutable container?*, and *closed type?* by recursing over `TypeRef` and `ClassFacts`. Backends only describe types.

**Getting the mypy backend right:**
- mypy is not a dependency. The composition root imports the backend only after `importlib.util.find_spec("mypy")` succeeds. Otherwise strictpy says so on stderr and runs the syntax tier.
- mypy runs with the project's `pyproject.toml` config, so its errors match what `mypy` itself reports.
- `export_types` and `preserve_asts` are on, and the incremental cache is used. On a warm cache mypy returns *no* tree for unchanged files. Passing the target files' text in their `BuildSource`s forces mypy to re-check just those files, while dependencies still come from the cache.
- Expressions come from mypy's own `get_subexpressions`, scoped to the target module, since `BuildResult.types` covers every module mypy loaded, stdlib included.

**No separate fact cache, for now.** On strictpy itself (~4,700 lines), a warm run with types takes about 0.7 s and one file takes about 0.15 s, with mypy's cache doing the work. A fact cache is added only if real projects show it is needed.

### 5.7 Purity inference

```mermaid
flowchart LR
    TYPED["Typed files"] --> NODES["Function nodes<br/>(effects + call edges)"]
    ALLOW["Allowlist<br/>(stdlib + pure_functions)"] --> INFER
    NODES --> INFER["Spread verdicts<br/>until stable"]
    INFER --> TABLE["Purity table<br/>Pure / Impure / Unknown"]
    TABLE --> RULES["EFF002, MOD003,<br/>PAR001"]
```

**Function nodes.** Every module-level function and method in a typed file becomes a node with:
- **direct effects:** known effectful calls (`print`, `open`, `datetime.now`, ...), `global`/`nonlocal`, `await`/`async def`, and parameter mutation (shared with EFF004);
- **call edges:** each call's target, from the backend's definition facts (`repo.get` → `app.Repo.get`, `text.join` → `builtins.str.join`). Building a value class is pure and is not an edge. Other constructors are edges to `Class.__init__`.

Nested functions and lambdas fold into the function that defines them. The exception is a nested function that is only defined and returned, or never referred to (a factory's product, a decorator's wrapper, a handler a decorator registers). It doesn't run when the outer function does, so its body is left out, though its decorators and defaults still count. Calls to parameters, local functions, and `Callable`-typed values are higher-order and are not edges: the caller decides what runs.

**Verdicts.** Every node gets one of three:

```python
type Verdict = Pure | Impure | Unknown

@final
@dataclass(frozen=True, slots=True)
class Impure:
    reason: str
    span: Span
    via: str | None = None   # the callee that made it impure, for reason chains
```

- A direct effect, or a library call that is not allowlisted, makes a function **Impure**.
- A call with no type information, or to a first-party function outside the files being checked, makes it **Unknown**.
- Verdicts then spread from callees to callers until nothing changes. Impure beats Unknown beats Pure. This handles recursion without a separate strongly-connected-components pass.

**Unknown is never reported.** Missing information can hide a problem but never invent one. On strictpy itself, 199 of 204 core functions are proven Pure, and the remaining 5 are Unknown only because of the non-ASCII limitation below.

**One problem, one report.** Inside core and kernel, every effect is already reported where it happens. So EFF002 reports only calls that *leave* core and kernel. Reason chains (`load → read_config: calls open()`) appear where the chain crosses into the shell: MOD003 and PAR001.

**Allowlist.** strictpy ships `data/pure_stdlib.toml`: full names or `prefix.*` patterns. A listed class also covers its constructor. Projects add names with `pure_functions`.

**Limitation: non-ASCII lines.** On lines with non-ASCII characters, mypy's columns match neither `ast`'s byte offsets nor character offsets, so a span key could point at the wrong expression. The backend drops type facts on those lines. Calls there are Unknown and are not checked.

---

## 6. Adoption: suppressions and baseline

**Suppressions** are per line, name one rule, and require a reason. There are no file-wide or blanket disables. To relax a whole area, put it in a different zone.

```python
total = vendor.apply(rates)  # strictpy: allow[EFF002] reason="vendored, pure, not annotated"
```

**Baseline.** An existing project runs `strictpy baseline` once. Current violations are recorded, and only new ones fail. Entries are fingerprints, not line numbers, so they survive unrelated edits:

```python
def fingerprint(d: Diagnostic, symbol: str, line_text: str) -> str:
    return sha256(f"{d.rule_id}|{d.span.path}|{symbol}|{normalize(line_text)}")
```

The baseline can only shrink. Updating it removes fixed entries and never adds new ones.

**Diff mode** (`--diff origin/main`) reports only problems on changed lines (and in untracked files), and reports suppressions the change adds beyond `suppression_budget` (default 0) as `SUP004`. This stops agents from suppressing their way past rules. Parsing the diff and filtering are core; running `git diff --relative --unified=0` is a small shell module.

---

## 7. Running strictpy

### 7.1 CLI

| Command | Purpose |
|---|---|
| `strictpy check [paths]` | All rules, plus mypy errors. |
| `strictpy check --fast [paths]` | Syntax rules only. |
| `strictpy check --diff=REF` | Only changes since `REF`. |
| `strictpy check --fix` | Apply safe fixes to what `check` reports, then check again. `--dry-run` prints them as a diff instead. |
| `strictpy explain RULE` | Show a rule's explanation and example. |
| `strictpy zones` | Show each module's zone. |
| `strictpy baseline` | Create or shrink the baseline. |

**Autofix** only makes edits that can't change behavior or break type checking: today, `Final` for MOD002. On a real project, 365 fixes left mypy clean and all 644 domain tests passing; `ruff check --fix` and `ruff format` then sort the new imports and wrap long lines. A fix must not create work in other tools, so implicit type aliases get no autofix (MOD002 in RULES.md says why). A fix is a set of edits on the original text (`Autofix`), produced by the rule and applied by the core (`fixes.py`). Names that fixes need are imported once per file, after strictpy has chosen which fixes apply, so a suppressed or baselined finding never leaves an unused import. Overlapping fixes are left for the next run, and line endings are kept.

**Formats:** `text`, `json`, `hook`, and `sarif`. **Exit codes:** `0` clean, `1` violations, `2` tool or config error. In `hook` format, results go to stderr and violations exit `2`.

### 7.2 Integrations

| Where | Command |
|---|---|
| Agent hook (e.g. Claude Code `PostToolUse`) | `strictpy check --fast --format=hook <file>` |
| pre-commit | `strictpy check --fast` |
| CI | `strictpy check --diff=origin/main --format=sarif` |

### 7.3 Performance

Measured with stdlib `ast` on Python 3.14's standard library (996 files, ~420,000 lines), single-threaded:

| Step | Time |
|---|---|
| Parse all files | 1.76 s |
| One walk with 6 rules | 1.87 s |

A 50,000-line project takes about half a second for the syntax tier, before parallelism. The semantic tier is bounded by mypy: seconds when warm, longer when cold.

```mermaid
flowchart LR
    subgraph fast["Fast tier: every edit"]
        direction LR
        E["Edit"] --> S["Syntax rules<br/>on that file"] --> F["Result in<br/>under 1 s"]
    end
    subgraph full["Full tier: CI"]
        direction LR
        C["Changed files<br/>+ dependents"] --> A["All rules<br/>+ mypy"] --> R["Report"]
    end
```

**What we do:** two tiers, and mypy's own incremental cache for the type tier. On strictpy itself (about 5,600 lines), `strictpy check` takes about 1 s with types and `--fast` about 0.3 s.

**What we don't do yet:** a result cache, a parallel syntax pass, a daemon, or an LSP server. At these speeds none of them is needed. We add them only if a real project turns out too slow.

---

## 8. Configuration

The configuration surface is deliberately small:

```toml
[tool.strictpy]
core             = ["myapp.domain"]
kernel           = ["myapp.numerics"]
composition_root = ["myapp.main", "myapp.__main__"]   # entry points
core_tests       = ["tests/domain"]
tests            = ["tests"]       # test code (the default); some rules skip it, see 11

immutable_types  = ["money.Money"]  # third-party values; covers subclasses too
pure_functions   = ["money.*"]      # third-party functions known to be pure
framework_globals = ["web.Router"]  # mutable objects the shell may declare at module level
not_resources    = ["api.Response"] # have close() but release themselves (RES001)
resources        = ["api.Stream"]   # subclasses of those that don't

source_roots     = ["src", "."]     # where module names start; the default
exclude          = ["tests/corpus"] # paths never checked

baseline           = ".strictpy-baseline.json"
suppression_budget = 0             # new suppressions a change may add (--diff)
disable          = []          # whole-rule opt-out, for adoption only
```

Everything not listed is shell. Zones match by longest module prefix. Unknown keys are an error, so a typo can't silently turn a rule off.

The five library keys add to what strictpy ships in `strictpy/data/libraries.toml`, which covers FastAPI, Starlette, Flask, Typer, Click, Celery, SQLAlchemy, pydantic, and Hypothesis. Idiomatic code using them needs no configuration. Generated code, such as Alembic migrations, belongs in `exclude`.

---

## 9. Testing

`make test` runs pytest in parallel and **requires 100% line and branch coverage**, including the CLI's subprocesses. The only exclusions are code mypy proves unreachable (`case _: assert_never(...)`, falling off an exhaustive `match`) and the Python version check.

The suite has five layers:

| Layer | Files | What it catches |
|---|---|---|
| **Rule tests** | `tests/test_rules_*.py` | Each rule against inline sources marked `# E: RULE`, with real mypy types for typed rules. |
| **Edge and shell paths** | `test_edges.py`, `test_shell_paths.py`, `test_cli.py` | Every error path: bad config, unreadable files, broken baselines, git missing, no mypy, Ctrl-C. Fakes are used only at real boundaries. |
| **Property tests** | `test_laws.py` | Laws that hold for any input. For example: purity inference agrees with a plain reachability oracle on random call graphs, in any node order. |
| **Fuzzing** | `test_fuzz.py`, `strategies.py` | Random programs built as syntax trees (functions, classes, match, try, imports, suppressions) through every rule in every zone, and through the type tier. |
| **Crash corpus** | `test_crashes.py`, `tests/corpus/` | Files using as many constructs as possible, through every tier, zone, and output format; plus the whole standard library through the syntax tier. |

**Every crash becomes a corpus entry.** The recursive-alias crash found on a real project is in `tests/corpus/kitchen_sink.py`; against the code before the fix, the corpus fails with the same `RecursionError`. The corpus test also asserts that the type tier really ran, because a blocking mypy error makes the backend return no facts.

**Rules can't hide dead guards.** Rules are registered through typed adapters (`on`, `on_typed`, `on_graph`) that hand each check its exact node type and, for typed rules, the `SemanticView`. The adapters hold the only guards, and they have their own tests.

**Self-hosting.** `make check` runs strictpy, with types, on its own source and its tests, so both keep to its rules. Only the crash corpus is excluded, since it breaks the rules on purpose.

---

## 10. Delivery plan

```mermaid
flowchart LR
    P1["v0.1<br/>Syntax rules<br/>+ baseline"] --> P2["v0.2<br/>mypy backend<br/>+ typed rules"]
    P2 --> P3["v0.3<br/>Purity inference<br/>+ diff mode"]
    P3 --> P4["v0.4<br/>Real-project fit<br/>+ resources"]
```

| Release | Contents | Ship when |
|---|---|---|
| **v0.1** ✅ | Config and zones, syntax engine, all S rules, suppressions (SUP001–003), baseline, CLI with `text`/`json`/`hook`, recommended ruff and mypy settings. | Runs clean on itself and on one real project with no false positives. |
| **v0.2** ✅ | mypy backend, type facts, type judgments, all T rules (IMM003–006, MOD001, SUM001–003, DI001–003, EFF004, PAR002), mypy errors reported through `strictpy`, SARIF. The fact cache was dropped: mypy's cache is fast enough (§5.6). | Runs clean on strictpy itself, with types, in under a second. |
| **v0.3** ✅ | Call graph, three-valued purity inference, stdlib allowlist plus `pure_functions`, G rules (EFF002, MOD003 graph part, PAR001), reason chains, diff mode with SUP004. | strictpy itself: 199 of 204 core functions proven pure, no EFF002 findings, under a second. |
| **v0.4** ✅ | Tried on a real FastAPI/SQLAlchemy/pydantic project. Findings explain their cause; `Any` is never mutable; common idioms accepted (§11) with shipped library knowledge; strictpy checks its own tests; RES rules for resources; `check --fix` for MOD002; pytest, Hypothesis, and 100% coverage (§9). | On that project: 812 findings down to 609 with none new, and no false positives from the RES rules. |

v0.1 is useful on its own and comes first. It catches the patterns that cause the most damage (mutable globals, import-time effects, swallowed errors, async in core, mocks in core tests) with no type analysis.

---

## 11. Edge-case decisions

| Case | Decision | Why |
|---|---|---|
| Iterators and generators returned from core | **Not allowed.** Return a tuple. Generators may be used inside a function. | Iterators get used up once and carry state. Large or streaming data goes in the kernel or shell. |
| `functools.cache` / `lru_cache` | **Allowed** in core. | The cache cannot be observed from outside, so results stay pure. |
| Exception objects | **Exempt** from immutability rules. | Python sets attributes on them, and core only raises programmer errors anyway. |
| `pathlib.Path` in core | **Allowed** as a value. I/O methods (`read_text`, `exists`, …) are effects. | Path manipulation is pure. Touching the disk is not. |
| Failure results | **Domain unions**, no shipped `Result` type. | `Rejected(reason)` reads better than `Err(...)` and keeps errors typed and specific. |
| Validation in `__post_init__` | **May raise `ValueError`.** | It protects class invariants. Parsing untrusted input returns a union and lives at the edge. |
| Value vs service | **Structural.** No `@service` marker. | One less thing to forget. The definition in 3.3 is unambiguous. |
| Libraries | **`kind = "library"`**, a preset: DI001 and DI002 only in core and kernel, no SUM004 and an open world for exhaustiveness, optional extras may be marked missing (ERR003), `raise_policy = "preconditions"`. | A library's users are its composition root and extend it by subclassing. Optional extras are how libraries depend on what may be installed; swapping implementations is still reported. Python libraries reject bad arguments with `ValueError`; custom exceptions remain domain failures. `raise_policy` can still be set on its own, as with mypy's `strict`. |
| Built-in argument errors in core (ERR002) | **Reported by default** (`raise_policy = "values"`). | Only then does a core function's type show every way it can fail. A validated type is the strict alternative; `"preconditions"` is the Python-idiomatic one. |
| Protocols in core | **Allowed as value protocols.** Core parameters can't use Protocols defined in the shell (DI003). | Structural typing of values is useful. Services in core are not. |
| Kernel return values | Must not be a parameter or reachable from one (EFF006). Checked by syntax. | Simple, precise, and it covers the real danger: aliasing caller data. |
| Unknown third-party types | **Mutable** unless in `immutable_types`. | Sound default, cheap to override. |
| Library functions | **Impure** unless allowlisted. | Same reasoning as for types. Only missing type information makes a call Unknown, and Unknown is never reported (§5.7). |
| Rule thresholds | **None.** | Thresholds are taste and fail the bar in 4.1. |
| `Any` | **Not mutable, not immutable: unknown.** Never reported. | A finding must be provable. `list[Any]` is still a `list`. |
| Framework objects at module level (routers, apps, tables, loggers) | **Allowed in the shell** (`framework_globals`). Not in core or kernel. | Frameworks require them there, and they are declarations: built at import, read afterwards. Forbidding them would only produce suppressions. |
| Services built from a resource the function opens (`with engine.begin() as c: Repo(c)`) | **Allowed** (DI001). | The unit-of-work pattern: the root can't build what doesn't exist yet. Injecting a factory for each repository is ceremony with no gain. |
| Catch-all in the shell that logs the traceback or re-raises | **Allowed** (ERR004). | Cleanup and per-item loops need it, and nothing is hidden. Core still may not catch everything. |
| Test code | **Checked**, except rules about object design (IMM002, SUM004, DI001, DI002, LAY002, MOD004, PAR001, PAR002). `conftest.py` is the suite's composition root. | Shared mutable state and import-time effects make tests flaky, so those rules stay. Fakes with state, doubles that subclass, and concurrency tests are how tests work. |
| pydantic validators | **May raise `ValueError`** (ERR002), like `__post_init__`. | Same job: reject a value that breaks an invariant. |
| Context managers that release themselves (HTTP responses, database results and client cursors, transactions) | **Not resources** (`not_resources`, shipped for common libraries). The nearest listed class in the MRO decides, so a server-side cursor stays a resource. | Their `close()` exists, but reading them releases them, and requiring `with` around every query would be noise. |
| A shared pydantic config (`STRICT = ConfigDict(frozen=True)`) | **A constant**, though `ConfigDict` is a `TypedDict`. Other `TypedDict`s are mutable `dict`s. | pydantic copies the config when it builds a model; nothing changes the shared one. |
| `with sqlite3.connect()` | **Reported** (RES001). | It commits but does not close. `contextlib.closing` does. |
