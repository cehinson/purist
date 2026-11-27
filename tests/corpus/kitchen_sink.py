"""Crash corpus: as many Python constructs as possible, written to stress strictpy.

This file is test data. It must parse, but it is not linted or type-checked, and much of
it breaks strictpy's rules on purpose. Add a construct here whenever strictpy crashes on
real code.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import functools
import os
import sys
import typing
from collections import Counter, defaultdict, deque
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import (
    Annotated,
    ClassVar,
    Concatenate,
    Final,
    Literal,
    NamedTuple,
    NewType,
    ParamSpec,
    Protocol,
    TypedDict,
    TypeVar,
    TypeVarTuple,
    assert_never,
    final,
    overload,
)

from . import sibling  # relative import from a module that may not exist
from os.path import *  # star import

P = ParamSpec("P")
Ts = TypeVarTuple("Ts")
T = TypeVar("T")
UserId = NewType("UserId", int)

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None
type Tree[T] = tuple[T, tuple[Tree[T], ...]]
type Pair[A, B] = tuple[A, B]
type Handler = Callable[[int], Json]

CACHE: dict[str, int] = {}
NAMES = ["α", "β", "γ"]
ÜMLAUT_KONSTANTE: Final = "äöü → ∑"
counter = Counter("hello")
client = os.environ.get("CLIENT", "none")
print("import-time side effect")
CACHE["x"] = 1
del CACHE["x"]

if sys.version_info >= (3, 12):
    VERSIONED: Final = 1
else:
    VERSIONED = 0

try:
    import tomllib
except ImportError:
    tomllib = None  # type: ignore[assignment]


class Color(enum.Enum):
    RED = enum.auto()
    GREEN = enum.auto()

    @property
    def label(self) -> str:
        return self.name.lower()


class Flags(enum.IntFlag):
    A = 1
    B = 2


class Point(NamedTuple):
    x: int
    y: int = 0
    tags: list[str] = []


class Movie(TypedDict, total=False):
    title: str
    year: int


class Readable(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Order:
    id: UserId
    items: tuple[str, ...] = ()
    extra: dict[str, Json] = field(default_factory=dict)
    total: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "total", len(self.items))
        if self.total < 0:
            raise ValueError("negative")

    def rename(self) -> Order:
        object.__setattr__(self, "id", UserId(0))
        super().__setattr__("id", UserId(1))
        return dataclasses.replace(self, items=())


@dataclass
class Mutable:
    values: list[int] = field(default_factory=list)


class Base:
    registry: ClassVar[dict[str, type]] = {}

    def __init_subclass__(cls, /, key: str = "", **kwargs: object) -> None:
        super().__init_subclass__()
        Base.registry[key] = cls

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Base)

    def __hash__(self) -> int:
        return 0


class Child(Base, key="child"):
    class Inner:
        class Deeper:
            value = [1, 2, 3]

    def method(self, *args: int, **kwargs: str) -> Iterator[int]:
        yield from args
        yield sum(args)

    @staticmethod
    def static(x: int) -> int:
        return x

    @classmethod
    def build(cls) -> Child:
        return cls()

    @functools.cached_property
    def lazy(self) -> list[int]:
        return []


class Meta(type):
    def __new__(mcs, name: str, bases: tuple[type, ...], ns: dict[str, object]) -> Meta:
        return super().__new__(mcs, name, bases, ns)


class WithMeta(metaclass=Meta):
    pass


class Generic[T]:
    def __init__(self, item: T) -> None:
        self.item = item

    def get[U](self, default: U) -> T | U:
        return self.item or default


@overload
def parse(value: str) -> int: ...
@overload
def parse(value: bytes) -> int: ...
def parse(value: str | bytes) -> int:
    return len(value)


def decorator[**Q, R](fn: Callable[Q, R]) -> Callable[Q, R]:
    @functools.wraps(fn)
    def wrapper(*args: Q.args, **kwargs: Q.kwargs) -> R:
        return fn(*args, **kwargs)

    return wrapper


def with_concat(fn: Callable[Concatenate[int, P], T]) -> Callable[P, T]:
    def inner(*args: P.args, **kwargs: P.kwargs) -> T:
        return fn(1, *args, **kwargs)

    return inner


def variadic(*args: *Ts) -> tuple[*Ts]:
    return args


@decorator
def everything(
    a: int,
    /,
    b: Annotated[str, "meta"] = "x",
    *rest: float,
    c: Literal["x", "y"] = "x",
    d: Sequence[list[int]] | None = None,
    **kw: Mapping[str, object],
) -> list[int]:
    global CACHE
    out: list[int] = []
    counter = 0

    def nested() -> int:
        nonlocal counter
        counter += 1
        return counter

    lam = lambda y, *z, w=1, **v: [y, *z, w]  # noqa: E731
    if (n := len(rest)) > 2 and not b or c == "y":
        out.append(n)
    elif a is None:
        pass
    else:
        out += [i for i in range(a) if i % 2 for _ in range(2)]
    for i, (j, *k) in enumerate([(1, 2, 3)]):
        if i:
            continue
        out.extend(k)
    else:
        out.insert(0, -1)
    while out:
        out.pop()
        if len(out) > 10:
            break
    else:
        out.append(0)
    with open(os.devnull) as f, open(os.devnull) as g:
        f.read()
        g.read()
    try:
        1 / 0
    except (ZeroDivisionError, ValueError) as error:
        out.append(len(str(error)))
    except Exception:
        raise
    else:
        out.reverse()
    finally:
        out.sort()
    try:
        raise ExceptionGroup("many", [ValueError(1), TypeError(2)])
    except* ValueError:
        pass
    except* TypeError as group:
        out.append(len(group.exceptions))
    assert out is not None, "message"
    del lam
    d = {k: v for k, v in zip("ab", (1, 2))} | {"c": 3}
    s = {x for x in "abc"}
    g = (x for x in range(3))
    text = f"{a!r:>{10}} {b=} {'nested ' f'{c}'} {datetime.now():%Y}"
    bits = a << 2 | a >> 1 & ~a ^ a
    m = [[1, 2], [3, 4]][0][1:]
    sl = out[::2]
    chained = 1 < a <= 3 != 4
    cond = a if a else -a
    starred = [*out, *s]
    out[0:1] = [9]
    out[0] += 1
    kw["x"] = {}
    return [len(text), bits, len(m), len(sl), chained, cond, len(starred), len(d), len(g)]


def matcher(value: object, color: Color, shape: Point | Order) -> str:
    match value:
        case None | True | False:
            return "const"
        case 1 | 2.5 | -3 | 1j | "s" | b"b":
            return "literal"
        case [1, 2, *rest]:
            return f"seq {rest}"
        case {"k": v, **others}:
            return f"map {v} {others}"
        case Point(x=0, y=y) if y > 0:
            return "point"
        case Point(1, _) as p:
            return str(p)
        case str() | bytes() as text:
            return str(text)
        case Color.RED:
            return "red"
        case [_, [_, (a | a)]]:
            return "nested"
        case _:
            pass
    match color:
        case Color.RED:
            return "r"
        case Color.GREEN:
            return "g"
        case _:
            assert_never(color)
    match shape:
        case Point():
            return "p"
        case other:
            return str(other)


def unreachable_class(value: int) -> None:
    # mypy never analyzes a class in unreachable code; its TypeInfo is a stub (crashed once).
    match value:
        case _:
            pass
        case _:

            class Orphan:
                x = 1


async def agen() -> AsyncIterator[int]:
    for i in range(3):
        yield i
        await asyncio.sleep(0)


async def consumer() -> list[int]:
    async with asyncio.timeout(1):
        values = [x async for x in agen() if x]
        async for item in agen():
            values.append(item)
        results = await asyncio.gather(*(asyncio.sleep(0, i) for i in range(2)))
        return values + list(results)


def threads(rows: list[int]) -> None:
    with ThreadPoolExecutor() as pool:
        pool.submit(print, rows)
        list(pool.map(str, [rows]))
    asyncio.run(consumer())


def generators() -> Iterator[list[int]]:
    acc: list[int] = []
    yield acc
    x = yield
    acc.append(len(str(x)))
    return None


def recursion(n: int) -> int:
    return 1 if n <= 1 else n * recursion(n - 1)


def even(n: int) -> bool:
    return n == 0 or odd(n - 1)


def odd(n: int) -> bool:
    return n != 0 and even(n - 1)


def unannotated(a, b=[], *c, **d):
    return a, b, c, d


def deque_and_defaults() -> tuple[deque[int], defaultdict[str, list[int]]]:
    return deque([1]), defaultdict(list)


def typing_module_usage() -> typing.Any:
    return typing.cast(typing.Any, 1)


if __name__ == "__main__":
    everything(1)
