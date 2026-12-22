"""An example for each rule, for `purist explain`. The same examples are in
docs/RULES.md, and a test keeps the two the same. Core."""

from types import MappingProxyType
from typing import Final

EXAMPLES: Final = MappingProxyType(
    {
        "LAY001": """\
# myapp/domain/pricing.py (core)
from myapp.adapters.db import PriceRepo   # ❌
from myapp.domain.money import Money       # ✅
""",
        "LAY002": """\
from myapp.main import container   # ❌ anywhere
""",
        "LAY003": """\
import logging                    # ❌
from datetime import datetime     # ✅ datetime values are fine; datetime.now() is EFF001
""",
        "LAY004": """\
async def score(order: Order) -> Score: ...   # ❌
def score(order: Order) -> Score: ...         # ✅ the shell awaits I/O, then calls this

type Step = Done | NeedUser
def next_step(state: State) -> Step: ...      # ✅ the shell fetches the user and calls again
""",
        "API001": """\
# myapp/scan.py; myapp/extract/__init__.py lists AlembicReader in __all__
from myapp.extract.alembic import AlembicReader   # ❌
from myapp.extract import AlembicReader           # ✅
""",
        "API002": """\
# myapp/extract/django.py
from myapp.extract import apply_migration       # ❌ loads myapp.extract, which imports this module
from myapp.extract.sql import apply_migration   # ✅
""",
        "API003": """\
from myapp.money import _round          # ❌ private to myapp.money
from myapp.extract._impl import Reader   # ❌ outside myapp.extract
from myapp.money import round_cents      # ✅
""",
        "API004": """\
# myapp/money.py; other modules import Money and nothing else
class Money: ...
def round_cents(amount: int) -> int: ...    # ❌ only Money uses it
def _round_cents(amount: int) -> int: ...   # ✅
""",
        "EFF001": """\
def stamp(order: Order) -> Stamped:
    return Stamped(order, datetime.now())     # ❌

def stamp(order: Order, now: datetime) -> Stamped:
    return Stamped(order, now)                # ✅ the shell reads the clock
""",
        "EFF002": """\
from app.adapters.rates import current_rate   # shell: fetches the rate over HTTP

def price(order: Order) -> Decimal:
    return order.total * current_rate("EUR")  # ❌ impure: does I/O via httpx.get

def price(order: Order, rate: Decimal) -> Decimal:
    return order.total * rate                 # ✅ the shell fetches the rate
""",
        "EFF003": """\
def bump() -> int:
    global counter        # ❌
    counter += 1
    return counter

def bump(counter: int) -> int:
    return counter + 1    # ✅
""",
        "EFF004": """\
def normalize(xs: list[float]) -> None:
    xs.sort()                                     # ❌

def normalize(xs: Sequence[float]) -> tuple[float, ...]:
    return tuple(sorted(xs))                      # ✅
""",
        "EFF005": """\
def evens(xs: Sequence[int]) -> list[int]:
    out = [x for x in xs if x % 2 == 0]
    return out                                    # ❌

def evens(xs: Sequence[int]) -> tuple[int, ...]:
    return tuple(x for x in xs if x % 2 == 0)     # ✅
""",
        "EFF006": """\
def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    return a                                      # ❌

def scale(a: NDArray[np.float64], k: float) -> NDArray[np.float64]:
    out = np.empty_like(a)
    np.multiply(a, k, out=out)
    return out                                    # ✅
""",
        "EFF007": """\
@lru_cache                          # ❌ a user who changes their name keeps the old one
def load_user(user_id: int) -> User:
    return repo.fetch(user_id)

@cache                              # ✅ pure
def parse_rate(text: str) -> Rate: ...
""",
        "EFF008": """\
def recompute(order: Order) -> None:      # ❌ nothing comes out
    total(order.lines)

def recompute(order: Order) -> Order:     # ✅
    return replace(order, total=total(order.lines))
""",
        "EFF009": """\
names = ", ".join(tags)            # ❌ a different order on each run
names = ", ".join(sorted(tags))    # ✅
""",
        "EFF010": """\
@property
def owner(self) -> User:                        # ❌ a query for each order in a loop
    return self.session.get(User, self.owner_id)

def load_owner(self) -> User: ...               # ✅ the name says what it costs
""",
        "EFF011": """\
for user in users:
    if user.inactive:
        users.remove(user)                       # ❌ skips the next user
users = [u for u in users if not u.inactive]     # ✅
""",
        "EFF012": """\
def items(self) -> list[Item]:
    return self._items                           # ❌ callers can append to the cart
def items(self) -> tuple[Item, ...]:
    return tuple(self._items)                    # ✅
""",
        "IMM001": """\
class Cart:                     # ❌ a plain mutable class
    def __init__(self) -> None:
        self.items = []

@final
@dataclass(frozen=True, slots=True)
class Cart:                     # ✅
    items: tuple[Item, ...]
""",
        "IMM002": """\
@dataclass                       # ❌
@dataclass(frozen=True)          # ✅

class Config(BaseModel): ...                  # ❌ pydantic without frozen
    model_config = ConfigDict(frozen=True)    # ✅
""",
        "IMM003": """\
@dataclass(frozen=True)
class Report:
    rows: tuple[list[int], ...]          # ❌
    rows: tuple[tuple[int, ...], ...]    # ✅
""",
        "IMM004": """\
def tags(p: Post) -> list[str]: ...              # ❌
def tags(p: Post) -> tuple[str, ...]: ...        # ✅
def tags(p: Post) -> Iterator[str]: ...          # ✅ lazy, yields immutable values
""",
        "IMM005": """\
def total(items: list[Item]) -> Money: ...       # ❌
def total(items: Sequence[Item]) -> Money: ...   # ✅
""",
        "IMM006": """\
class Registry:
    handlers = {}                                          # ❌
    handlers: Final = MappingProxyType({...})              # ✅
""",
        "IMM007": """\
def __post_init__(self) -> None:
    object.__setattr__(self, "total", sum(self.items))   # ✅

def rename(self, name: str) -> None:
    object.__setattr__(self, "name", name)               # ❌ use dataclasses.replace
""",
        "MOD001": """\
RETRY_CODES = [500, 502, 503]                                   # ❌
RETRY_CODES: Final = frozenset({500, 502, 503})                 # ✅
DEFAULT_HEADERS: Final = MappingProxyType({"Accept": "json"})  # ✅
""",
        "MOD002": """\
MAX_RETRIES = 3          # ❌
MAX_RETRIES: Final = 3   # ✅

Pair = tuple[int, int]        # ❌ an implicit alias
type Pair = tuple[int, int]   # ✅

# FastAPI reads `Depends` at runtime, where `type` would hide it:
CurrentUser: TypeAlias = Annotated[User, Depends(current_user)]  # noqa: UP040  ✅
""",
        "MOD003": """\
client = httpx.Client()     # ❌ build it in the composition root and pass it in
load_dotenv()               # ❌
router = APIRouter()        # ✅ in the shell
""",
        "MOD004": """\
API_URL = os.getenv("API_URL", "http://localhost")   # ❌

# myapp/main.py (root)
settings = Settings(api_url=os.environ["API_URL"])    # ✅
app = build_app(settings)
""",
        "DI001": """\
class OrderService:
    def __init__(self) -> None:
        self.repo = PostgresOrderRepo()             # ❌

class OrderService:
    def __init__(self, repo: OrderRepo) -> None:    # ✅ the root builds it and passes it in
        self.repo = repo
""",
        "DI002": """\
def __init__(self, repo: PostgresOrderRepo) -> None: ...   # ❌
def __init__(self, repo: OrderRepo) -> None: ...           # ✅ OrderRepo is a Protocol
""",
        "DI003": """\
def checkout(cart: Cart, clock: Clock) -> Decision: ...      # ❌
def checkout(cart: Cart, now: datetime) -> Decision: ...     # ✅
""",
        "DI004": """\
class Handler:
    def log(self, event: Event) -> None:
        print(event)
class AuditHandler(Handler):                       # ❌ exists only to log elsewhere
    def log(self, event: Event) -> None:
        audit_file.write(str(event))

class Handler:                                     # ✅ the root picks where logs go
    def __init__(self, log: Callable[[Event], None]) -> None:
        self.log = log
""",
        "SUM001": """\
match status:
    case Status.ACTIVE: ...
    case _: ...                       # ❌

match status:
    case Status.ACTIVE: ...
    case Status.SUSPENDED: ...        # ✅ every case listed
""",
        "SUM002": """\
if isinstance(shape, Circle): ...
elif isinstance(shape, Square): ...   # ❌

if not isinstance(shape, Circle):     # ❌ every other shape gets 0
    return 0

match shape:
    case Circle(r): ...
    case Square(s): ...               # ✅
""",
        "SUM003": """\
def area(shape: ShapeBase) -> float:   # ❌ ShapeBase is an open base class
    match shape:
        case Circle(r): ...

type Shape = Circle | Square           # ✅ a closed union
def area(shape: Shape) -> float: ...
""",
        "SUM004": """\
class BaseHandler:                # ❌ OrderHandler inherits `handled`
    def __init__(self) -> None:
        self.handled = 0
class OrderHandler(BaseHandler): ...

class OrderHandler:               # ✅ holds a handler instead
    def __init__(self, handler: BaseHandler) -> None:
        self.handler = handler
""",
        "SUM005": """\
match result:      # ❌ `Failed` has no case
    case Ok(value=v):
        return v

match result:      # ✅
    case Ok(value=v):
        return v
    case Failed(reason=r):
        return default(r)
""",
        "SUM006": """\
@dataclass(frozen=True)
class Order:
    status: str                              # ❌ the code below dispatches on it
    status: Literal["open", "paid"]          # ✅

if order.status == "open": ...
elif order.status == "paid": ...
""",
        "SUM007": """\
@dataclass(frozen=True)
class Payment:                                       # ❌
    card: str | None = None
    iban: str | None = None

    def __post_init__(self) -> None:
        if (self.card is None) == (self.iban is None):
            raise ValueError("give a card or an IBAN")

type Payment = CardPayment | BankPayment             # ✅ each case has its fields required
""",
        "SUM008": """\
def handle(event: Event) -> str:                 # ❌ Event is a base class
    if isinstance(event, Placed): ...
    elif isinstance(event, Cancelled): ...

type Event = Placed | Cancelled                  # ✅
def handle(event: Event) -> str:
    match event:
        case Placed(): ...
        case Cancelled(): ...
""",
        "SUM009": """\
@dataclass(frozen=True)
class Result:                                    # ❌
    ok: bool
    value: int | None
    error: str | None

def parse(text: str) -> tuple[bool, int | None]: # ❌

type Result = Ok | Failed                        # ✅ Ok(value), Failed(error)
""",
        "SUM010": """\
def sync(dry_run: bool, force: bool) -> None:
    if dry_run and force:                # ❌ 3 valid states in a type that allows 4
        raise ValueError("pick one")

type Mode = Literal["normal", "dry_run", "force"]
def sync(mode: Mode) -> None: ...        # ✅
""",
        "SUM011": """\
if item["type"] == "keyboard": ...               # ❌
elif item["type"] == "mouse": ...

match parse_input(item):                         # ✅ KeyboardInput | MouseInput
    case KeyboardInput(key=key): ...
    case MouseInput(x=x, y=y): ...
""",
        "SUM012": """\
# shell
order = Order(status=payload["status"])  # the value enters here
# core
match order.status:                      # ❌ can hold any string
    case "open": ...
    case "paid": ...

order = Order(status=parse_status(payload["status"]))   # ✅ a Status from here on
""",
        "CAS001": """\
def grade(score: int) -> str:
    if score >= 50:
        return "pass"
    elif score >= 90:                    # ❌ every 90 already passed: wrong order
        return "distinction"
    return "fail"

if score >= 90: return "distinction"     # ✅ each branch gets some scores
elif score >= 50: return "pass"
""",
        "CAS002": """\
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
""",
        "CAS003": """\
if score < 50:
    status = "fail"
elif score > 50:
    status = "pass"                      # ❌ 50 leaves `status` as it was

def sign(x: int) -> int:
    if x < 0: return -1
    if x > 0: return 1
    return 0                             # ✅ the default is the point 0, on purpose
""",
        "CAS004": """\
Order(id=i, status="open")
replace(order, status="paid")
replace(order, status="refunded")

def label(order: Order) -> str:
    if order.status == "open":
        return "Awaiting payment"
    elif order.status == "paid":
        return "Paid"
    return "?"           # ❌ "refunded", set above, shows as "?"
""",
        "CAS005": """\
replace(order, status="cancelled")
if order.status == "canceled": ...       # ❌ the project writes "cancelled"
""",
        "CAS006": """\
if resp.status >= 400: raise ApiError(resp)
if resp.status > 400: retry(resp)        # ❌ 400 is an error but never retried

if resp.status >= 400: ...               # ✅ 400 and 500 are different states
if resp.status >= 500: ...
""",
        "INH001": """\
class Fast(Counter):
    def __init__(self, speed: int) -> None:      # ❌ Counter.__init__ sets self.count
        self.speed = speed

class Fast(Counter):
    def __init__(self, speed: int) -> None:      # ✅
        super().__init__()
        self.speed = speed
""",
        "INH002": """\
@dataclass(frozen=True)
class Event:
    at: int

class Opened(Event):                             # ❌ `by` is a class attribute
    by: str = "system"

@dataclass(frozen=True)
class Opened(Event):                             # ✅ `by` is a field
    by: str = "system"
""",
        "INH003": """\
class Html(Formatter):
    def heder(self) -> str: ...                  # ❌ Formatter.header still runs

class Html(Formatter):
    @override
    def header(self) -> str: ...                 # ✅
""",
        "INH004": """\
class Store(ABC):
    @abstractmethod
    def load(self, key: str) -> str | None: ...
    def get(self, key: str, default: str) -> str: ...

class Cached(Store):
    def get(self, key: str, default: str) -> str: ...   # ❌ replaces logic Store relies on

class Store(ABC):
    @final
    def get(self, key: str, default: str) -> str: ...   # ✅ subclasses implement `load`
""",
        "INH005": """\
class Plugin:                                     # ❌ nothing enforces `run`
    @abstractmethod
    def run(self) -> None: ...

class Plugin(ABC):                                # ✅
    @abstractmethod
    def run(self) -> None: ...
""",
        "INH006": """\
class Square(Shape):                              # ❌ no `name`, no subclass
    def area(self) -> float: ...

class Square(Shape):                              # ✅
    def area(self) -> float: ...
    def name(self) -> str: ...
""",
        "ERR001": """\
try:
    ...
except Exception:    # ❌
    ...
""",
        "ERR002": """\
def withdraw(acct: Account, amt: Money) -> Account:
    if amt > acct.balance:
        raise InsufficientFunds()                    # ❌

def withdraw(acct: Account, amt: Money) -> Withdrawn | Insufficient:
    ...                                              # ✅
""",
        "ERR003": """\
try:
    import orjson as json      # ❌
except ImportError:
    import json
""",
        "ERR004": """\
except Exception:                 # ❌ in the shell
    logger.error("failed")
except httpx.TimeoutException:    # ✅
except Exception:                 # ✅ the traceback is logged
    logger.exception("could not apply %s", item)
""",
        "ERR005": """\
port = settings["port"]              # ❌ KeyError
port = settings.get("port", 8080)    # ✅
first = next(rows)                   # ❌ StopIteration
first = next(rows, None)             # ✅ and handle None
""",
        "PAR001": """\
pool.submit(sync_inventory, db)            # ❌ impure
pool.map(score_order, orders)              # ✅ score_order is a core function
await asyncio.to_thread(load_config, path) # ✅ I/O, off the loop
await asyncio.to_thread(remember, key)     # ❌ adds to a module-level cache
pool.submit(counter.add)                   # ❌ changes `counter`
""",
        "PAR002": """\
pool.submit(score_all, orders_list)           # ❌ a list
pool.submit(score_all, tuple(orders_list))    # ✅
""",
        "PAR003": """\
def bump(key: str) -> None:
    with threading.Lock():              # ❌ a new lock on each call
        COUNTS[key] += 1

class Counter:
    def __init__(self) -> None:
        self._lock = threading.Lock()   # ✅ one lock for every call on this counter
""",
        "RES001": """\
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
""",
        "RES002": """\
lock.acquire()                      # ❌
try:
    ...
finally:
    lock.release()                  # ❌

with lock:                          # ✅
    ...
""",
        "RES003": """\
class Client:                       # ❌ has close(), but no __enter__
    def close(self) -> None: ...

class Client:                       # ✅
    def close(self) -> None: ...
    def __enter__(self) -> Self:
        return self
    def __exit__(self, *exc: object) -> None:
        self.close()
""",
        "RES004": """\
asyncio.create_task(notify(user))           # ❌ dropped
task = asyncio.create_task(fetch(url))      # ❌ keeps running if `other` fails
result = await other
page = await task

async with asyncio.TaskGroup() as tg:       # ✅ waits for both, cancels on failure
    task = tg.create_task(fetch(url))
    result = await other
page = task.result()
""",
        "RES005": """\
Thread(target=poll).start()                # ❌ errors unseen, exit waits for it
with ThreadPoolExecutor() as pool:         # ✅ waits for the work, raises its errors
    pool.submit(poll)
""",
        "RES006": """\
async for row in stream_rows(conn):        # ❌ `return` leaves the connection busy
    return row

async with contextlib.aclosing(stream_rows(conn)) as rows:   # ✅ closed on the way out
    async for row in rows:
        return row
""",
        "RES007": """\
def __del__(self) -> None:                 # ❌
    self.conn.close()
""",
        "USE001": """\
name.strip()                    # ❌
replace(order, paid=True)       # ❌ builds a new order and drops it
name = name.strip()             # ✅
""",
        "USE002": """\
withdraw(account, amount)             # ❌ Insufficient is ignored
match withdraw(account, amount):      # ✅
    case Withdrawn(balance=b): ...
    case Insufficient(short=s): ...
""",
        "USE003": """\
rows = map(parse, lines)
count = len(list(rows))
for row in rows: ...                 # ❌ empty: list() used it up
rows = [parse(line) for line in lines]   # ✅ a list can be read twice
""",
        "AIO001": """\
async def handler(request: Request) -> Response:
    config = load_config()                          # ❌ load_config → open()
    config = await asyncio.to_thread(load_config)   # ✅
""",
        "AIO002": """\
with self._lock:                 # ❌ threading.Lock
    data = await fetch()
async with self._lock:           # ✅ asyncio.Lock
    data = await fetch()
""",
        "TST001": """\
def test_checkout(mocker): ...                    # ❌

def test_checkout() -> None:                      # ✅
    assert checkout(cart, prices, user, NOW) == Approved(expected)
""",
        "SUP001": """\
x = vendor.f(y)  # purist: allow[EFF002] reason="vendored, pure, not annotated"   ✅
x = vendor.f(y)  # purist: allow                                                 ❌
""",
        "SUP002": """\
x = f(y)  # purist: allow[EFF02] reason="vendored"    ❌ no such rule
x = f(y)  # purist: allow[EFF002] reason="vendored"   ✅
""",
    }
)
"""Code that breaks the rule, marked ❌, and the fix, marked ✅."""
