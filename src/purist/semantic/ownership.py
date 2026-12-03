"""Who owns a value, layer by layer. Core.

A value a function works with is made of layers: a list is one layer, the objects in it
the next. The function may have built some outer layers itself (`[self.head]` is a new
list around `self`'s object); everything under those belongs to someone else. An `Owner`
says whose the value is (`base`) and how many outer layers are new (`Layers`).

Changing a value changes its base's object only when no outer layer is new:

    self.x                    base self, 0 new layers   → `self.x.y = 1` changes self
    c = copy.copy(self.x)     base self, 1 new layer    → `c.y = 1` changes only the copy
    c.y                       base self, 0 new layers   → `c.y.z = 1` changes self
    nodes = [self.head]       base self, 1 new layer    → `nodes[0].v = 1` changes self

A value that comes from a call to a project function is owned by that call's `Result`
until the callee's `Returns` are known (`resolve`), since the callee may be in another file.

Precision first: whenever the parts of a value have different owners, or purist can't
tell, the value counts as the function's own. That can hide a change, never invent one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, TypeGuard, final

LIMIT: Final = 8
"""Beyond this many new layers a value counts as the function's own (it bounds loops like
`x = [x]`)."""


class Held(Enum):
    """Bases that aren't parameters or call results."""

    OWN = "own"
    """Made by the function, all the way down: literals, `copy.deepcopy`, unknown calls."""
    SHARED = "shared"
    """A module-level object, a class, an imported module: it outlives the call."""
    IMMUTABLE = "immutable"
    """`None`, a number, a string: nothing can change it, so it never decides an owner."""


class Binds(Enum):
    """How a call's arguments line up with a callee's parameters."""

    FUNCTION = "function"
    """A plain function or staticmethod: argument i is parameter i."""
    INSTANCE = "instance"
    """A method on an instance: `obj.m(a)` binds `obj` to parameter 0."""
    CLASS = "class"
    """A classmethod: parameter 0 is the class."""


@final
@dataclass(frozen=True, slots=True)
class Layers:
    """How many outer layers of a value are new, given how many the value it came from
    had: `max(inner + shift, floor)`. Composes, so a chain of steps is one `Layers`."""

    shift: int = 0
    floor: int = 0

    def inside(self) -> Layers:
        """One layer in: `x.attr`, `x[i]`, `for v in x`."""
        return Layers(self.shift - 1, max(self.floor - 1, 0))

    def wrapped(self) -> Layers:
        """One new layer around: `[x]`, `(x,)`, `{k: x}`."""
        return Layers(self.shift + 1, self.floor + 1)

    def copied(self) -> Layers:
        """A new outer layer over the same contents: `list(x)`, `copy.copy(x)`, `x[:]`."""
        return Layers(self.shift, max(self.floor, 1))

    def then(self, after: Layers) -> Layers:
        """These steps, then `after`'s."""
        return Layers(self.shift + after.shift, max(self.floor + after.shift, after.floor))

    def at(self, inner: int) -> int:
        """New layers, for a value that came from one with `inner` new layers."""
        return max(inner + self.shift, self.floor)

    def join(self, other: Layers) -> Layers:
        """The fresher of the two at every depth: a value that may be either."""
        return Layers(max(self.shift, other.shift), max(self.floor, other.floor))


SAME: Final = Layers()


@final
@dataclass(frozen=True, slots=True)
class Parameter:
    """A parameter of the function whose values are being described."""

    name: str
    position: int | None
    """In the parameter list (self is 0); None for keyword-only and `*args`."""
    is_self: bool = False
    outer: bool = True
    """The function's own parameter; False for a nested function's or a lambda's."""
    variadic: bool = False
    """`*args` in a signature: every positional argument from `position` on."""


@final
@dataclass(frozen=True, slots=True)
class Operands:
    """What a call passes: the owners of its receiver and arguments."""

    receiver: Owner | None = None
    """For `obj.m(...)`, `obj`'s owner (a class for a classmethod or `Class.m(obj)`)."""
    through_class: bool = False
    """`Class.m(obj, ...)`: the receiver is a class, and the object is the first argument."""
    args: tuple[Owner, ...] | None = ()
    """Positional arguments; None when a `*xs` argument hides the positions."""
    keywords: tuple[tuple[str, Owner], ...] = ()


@final
@dataclass(frozen=True, slots=True)
class Result:
    """What a call to a project function returned, before its `Returns` are known."""

    callee: str
    operands: Operands


type Base = Held | Parameter | Result


@final
@dataclass(frozen=True, slots=True)
class Owner:
    """Whose a value is: `base`'s, under `layers` new ones."""

    base: Base
    layers: Layers = SAME

    def inside(self) -> Owner:
        return _owner(self.base, self.layers.inside())

    def wrapped(self) -> Owner:
        return _owner(self.base, self.layers.wrapped())

    def copied(self) -> Owner:
        return _owner(self.base, self.layers.copied())

    def then(self, after: Layers) -> Owner:
        return _owner(self.base, self.layers.then(after))

    def changed(self) -> Held | Parameter | None:
        """Whose object changes when this value is changed in place: its base's, if no
        outer layer is new and the base is known (a call's result must be resolved first)."""
        if self.layers.at(0) != 0:
            return None
        match self.base:
            case Held.SHARED | Parameter():
                return self.base
            case Held.OWN | Held.IMMUTABLE | Result():
                return None


def is_call_result(owner: Owner | None) -> TypeGuard[Owner]:
    """Whether `owner` is what a call to a project function returned."""
    if owner is None:
        return False
    match owner.base:
        case Result():
            return True
        case Held() | Parameter():
            return False


OWN: Final = Owner(Held.OWN)
SHARED: Final = Owner(Held.SHARED)
IMMUTABLE: Final = Owner(Held.IMMUTABLE)


def _owner(base: Base, layers: Layers) -> Owner:
    if base in {Held.OWN, Held.IMMUTABLE}:
        return Owner(base)
    if layers.shift > LIMIT or layers.floor > LIMIT:
        return OWN
    return Owner(base, layers)


def join(owners: Iterable[Owner]) -> Owner:
    """The owner of a value that may be any of these: their common base with the freshest
    layers, or the function's own when the bases differ. Immutable values don't count; if
    there is nothing else, the value is immutable."""
    found = IMMUTABLE
    for owner in owners:
        if owner.base is Held.IMMUTABLE:
            continue
        if found.base is Held.IMMUTABLE:
            found = owner
        elif found.base != owner.base:
            return OWN
        else:
            found = Owner(found.base, found.layers.join(owner.layers))
    return found


@final
@dataclass(frozen=True, slots=True)
class Returns:
    """What a function's result is made of, relative to its parameters: each source is a
    parameter (or shared state, or a call's result) and the steps taken from it. A function
    whose result may be a new value has no `Returns` (None)."""

    sources: tuple[Owner, ...]
    binds: Binds = Binds.FUNCTION
    positional: tuple[int, int | None] = (0, None)
    """How many positional arguments a call to it takes, counting a bound receiver: at
    least, and at most (None: any number). Picks among a library function's overloads."""

    @property
    def pending(self) -> bool:
        """Some source is a project call's result, not yet resolved."""
        return any(isinstance(source.base, Result) for source in self.sources)

    def takes(self, operands: Operands) -> bool:
        """Whether a call passing `operands` can be a call to this signature."""
        if operands.args is None:
            return True
        bound = self.binds is not Binds.FUNCTION and not operands.through_class
        given = len(operands.args) + (1 if bound else 0)
        least, most = self.positional
        return least <= given and (most is None or given <= most)


NOTHING: Final = Returns(())


def returned(owners: Iterable[Owner], binds: Binds) -> Returns | None:
    """The `Returns` of a function whose `return` statements give these owners."""
    sources: list[Owner] = []
    for owner in owners:
        match owner.base:
            case Held.OWN:
                return None
            case Held.IMMUTABLE:
                pass
            case Parameter(outer=False):
                return None  # a nested function's parameter: nothing the caller passes
            case Held.SHARED | Parameter() | Result():
                if owner not in sources:
                    sources.append(owner)
    return Returns(tuple(sources), binds) if sources else None


def apply(returns: Returns | None, operands: Operands) -> Owner:
    """The owner of what a call returns, from the callee's `Returns` and what it passed."""
    if returns is None:
        return OWN
    found: list[Owner] = []
    for source in returns.sources:
        match source.base:
            case Parameter() as parameter:
                given = _operand(parameter, operands, returns.binds)
                if given is None:
                    continue  # not passed: its default, which the callee owns
                found.append(given.then(source.layers))
            case Held.SHARED:
                found.append(source)
            case Held.OWN | Held.IMMUTABLE | Result():
                return OWN  # still pending: can't be told yet
    if not found:
        return OWN
    return join(found)


def apply_any(alternatives: Iterable[Returns], operands: Operands) -> Owner:
    """The owner of what a call returns, for a callee with several signatures (overloads):
    joined over those the call can be one of."""
    fitting = tuple(returns for returns in alternatives if returns.takes(operands))
    return join(apply(returns, operands) for returns in fitting) if fitting else OWN


def _operand(parameter: Parameter, operands: Operands, binds: Binds) -> Owner | None:
    """The owner of what a call passes for `parameter`, if anything."""
    position = parameter.position
    args = operands.args
    if position is not None and args is not None:
        if binds is Binds.INSTANCE and not operands.through_class:
            if position == 0:
                return operands.receiver
            position -= 1
        elif binds is Binds.CLASS:
            if position == 0:
                return SHARED
            position -= 1
        if parameter.variadic:
            return join(args[position:]) if args[position:] else None
        if position < len(args):
            return args[position]
    elif position is not None:
        return OWN  # `*xs` hides which argument it is
    return next((owner for name, owner in operands.keywords if name == parameter.name), None)


def resolve(owner: Owner, summaries: Mapping[str, Returns | None]) -> Owner:
    """`owner` with any project call's result replaced by what that call returns, once the
    callees' `Returns` are known (`resolve_returns`). Unknown callees return new values."""
    match owner.base:
        case Result(callee=callee, operands=operands):
            given = Operands(
                receiver=None
                if operands.receiver is None
                else resolve(operands.receiver, summaries),
                through_class=operands.through_class,
                args=None
                if operands.args is None
                else tuple(resolve(arg, summaries) for arg in operands.args),
                keywords=tuple((name, resolve(o, summaries)) for name, o in operands.keywords),
            )
            return apply(summaries.get(callee), given).then(owner.layers)
        case Held() | Parameter():
            return owner


def resolve_returns(
    summaries: Mapping[str, Returns | None],
) -> MappingProxyType[str, Returns | None]:
    """Each function's `Returns` with the project calls it returns resolved, as far as they
    can be. A source that stays pending (recursion) makes the result count as new."""
    found = dict(summaries)
    pending = {name for name, returns in found.items() if returns is not None and returns.pending}
    while pending:  # each round resolves the functions whose callees are all resolved
        ready = {
            name
            for name in pending
            if not any(_waits_on(source, pending) for source in (found[name] or NOTHING).sources)
        }
        if not ready:
            break
        for name in ready:
            returns = found[name]
            assert returns is not None  # only pending summaries are in `pending`
            found[name] = returned(
                (resolve(source, found) for source in returns.sources), returns.binds
            )
        pending -= ready
    for name in pending:
        found[name] = None
    return MappingProxyType(found)


def _waits_on(source: Owner, pending: AbstractSet[str]) -> bool:
    return isinstance(source.base, Result) and source.base.callee in pending
