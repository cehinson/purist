# strictpy — Rule Reference

Each rule has its zones, its analysis level, why it exists, and a bad/good example.
The design behind the rules is in [DESIGN.md](DESIGN.md).

**Levels:** **S** = syntax only · **T** = needs types · **G** = needs the call graph

**Opt-in:** rules marked **off by default** run only when listed in `enable = ["ERR005", "EFF009"]`. They are right, but report more than most projects will act on.

**Tests:** files under the `tests` setting (default `["tests"]`) are checked too. Rules marked **not in tests** are about object design that test code breaks for good reasons: fakes keep state, test doubles subclass real classes, tests wire concrete objects and read their own settings, and concurrency tests run effects on threads on purpose. A test suite's `conftest.py` is its composition root.

**Findings must be provable.** `Any`, and types strictpy can't read, never count as mutable. When a type is mutable because of something inside it, the message names that part: `` `Interval.credits` has type `Mapping[Flow, int]`, which is read-only, but not immutable ``. Types are shown the way you wrote them: `dict[str, JsonValue]`, not the alias's expansion. A `TypedDict` keeps its name and counts as a mutable `dict`.

## Contents

- [LAY — Layering](#lay--layering)
- [EFF — Effects](#eff--effects)
- [IMM — Immutability](#imm--immutability)
- [MOD — Module level](#mod--module-level)
- [DI — Dependency injection](#di--dependency-injection)
- [SUM — Sum types and matching](#sum--sum-types-and-matching)
- [ERR — Errors](#err--errors)
- [PAR — Parallelism](#par--parallelism)
- [RES — Resources](#res--resources)
- [USE — Results are used](#use--results-are-used)
- [AIO — Async](#aio--async)
- [MYPY — Type errors](#mypy--type-errors)
- [TST — Tests](#tst--tests)
- [SUP — Suppressions](#sup--suppressions)

---

## LAY — Layering

### LAY001 — Core and kernel do not import the shell
**Zones:** core, kernel · **Level:** S
**Why:** If core depends on I/O code, core is no longer pure.
**Zones are often the fix:** a pure module left out of `core` (a package of interfaces, a types module) is shell by default. The fix text names the imported module, so adding it to `core` is one line.

```python
# myapp/domain/pricing.py (core)
from myapp.adapters.db import PriceRepo   # ❌
from myapp.domain.money import Money       # ✅
```

### LAY002 — Nothing imports the composition root
**Zones:** all but root, not in tests · **Level:** S
**Why:** Importing the root turns it into a service locator and hides dependencies.

```python
from myapp.main import container   # ❌ anywhere
```

### LAY003 — No effect-only modules in core and kernel
**Zones:** core, kernel · **Level:** S
**Why:** These modules exist to do I/O, read the system, or coordinate threads.
**Denylist:** `os`, `sys`, `subprocess`, `socket`, `io`, `shutil`, `logging`, `random`, `time`, `threading`, `multiprocessing`, `asyncio`, `sqlite3`, `requests`, `httpx`, `urllib.request`, database and queue clients (`asyncpg`, `psycopg`, `pymongo`, `redis`, `kafka`, `pika`, ...), and similar packages. `sys` is allowed when it is only used for what is fixed while the interpreter runs: `sys.version_info`, `hexversion`, `implementation`, `platform`, `byteorder`, `maxsize`, `float_info`, `int_info` and `intern`; `sys.argv`, `sys.path` or the streams make it an effect module again. Add your own with `io_modules = ["vendorbus"]`; the same list decides which calls make a class a service (DI001). The project's own modules never count, even if the project is one of these (httpx's own core); LAY001 handles first-party layering.

```python
import logging            # ❌
from datetime import datetime   # ✅ datetime values are fine; datetime.now() is caught by EFF001
```

### LAY004 — No async in core and kernel
**Zones:** core, kernel · **Level:** S
**Why:** `async` exists to wait on effects. Concurrency belongs in the shell.

```python
async def score(order: Order) -> Score: ...   # ❌
def score(order: Order) -> Score: ...         # ✅ the shell awaits I/O, then calls this
```

If logic needs data partway through, return a "need X" variant and let the shell fetch it:

```python
type Step = Done | NeedUser

def next_step(state: State) -> Step: ...   # the shell fetches the user and calls again
```

---

## EFF — Effects

### EFF001 — No known effectful calls
**Zones:** core, kernel · **Level:** S (names) / T (methods)
**Why:** Time, randomness, and I/O make results unrepeatable and untestable.
**Includes:** `print`, `input`, `open`, `exec`, `eval`, `datetime.now/today/utcnow`, `date.today`, `uuid.uuid1/uuid4`, `Path.read_*/write_*/open/exists/mkdir/unlink/iterdir`, and similar.

```python
# ❌
def stamp(order: Order) -> Stamped:
    return Stamped(order, datetime.now())

# ✅ the shell reads its Clock service and passes the value
def stamp(order: Order, now: datetime) -> Stamped:
    return Stamped(order, now)
```

### EFF002 — Call only pure functions
**Zones:** core, kernel · **Level:** G
**Why:** A function that calls an impure function is impure.
**Rule:** Every callee must be inferred pure (project code) or allowlisted (libraries). Library calls that are not on the allowlist are impure.
**Reported at:** calls that *leave* core and kernel (library calls, shell functions). A core or kernel callee's own effects are already reported inside it (EFF001, EFF003, EFF004, or EFF002 there), so one problem gives one report. Also at a call to a method that changes its own object (`self.name = ...`, `self.items.append(x)`, or such a method on `self`) when that object is a parameter or shared state: `tree.relabel()` changes the caller's tree. Changing `self` is no effect inside the method, so the call is where it shows.
**What counts as an effect:** besides I/O, `global` and mutating a parameter, changing an object that outlives the call: a module-level value, a class attribute, an imported module's state (`REGISTRY[k] = v`, `cls.made = 1`, `os.environ[k] = v`), and calling a method that changes its object on a parameter or shared state. Changing a value the function made itself is not an effect, and neither is a constructor building its object. strictpy follows names, not aliases: `node = self.head; node.value = 1` changes `self` without being seen.
**Never reported:** calls strictpy can't judge: no type information, or a first-party function outside the files being checked. These are *Unknown*, and Unknown is never an error.
**Allowlist:** strictpy ships a list of pure stdlib names (`strictpy/data/pure_stdlib.toml`). Add your own with `pure_functions = ["vendor.money.*", "lib.parse"]`. A listed class also covers its constructor.

```text
src/app/domain/pricing.py:14:12  EFF002  `shelve.open(...)` is impure: calls `shelve.open`, which is not known to be pure
```

**Not checked:** functions passed in as parameters or `Callable` values. Calling them is treated as pure; the caller decides what runs.

### EFF003 — No `global` or `nonlocal`
**Zones:** core, kernel · **Level:** S
**Why:** Hidden shared state makes results depend on call order.

```python
# ❌
def bump() -> int:
    global counter
    counter += 1
    return counter

# ✅
def bump(counter: int) -> int:
    return counter + 1
```

### EFF004 — Do not mutate parameters
**Zones:** core, kernel · **Level:** T
**Why:** Callers don't expect their data to change.
**Includes:** attribute and item assignment or deletion, augmented assignment, and mutating methods (`append`, `extend`, `insert`, `pop`, `remove`, `clear`, `update`, `add`, `discard`, `setdefault`, `sort`, `reverse`, numpy in-place operations).
**Notes:** A method call counts only when the receiver's checked type is a mutable container. A parameter that the function rebinds (`xs = list(xs)`) is treated as a local copy. The receiver (`self`) is not a parameter here, and neither is `**kwargs`, which is a new dict on every call.

```python
# ❌
def normalize(xs: list[float]) -> None:
    xs.sort()

# ✅
def normalize(xs: Sequence[float]) -> tuple[float, ...]:
    return tuple(sorted(xs))
```

### EFF005 — Local mutable values must not escape
**Zones:** core · **Level:** S
**Why:** Building a list locally is fine. Leaking it lets callers share mutable state.
**Rule:** A local `list`/`dict`/`set`/`bytearray` must not be returned, yielded, stored in an attribute or container, or captured by a closure.

```python
# ❌
def evens(xs: Sequence[int]) -> list[int]:
    out = []
    for x in xs:
        if x % 2 == 0:
            out.append(x)
    return out

# ✅
def evens(xs: Sequence[int]) -> tuple[int, ...]:
    out: list[int] = []
    for x in xs:
        if x % 2 == 0:
            out.append(x)
    return tuple(out)
```

### EFF006 — Kernel returns only fresh values
**Zones:** kernel · **Level:** S
**Why:** The kernel may return mutable objects, but only new ones. Returning a parameter, or part of one, aliases the caller's data.

```python
# ❌
def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    return a

# ✅
def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    out = np.empty_like(a)
    np.multiply(a, k, out=out)
    return out
```

### EFF007 — Cached functions don't do I/O
**Zones:** all, not in tests · **Level:** G
**Why:** `@cache` and `@lru_cache` keep the first answer for each argument forever. A cached database or clock read serves stale data, and the I/O silently stops happening.
**Not reported:** a cached function without arguments (`@cache def settings()`): that is a lazily built singleton, which DI and MOD rules judge. Logging doesn't count as I/O.

```python
@lru_cache                          # ❌ a user who changes their name keeps the old one
def load_user(user_id: int) -> User:
    return repo.fetch(user_id)

@cache                              # ✅ pure
def parse_rate(text: str) -> Rate: ...
```

### EFF008 — Core functions return a value
**Zones:** core, not in tests · **Level:** S
**Why:** A pure function's result is all it does, so a core function that returns `None` does nothing. Either it is dead code, or it has an effect strictpy didn't catch, which makes this rule a net for gaps in the others.
**Not reported:** functions that raise or assert (validators), generators, stubs (`...`, `pass`, a docstring), dunder methods, decorated functions, and functions that visibly change something (an attribute, an item, a container, `global`/`nonlocal`), which other rules already report.

```python
def recompute(order: Order) -> None:      # ❌ nothing comes out
    total(order.lines)

def recompute(order: Order) -> Order:     # ✅
    return replace(order, total=total(order.lines))
```

### EFF009 — Core output doesn't depend on set order (opt-in)
**Zones:** core, not in tests · **Level:** T · **Off by default:** `enable = ["EFF009"]`
**Why:** strings are hashed with a random seed per process, so a set of strings (or of objects, hashed by identity) iterates in a different order in every run. A tuple, list or text built from it changes from run to run: flaky tests and unstable output.
**Includes:** `tuple(s)`, `list(s)`, `", ".join(s)`, and list comprehensions over `s`, when `s` is a set of anything but `int`, `float` or `bool`. Order-free uses (`sorted`, `len`, `sum`, `frozenset`) are fine.

```python
names = ", ".join(tags)            # ❌ different order each run
names = ", ".join(sorted(tags))    # ✅
```

---

## IMM — Immutability

### IMM001 — Core classes are values
**Zones:** core · **Level:** S
**Why:** Core holds data and decisions, not stateful objects.
**Allowed:** frozen dataclasses, `NamedTuple`, `Enum`, frozen attrs or pydantic models, `Protocol`s, and exceptions.

```python
class Cart:                     # ❌ plain mutable class
    def __init__(self) -> None:
        self.items = []

@final
@dataclass(frozen=True, slots=True)
class Cart:                     # ✅
    items: tuple[Item, ...]
```

### IMM002 — Dataclasses and models are frozen
**Zones:** all, not in tests (fakes keep state) · **Level:** S

```python
@dataclass                       # ❌
@dataclass(frozen=True)          # ✅
class Config(BaseModel):         # ❌ pydantic without frozen
    model_config = ConfigDict(frozen=True)   # ✅
```

### IMM003 — Fields are deeply immutable
**Zones:** all · **Level:** T
**Why:** `frozen=True` is shallow. A frozen class holding a list is still mutable.
**Deeply immutable:** scalars (`int`, `str`, `datetime`, `Path`, `Decimal`, ...), `tuple`/`frozenset`/`MappingProxyType` of deeply immutable types, enums, exceptions, first-party Protocols, frozen records whose fields are deeply immutable, and anything in `immutable_types` (including subclasses). Unknown classes count as mutable, and the message says to list them in `immutable_types` if they aren't. `Any` is not reported.

```python
@dataclass(frozen=True)
class Report:
    rows: tuple[list[int], ...]       # ❌
    rows: tuple[tuple[int, ...], ...] # ✅
```

### IMM004 — Core returns deeply immutable values
**Zones:** core · **Level:** T
**Why:** Returned data gets shared. Shared data must not change.
**Lazy sequences:** a function may return an `Iterator`, `Generator`, `AsyncIterator` or `AsyncGenerator`: each call makes a fresh one that the caller owns, and generators are how pure code stays lazy. What it yields (and a generator's return value) must be immutable. Storing an iterator in a field (IMM003) or at module level (MOD001) is still reported, since that makes single-use state long-lived. Dunder methods (`__iter__`, ...) are exempt, since their return types are fixed by protocols.

```python
def tags(p: Post) -> list[str]: ...              # ❌
def tags(p: Post) -> tuple[str, ...]: ...        # ✅
def tags(p: Post) -> Iterator[str]: ...          # ✅ lazy, yields immutable values
def rows(p: Post) -> Iterator[list[str]]: ...    # ❌ yields mutable values
```

### IMM005 — Core parameters are immutable or read-only
**Zones:** core · **Level:** T
**Why:** Read-only types let core accept data from the shell without copying, and they promise it is not changed.
**Allowed:** deeply immutable types, or `Sequence`, `Mapping`, `AbstractSet`, `Iterable`, `Collection`.

```python
def total(items: list[Item]) -> Money: ...       # ❌
def total(items: Sequence[Item]) -> Money: ...   # ✅
```

### IMM006 — Class attributes are immutable and `Final`
**Zones:** all · **Level:** S (literals) and T (checked types; `Final` on plain classes)
**Why:** A mutable class attribute is shared state across all instances.
**Field declarations are not state:** these are skipped:
- descriptors (types with `__get__`/`__set__`, such as ORM columns);
- methods bound by assignment, whose type is a callable (`visit_Neg = _make_unop("-")`, `__radd__ = __add__`);
- calls to field factories (`dataclasses.field`, `attr.ib`, `attrs.field`, `pydantic.Field`, `sqlmodel.Field`, `sqlalchemy.Column`, `mapped_column`, `relationship`, …);
- ctypes `_fields_`/`_anonymous_` in a `ctypes.Structure` or `Union`.

In a class whose base couldn't be resolved, such as a form or model from a library that isn't installed, attributes are not asked to be `Final`.

```python
class Registry:
    handlers = {}                                          # ❌
    handlers: Final = MappingProxyType({...})              # ✅ Final in a class body implies ClassVar
```

### IMM007 — `object.__setattr__` only while constructing
**Zones:** all · **Level:** S
**Why:** It is the only way to set derived fields on a frozen class. After construction, it breaks immutability.
**Allowed in:** `__init__`, `__new__`, `__post_init__`, `__attrs_post_init__`, `__setstate__`. Also covers `super().__setattr__`.

```python
def __post_init__(self) -> None:
    object.__setattr__(self, "total", sum(self.items))   # ✅

def rename(self, name: str) -> None:
    object.__setattr__(self, "name", name)               # ❌ use dataclasses.replace
```

---

## MOD — Module level

### MOD001 — Module-level values are deeply immutable
**Zones:** all · **Level:** T (S for literals)
**Why:** A mutable module-level value is a global variable.
**Exempt:** imports, functions, classes, type aliases, `TypeVar`/`ParamSpec`/`NewType`, and `__all__`.
**Typed part:** uses the checked type of each assigned value, so values built by calls (`SETTINGS: Final = load()`) are caught too. A wider annotation doesn't count: `labels: str | Sequence[str] | None = None` holds `None`. A sentinel `MISSING = object()` is immutable: a bare `object` has no attributes to change.
**Tests:** only shared mutable containers (`CASES = [...]`, a dict from a helper) are reported, since tests that change them affect each other. Module-level tool objects such as `runner = CliRunner()` or a `pytest.mark.skipif(...)` marker are idiomatic there.
**Framework globals (shell and root only):** objects a framework expects at module level may be kept there: FastAPI/Starlette apps and routers, Flask apps and blueprints, Typer and Click commands, Celery apps, SQLAlchemy `MetaData` and tables, `logging.Logger`, `ContextVar`, and `argparse` parsers with their argument groups and sub-parsers. Declaring a parser does no I/O; `args = parser.parse_args()` at module level reads `sys.argv` and is still reported (MOD003). Add your own with `framework_globals = ["myframework.Registry"]` (subclasses are covered). Core and kernel get no exemption.

```python
RETRY_CODES = [500, 502, 503]                    # ❌
DEFAULT_HEADERS = {"Accept": "json"}             # ❌
RETRY_CODES: Final = frozenset({500, 502, 503})  # ✅
DEFAULT_HEADERS: Final = MappingProxyType({"Accept": "json"})  # ✅
```

### MOD002 — Module-level constants are `Final`
**Zones:** all · **Level:** S
**Why:** Without `Final`, a "constant" can be reassigned and becomes a global.

**Type aliases:** `Final` would stop a name being usable as a type, so an implicit alias gets its own message.
**Autofix:** `strictpy check --fix` adds `Final` and its import. It skips names bound more than once at module level or declared `global`, where `Final` would be a type error. Implicit type aliases are left to you: `type X = ...` can change runtime behavior (FastAPI and pydantic read `Annotated` metadata), and `X: TypeAlias` is flagged by ruff's UP040 on Python 3.12+. Run `ruff check --fix` and `ruff format` afterwards to sort the added imports and wrap long lines.

```python
MAX_RETRIES = 3          # ❌
MAX_RETRIES: Final = 3   # ✅

CurrentUser = Annotated[User, Depends(current_user)]             # ❌ implicit alias
CurrentUser: TypeAlias = Annotated[User, Depends(current_user)]  # ✅ (or `type CurrentUser = ...`
                                                                 #    where libraries accept it)
```

### MOD003 — No side effects at import time
**Zones:** all but root · **Level:** S (denylist) / T (configuring objects) / G (purity of initializers)
**Why:** Import-time effects run in tests, tools, and every importer. They also hide dependencies.
**Rule:** Module-level expressions may only be literals, value-class constructors, and pure function calls.
**Shell exception:** building and configuring a framework global (see MOD001), e.g. `router = APIRouter(...)` followed by `router.include_router(...)`, `users = Table(...)`, `logger = logging.getLogger(__name__)`. A method call on an object the module built is judged by its type: allowed on a framework global, reported on anything else, and not reported when the type is unknown. In tests, `pytest.importorskip(...)` at module level is allowed: it is pytest's way to skip a module whose dependency is missing. In the shell, the fix names the `framework_globals` entry that would allow it, for a project's own declaration objects such as a CLI spec (`framework_globals = ["httpie.cli.options.ParserSpec"]`).
**Graph part:** a module-level initializer that calls an impure function is reported with the reason chain, e.g. `` `load(...)` runs at import time and is impure: load: calls `open()` ``.

```python
client = httpx.Client()     # ❌ build in the composition root and inject
load_dotenv()               # ❌
logging.basicConfig()       # ❌
router = APIRouter()        # ✅ in the shell: a declaration FastAPI expects
```

### MOD004 — Environment and argv only in the root
**Zones:** all but root, not in tests · **Level:** S
**Why:** Config scattered as `os.getenv` calls with silent defaults is hidden input.
**Includes:** `os.environ`, `os.getenv`, `os.putenv`, `sys.argv`, and config-file loaders.

```python
API_URL = os.getenv("API_URL", "http://localhost")   # ❌

# ✅ myapp/main.py (root)
settings = Settings(api_url=ApiUrl(os.environ["API_URL"]))
app = build_app(settings)
```

---

## DI — Dependency injection

### DI001 — Services are built only in the composition root
**Zones:** all but root, not in tests · **Level:** T
**Why:** A class that builds its own dependencies cannot be configured or tested without patching.
**Service:** a first-party plain class (not a value, record, model, Protocol, NewType, or TypedDict) with evidence that it has collaborators. That means one of these:
- it holds, in an attribute that is never `None`, a resource (a connection, a client, a file), a first-party Protocol (how injected dependencies are typed), another service, a third-party object (a database engine, a session factory, an SDK client), or a stdlib object from an effect module (`asyncio.Event`, `random.Random`, `threading.Lock`). An `X | None` attribute is an optional or back-reference (a syntax tree node's `environment`), not evidence; a real optional dependency shows itself as I/O when used;
- it implements a *service interface*: an abstract class (or `NotImplementedError` interface) that some service implements. `Clock` is one because `SystemClock.now()` reads the clock, so a `FrozenClock(at)` used in its place is a service too. A value hierarchy's abstract base (`BaseSpecifier`, a Specification) is not one, so its implementations stay values;
- a public method, `__init__` or `__call__` does I/O, directly or through the functions it calls, even though the class holds only plain values. `PostgresListener(url)` is a service because `run()` connects to the database. I/O means reading or writing files (`open`, `json.load`), the console's input, the clock, randomness, the process (`sys.exit`), and calls into a library module that exists for I/O (`os`, `socket`, `subprocess`, `httpx`, `sqlalchemy`, ...; logging is exempt; the LAY003 list plus your `io_modules`). `print()`, `setattr()`, `global`, and `async`/`await` on their own are not I/O. Neither are calls within the project being checked, so `httpx`'s own `URL` stays data when checking httpx. A mapped entity (an ORM model, whose attributes are descriptors such as `Mapped[int]`) stays data even if a method reads the clock. The message shows one call chain: `__init__`'s if it does I/O, otherwise the shortest, e.g. `it does I/O: PostgresListener.run: calls psycopg.AsyncConnection.connect`.

Plain classes that only hold data, such as a tree `Node`, a `Table` of rows or a mutable entity, are not services, so they can be built anywhere. Classes with a base that couldn't be resolved, for example from a library that isn't installed, are never services. A module's own private classes (`_Helper`) are implementation details and may be built inside that module.
**Libraries:** with `kind = "library"`, DI001 runs only in core and kernel. A library has no composition root: its users' code is the root, and building its own objects for them (`click`'s `Context`, `rich`'s `Console`) is the library's job. In an application those classes are third-party, so building them is never a DI001, but a class of yours that holds one is a service. When the project has no `composition_root`, the DI001 fix suggests `kind = "library"`.
**Scoped services (unit of work):** a service built as a `with` item (`with Client(...) as client:`) is owned by that block and allowed. So is a service built from a resource the same function opens with `with`/`async with`. The resource (a transaction, a request) doesn't exist when the root runs, so the root can't build it.

```python
class OrderService:
    def __init__(self) -> None:
        self.repo = PostgresOrderRepo()     # ❌

class OrderService:
    def __init__(self, repo: OrderRepo) -> None:   # ✅ built and passed in by the root
        self.repo = repo

class UnitOfWork:
    def save(self, order: Order) -> None:
        with self._engine.begin() as connection:
            OrderRepo(connection).save(order)       # ✅ bound to this transaction
```

### DI002 — Dependencies are Protocols
**Zones:** all, not in tests · **Level:** T
**Why:** A concrete type couples the service to one implementation and blocks test fakes.
**Libraries:** with `kind = "library"`, only in core and kernel. A library's own classes working together (`Capture(console)`, a `Response` holding its `Request`) are its design; its users do the composing.

```python
def __init__(self, repo: PostgresOrderRepo) -> None: ...   # ❌
def __init__(self, repo: OrderRepo) -> None: ...           # ✅ OrderRepo is a Protocol
def __init__(self, uow: AbstractUnitOfWork) -> None: ...   # ✅ an abstract class works too
```

### DI003 — Core and kernel take values, not services
**Zones:** core, kernel · **Level:** T
**Why:** A service inside core is an effect that has been passed in.
**Rule:** A parameter must not be typed as a service class, or as a `Protocol` defined outside core and kernel.

```python
def checkout(cart: Cart, clock: Clock) -> Decision: ...      # ❌
def checkout(cart: Cart, now: datetime) -> Decision: ...     # ✅
```

---

## SUM — Sum types and matching

### SUM001 — No wildcard on a closed subject
**Zones:** all · **Level:** T
**Why:** A wildcard silently absorbs new variants, which defeats exhaustiveness.
**Allowed:** `case _: assert_never(x)`.

```python
match status:
    case Status.ACTIVE: ...
    case _: ...                       # ❌

match status:
    case Status.ACTIVE: ...
    case Status.SUSPENDED: ...        # ✅ every variant listed
```

### SUM002 — Dispatch on a closed type uses `match`
**Zones:** all · **Level:** T
**Why:** `if/elif` chains are not checked for exhaustiveness.
**Rule:** Two or more branches that test the same closed-type variable (`isinstance`, `is`, `==`) must be a `match`. A comparison counts only against a variant: a literal, `None`, an enum member, or a `Literal`-typed name. `node == self.head` compares two objects and is not dispatch.

```python
if isinstance(shape, Circle): ...
elif isinstance(shape, Square): ...   # ❌

match shape:
    case Circle(r): ...
    case Square(s): ...               # ✅
```

### SUM003 — Class patterns need a closed subject
**Zones:** core · **Level:** T
**Why:** A match on an open type can never be exhaustive.
**Scope:** open *first-party* types: Protocols and ABCs the project defines. Concrete first-party classes are already closed by SUM004. Open third-party types (e.g. `ast.AST`) are outside the project's control and are not flagged.

```python
def area(shape: ShapeBase) -> float:   # ❌ ShapeBase is an open base class
    match shape:
        case Circle(r): ...

type Shape = Circle | Square           # ✅ closed union
def area(shape: Shape) -> float: ...
```

### SUM004 — No open class hierarchies
**Zones:** all, not in tests (test doubles) · **Level:** S
**Why:** Inheritance for reuse spreads behavior across files and makes types open. Use composition and unions.
**Rule:** Only `Protocol`, `Exception`, `Enum`, ABCs where every member is abstract, and classes whose public methods all just `raise NotImplementedError` (the interface Python wrote before `abc`) may be subclassed. Everything else is final.
**Libraries:** off with `kind = "library"`: users extend a library by subclassing its classes (`click.Command`, `rich`'s `ProgressColumn`). For the same reason, only `@final` classes, enums and literals count as closed there when SUM001/SUM002 judge exhaustiveness.

```python
class BaseHandler:            # ❌ concrete class used as a base
    def log(self) -> None: ...
class OrderHandler(BaseHandler): ...

class Handler(Protocol):      # ✅
    def handle(self, e: Event) -> Outcome: ...
```

### SUM005 — A match on a closed type handles every variant
**Zones:** all · **Level:** T
**Why:** SUM001 forbids the wildcard that would absorb a new variant; this makes sure each variant then has its case. A variant with no case falls through the `match` silently.
**How:** strictpy turns on mypy's `exhaustive-match` check and reports it for matches whose subject is closed. A match on an open type (`str`, an open class) is not reported. If the project enables `exhaustive-match` in its own mypy config, mypy's errors are also reported as `MYPY`, as before.

```python
match result:      # ❌ `Failed` has no case
    case Ok(value=v):
        return v

match result:      # ✅
    case Ok(value=v):
        return v
    case Failed(reason=r):
        return default(r)
```

---

## ERR — Errors

### ERR001 — No broad except in core and kernel
**Zones:** core, kernel · **Level:** S
**Why:** Catching everything hides bugs as wrong results.

```python
try:
    ...
except Exception:    # ❌
    ...
```

### ERR002 — Raise only programmer errors in core and kernel
**Zones:** core, kernel · **Level:** S
**Why:** Domain failures are part of a function's result and belong in its type.
**Allowed:** `assert`, `AssertionError`, `assert_never`, and `ValueError` inside `__post_init__` or a pydantic validator (`field_validator`, `model_validator`, ...). Those reject a value that breaks an invariant, which is a programmer error.
**Settings:** a `raise` means one of three things. A domain failure (`InsufficientFunds`) is something the caller should handle, so it belongs in the return type. A precondition violation (`factorial(-1)`) is a bug in the caller. An impossible state is `assert`. With `raise_policy = "values"`, the default, a precondition is a validated type, for example a `NonNegative` whose `__post_init__` raises. With `raise_policy = "preconditions"`, the default for `kind = "library"`, built-in `ValueError` and `TypeError` are allowed anywhere, which is Python's convention for rejecting an argument. Custom exception classes are still reported under both policies, even ones that subclass `ValueError`: defining your own exception means you expect callers to catch it. `allowed_raises = ["LookupError", "mylib.errors.InvalidArgument"]` allows more exceptions under either policy. A bare name means a builtin.

```python
# ❌
def withdraw(acct: Account, amt: Money) -> Account:
    if amt > acct.balance:
        raise InsufficientFunds()
    ...

# ✅
def withdraw(acct: Account, amt: Money) -> Withdrawn | Insufficient:
    ...
```

### ERR003 — No import fallbacks
**Zones:** all but root · **Level:** S
**Why:** A silent fallback means the program behaves differently depending on what is installed.
**Not reported:** a handler that ends by raising, such as `raise ImportError("install the yaml extra") from e`. It only improves the error message.
**Libraries:** with `kind = "library"`, an optional extra may be marked missing: a handler that only assigns `None` or `False` or passes (`except ImportError: brotli = None`). The library checks for it where it is used. Swapping in another implementation (`except ImportError: import json`) is still reported.

```python
try:
    import orjson as json      # ❌
except ImportError:
    import json
```

### ERR004 — No catch-alls in the shell
**Zones:** shell · **Level:** S
**Why:** Catch exactly what you can handle. The one catch-all for crash reporting belongs at the entry point.
**Allowed:** a catch-all that keeps the failure visible: it re-raises (`raise`, `raise ... from error`) or logs the traceback (`logger.exception(...)`, `exc_info=`). That is how cleanup code and per-item loops isolate failures.

```python
except Exception:             # ❌ in shell
    logger.error("failed")
except httpx.TimeoutException:  # ✅
except Exception:             # ✅ the traceback is logged; the next item still runs
    logger.exception("could not apply %s", item)
```

### ERR005 — No hidden raises in core (opt-in)
**Zones:** core, not in tests · **Level:** T · **Off by default:** `enable = ["ERR005"]`
**Why:** ERR002 wants failures in the return type, but some expressions raise without a `raise`: they are partial functions.
**Includes:** `table[key]` on a `dict` or `Mapping` (not `defaultdict` or `Counter`, and not inside `if key in table`), `next(items)` without a default, `int(text)` and `float(text)` of a string, and `.index()` on a `str`, `bytes`, `list` or tuple. Indexing a sequence (`xs[0]`) is not included: it is too common to be useful.

```python
port = settings["port"]              # ❌ KeyError
port = settings.get("port", 8080)    # ✅
first = next(rows)                   # ❌ StopIteration
first = next(rows, None)             # ✅ and handle None
```

---

## PAR — Parallelism

### PAR001 — Work sent to threads and processes is pure
**Zones:** shell, root, not in tests (concurrency tests race on purpose) · **Level:** G
**Why:** Pure work can't race on shared state.
**Applies to:** `Thread(target=)`, `Process(target=)`, `submit`/`map`-style methods on executors and pools (including `InterpreterPoolExecutor`), `asyncio.to_thread`, `loop.run_in_executor`. The message shows the reason chain. Lambdas and functions strictpy can't resolve are not reported. Logging doesn't make work impure here: it is thread-safe and ambient (it is still an effect in core, EFF002).

```python
pool.submit(sync_inventory, db)      # ❌ impure
pool.map(score_order, orders)        # ✅ score_order is a core function
```

### PAR002 — Arguments to that work are deeply immutable
**Zones:** shell, root, not in tests · **Level:** T
**Why:** Mutable arguments are shared state across workers.
**Applies to:** `submit`/`apply`/`apply_async` and `map`-style methods on executors and pools (each item is checked for `map`), `loop.run_in_executor`, `asyncio.to_thread`, and `Thread`/`Process` `args=`/`kwargs=`.
**Made to be shared:** locks, events, semaphores, conditions, barriers and queues (`threading`, `queue`, `multiprocessing`, `asyncio`, and their subclasses), also as `X | None`.

```python
pool.submit(score_all, orders_list)           # ❌ list
pool.submit(score_all, tuple(orders_list))    # ✅
```

---

## RES — Resources

Anything with a lifetime is managed by a context manager. A **resource** is a context manager that also has `close()`, `aclose()`, `shutdown()`, `cleanup()`, or `terminate()`: files, sockets, HTTP clients, database connections and sessions, executors, temporary directories, subprocesses. Locks, `mock.patch`, and `decimal` contexts are not: creating one starts no lifetime.

Objects that have `close()` but release themselves are not resources either: HTTP responses (`requests`, `httpx`), SQLAlchemy results and transactions, psycopg client-side cursors, Starlette's `TestClient`, and in-memory buffers (`StringIO`, `BytesIO`). Add your own with `not_resources = [...]`. A subclass that does hold something open can be listed in `resources = [...]`; the nearest listed class in the MRO decides (psycopg's server-side cursors are shipped this way).

### RES001 — Resources are closed by `with`
**Zones:** all · **Level:** T
**Why:** A resource closed by hand, or by the garbage collector, leaks when an exception skips the close.
**Rule:** A resource a function creates must be entered (`with`, `async with`, `ExitStack.enter_context`, `contextlib.closing`) or handed off: returned, yielded, stored, or passed to another call. Temporaries are reported: `open(p).read()`, `for line in open(p)`, a dropped `open(p)`. In the composition root, passing a resource to a service doesn't count as handing it off: services borrow what the root owns.
**Creating vs. looking up:** only calls that open a resource count. These return one that someone else owns:
- lookups named `get…`, `current…`, `find…` or `lookup…` (leading underscores ignored), such as `click.get_current_context()`;
- a method's calls on its own receiver (`self._transport_for(url)`), since an object's helpers hand out what the object owns;
- `inner.__enter__()`, which delegates to a wrapped context manager.

**Not reported:**
- `make().close()`;
- a fluent call that returns the same resource into a `with` (`with engine.connect().execution_options(...) as c:`);
- calls and assignments inside `pytest.raises` or `assertRaises`;
- module-level resources.
**Also:** `with sqlite3.connect(...)` commits but does not close. Use `with contextlib.closing(sqlite3.connect(...)) as db:`.

```python
text = open(path).read()            # ❌ use Path(path).read_text()
pool = ThreadPoolExecutor()         # ❌ never shut down
pool.submit(job)

with ThreadPoolExecutor() as pool:  # ✅
    pool.submit(job)

def connect(url: str) -> Connection:
    conn = Connection(url)          # ✅ handed to the caller, who enters it
    return conn
```

### RES002 — No manual close or release
**Zones:** all · **Level:** S
**Why:** `with` closes on every path, including exceptions, in one line.
**Rule:** Reports `name.close()` (or `aclose`, `release`, `shutdown`, `cleanup`, `terminate`, `unlock`) in a `finally`, and a bare `lock.acquire()` statement. Calls with positional arguments, like `os.close(fd)`, are module functions and are not reported.

```python
lock.acquire()                      # ❌
try:
    ...
finally:
    lock.release()                  # ❌

with lock:                          # ✅
    ...
```

### RES003 — Classes that close are context managers
**Zones:** all · **Level:** T
**Why:** If a class has a lifetime, callers should be able to manage it with `with`.
**Rule:** A class that defines `close()`, `aclose()`, or `shutdown()` has `__enter__` or `__aenter__`, its own or inherited. Protocols are exempt.

```python
class Client:                       # ❌ has close(), but no __enter__
    def close(self) -> None: ...

class Client:                       # ✅
    def close(self) -> None: ...
    def __enter__(self) -> Self:
        return self
    def __exit__(self, *exc: object) -> None:
        self.close()
```

---

## USE — Results are used

### USE001 — The result of a pure call is used
**Zones:** all, not in tests · **Level:** G
**Why:** A pure call does nothing but return its result, so a pure call on a line of its own is a mistake: `name.strip()` leaves `name` as it was.
**Not reported:** calls that return `None` (they are run for a check that may raise), calls inside a `try` body (run to see whether they raise: `int(text)`), methods on mutable objects (they may change the object), `next()`/`iter()`, and calls whose arguments contain calls (`list(map(save, rows))` is run for `save`).

```python
name.strip()                          # ❌
replace(order, paid=True)             # ❌ frozen: this builds a new order and drops it
name = name.strip()                   # ✅
```

### USE002 — Returned outcomes are handled
**Zones:** all, not in tests · **Level:** T
**Why:** ERR002 puts failures in the return type (`Withdrawn | Insufficient`). That only helps if the caller looks: a dropped outcome is a swallowed exception.
**Rule:** a call to one of the project's functions whose result is a union of two or more of the project's classes (besides `None`) may not be dropped. `_ = withdraw(...)` says the drop is intended.

```python
withdraw(account, amount)             # ❌ Insufficient is ignored
match withdraw(account, amount):      # ✅
    case Withdrawn(balance=b): ...
    case Insufficient(short=s): ...
```

---

## AIO — Async

### AIO001 — Async functions don't wait on blocking I/O
**Zones:** shell, root, not in tests · **Level:** G
**Why:** A blocking call inside `async def` stops the whole event loop until it returns, so every other request waits.
**Rule:** inside an `async def`, no call that waits on files, the network, a database or a process: directly (`open()`, `time.sleep`, `requests.get`, `subprocess.run`, `sqlite3`, `Path.read_text`, ...) or through any number of the project's plain functions. The message shows the chain. Calling an `async def` only makes a coroutine, and work handed to `asyncio.to_thread` or `run_in_executor` runs elsewhere, so neither is reported.

```python
async def handler(request: Request) -> Response:
    config = load_config()                          # ❌ load_config → open()
    config = await asyncio.to_thread(load_config)   # ✅
```

---

## MYPY — Type errors

When the type tier runs, mypy's own errors (with the project's mypy configuration) are reported as `MYPY` diagnostics, so one command covers types and design. Silence them with `# type: ignore[code]` as usual, or turn them off with `disable = ["MYPY"]`. `--fast` skips mypy entirely.

---

## TST — Tests

### TST001 — No mocks in core tests
**Zones:** files under `core_tests` · **Level:** S
**Why:** Pure code needs only values. A mock in a core test means the core has a hidden dependency.
**Banned:** `unittest.mock`, the `mocker` fixture (pytest-mock), and the `monkeypatch` fixture.

```python
def test_checkout(mocker): ...                    # ❌

def test_checkout() -> None:                      # ✅
    assert checkout(cart, prices, user, NOW) == Approved(expected)
```

---

## SUP — Suppressions

### SUP001 — Suppressions name one rule and give a reason
```python
x = vendor.f(y)  # strictpy: allow[EFF002] reason="vendored, pure, not annotated"   ✅
x = vendor.f(y)  # strictpy: allow                                                 ❌
```

### SUP002 — Unknown rule IDs are errors

### SUP003 — Unused suppressions are errors

### SUP004 — Diff mode does not allow new suppressions
With `--diff REF`, only problems on lines changed since `REF` (and in untracked files) are reported, and every suppression the change adds beyond `suppression_budget` (default 0) is reported as SUP004. Relaxing a rule is a human decision: change the zone, update `pure_functions`, or approve the baseline.

```sh
strictpy check --diff origin/main
```
