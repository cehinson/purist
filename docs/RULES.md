# purist rules

This page lists every rule. For each one it gives the zones it applies to, the level of
analysis it needs, why it exists, and an example. `purist explain RULE` prints the same
summary from the code. Why the rules exist as a whole is in [DESIGN.md](DESIGN.md).

Levels: **S** needs only the syntax tree. **T** needs types from mypy. **G** needs the call
graph of the whole project, which also comes from mypy.

Some rules are off by default. They are correct, but report more than most projects will
act on. Turn them on with `enable = ["ERR005"]`.

Test code is checked too, for what makes a test wrong or flaky: leaks, effects at import
time, races. Rules marked "not in tests" are about how production code should be designed,
which test code breaks on purpose: fakes keep state, test doubles subclass real classes,
tests wire concrete objects, keep data at module level, catch `Exception` to look at it,
and skip when an optional package is missing. A test suite's `conftest.py` counts as its
composition root.

A file is test code if it is:

- under a directory named `tests` or `test`, anywhere in the project;
- named `test_*.py`, `*_test.py`, `*_tests.py` or `conftest.py`;
- under one of the directories in the `tests` setting, for other layouts.

A type purist can't read, or `Any`, never counts as mutable or impure. When a type is
mutable because of something inside it, the message names that part.

## Contents

- [LAY: layering](#lay-layering)
- [API: module boundaries](#api-module-boundaries)
- [EFF: effects](#eff-effects)
- [IMM: immutability](#imm-immutability)
- [MOD: module level](#mod-module-level)
- [DI: dependency injection](#di-dependency-injection)
- [SUM: sum types and matching](#sum-sum-types-and-matching)
- [CAS: cases](#cas-cases)
- [INH: inheritance](#inh-inheritance)
- [ERR: errors](#err-errors)
- [PAR: parallelism](#par-parallelism)
- [RES: resources](#res-resources)
- [USE: results are used](#use-results-are-used)
- [AIO: async](#aio-async)
- [TST: tests](#tst-tests)
- [SUP: suppressions](#sup-suppressions)

---

## LAY: layering

Imports go one way. Core never depends on the shell or on modules that exist for I/O.

### LAY001 — Core and kernel do not import the shell
**Zones:** core, kernel · **Level:** S

If core imports I/O code, core is no longer pure. Often the fix is the config: a pure
module left out of `core` (a module of types, or of interfaces) is shell by default, and
the message names it so you can add it.

```python
# myapp/domain/pricing.py (core)
from myapp.adapters.db import PriceRepo   # ❌
from myapp.domain.money import Money       # ✅
```

### LAY002 — Nothing imports the composition root
**Zones:** all but root, not in tests · **Level:** S

Importing the root turns it into a service locator and hides dependencies.

```python
from myapp.main import container   # ❌ anywhere
```

### LAY003 — No I/O modules in core and kernel
**Zones:** core, kernel · **Level:** S

Some modules exist to do I/O, read the system or run threads: `os`, `sys`, `subprocess`,
`socket`, `io`, `shutil`, `logging`, `random`, `time`, `threading`, `multiprocessing`,
`asyncio`, `sqlite3`, HTTP clients, and database and queue clients. Core may not import
them. Add more with `io_modules`. `sys` is allowed when only its fixed facts are used
(`sys.version_info`, `sys.platform`, `sys.maxsize`, ...). The project's own modules never
count, even if the project is one of these libraries.

```python
import logging                    # ❌
from datetime import datetime     # ✅ datetime values are fine; datetime.now() is EFF001
```

### LAY004 — No async in core and kernel
**Zones:** core, kernel · **Level:** S

`async` exists to wait on effects, so concurrency belongs in the shell. If logic needs more
data partway through, return a "need X" case and let the shell fetch it.

```python
async def score(order: Order) -> Score: ...   # ❌
def score(order: Order) -> Score: ...         # ✅ the shell awaits I/O, then calls this

type Step = Done | NeedUser
def next_step(state: State) -> Step: ...      # ✅ the shell fetches the user and calls again
```

---

## API: module boundaries

A package's `__init__` says what it offers. Code outside the package goes through it, code
inside does not, and no module reaches for another's private names.

### API001 — Outside a package, import from the package
**Zones:** all · **Level:** S

A package that lists a name in `__all__` offers it from the package, so it can move the
name between its modules without breaking the code that uses it. Only names the package
lists count: a package without `__all__`, or a name it leaves out, is not reported.
Tests are outside, like any other user. `--fix` rewrites the import when the package
offers every name in it.

```python
# myapp/scan.py; myapp/extract/__init__.py lists AlembicReader in __all__
from myapp.extract.alembic import AlembicReader   # ❌
from myapp.extract import AlembicReader           # ✅
```

### API002 — Inside a package, import siblings by module
**Zones:** all · **Level:** S

Importing from your own package's `__init__` loads every module it imports, which may be
the one importing: an import cycle that breaks when the order changes. Any name the
`__init__` imports from one of its modules is reported, with or without `__all__`.
`--fix` imports each name from its module.

```python
# myapp/extract/django.py
from myapp.extract import apply_migration       # ❌ loads myapp.extract, which imports this module
from myapp.extract.sql import apply_migration   # ✅
```

### API003 — Don't import another module's private names
**Zones:** all · **Level:** S

A leading underscore means private: to its module for a name, to its package for a
module. This holds between a project's own modules too, siblings included, and in tests:
a helper worth testing on its own is worth making public. `_` alone, dunders, imports
under `if TYPE_CHECKING:` and other projects' modules are left alone.

```python
from myapp.money import _round          # ❌ private to myapp.money
from myapp.extract._impl import Reader   # ❌ outside myapp.extract
from myapp.money import round_cents      # ✅
```

### API004 — A name only its module uses is private
**Zones:** all, not in tests · **Level:** S · off by default

A public name is a promise to other modules. When none of them uses it, readers can't
tell what the module offers from what it works with, and changing it looks riskier than
it is. It checks functions, classes and type aliases; constants and other values are left
out. A use is an import of the name, an attribute read of the module, a string naming it
(`"myapp.views:index"`), or a test using it. It runs only when purist checks the whole
project. These are kept public:

- names a public name shows: a type in its signature, fields or bases, or a type alias's
  value, as a function's return type;
- names in the module's `__all__`, `main`, and functions or classes a decorator may
  register with a framework (`@app.get(...)`, `@pytest.fixture`);
- every name of a module that is star-imported or passed around as a value
  (`for command in (serve, worker): command.register(...)`).

It skips libraries (`kind = "library"`), whose users are outside the project, scripts
(`if __name__ == "__main__":`), and modules nothing imports, such as migrations, which a
framework loads by path. There is no `--fix`: code may reach a name through `getattr`.

```python
# myapp/money.py; other modules import Money and nothing else
class Money: ...
def round_cents(amount: int) -> int: ...    # ❌ only Money uses it
def _round_cents(amount: int) -> int: ...   # ✅
```

---

## EFF: effects

Core functions have no effects, either directly or through what they call.

### EFF001 — No known effectful calls
**Zones:** core, kernel · **Level:** S (by name), T (methods)

Time, randomness and I/O make results unrepeatable. This covers `print`, `input`, `open`,
`exec`, `eval`, `datetime.now`, `date.today`, `uuid4`, the I/O methods of `Path`, and
similar calls.

```python
def stamp(order: Order) -> Stamped:
    return Stamped(order, datetime.now())     # ❌

def stamp(order: Order, now: datetime) -> Stamped:
    return Stamped(order, now)                # ✅ the shell reads the clock
```

### EFF002 — Call only pure functions
**Zones:** core, kernel · **Level:** G

A function that calls an impure function is impure. purist works out which of the
project's functions are pure. Library functions are impure unless they are on its list of
pure functions, or in `pure_functions`.

An effect is I/O, `global`, changing a parameter, or changing something that outlives the
call: a module-level value, a class attribute, or an imported module's state. Calling a
method that changes its own object counts when that object is a parameter or shared
state: `tree.relabel()` changes the caller's tree.

purist follows an object through aliases, loops, shallow copies, containers and what
calls return (see EFF004), so `node = self.head; node.value = 1` makes the method one that
changes `self`.

To give one report per problem, EFF002 reports only calls that leave core and kernel. A
core function's own effects are reported inside it. Repeated calls to the same function
are reported once, at the first, with the lines of the others.

Calls purist can't judge (no types, or a project function outside the files being
checked) are never reported. Neither are calls to functions passed in as parameters.

A decorator's wrapper runs on every call, so an impure decorator on a core function is
reported at the decorator. Decorators that cache, make methods or properties, or only
inform the type checker (`functools.cache`, `property`, `overload`, ...) change nothing.

```text
src/app/domain/pricing.py:14:12  EFF002  `shelve.open(...)` is impure: calls `shelve.open`, which is not known to be pure
src/app/domain/pricing.py:20:1   EFF002  `@retry` is impure: calls `tenacity.retry`, which is not known to be pure
```

```python
from app.adapters.rates import current_rate   # shell: fetches the rate over HTTP

def price(order: Order) -> Decimal:
    return order.total * current_rate("EUR")  # ❌ impure: does I/O via httpx.get

def price(order: Order, rate: Decimal) -> Decimal:
    return order.total * rate                 # ✅ the shell fetches the rate
```

### EFF003 — No `global` or `nonlocal`
**Zones:** core, kernel · **Level:** S

Hidden shared state makes results depend on the order of calls.

```python
def bump() -> int:
    global counter        # ❌
    counter += 1
    return counter

def bump(counter: int) -> int:
    return counter + 1    # ✅
```

### EFF004 — Do not change parameters
**Zones:** core, kernel · **Level:** T

Callers don't expect the data they pass in to change. This covers assigning to an
attribute or item, deleting one, and calling a method like `append`, `pop`, `update` or
`sort` on a mutable container. `self` and `**kwargs` are not parameters here.

```python
def normalize(xs: list[float]) -> None:
    xs.sort()                                     # ❌

def normalize(xs: Sequence[float]) -> tuple[float, ...]:
    return tuple(sorted(xs))                      # ✅
```

The change doesn't have to go through the parameter's name. purist follows the object:

- aliases: `same = order; same.paid = True`;
- loops: `for line in order.lines: line.count = 0`, including `enumerate`, `zip` and
  `.items()`;
- shallow copies: `list(xs)`, `xs[:]`, `xs.copy()` and `copy.copy(x)` make a new outer
  object, but the objects inside are still the caller's. `copy.deepcopy` shares nothing;
- containers: `[order]` is a new list holding the caller's order;
- what calls return: `store.find(key).name = "x"` changes the caller's store when `find`
  returns part of it. For project functions purist reads their code; for library
  functions, their type signatures (`heapq.heappop`, `dict.get`, `next`, `min`).

```python
def mark_paid(orders: list[Order]) -> None:
    for order in orders:
        order.paid = True                         # ❌ the caller's orders

def own_copy(order: Order) -> Order:
    lines = list(order.lines)
    lines.append(Line("fee"))                     # ✅ a new list
    return dataclasses.replace(order, lines=tuple(lines))
```

When a name may hold objects from different owners (`x = a if flag else Item()`), or
purist can't tell where a value came from, the value counts as the function's own. That
can hide a change, never invent one. What is still not followed:

- one value holding parts from different owners, like `[self.a, param.b]`;
- library functions without type annotations, and objects passed through callbacks or
  registries inside libraries;
- order: a name's bindings are combined without regard to which comes first.

### EFF005 — Local mutable values don't escape
**Zones:** core · **Level:** S

Building a list inside a function is fine. Returning it, yielding it, storing it or
capturing it in a closure shares mutable state with the caller.

```python
def evens(xs: Sequence[int]) -> list[int]:
    out = [x for x in xs if x % 2 == 0]
    return out                                    # ❌

def evens(xs: Sequence[int]) -> tuple[int, ...]:
    return tuple(x for x in xs if x % 2 == 0)     # ✅
```

### EFF006 — Kernel returns only new values
**Zones:** kernel · **Level:** S

The kernel may return mutable objects, but only new ones. Returning a parameter, or part
of one, gives the caller back its own data.

```python
def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    return a                                      # ❌

def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    out = np.empty_like(a)
    np.multiply(a, k, out=out)
    return out                                    # ✅
```

### EFF007 — Cached functions don't do I/O
**Zones:** all, not in tests · **Level:** G · off by default

`@cache` and `@lru_cache` keep the first answer for each argument forever. A cached
database read serves stale data, and the I/O quietly stops happening. A cached function
with no arguments is a lazily built singleton and is not reported. Logging doesn't count.

```python
@lru_cache                          # ❌ a user who changes their name keeps the old one
def load_user(user_id: int) -> User:
    return repo.fetch(user_id)

@cache                              # ✅ pure
def parse_rate(text: str) -> Rate: ...
```

### EFF008 — Core functions return a value
**Zones:** core, not in tests · **Level:** G

A pure function's result is all it does, so a pure core function that returns `None` does
nothing. Either it is dead code, or it has an effect purist didn't catch. Functions that
raise or assert (checks), generators, stubs, dunder methods, decorated functions, and
functions that visibly change something are not reported.

```python
def recompute(order: Order) -> None:      # ❌ nothing comes out
    total(order.lines)

def recompute(order: Order) -> Order:     # ✅
    return replace(order, total=total(order.lines))
```

### EFF009 — Core output doesn't depend on set order
**Zones:** core, not in tests · **Level:** T · off by default

Strings are hashed with a new random seed in each process, so a set of strings iterates in
a different order on every run. A tuple, list or text built from it changes too. This
covers `tuple(s)`, `list(s)`, `", ".join(s)` and list comprehensions over a set of
anything but numbers. `sorted`, `len`, `sum` and `frozenset` don't depend on order.

```python
names = ", ".join(tags)            # ❌ a different order on each run
names = ", ".join(sorted(tags))    # ✅
```

### EFF010 — Properties and dunder methods don't wait on I/O
**Zones:** all, not in tests · **Level:** G

Reading an attribute, printing an object, or comparing two looks free. So properties and
the methods Python calls for you (`__repr__`, `__str__`, `__eq__`, `__hash__`,
`__bool__`, `__len__`, `__contains__`, ...) end up in loops, logs and `if` tests, and a
query hidden there runs once per item. This reports properties, their setters, and those
methods when they wait on files, the network, a database or a process, directly or
through what they call. Cheap reads, like the clock or an environment variable, are fine.

```python
@property
def owner(self) -> User:                        # ❌ a query for each order in a loop
    return self.session.get(User, self.owner_id)

def load_owner(self) -> User: ...               # ✅ the name says what it costs
```

### EFF011 — No resizing a collection while looping over it
**Zones:** all · **Level:** T

A list that loses or gains items before the current one skips or repeats items without
an error. A dict, set or deque raises `RuntimeError` on the next step. This reports
`remove`, `pop`, `insert`, `clear` and `del xs[i]` on the list being looped over, and any
change of size (`add`, `discard`, `update`, `pop`, ...) to the dict, set or deque,
including through `.items()`, `.keys()` and `.values()`. Appending to a list is fine: the
loop reaches the new items in turn, which is how a worklist runs. So are changing a value
in place, a loop over a copy, and a change followed by `break` or `return`.

```python
for user in users:
    if user.inactive:
        users.remove(user)                       # ❌ skips the next user
users = [u for u in users if not u.inactive]     # ✅
```

### EFF012 — Methods don't hand out private mutable state
**Zones:** all, not in tests · **Level:** T · off by default

A public method or property that returns `self._items` lets every caller change the
object's state, and the class can't keep its own rules. Return a copy or a read-only
view.

```python
def items(self) -> list[Item]:
    return self._items                           # ❌ callers can append to the cart
def items(self) -> tuple[Item, ...]:
    return tuple(self._items)                    # ✅
```

---

## IMM: immutability

Data can't change once it is built.

### IMM001 — Core classes are values
**Zones:** core · **Level:** S

Core holds data and decisions, not objects with changing state. Allowed: frozen
dataclasses, `NamedTuple`, `Enum`, frozen attrs or pydantic models, `Protocol`s, abstract
classes without state, and exceptions. A parameter typed as such an ABC counts as
immutable, as a `Protocol` does (IMM005): the classes implementing it are checked.

```python
class Cart:                     # ❌ a plain mutable class
    def __init__(self) -> None:
        self.items = []

@final
@dataclass(frozen=True, slots=True)
class Cart:                     # ✅
    items: tuple[Item, ...]
```

### IMM002 — Dataclasses and models are frozen
**Zones:** all, not in tests · **Level:** S

```python
@dataclass                       # ❌
@dataclass(frozen=True)          # ✅

class Config(BaseModel): ...                  # ❌ pydantic without frozen
    model_config = ConfigDict(frozen=True)    # ✅
```

### IMM003 — Fields are deeply immutable
**Zones:** all · **Level:** T

`frozen=True` is shallow: a frozen class that holds a list can still change. Deeply
immutable types are scalars (`int`, `str`, `datetime`, `Path`, `Decimal`, ...), `tuple`,
`frozenset` and `MappingProxyType` of those, enums, exceptions, the project's Protocols,
and frozen classes whose fields are all deeply immutable. A library class counts as
mutable unless it is listed in `immutable_types`.

```python
@dataclass(frozen=True)
class Report:
    rows: tuple[list[int], ...]          # ❌
    rows: tuple[tuple[int, ...], ...]    # ✅
```

### IMM004 — Core returns deeply immutable values
**Zones:** core · **Level:** T

Returned data gets shared, and shared data must not change. A function may return an
iterator or generator: each call makes a new one, and laziness is how pure code handles
large data. What it yields must be immutable. Dunder methods are exempt.

```python
def tags(p: Post) -> list[str]: ...              # ❌
def tags(p: Post) -> tuple[str, ...]: ...        # ✅
def tags(p: Post) -> Iterator[str]: ...          # ✅ lazy, yields immutable values
```

### IMM005 — Core parameters are immutable or read-only
**Zones:** core · **Level:** T

A read-only type lets core take data from the shell without copying it, and promises not
to change it. Allowed: deeply immutable types, and from `collections.abc`, `Sequence`,
`Mapping`, `Set`, `Iterable` and `Collection`.

```python
def total(items: list[Item]) -> Money: ...       # ❌
def total(items: Sequence[Item]) -> Money: ...   # ✅
```

### IMM006 — Class attributes are immutable and `Final`
**Zones:** all, not in tests · **Level:** S (literals), T (other values)

A mutable class attribute is state shared by every instance. Field declarations are not
state and are skipped: descriptors such as ORM columns, field factories
(`dataclasses.field`, `pydantic.Field`, `mapped_column`, ...), methods bound by assignment,
and ctypes `_fields_`.

An immutable class attribute must be `Final`, unless the file also sets it on an instance
of the class or a subclass (`self.limit = n`, `retry.limit = n`): then it is the default
for an instance attribute. Setting it through the class (`cls.limit = n`) still counts as
changing it. `purist check --fix` adds
`Final`, unless it is a `ClassVar`, or any file of the project assigns an attribute of that
name (`Retry.limit = 4`) or declares it in a protocol. An attribute that a base class also
defines, in a library too, isn't reported: mypy wouldn't accept `Final` there.

```python
class Registry:
    handlers = {}                                          # ❌
    handlers: Final = MappingProxyType({...})              # ✅
```

### IMM007 — `object.__setattr__` only while constructing
**Zones:** all · **Level:** S

It is the only way to set a derived field on a frozen class. Anywhere but in the class's
own dunder methods (`__init__`, `__post_init__`, `__setstate__`, `__copy__`, its own
`__setattr__`, ...), it breaks immutability.

```python
def __post_init__(self) -> None:
    object.__setattr__(self, "total", sum(self.items))   # ✅

def rename(self, name: str) -> None:
    object.__setattr__(self, "name", name)               # ❌ use dataclasses.replace
```

---

## MOD: module level

Importing a module does nothing, and module-level values are constants.

### MOD001 — Module-level values are deeply immutable
**Zones:** all, not in tests · **Level:** T (S for literals)

A mutable module-level value is a global variable.

In the shell, objects a framework expects at module level are allowed: FastAPI and Flask
apps and routers, Typer and Click commands, Celery apps, SQLAlchemy tables, loggers,
`ContextVar`s and `argparse` parsers. Add your own with `framework_globals`.

```python
RETRY_CODES = [500, 502, 503]                                   # ❌
RETRY_CODES: Final = frozenset({500, 502, 503})                 # ✅
DEFAULT_HEADERS: Final = MappingProxyType({"Accept": "json"})  # ✅
```

### MOD002 — Module-level constants are `Final`
**Zones:** all, not in tests · **Level:** S

Without `Final`, a constant can be reassigned and becomes a global. `purist check --fix`
adds `Final` and its import. Type aliases get their own message, since `Final` would stop
them working as types. `--fix` also leaves alone what may be an alias (for a name from
a package without types, purist can't always tell), and a name that any file of the project
sets as an attribute (`settings.DEBUG = True`).

```python
MAX_RETRIES = 3          # ❌
MAX_RETRIES: Final = 3   # ✅

Pair = tuple[int, int]        # ❌ an implicit alias
type Pair = tuple[int, int]   # ✅

# FastAPI reads `Depends` at runtime, where `type` would hide it:
CurrentUser: TypeAlias = Annotated[User, Depends(current_user)]  # noqa: UP040  ✅
```

### MOD003 — No side effects at import time
**Zones:** all but root · **Level:** S, T and G

Code that runs on import runs in tests, in tools, and in every module that imports it, and
it hides dependencies. At module level, only literals, values and pure calls are allowed.
In the shell, building and configuring a framework object is allowed
(`router = APIRouter()`, `router.include_router(...)`). An initializer that calls an
impure function is reported with the chain of calls that makes it impure. A module that a
tool runs as a script is an entry point, as a `__main__` block is: alembic's `env.py`,
which imports `alembic.context`, is checked by neither MOD003 nor MOD004.

```python
client = httpx.Client()     # ❌ build it in the composition root and pass it in
load_dotenv()               # ❌
router = APIRouter()        # ✅ in the shell
```

### MOD004 — Environment and argv only in the root
**Zones:** all but root, not in tests · **Level:** S

Settings read with `os.getenv` all over the code are hidden inputs. Read `os.environ`,
`sys.argv` and config files in the composition root and pass the values in.

```python
API_URL = os.getenv("API_URL", "http://localhost")   # ❌

# myapp/main.py (root)
settings = Settings(api_url=os.environ["API_URL"])    # ✅
app = build_app(settings)
```

---

## DI: dependency injection

Services get their dependencies passed in, typed as interfaces.

### DI001 — Services are built only in the composition root
**Zones:** all but root, not in tests · **Level:** T

A class that builds its own collaborators can't be configured or tested without patching.

A service is one of the project's plain classes with evidence that it has collaborators:

- it holds a resource, one of the project's Protocols, another service, a library object,
  or an object from an I/O module, in an attribute that is never `None`;
- it implements an interface that some service implements;
- a public method does I/O, directly or through the functions it calls. The message shows
  one chain of calls.

Classes that only hold data are not services and can be built anywhere. A service built in
a `with` statement, or from a resource the function opens with `with` (a transaction), is
owned by that block and allowed. With `kind = "library"`, DI001 runs only in core and
kernel, since a library's users are its composition root.

```python
class OrderService:
    def __init__(self) -> None:
        self.repo = PostgresOrderRepo()             # ❌

class OrderService:
    def __init__(self, repo: OrderRepo) -> None:    # ✅ the root builds it and passes it in
        self.repo = repo
```

### DI002 — Dependencies are Protocols
**Zones:** all, not in tests · **Level:** T

A concrete type ties a service to one implementation and blocks test fakes. With
`kind = "library"`, only in core and kernel.

```python
def __init__(self, repo: PostgresOrderRepo) -> None: ...   # ❌
def __init__(self, repo: OrderRepo) -> None: ...           # ✅ OrderRepo is a Protocol
```

### DI003 — Core and kernel take values, not services
**Zones:** core, kernel · **Level:** T

A service passed into core is an effect passed in. A parameter may not be a service, or a
Protocol defined outside core and kernel.

```python
def checkout(cart: Cart, clock: Clock) -> Decision: ...      # ❌
def checkout(cart: Cart, now: datetime) -> Decision: ...     # ✅
```

### DI004 — Effects are passed in, not chosen by subclassing
**Zones:** all, not in tests · **Level:** G

A subclass that only overrides methods with an effect (I/O, output, logging, or a change
to shared state) to do another effect, adding no state or methods of its own, chooses a
dependency by inheritance: where logs go, which file is written. Each new target needs a
new class, and the choice is fixed in code instead of the composition root. An override
that calls `super()` adds to the base and isn't reported; nor is implementing a hook or an
abstract method, or a subclass in a library outside core.

```python
class Handler:
    def log(self, event: Event) -> None:
        print(event)
class AuditHandler(Handler):                       # ❌ exists only to log elsewhere
    def log(self, event: Event) -> None:
        audit_file.write(str(event))

class Handler:                                     # ✅ the root picks where logs go
    def __init__(self, log: Callable[[Event], None]) -> None:
        self.log = log
```

---

## SUM: sum types and matching

A closed type is an `Enum`, a `Literal`, `bool`, a `@final` class, or a union of those.
States are closed types, and every `match` on one handles every case.

### SUM001 — No wildcard on a closed type
**Zones:** all · **Level:** T

A wildcard case quietly takes in new cases, so adding one is never caught.
`case _: assert_never(x)` is allowed. In a `match` on a tuple, `_` in a position that holds
an enum or a `Literal` is a wildcard on it too, and so is a whole `case _:`; `_` over a
`bool` or `None` can't take in a new case and is allowed. Or-patterns keep a long list of
pairs short.

```python
match status:
    case Status.ACTIVE: ...
    case _: ...                       # ❌

match status:
    case Status.ACTIVE: ...
    case Status.SUSPENDED: ...        # ✅ every case listed
```

### SUM002 — Dispatch on a closed type uses `match`
**Zones:** all · **Level:** T

`if`/`elif` chains and `isinstance` checks are not checked for missing cases. Two or more
branches that test the same closed value against its cases should be a `match`, and so
should a single `isinstance` that decides an `if`, a `while` or a conditional expression:
the variants it doesn't name fall through to code written for the others. When the check
picks one variant and gives the rest a default, write the choice once as a function that
matches every variant (`def as_circle(shape: Shape) -> Circle | None`); the finding names
such a function when the project has one. `assert isinstance(...)` and comprehension
filters are not reported.

```python
if isinstance(shape, Circle): ...
elif isinstance(shape, Square): ...   # ❌

if not isinstance(shape, Circle):     # ❌ every other shape gets 0
    return 0

match shape:
    case Circle(r): ...
    case Square(s): ...               # ✅
```

### SUM003 — Class patterns need a closed type
**Zones:** core · **Level:** T

A `match` on an open type, such as a Protocol or base class the project defines, can never
handle every case. An ABC can stay as the base of the union's classes: its abstract methods
make each class implement every operation, and the union makes each `match` handle every
class.

```python
def area(shape: ShapeBase) -> float:   # ❌ ShapeBase is an open base class
    match shape:
        case Circle(r): ...

type Shape = Circle | Square           # ✅ a closed union
def area(shape: Shape) -> float: ...
```

### SUM004 — Subclasses don't inherit mutable state
**Zones:** all, not in tests · **Level:** S

A base class that holds state, in its body or on `self`, splits one object's state and the
code that keeps it consistent across files: a change to the base can break a subclass
without touching it. Bases without state, records, frozen values, exceptions, enums,
Protocols and ABCs that are interfaces may be subclassed. A subclass is also reported when
the state comes from further up, through a base without state of its own. Off with
`kind = "library"`, since users extend a library by subclassing.

```python
class BaseHandler:                # ❌ OrderHandler inherits `handled`
    def __init__(self) -> None:
        self.handled = 0
class OrderHandler(BaseHandler): ...

class OrderHandler:               # ✅ holds a handler instead
    def __init__(self, handler: BaseHandler) -> None:
        self.handler = handler
```

### SUM005 — A match on a closed type handles every case
**Zones:** all · **Level:** T

SUM001 forbids the wildcard; this makes sure each case then has its own branch. purist
turns on mypy's `exhaustive-match` check and reports it for matches on closed types. On a
tuple of closed types, purist works out the missing cases itself, and reports each one:
mypy names only the tuple's type, and reports some complete matches.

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

### SUM006 — A fixed set of strings is a Literal or an Enum
**Zones:** all, not in tests · **Level:** T

A `str` field that the code dispatches on, in an `if`/`elif` chain or a `match` with two or
more string cases, is a closed set of cases the type checker can't see. A typo is never
caught, and no `match` on it is checked for a missing case. A single comparison, or a
filter like `rule.id in {"A", "B"}`, is not dispatch and doesn't count. Neither does test
code, nor strings without a letter: a token's text compared with `"("` is open text.
The finding also lists the values the project only writes into the field, so the
`Literal` holds them all. An `int` field is reported the same way when the project sets it
only to literals and constants and only compares it for equality: it is a code, and an
`IntEnum` names its values. Constants sharing a prefix (`STATE_PENDING`, `STATE_DONE`)
that the field holds are named as the enum to make.

```python
@dataclass(frozen=True)
class Order:
    status: str                              # ❌ the code below dispatches on it
    status: Literal["open", "paid"]          # ✅

if order.status == "open": ...
elif order.status == "paid": ...
```

### SUM007 — Fields set one at a time are a union
**Zones:** all, not in tests · **Level:** S

Two optional fields where a validator checks that exactly one is set, or that not both
are, are really cases of a union. The class allows combinations that are invalid, and
every user has to check which field is set. This is reported when a check in `__init__`,
`__post_init__` or a pydantic validator raises, and the check is made only of tests of
whether the fields are `None`.

```python
@dataclass(frozen=True)
class Payment:                                       # ❌
    card: str | None = None
    iban: str | None = None

    def __post_init__(self) -> None:
        if (self.card is None) == (self.iban is None):
            raise ValueError("give a card or an IBAN")

type Payment = CardPayment | BankPayment             # ✅ each case has its fields required
```

### SUM008 — Dispatch on a class hierarchy is a union
**Zones:** all, not in tests · **Level:** T · off by default

An `if`/`elif` chain of `isinstance` tests, where every tested class is a project subclass
of the value's declared base class, treats the subclasses as a closed set of cases. The
type says any subclass may come, so a new one falls through unnoticed. The finding names
the subclasses the chain doesn't test. A chain that picks out a few of many subclasses is
special-casing, not dispatch, and isn't reported unless its `else` raises. Neither is a
method that overrides a base class's, whose parameter type isn't its own to narrow.

```python
def handle(event: Event) -> str:                 # ❌ Event is a base class
    if isinstance(event, Placed): ...
    elif isinstance(event, Cancelled): ...

type Event = Placed | Cancelled                  # ✅
def handle(event: Event) -> str:
    match event:
        case Placed(): ...
        case Cancelled(): ...
```

### SUM009 — A flag that says which fields are set is a union
**Zones:** all, not in tests · **Level:** T · off by default

A `bool` field whose two sides read different optional fields of the same object (`value`
when true, `error` when false) is a hand-written tag. A flag both sides read the same
fields under chooses behavior and isn't reported. A function that returns a `bool` next to
optional values is reported too. So is a class with a closed field whose value, at every
one of three or more constructions, decides which optional fields are set: each value is a
class of the union.

```python
@dataclass(frozen=True)
class Result:                                    # ❌
    ok: bool
    value: int | None
    error: str | None

def parse(text: str) -> tuple[bool, int | None]: # ❌

type Result = Ok | Failed                        # ✅ Ok(value), Failed(error)
```

### SUM010 — Flags that exclude each other are one Enum
**Zones:** core, kernel, not in tests · **Level:** S · off by default

A branch that only raises, taken by a combination of two or more bools or enums, says the
values aren't independent: some combinations are invalid. The type allows them, and every
caller can still write them. One `Literal` or `Enum` naming each valid combination makes
the invalid ones impossible to write. SUM007 is the same finding for `is None` tests. A
range check like `retries < 0` isn't a combination, and the shell, where raw flags arrive,
isn't checked.

```python
def sync(dry_run: bool, force: bool) -> None:
    if dry_run and force:                # ❌ 3 valid states in a type that allows 4
        raise ValueError("pick one")

type Mode = Literal["normal", "dry_run", "force"]
def sync(mode: Mode) -> None: ...        # ✅
```

### SUM011 — A dict dispatched on a tag key is a union
**Zones:** all, not in tests · **Level:** T · off by default

Two or more branches that compare the same key of a dict (`msg["type"]` or
`msg.get("type")`) with strings, and read different other keys of it, mean the dict is one
of several shapes. Branches that only pass the dict on (routing) aren't reported. A key
typed as a `Literal`, as in a union of `TypedDict`s, is a tagged union already.

```python
if item["type"] == "keyboard": ...               # ❌
elif item["type"] == "mouse": ...

match parse_input(item):                         # ✅ KeyboardInput | MouseInput
    case KeyboardInput(key=key): ...
    case MouseInput(x=x, y=y): ...
```

### SUM012 — Core doesn't dispatch on raw values from outside
**Zones:** core, kernel, not in tests · **Level:** T · off by default

A dispatch in core, on two or more strings, on a field that is somewhere set from a value
purist can't follow (`payload["status"]`, a function's result) means anything that
arrives falls through, and nothing checks that the cases are all handled. The finding
points at where the value enters: parse it into a `Literal` or `Enum` there, in the
shell, and reject anything else. It needs the whole project, so a run on some files
doesn't check it.

```python
# shell
order = Order(status=payload["status"])  # the value enters here
# core
match order.status:                      # ❌ can hold any string
    case "open": ...
    case "paid": ...

order = Order(status=parse_status(payload["status"]))   # ✅ a Status from here on
```

---

## CAS: cases

Every state reaches a branch written for it, and every branch some state. A decision is a
run of `if`s that return or raise, an `if`/`elif` chain, or a `match`. purist works out
which values each branch takes, from the declared types (`bool`, enums, `Literal`,
optionals), from bounds (`len()`, `Annotated[int, Ge(0)]`) and from the values the
project writes into a field or passes to a parameter. It reads the conditions of earlier
branches, enclosing `if`s and `assert`s, and stops trusting one once the location may have
changed. A condition it can't read leaves the decision alone.

Rules that use the values the project writes (CAS004, CAS005, CAS006) need the whole
project: a run on some files doesn't check them, and the baseline keeps their entries. A
field written by code outside the project, such as a model's, a public field of a library
or a parameter of a function passed as a callback, can hold anything, and isn't checked.
Each of these rules reports one finding per missing value, and gives the line that sets
it, which `--diff` also reads.

### CAS001 — Every branch is reachable
**Zones:** all · **Level:** S · off by default

A branch that the conditions before it leave no value for is dead code, and usually a
mistake: conditions in the wrong order, or a test already made. This covers bools, enums
and optionals, thresholds on numbers, and bounds: a length is never negative, and an
`Annotated` bound is a promise. A branch that can't be reached on purpose isn't reported:
one that only raises or asserts, `if TYPE_CHECKING:`, and constant tests.

```python
def grade(score: int) -> str:
    if score >= 50:
        return "pass"
    elif score >= 90:                    # ❌ every 90 already passed: wrong order
        return "distinction"
    return "fail"

if score >= 90: return "distinction"     # ✅ each branch gets some scores
elif score >= 50: return "pass"
```

### CAS002 — A decision that lists combinations lists all of them
**Zones:** all · **Level:** S · off by default

Two or more branches that each test two or more of the same bools, enums or optionals
are listing combinations. Combinations no branch lists fall into the default, which was
written for none of them. The finding names each one, grouped by the first value. List
them in a `match` on a tuple, where SUM005 checks every case; an or-pattern keeps the
list short. Guard clauses, which test one value, aren't reported, nor is a chain where
only one branch tests a combination.

```python
def badge(is_member: bool, is_trial: bool) -> str:
    if is_member and not is_trial:
        return "Member"
    if is_trial and not is_member:
        return "Trial"
    return "Guest"       # ❌ (True, True) and (False, False) both get "Guest"

match (is_member, is_trial):             # ✅ every pair listed
    case (True, False): return "Member"
    case (False, True): return "Trial"
    case (True, True) | (False, False): return "Guest"
```

### CAS003 — Ranges leave no gaps
**Zones:** all · **Level:** S · off by default

A chain of comparisons with constants on one number that leaves out a value, or a range,
between two of its branches. `x < 50` then `x > 50` does nothing for 50, the off-by-one
signature. A point is reported unless an explicit default gets that point and nothing
else, as in `sign()`; a range is reported only when it falls into a default that raises
or returns `None`.

```python
if score < 50:
    status = "fail"
elif score > 50:
    status = "pass"                      # ❌ 50 leaves `status` as it was

def sign(x: int) -> int:
    if x < 0: return -1
    if x > 0: return 1
    return 0                             # ✅ the default is the point 0, on purpose
```

### CAS004 — Every value a field is given has a branch
**Zones:** all, not in tests · **Level:** T · off by default

A dispatch on a `str` or `int` field, or a parameter, that has no branch for a value the
project writes into it, at a construction, `replace()` or a call. The value silently gets
the default. A default that uses the value (`order.status.title()`), or passes on the
object holding it, handles it. The finding gives the line that writes the value.

```python
Order(id=i, status="open")
replace(order, status="paid")
replace(order, status="refunded")

def label(order: Order) -> str:
    if order.status == "open":
        return "Awaiting payment"
    elif order.status == "paid":
        return "Paid"
    return "?"           # ❌ "refunded", set above, shows as "?"
```

### CAS005 — Every value tested is one the field can hold
**Zones:** all, not in tests · **Level:** T · off by default

A comparison of a `str` or `int` field with a value the project never writes into it:
usually a typo, or a state that was removed. Each `==`, `!=`, `in` and `case` is read on
its own, wherever it is, so the rest of a condition needn't be readable. A field that something outside the project
writes, or that the project sets from a value purist can't follow, can hold anything and
isn't reported, nor is a field only its class default sets.

```python
replace(order, status="cancelled")
if order.status == "canceled": ...       # ❌ the project writes "cancelled"
```

### CAS006 — Thresholds on one value agree
**Zones:** all, not in tests · **Level:** T · off by default

Two comparisons of the same field with constants one apart, such as `>= 400` and `> 400`,
in different places. One of them is usually off by one: here 400 is an error but never
retried. Put the thresholds in one function that returns a closed type, and `match` on
its result.

```python
if resp.status >= 400: raise ApiError(resp)
if resp.status > 400: retry(resp)        # ❌ 400 is an error but never retried

if resp.status >= 400: ...               # ✅ 400 and 500 are different states
if resp.status >= 500: ...
```

---

## INH: inheritance

A subclass fills in what its base leaves open. These rules find a subclass and its base that
silently disagree. Python checks none of them, and mypy only some, in some places.

---

### INH001 — `__init__` calls the base `__init__`
**Zones:** all · **Level:** S

A subclass that defines `__init__` without calling the base's, and doesn't set an attribute the base's
`__init__` sets (or a field of a base dataclass) that an inherited method reads: calling that method
raises `AttributeError`. A subclass that sets what it needs itself, replaces the methods that read
it, or inherits a class-level default for it, isn't reported. Any call of an `__init__` counts (`super().__init__()`, `Base.__init__(self)`).

```python
class Fast(Counter):
    def __init__(self, speed: int) -> None:      # ❌ Counter.__init__ sets self.count
        self.speed = speed

class Fast(Counter):
    def __init__(self, speed: int) -> None:      # ✅
        super().__init__()
        self.speed = speed
```

---

### INH002 — A dataclass's subclass is a dataclass
**Zones:** all · **Level:** S

A class that inherits from a project dataclass or attrs class without being one itself. Its annotated
attributes aren't fields: `__init__`, `__eq__` and `__repr__` leave them out, and a default becomes
a class attribute. `ClassVar` and `Final` annotations are class constants and aren't reported.

```python
@dataclass(frozen=True)
class Event:
    at: int

class Opened(Event):                             # ❌ `by` is a class attribute
    by: str = "system"

@dataclass(frozen=True)
class Opened(Event):                             # ✅ `by` is a field
    by: str = "system"
```

---

### INH003 — An override overrides
**Zones:** all · **Level:** T

A method that overrides nothing, whose name is a typo of a base method it doesn't override: the
same name but for case (`setup` for `setUp`), or one edit apart (two for names of eight letters or
more), past the first letter, with each word that differs mostly kept. Plurals, numbered names,
another word (`get_name` for `set_name`) and methods the file calls by their own name aren't typos.
Marking overrides `@typing.override`, with mypy's `explicit-override` error code on, makes mypy
check every override.

```python
class Html(Formatter):
    def heder(self) -> str: ...                  # ❌ Formatter.header still runs

class Html(Formatter):
    @override
    def header(self) -> str: ...                 # ✅
```

---

### INH004 — Subclasses replace only abstract methods and hooks
**Zones:** all, not in tests · **Level:** S · off by default

A subclass method that replaces a project base's method with logic: not abstract, not an empty hook
(`pass`, `...`, a constant, `raise NotImplementedError`) and not `@final`. The base's other methods
were written against its version. An override that calls `super()` adds to the base's version and
isn't reported.

```python
class Store(ABC):
    @abstractmethod
    def load(self, key: str) -> str | None: ...
    def get(self, key: str, default: str) -> str: ...

class Cached(Store):
    def get(self, key: str, default: str) -> str: ...   # ❌ replaces logic Store relies on

class Store(ABC):
    @final
    def get(self, key: str, default: str) -> str: ...   # ✅ subclasses implement `load`
```

---

### INH005 — `@abstractmethod` is in an ABC
**Zones:** all · **Level:** S

`@abstractmethod` in a class that isn't an `ABC` (no `ABC` base, `ABCMeta` metaclass or `Protocol`
anywhere among its bases): Python doesn't enforce it, so a subclass can leave the method out. Classes
with a base outside the project aren't reported, since that base may be an ABC.

```python
class Plugin:                                     # ❌ nothing enforces `run`
    @abstractmethod
    def run(self) -> None: ...

class Plugin(ABC):                                # ✅
    @abstractmethod
    def run(self) -> None: ...
```

---

### INH006 — A class leaves no abstract method unimplemented by accident
**Zones:** all, not in tests · **Level:** T · off by default

A class whose metaclass is `ABCMeta` that inherits `@abstractmethod` methods it doesn't implement,
doesn't declare any of its own or list `ABC` among its bases, and has no subclass in the project:
creating one raises `TypeError`, and mypy only says so where it is created. A protocol's empty
methods, classes under `if TYPE_CHECKING:`, classes with a base mypy can't see, and `@final`
classes (mypy's to report) aren't reported. Not checked with `kind = "library"`, whose users
complete its abstract classes. Off by default: where the class is created in checked code, mypy
reports it already, and a class used only as a type is never created.

```python
class Square(Shape):                              # ❌ no `name`, no subclass
    def area(self) -> float: ...

class Square(Shape):                              # ✅
    def area(self) -> float: ...
    def name(self) -> str: ...
```

---

## ERR: errors

Failures are values in core. Catch-alls live only in the composition root.

### ERR001 — No broad except in core and kernel
**Zones:** core, kernel · **Level:** S

Catching everything turns bugs into wrong results.

```python
try:
    ...
except Exception:    # ❌
    ...
```

### ERR002 — Raise only programmer errors in core and kernel
**Zones:** core, kernel · **Level:** S

A domain failure is part of a function's result and belongs in its return type. Core may
raise only for bugs: `assert`, `AssertionError`, `assert_never`, and `ValueError` in
`__post_init__` or a pydantic validator. With `raise_policy = "preconditions"` (the default
for libraries), built-in `ValueError` and `TypeError` are allowed anywhere, which is
Python's way of rejecting a bad argument. `allowed_raises` allows more.

```python
def withdraw(acct: Account, amt: Money) -> Account:
    if amt > acct.balance:
        raise InsufficientFunds()                    # ❌

def withdraw(acct: Account, amt: Money) -> Withdrawn | Insufficient:
    ...                                              # ✅
```

### ERR003 — No import fallbacks
**Zones:** all but root, not in tests · **Level:** S

A fallback import makes the program behave differently depending on what is installed. A
handler that raises a clearer error is fine. With `kind = "library"`, an optional extra
may be marked missing (`except ImportError: brotli = None`).

```python
try:
    import orjson as json      # ❌
except ImportError:
    import json
```

### ERR004 — No catch-alls in the shell
**Zones:** shell, not in tests · **Level:** S

Catch what you can handle. The one catch-all for crash reports belongs at the entry point.
A catch-all that re-raises, or logs the traceback, is allowed: cleanup code and loops over
items need it, and nothing is hidden.

```python
except Exception:                 # ❌ in the shell
    logger.error("failed")
except httpx.TimeoutException:    # ✅
except Exception:                 # ✅ the traceback is logged
    logger.exception("could not apply %s", item)
```

### ERR005 — No hidden raises in core
**Zones:** core, not in tests · **Level:** T · off by default

Some expressions raise without a `raise`: `table[key]` on a dict or mapping (unless
guarded by `if key in table`), `next(items)` without a default, `int(text)`, `float(text)`,
and `.index()`. In core, their failures should be in the return type too.

```python
port = settings["port"]              # ❌ KeyError
port = settings.get("port", 8080)    # ✅
first = next(rows)                   # ❌ StopIteration
first = next(rows, None)             # ✅ and handle None
```

---

## PAR: parallelism

Work sent to threads and processes is pure, and so are its arguments. Then it can't race.
What is made to be shared, such as a lock, is shared.

### PAR001 — Work sent to threads and processes is pure
**Zones:** shell, root, not in tests · **Level:** G

Covers `Thread(target=)`, `Process(target=)`, and `submit` and `map` on executors and
pools. The message shows why the work is impure. Logging is allowed here, since it is
thread-safe.

`asyncio.to_thread` and `loop.run_in_executor` are how async code waits on blocking I/O
without stalling the event loop (AIO001), so the work they run may do I/O. But the loop
goes on meanwhile, so that work must not change shared state: module-level values, class
attributes or `global` names, directly or through the functions it calls. Its arguments
must be deeply immutable (PAR002).

For all of these, a bound method that changes its own object is reported too: the caller
still holds that object.

```python
pool.submit(sync_inventory, db)            # ❌ impure
pool.map(score_order, orders)              # ✅ score_order is a core function
await asyncio.to_thread(load_config, path) # ✅ I/O, off the loop
await asyncio.to_thread(remember, key)     # ❌ adds to a module-level cache
pool.submit(counter.add)                   # ❌ changes `counter`
```

### PAR002 — Arguments to that work are deeply immutable
**Zones:** shell, root, not in tests · **Level:** T

Mutable arguments are state shared between workers. Locks, events, semaphores and queues
are made to be shared and are allowed.

```python
pool.submit(score_all, orders_list)           # ❌ a list
pool.submit(score_all, tuple(orders_list))    # ✅
```

### PAR003 — Shared objects are shared
**Zones:** all · **Level:** T

A lock, event, semaphore, barrier or queue coordinates only the code that holds the same
instance. One a function makes and keeps to itself has no other holder: a new lock on each
call guards nothing, and an event nobody else can see signals nothing. It is shared once
it leaves the function: returned, yielded, stored, passed to a call, or used by a nested
function or lambda.

```python
def bump(key: str) -> None:
    with threading.Lock():              # ❌ a new lock on each call
        COUNTS[key] += 1

class Counter:
    def __init__(self) -> None:
        self._lock = threading.Lock()   # ✅ one lock for every call on this counter
```

---

## RES: resources

Anything with a lifetime is managed by a context manager, and tasks by a `TaskGroup`. A
resource is a context manager that also has `close()`, `aclose()`, `shutdown()`,
`cleanup()` or `terminate()`: files, sockets, HTTP clients, database connections,
executors, temporary directories and subprocesses.

Some objects have `close()` but release themselves: HTTP responses, SQLAlchemy results and
transactions, client-side cursors, and in-memory buffers. They are not resources. Add your
own with `not_resources`, and list subclasses that do hold something open in `resources`.

### RES001 — Resources are closed by `with`
**Zones:** all · **Level:** T

A resource closed by hand, or left to the garbage collector, leaks when an exception skips
the close. A resource a function creates must be entered with `with` (or an `ExitStack`)
or handed off: returned, yielded, stored or passed on. In the composition root, passing it
to a service doesn't count, because services borrow what the root owns. Lookups such as
`get_current_context()` return a resource someone else owns and are not reported.
`with sqlite3.connect()` commits but does not close; use `contextlib.closing`.

`purist check --fix` rewrites `open(path).read()` as `Path(path).read_text()` (or
`read_bytes()`) where that reads the same file the same way: `path` is a `Path`, or a
string literal that `Path` keeps as written (`Path("logs/")` drops the slash), and the only
other arguments are a reading mode, `encoding` and `errors`.

A `@contextmanager` or `@asynccontextmanager` function only lends what it yields: the
`with` block that uses it ends, and the function must close it. Yield from inside a `with`.

```python
text = open(path).read()            # ❌ use Path(path).read_text()
pool = ThreadPoolExecutor()         # ❌ never shut down
pool.submit(job)

with ThreadPoolExecutor() as pool:  # ✅
    pool.submit(job)

@contextmanager
def connected(path: str) -> Iterator[Connection]:
    conn = sqlite3.connect(path)    # ❌ an exception in the `with` block skips the close
    yield conn
    conn.close()

@contextmanager
def connected(path: str) -> Iterator[Connection]:
    with contextlib.closing(sqlite3.connect(path)) as conn:  # ✅
        yield conn
```

### RES002 — No manual close or release
**Zones:** all · **Level:** S

`with` closes on every path, including exceptions. This reports `x.close()` (or `release`,
`shutdown`, ...) in a `finally` block, and a bare `lock.acquire()`. A class's own
`__enter__` may acquire, and its `__exit__` release: that is how a context manager is
written. In a `@contextmanager` function, `with x: yield x` replaces
`try: yield x` / `finally: x.close()`. A sqlite3 connection's `with` commits but doesn't
close, so its fix is `with contextlib.closing(conn):`.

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
**Zones:** all, not in tests · **Level:** T

If a class has a lifetime, callers should be able to manage it with `with`. A class with
`close()`, `aclose()` or `shutdown()` needs `__enter__` or `__aenter__`. Protocols are
exempt.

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

### RES004 — Tasks are owned by a TaskGroup
**Zones:** all, not in tests · **Level:** T

A task outlives the code that started it. If that code fails before awaiting the task,
the task runs on unseen, and a task nothing holds may be garbage collected mid-run. This
reports `asyncio.create_task`, `asyncio.ensure_future` and `loop.create_task` when the
task is dropped, or held in a local that the function only awaits, cancels, or waits for
with `asyncio.gather` and the like. Not reported:

- a task returned, stored, or passed on: it belongs to whoever takes it;
- a task cancelled or awaited in a `finally` block: a background task that runs while a
  `with` block or an app's lifespan does;
- tests, which start tasks to drive concurrent code step by step.

```python
asyncio.create_task(notify(user))           # ❌ dropped
task = asyncio.create_task(fetch(url))      # ❌ keeps running if `other` fails
result = await other
page = await task

async with asyncio.TaskGroup() as tg:       # ✅ waits for both, cancels on failure
    task = tg.create_task(fetch(url))
    result = await other
page = task.result()
```

### RES005 — Threads and processes are joined
**Zones:** all, not in tests · **Level:** T

A thread or process that nothing joins outlives the code that started it: its errors go
unseen, and Python waits for it at exit. This reports a `threading.Thread` or
`multiprocessing.Process` (or a subclass) that is started and dropped, or kept in a local
that is never joined. One that is returned, stored, or passed on belongs to whoever takes
it. A daemon (`daemon=True`) is not waited for on purpose and is not reported.

```python
Thread(target=poll).start()                # ❌ errors unseen, exit waits for it
with ThreadPoolExecutor() as pool:         # ✅ waits for the work, raises its errors
    pool.submit(poll)
```

### RES006 — Async generators that clean up are closed
**Zones:** all, not in tests · **Level:** G

Leaving an `async for` early (`break`, `return`, `raise`) leaves the async generator
paused at its `yield`. Its `finally` blocks and `async with` exits run later, when it is
garbage collected, maybe in another task, or never. This reports early exits from a loop
straight over one of the project's async generators that has a `yield` inside `with`,
`async with` or `try`/`finally`.

```python
async for row in stream_rows(conn):        # ❌ `return` leaves the connection busy
    return row

async with contextlib.aclosing(stream_rows(conn)) as rows:   # ✅ closed on the way out
    async for row in rows:
        return row
```

### RES007 — No `__del__` without a context manager
**Zones:** all, not in tests · **Level:** S

`__del__` runs when the garbage collector gets to the object: late, on any thread, maybe
not at all at exit, and an exception in it is only printed. Release in `__exit__`, or
register the cleanup with `weakref.finalize(self, ...)`. A `__del__` in a class that also
has `__exit__` or `close()` is a backstop for callers who forget, and is fine.

```python
def __del__(self) -> None:                 # ❌
    self.conn.close()
```

---

## USE: results are used

### USE001 — The result of a pure call is used
**Zones:** all, not in tests · **Level:** G

A pure call does nothing but return its result, so a pure call on a line of its own is a
mistake. Not reported: calls that return `None`, calls anywhere in a `try` body (run to
see whether they raise), methods on mutable objects (they may change the object), `next()`
and `iter()`, calls whose arguments contain calls, and calls given a function that isn't
known to be pure (`re.sub(pattern, record, text)`).

```python
name.strip()                    # ❌
replace(order, paid=True)       # ❌ builds a new order and drops it
name = name.strip()             # ✅
```

### USE002 — Returned outcomes are handled
**Zones:** all, not in tests · **Level:** T

When a function returns its failures as values (`Withdrawn | Insufficient`), the caller
has to look at the result. Dropping a union of two or more of the project's classes is a
swallowed exception. Assign it to `_` if dropping it is really meant.

```python
withdraw(account, amount)             # ❌ Insufficient is ignored
match withdraw(account, amount):      # ✅
    case Withdrawn(balance=b): ...
    case Insufficient(short=s): ...
```

### USE003 — One-pass iterators are used once
**Zones:** all · **Level:** T

A generator, `map`, `filter`, `zip` or other iterator is used up by the first pass over
it. A second pass sees nothing, with no error. This reports a local iterator read again
after an earlier read in the same block or statement, or read inside a loop that runs
more than once. Reading it means a `for` loop, a comprehension, `*it`, `yield from`, or
`list`, `tuple`, `set`, `sorted`, `sum`, `min`, `max`, `any`, `all` or `str.join`.
`next(it)` reads only one item and doesn't count. An explicit `it = iter(xs)` is a cursor
made to be advanced from several places, and files can be rewound: neither is checked.

```python
rows = map(parse, lines)
count = len(list(rows))
for row in rows: ...                 # ❌ empty: list() used it up
rows = [parse(line) for line in lines]   # ✅ a list can be read twice
```

---

## AIO: async

### AIO001 — Async functions don't block on I/O
**Zones:** shell, root, not in tests · **Level:** G

A blocking call inside `async def` stops the whole event loop until it returns. This
reports calls that wait on files, the network, a database or a process, directly or through
any number of the project's plain functions. The message shows the chain. Work handed to
`asyncio.to_thread` or `run_in_executor` runs elsewhere and is fine. It may do I/O, but
must not change shared state (PAR001), and its arguments must be deeply immutable (PAR002).

```python
async def handler(request: Request) -> Response:
    config = load_config()                          # ❌ load_config → open()
    config = await asyncio.to_thread(load_config)   # ✅
```

### AIO002 — No threading lock held across `await`
**Zones:** shell, root · **Level:** T

While one task waits with a `threading` lock held, any other task that asks for the same
lock blocks the whole event loop, which then never gets back to the task holding it: a
deadlock. This reports `with` on a `threading` or `multiprocessing` lock, semaphore or
condition whose block awaits.

```python
with self._lock:                 # ❌ threading.Lock
    data = await fetch()
async with self._lock:           # ✅ asyncio.Lock
    data = await fetch()
```

---

## TST: tests

### TST001 — No mocks in core tests
**Zones:** files under `core_tests` · **Level:** S

Pure code needs only values. A mock in a core test means the core has a hidden dependency.
`unittest.mock`, the `mocker` fixture and the `monkeypatch` fixture are not allowed.

```python
def test_checkout(mocker): ...                    # ❌

def test_checkout() -> None:                      # ✅
    assert checkout(cart, prices, user, NOW) == Approved(expected)
```

---

## SUP: suppressions

### SUP001 — Suppressions name one rule and give a reason

```python
x = vendor.f(y)  # purist: allow[EFF002] reason="vendored, pure, not annotated"   ✅
x = vendor.f(y)  # purist: allow                                                 ❌
```

### SUP002 — Unknown rule IDs are errors

```python
x = f(y)  # purist: allow[EFF02] reason="vendored"    ❌ no such rule
x = f(y)  # purist: allow[EFF002] reason="vendored"   ✅
```

### SUP003 — Unused suppressions are errors

A suppression of a rule that didn't run on the file is not judged: one turned off, or one
that needs types when they are missing (mypy stopped). Nor, in a run on some paths, is one of
a rule that follows calls into other files (those of level **G**, and EFF004): what those files
do may be why it is needed, and the run can't see them. A run on the whole project judges
it. `purist check --fix` removes an unused
suppression, and the line if the comment was alone on it.

### SUP004 — Diff mode allows no new suppressions

With `--diff REF`, only problems on lines changed since `REF` are reported, and each
suppression the change adds beyond `suppression_budget` (default 0) is reported. Relaxing a
rule is a decision for a person: change the zone, add to `pure_functions`, or update the
baseline.
