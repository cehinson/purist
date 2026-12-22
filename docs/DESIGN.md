# purist design

This document explains the design purist enforces, what makes a good rule, and how the
checker works. It sticks to ideas. The rules themselves are in [RULES.md](RULES.md), the
settings are in the [README](../README.md#settings), and changes are in the
[changelog](../CHANGELOG.md).

## Contents

1. [Goals](#1-goals)
2. [The design it enforces](#2-the-design-it-enforces)
3. [Rules](#3-rules)
4. [How it works](#4-how-it-works)
5. [Adopting purist](#5-adopting-purist)
6. [Running purist](#6-running-purist)
7. [Other tools](#7-other-tools)
8. [Testing purist](#8-testing-purist)

---

## 1. Goals

purist aims to make code easier to read and change, and to prevent common classes of
bugs.

- A rule reports only code that breaks it. A false report is a bug in purist.
- Every report says what is wrong, why, and how to fix it.
- Rules have no thresholds. The controls are zones, per-line suppressions, a baseline, and
  a few rules that are off by default.
- The rules that don't need types are fast enough to run as you type, in an editor.
- When purist can't check some code, for example because it has no types, it says so.

purist is not a style checker, a formatter or a type checker.

---

## 2. The design it enforces

### Core and shell

The core makes decisions. The shell does I/O. The shell parses input into frozen domain
types, passes them to the core, and acts on the result.

```mermaid
flowchart LR
    IN["Outside world<br/>HTTP, files, env, clock"] --> PARSE["Shell<br/>parse input into<br/>frozen domain types"]
    PARSE --> CORE["Core<br/>pure decision,<br/>returns a sum type"]
    CORE --> ACT["Shell<br/>match on the result,<br/>perform effects"]
    ACT --> OUT["Outside world"]
```

This means:

- Services get their dependencies passed in.
- Core code has no I/O, hidden state or side effects.
- Data is frozen: frozen dataclasses, tuples, no mutable globals.
- Every case of a type is handled, with no catch-all.
- A state is a union of classes, not a set of flags and optional fields.

### Zones

Each module is in one zone, and the zone decides which rules apply.

| Zone | Holds | Promises |
|---|---|---|
| Core | Domain logic | Pure, deeply immutable, every case handled. |
| Kernel | Fast numeric code | Pure from the outside. May change its own local buffers and return new mutable objects. |
| Shell | I/O, adapters, services | Nothing happens on import. Dependencies are passed in. Work sent to threads is pure. |
| Composition root | The entry point | May build services, read the environment and arguments, and catch every exception. |

Modules not listed in the config are shell. Imports go one way; an arrow means "may
import":

```mermaid
flowchart LR
    ROOT["Composition root"] --> SHELL["Shell"]
    ROOT --> CORE["Core"]
    ROOT --> KERNEL["Kernel"]
    SHELL --> CORE
    SHELL --> KERNEL
    CORE <--> KERNEL
```

- Concurrency is in the shell. Core and kernel are synchronous. When the core needs more
  data partway through, it returns a "need X" case and the shell fetches X.
- Parallelism is in the shell too. The shell may send only pure functions and immutable
  arguments to threads and processes, so that work can't have data races.

### Terms

| Term | Meaning |
|---|---|
| Value class | A frozen dataclass, `NamedTuple`, `Enum`, frozen attrs or pydantic model, or exception. |
| Service | One of the project's plain classes with evidence of collaborators: it holds a resource, an interface, another service or a library object, or its methods do I/O. Other plain classes are data with methods. There is no marker; purist decides from the code. |
| Interface | One of the project's `Protocol`s or abstract classes. Services depend on these. |
| Shared object | A lock, event, semaphore, barrier or queue. Its users coordinate through the one instance, so it is made to be shared. Using one is an effect, but not I/O, and holding one doesn't make a class a service: there is nothing in it to configure or fake. |
| Closed type | An `Enum`, a `Literal`, `bool`, a `@final` class, or a union of those. |
| Deeply immutable | Can't change at any depth: `int`, `str`, `tuple` and `frozenset` of immutable types, enums, and frozen classes whose fields are all deeply immutable. A library type purist knows nothing about counts as mutable. |
| Pure function | Has no effects and calls only pure functions. purist works this out for the project's code and keeps a list for libraries. A library function not on the list counts as impure. |

### An example

```python
# myapp/domain/checkout.py (core)
type Decision = Approved | Rejected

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
# myapp/adapters/http.py (shell)
async def handle_checkout(cart_id: CartId, deps: Deps) -> Response:
    cart, prices, user = await asyncio.gather(
        deps.carts.get(cart_id), deps.pricing.current(), deps.users.get_by_cart(cart_id)
    )
    match checkout(cart, prices, user, now=deps.clock.now()):
        case Approved(order):
            await deps.orders.save(order)
            return ok(order)
        case Rejected(reason):
            return error(reason)
```

- The core gets the time as a value. Only the shell has the clock.
- Failures are a union of the domain's own classes, not exceptions.
- Adding a new `UserStatus` makes every `match` that doesn't handle it fail the check.

---

## 3. Rules

### What makes a good rule

A rule is added only if:

- it can be decided from the syntax tree, or from the tree and the types;
- it almost never reports correct code;
- it has one obvious fix;
- it is about a property such as purity, immutability or layering, not taste;
- no other rule or common tool already catches it.

Every rule is tried on real open-source projects before it is added (section 8). A rule
that is correct but reports more than most projects will act on is off by default.

Each rule needs one level of analysis:

- **S**: the syntax tree only, one file at a time.
- **T**: types.
- **G**: the call graph of the whole project.

### Messages

Every message has three parts: what is wrong, why, and how to fix it. The line of code is
shown with the problem underlined. The fix fits the finding, not just the rule. A rule's
why is the same every time, so a run shows it once, the first time the rule comes up.

```text
myapp/domain/pricing.py:42:15: EFF001 core code calls `datetime.datetime.now()`
   |
42 |     if order.placed < datetime.now() - WINDOW:
   |                       ^^^^^^^^^^^^^^
   = why: time, randomness, and I/O make results unrepeatable and untestable.
   = fix: add a `now: datetime` parameter; the shell reads the clock.
```

When a function is impure because of something it calls, the message shows the chain:

```text
myapp/domain/pricing.py:57:12: EFF002 `apply_discount(...)` is impure: apply_discount → log_event: calls `logging.info`
```

A problem is reported once, at its cause. A parameter whose type is a class that is not
frozen is reported at the class (IMM002), not at every function that takes one.

`--format concise` gives one line per finding, `path:line:col: RULE message`, for scripts
and editors. `[*]` marks findings that `purist check --fix` fixes.

When a function makes the same impure call several times, there is one report, at the
first call, listing the lines of the others.

### Rule families

| Family | What it checks |
|---|---|
| LAY | Imports go one way: core never depends on the shell or on I/O modules. |
| API | Code outside a package imports what it offers, code inside imports by module, no module reaches for another's private names, and names no other module uses are private. |
| EFF | Core functions have no effects, directly or through what they call. |
| IMM | Data is deeply immutable. |
| MOD | Importing a module does nothing, and module-level values are constants. |
| DI | Services get their dependencies passed in, typed as interfaces. |
| SUM | States are closed types, and every `match` on one handles every case. |
| CAS | Every state reaches a branch written for it, and every branch some state. |
| ERR | Failures are values in core. Catch-alls live only in the composition root. |
| PAR | Work sent to threads and processes is pure, and so are its arguments. Locks and queues are shared. |
| RES | Anything with a lifetime is managed by a context manager. |
| USE | Results are used: a pure call's result, and every returned failure. |
| AIO | Async code doesn't block on I/O. |
| TST | Core tests use plain values, not mocks. |
| SUP | Suppressions are rare, specific and explained. |

---

## 4. How it works

### Technology

purist is written in Python, and mypy is its only runtime dependency. It reads code with the
standard `ast` module. For types it uses mypy as a library, behind a small interface, so
another type checker could be added later without changing any rule. Other options were
ruled out: ruff and pyright have no plugin API for this, mypy plugins are not meant for
linting, and the slow part (type inference) has no faster library in another language.

### Pipeline

```mermaid
flowchart LR
    CLI["CLI"] --> CFG["Load config"]
    CFG --> DISC["Find files,<br/>assign zones"]
    DISC --> SYN["Parse with ast"]
    DISC --> BACK["Run mypy"]
    BACK --> FACTS["Type facts"]
    FACTS --> GRAPH["Call graph"]
    SYN --> RULES["Rules"]
    FACTS --> RULES
    GRAPH --> RULES
    RULES --> FILT["Suppressions<br/>and baseline"]
    FILT --> OUT["Output"]
```

purist loads the config, finds the files and gives each module its zone. It parses every
file, runs mypy once, and turns mypy's results into small, frozen "type facts". From those
it builds the call graph and works out what each function does. Then it walks each syntax
tree once, handing each node to the rules that apply in that file's zone, and finally
removes suppressed and baselined problems.

purist follows its own design. Everything is core except reading files, running mypy and
git, and the command line.

### Types

Rules never see mypy's objects. They walk the standard `ast` tree and look types up by
the source position of each expression, which is the same in both. This avoids keeping a
second walker over mypy's internal trees, which change between releases. When there is no
type for a position, the rule does nothing, so a missing type can hide a problem but never
invent one.

Judging types (is this deeply immutable? is this type closed?) is purist's own logic, not
mypy's. mypy only describes the types.

mypy runs with the project's own settings, so types are what `mypy` alone would give. Its
errors are not reported: purist is not a type checker, and the project runs its own.
purist uses mypy's internals, which can change in any release. It knows which mypy
versions it was tested with. With another version it warns and tries anyway, and if the
type tier fails it says why and runs the other rules.

### Purity

```mermaid
flowchart LR
    TYPED["Typed files"] --> NODES["One node per function:<br/>its effects and calls"]
    ALLOW["List of pure<br/>library functions"] --> INFER
    NODES --> INFER["Spread to callers"]
    INFER --> TABLE["Pure / Impure / Unknown"]
    TABLE --> RULES["Graph rules"]
```

Each function becomes a node with its direct effects and its calls. Effects are known
effectful calls (`print`, `open`, `datetime.now`), `global`, `await`, changing a parameter,
and changing something that outlives the call. Each call records whose object it runs on:
the function's own, a parameter, or shared state. Building a value is not a call.

Whose object a change affects comes from an ownership model. Every value has an owner
(`self`, a parameter, shared state, or the function itself) and a count of how many outer
layers the function built new:

```text
self.head                    self's, 0 new layers  → node.value = 1 changes self
nodes = [self.head]          self's, 1 new layer   → nodes.append(x) changes only nodes
nodes[0]                     self's, 0 new layers  → nodes[0].value = 1 changes self
c = copy.copy(self.x)        self's, 1 new layer   → c.y.z = 1 changes self
```

A name's owner combines all the places it is bound. If they disagree, the name counts as
the function's own. Each function also gets a summary of what it returns relative to its
parameters (`find` returns part of `self`). A change to what a project call returned is
judged once those summaries are known for the whole project. Library functions get the
same summary from their type signatures.

A nested function counts as part of the function that defines it, unless it is only
defined and returned (a factory or a decorator's wrapper), because then it doesn't run
when the outer function does. Calls to parameters and other callables passed in are not
followed: the caller decides what runs.

A decorator changes what a call runs, so calling a decorated function also calls the
decorator's wrapper:

- A project decorator's wrapper is what it defines and returns (two levels down for a
  decorator factory, `@retry(times=3)`). It gets a node of its own in the graph.
- A project decorator that returns the function as it is (it registers it, or does
  nothing) adds nothing.
- A library decorator is judged like any library call. `functools.cache`, `property`,
  `staticmethod`, `overload` and the like leave the call as it is.

The decorator expressions themselves run where the function is defined, not when it is
called.

Every function then gets a verdict. A direct effect, or a call to a library function that
is not on the list, makes it **impure**. A call purist can't follow, because it has no
type or goes to project code outside the files being checked, makes it **unknown**. Then
verdicts spread from each function to its callers, one call level at a time, so each
reason chain is as short as it can be. Impure beats unknown, and unknown beats pure.
Unknown is never reported. Other properties spread the same way: doing I/O, blocking,
raising, and changing `self`.

Which library modules do I/O comes from a built-in list, the `io_modules` setting, and the
libraries themselves: purist reads, without importing, the installed source of each
library the project imports, and a module that imports `socket`, `subprocess` or a similar
module counts as doing I/O. What it reads is cached per library until the library's files
change. `pathlib` is not on the list, because paths are values: building and joining them
is pure. Its methods that touch the file system (`read_text`, `exists`, `glob`, `mkdir`,
...) are I/O one by one.

### Limits

- On lines with non-ASCII characters, mypy's column numbers are neither bytes nor
  characters. purist pairs mypy's expressions with `ast`'s by where they start, their
  kind and their nesting, and drops the types of any that don't line up.
- The ownership model loses track of a value made of parts with different owners
  (`[self.a, param.b]`), of objects passed through library code without annotations, and
  of the order of bindings. In each case the value counts as the function's own.
- Compiled libraries have no source to read, so their I/O is known only from the built-in
  list and `io_modules`.

---

## 5. Adopting purist

With no config, every module is shell and only the shell rules run. A zone states what a
module is meant to be, so the team chooses which modules are core; purist doesn't infer
it from which modules happen to be pure today. Naming a package as core shows what the
core rules ask of it, and a baseline holds those findings while the team works through
them.

The first run says what it couldn't check (the share of calls without types, and the
packages mypy can't find), and ends with a summary by rule that points out where a rule's
findings cluster in one folder.

A suppression allows one rule on one line, and must give a reason. There are no
file-wide suppressions: to relax a whole area, put it in a different zone.

```python
total = vendor.apply(rates)  # purist: allow[EFF002] reason="vendored, pure, not annotated"
```

A baseline records the problems a project has today, so only new ones fail. Each entry is a
fingerprint of the rule, the file and the line's text (ignoring spacing), not the line
number, so entries survive edits elsewhere in the file. Each entry also records the rule,
the file and the message, so a change to the baseline can be reviewed; matching uses only
the fingerprint. Updating a baseline removes fixed problems, and adds new ones only with
`--add`: without it, they are listed and the command fails, as `check` would. The
fingerprint format is fixed by a test, because changing it would break every user's
baseline.

Diff mode (`--diff origin/main`) reports only problems on changed lines, and reports every
new suppression beyond `suppression_budget`.

---

## 6. Running purist

Output comes as text, JSON, SARIF (for code scanning) or the `hook` format for agent
hooks, which writes to stderr. The exit status is 0 when clean, 1 for problems and 2 for
errors.

`--fix` makes only edits that can't change behavior or break type checking. For
example, it adds `Final` to constants, but not where the name may be a type alias.

| Where | How |
|---|---|
| Agent hook after each edit | `purist check --format=hook <file>` |
| pre-commit | a local hook that runs purist in the project's environment |
| Before merging | `purist check --diff=origin/main` |

- The check runs mypy, and uses its cache.
- purist's own work grows linearly with the project: each function is analyzed once, and
  the call graph is walked once per property.
- `purist server`, the language server, runs every rule when it starts and on each save, and
  only the syntax rules as you type.

---

## 7. Other tools

purist doesn't rebuild what other tools do well. Where ruff or mypy reports a problem,
purist leaves it to them, and a rule that only repeated one of their checks is removed
([RULES.md](RULES.md#left-to-ruff-and-mypy) lists them). purist keeps to what they can't
see: who owns a value and who may change it, which code does I/O, how modules depend on
each other, and which cases a decision leaves out.

After a run, purist says when the project's ruff or mypy configuration leaves off a check
it hands to them. We recommend these settings; purist doesn't apply them for you.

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

[tool.ruff.lint]
extend-select = [
    "B",                                # likely bugs: mutable defaults, loop variables, ...
    "DTZ",                              # datetimes without a time zone
    "ASYNC",                            # blocking calls in async functions
    "E722", "BLE001", "S110", "S112",   # bare, blind and silent except
    "FBT",                              # boolean positional arguments
    "RUF006",                           # asyncio tasks that may be garbage-collected
    "RUF009", "RUF012",                 # call defaults in dataclasses, mutable class attributes
    "PLW0602", "PLW0603", "PLW2901",    # global statements, loop variable overwritten
    "PGH003",                           # blanket type: ignore
    "T201", "T203",                     # print and pprint
    "ANN",                              # annotations
]
```

purist recommends mypy rather than another type checker because it already runs mypy.

---

## 8. Testing purist

The tests require full line and branch coverage, including the command line run as a
separate process. They come in layers:

| Layer | What it catches |
|---|---|
| Rule tests | Each rule on small sources marked with the expected reports, with real mypy types. |
| Shell paths | Every error path: bad config, unreadable files, broken baselines, no git, no mypy. |
| Property tests | Laws that hold for any input, such as purity inference agreeing with a simple reachability check on random call graphs. |
| Fuzzing | Random programs through every rule in every zone. |
| Crash corpus | Files that use as many language features as possible, and the whole standard library. Every crash found becomes a corpus file. |
| Docs | Every rule is in RULES.md with its level, and every setting is in the README. |

purist checks its own code and tests with all its rules.

A rule change is judged on real open-source projects: every report that disappears should
have been wrong, and every new one should be right.

