"""Purity inference over the project's call graph. Core.

Every analyzed function gets a verdict:

- `Pure`: no direct effects, and every callee is pure.
- `Impure`: a direct effect, or a call to something impure. `via` links to the callee
  that made it impure, so the full reason chain can be shown.
- `Unknown`: some callee can't be judged (no type information, or a first-party function
  outside the files being checked). Rules never report Unknown, so missing information
  can only hide a problem, never invent one.

Verdicts spread from callees to callers until nothing changes. This handles recursion
without a separate strongly-connected-components pass.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, final

from purist.config.model import is_within
from purist.model.diagnostics import Span
from purist.semantic.allowlist import Allowlist
from purist.semantic.modules import (
    AMBIENT_MODULES,
    ASYNC_SUBMODULES,
    BLOCKING_MODULES,
    SHARED_BY_DESIGN,
)
from purist.semantic.ownership import (
    Held,
    Owner,
    Parameter,
    Returns,
    resolve,
    resolve_returns,
)

WRAPPER: Final = "<wrapper>"
"""The last part of a decorator's wrapper node. `app.retry.<wrapper>` holds the functions
`retry` returns, which run each time a function decorated with `@retry` is called;
`app.retry.<wrapper>.<wrapper>` holds what those return in turn, for `@retry(times=3)`."""


@final
@dataclass(frozen=True, slots=True)
class Effect:
    """Something a function does directly: print, mutate a parameter, use `global`, ..."""

    what: str
    span: Span
    is_io: bool = False
    """Reaches outside the program: files, the clock, the process (`effects.IO_CALLS`).
    Mutating an argument, `global`, `await` and `print()` are effects, but not I/O."""
    blocks: bool = False
    """Waits on the outside world, so it stalls an event loop (`effects.BLOCKING_CALLS`):
    `open()` does, reading the clock doesn't."""
    outputs: bool = False
    """Writes to the console or the warnings system: `print()`, `warnings.warn()`."""
    shares: bool = False
    """Changes state that outlives the call and other code can reach: a module-level
    value, a class attribute, an imported module's state, a `global` or `nonlocal`. Work
    in another thread that does this races with whatever else reads it."""


@final
@dataclass(frozen=True, slots=True)
class CallSite:
    """A call in a function body. `callee` is None when its target is not known."""

    callee: str | None
    shown: str
    span: Span
    receiver: Receiver | None = None
    """For a method call, whose object it runs on; None for a value the function made
    itself, or a call that isn't on an object."""
    result_receiver: Owner | None = None
    """For a method call on what a project function returned (`store.find(k).relabel()`),
    that value's owner: `receiver` is known once the callee's `Returns` are."""


@final
@dataclass(frozen=True, slots=True)
class ResultChange:
    """A change to a value a project function returned (`store.find(k).name = x`): whose
    object it changes is known once the callee's `Returns` are."""

    owner: Owner
    what: str
    """"changes `item`"."""
    span: Span


class Receiver(Enum):
    """Whose object a method call runs on, as seen from the calling function."""

    SELF = "self"
    """The caller's own `self` (or something inside it)."""
    PARAMETER = "parameter"
    """An object the caller was given."""
    SHARED = "shared"
    """A module-level object, a class, or an imported module's state: it outlives the call."""


def receiver_for(owner: Owner) -> Receiver | None:
    """Whose object changing a value with this owner changes, as seen from the function:
    None for its own values, and for a call's result that isn't resolved yet."""
    match owner.changed():
        case Parameter(is_self=True):
            return Receiver.SELF
        case Parameter():
            return Receiver.PARAMETER
        case Held.SHARED:
            return Receiver.SHARED
        case Held.OWN | Held.IMMUTABLE | None:
            return None


def changes_parameter(owner: Owner) -> bool:
    """Changing a value with this owner changes an object the function's caller passed
    (not `self`, and not one passed to a nested function)."""
    changed = owner.changed()
    return isinstance(changed, Parameter) and changed.outer and not changed.is_self


@final
@dataclass(frozen=True, slots=True)
class FunctionNode:
    """One function in the call graph."""

    fullname: str
    span: Span
    effects: tuple[Effect, ...]
    calls: tuple[CallSite, ...]
    is_instance_method: bool = False
    """A method that runs on an instance: not a staticmethod or classmethod."""
    is_async: bool = False
    raises: bool = False
    """Raises or asserts: it may be called to check something rather than for its result.
    (What it changes is an effect, or `changes_self`.)"""
    changes_self: bool = False
    """A method that changes its own object (`self.n += 1`, `self.items.append(x)`). Not an
    effect by itself: it is one for a caller whose object that is not its own."""
    returns: Returns | None = None
    """What its result is made of, relative to its parameters; None for a new value."""
    result_changes: tuple[ResultChange, ...] = ()
    """Changes to values project calls returned, judged in `build_purity_table`."""
    cleans_up: bool = False
    """An async generator with a `yield` inside `with`, `async with` or `try`/`finally`:
    leaving its loop early puts that cleanup off until garbage collection."""


def spread_to_callers[T](
    functions: Iterable[FunctionNode],
    seeds: Mapping[str, T],
    extend: Callable[[FunctionNode, CallSite, str, T], T],
    follows: Callable[[CallSite], bool] = lambda _: True,
) -> MappingProxyType[str, T]:
    """The seeds, and every function that reaches one through calls `follows` accepts.

    Each caller's value is `extend(caller, call, callee, callee's value)`, for its first
    call (in source order) on a shortest chain to a seed, so reason chains are as short as
    they can be. Breadth first over a reverse call index: one pass over the graph, however
    deep the chains. Every property that spreads from callees to callers (purity, I/O,
    blocking, raising, changing `self`) goes through here.
    """
    nodes = tuple(functions)
    callers: dict[str, list[FunctionNode]] = {}
    for node in nodes:
        for call in node.calls:
            if call.callee is not None and follows(call):
                callers.setdefault(call.callee, []).append(node)
    found = dict(seeds)
    depth = dict.fromkeys(seeds, 0)
    frontier = tuple(seeds)
    level = 0
    while frontier:  # local mutation: one call level per round
        level += 1
        reached: list[str] = []
        for callee in frontier:
            for caller in callers.get(callee, ()):
                if caller.fullname in found:
                    continue
                # The first call to a function reached before this level; there is one,
                # the call to `callee`.
                call = next(
                    c
                    for c in caller.calls
                    if c.callee is not None and follows(c) and depth.get(c.callee, level) < level
                )
                via = call.callee or callee
                found[caller.fullname] = extend(caller, call, via, found[via])
                depth[caller.fullname] = level
                reached.append(caller.fullname)
        frontier = tuple(reached)
    return MappingProxyType(found)


def methods_changing_self(functions: Iterable[FunctionNode]) -> frozenset[str]:
    """The methods that change their own object, directly or by calling such a method on
    `self` (`self.reset()`). A constructor counts too, but is called as `Tree()`: no
    receiver changes."""
    nodes = tuple(functions)
    found = spread_to_callers(
        nodes,
        {node.fullname: None for node in nodes if node.changes_self},
        lambda _caller, _call, _callee, _value: None,
        follows=lambda call: call.receiver is Receiver.SELF,
    )
    return frozenset(found)


def raising_functions(functions: Iterable[FunctionNode]) -> frozenset[str]:
    """The functions that raise or assert, themselves or through a callee: a function that
    calls the helper that raises is a check too (`PurityTable.checking`)."""
    nodes = tuple(functions)
    found = spread_to_callers(
        nodes,
        {node.fullname: None for node in nodes if node.raises},
        lambda _caller, _call, _callee, _value: None,
    )
    return frozenset(found)


def with_receiver_effects(
    functions: Iterable[FunctionNode], changing: frozenset[str]
) -> tuple[FunctionNode, ...]:
    """The functions, with an effect for each call to a `changing` method on an object
    the caller doesn't own: `tree.relabel()` on a parameter, `REGISTRY.add(x)` on a
    module global. On `self` it makes the caller a changing method instead; on an object
    the function made itself it is no effect."""
    return tuple(_with_changes(node, changing) for node in functions)


def _with_changes(node: FunctionNode, changing: frozenset[str]) -> FunctionNode:
    added = tuple(
        Effect(
            f"calls `{call.shown}()`, which changes {_whose(call.receiver)}",
            call.span,
            shares=call.receiver is Receiver.SHARED,
        )
        for call in node.calls
        if call.callee in changing and call.receiver in {Receiver.PARAMETER, Receiver.SHARED}
    )
    if not added:
        return node
    return dataclasses.replace(node, effects=(*node.effects, *added))


def _whose(receiver: Receiver | None) -> str:
    return "an object it was given" if receiver is Receiver.PARAMETER else "shared state"


@final
@dataclass(frozen=True, slots=True)
class Pure:
    """No effects, directly or through callees."""


@final
@dataclass(frozen=True, slots=True)
class Impure:
    """Has an effect, directly or through `via`."""

    reason: str
    span: Span
    via: str | None = None


@final
@dataclass(frozen=True, slots=True)
class Unknown:
    """Can't be judged with the information available."""

    reason: str
    span: Span
    via: str | None = None


type Verdict = Pure | Impure | Unknown

PURE: Final = Pure()


def is_impure(verdict: Verdict | None) -> bool:
    """Whether `verdict` says impure."""
    match verdict:
        case Impure():
            return True
        case Pure() | Unknown() | None:
            return False


def is_pure(verdict: Verdict | None) -> bool:
    """Whether `verdict` says pure: not impure, and not unknown."""
    match verdict:
        case Pure():
            return True
        case Impure() | Unknown() | None:
            return False


def infer_purity(
    functions: Iterable[FunctionNode], allowlist: Allowlist, first_party: frozenset[str]
) -> MappingProxyType[str, Verdict]:
    """A verdict for every function in the graph.

    Impure spreads first, to every caller. Unknown then spreads to the callers that are
    still not impure: Impure beats Unknown beats Pure.
    """
    nodes = {node.fullname: node for node in functions}
    local = {
        name: _local_verdict(node, nodes, allowlist, first_party) for name, node in nodes.items()
    }
    impure = spread_to_callers(
        nodes.values(),
        {name: v for name, v in local.items() if isinstance(v, Impure)},
        lambda _caller, call, callee, _value: Impure(
            f"calls `{_short(callee)}`", call.span, via=callee
        ),
    )
    unknown = spread_to_callers(
        (node for name, node in nodes.items() if name not in impure),
        {name: v for name, v in local.items() if isinstance(v, Unknown) and name not in impure},
        lambda _caller, call, callee, _value: Unknown(
            f"calls `{_short(callee)}`", call.span, via=callee
        ),
    )
    return MappingProxyType({name: impure.get(name) or unknown.get(name) or PURE for name in nodes})


@final
@dataclass(frozen=True, slots=True)
class IoPath:
    """How a function does I/O (or has another effect that spreads to its callers, like
    changing shared state): the call chain from it to the effect, and what that is."""

    names: tuple[str, ...]
    """The function first, then each callee down to the one that does the I/O."""
    what: str
    """"calls `socket.create_connection`"."""

    def shown(self) -> str:
        """ "`Listener.run` → `Listener._connect`: calls `socket.create_connection`"."""
        return f"{' → '.join(f'`{_short(n)}`' for n in self.names)}: {self.what}"


def io_functions(
    functions: Iterable[FunctionNode],
    allowlist: Allowlist,
    first_party: frozenset[str],
    io_modules: frozenset[str],
) -> MappingProxyType[str, IoPath]:
    """The functions that do I/O, directly or through a callee in the graph, each with the
    shortest call chain that shows it.

    Narrower than `Impure`, which also covers calls nothing is known about. A function does
    I/O if it has an I/O effect (`open()`, ...) or calls into a library module that exists
    for I/O (`io_modules`, except logging). Unknown library calls don't count, and neither
    do calls within the project: when checking httpx itself, `httpx` is just the project.
    Nor do locks, events and queues: they coordinate threads and tasks, without I/O.
    """
    modules = io_modules - AMBIENT_MODULES

    def into_io(callee: str) -> bool:
        return (
            not allowlist.allows(callee)
            and any(is_within(callee, m) for m in modules)
            and not any(is_within(callee, s) for s in SHARED_BY_DESIGN)
        )

    return _effect_paths(
        tuple(functions),
        lambda node: _direct_io(node, first_party, lambda e: e.is_io, into_io),
    )


def blocking_functions(
    functions: Iterable[FunctionNode], allowlist: Allowlist, first_party: frozenset[str]
) -> MappingProxyType[str, IoPath]:
    """The plain (not `async`) functions that wait on I/O, directly or through plain
    callees: what an `async def` must not call without handing it to a thread. Calling an
    `async def` only makes a coroutine, so async callees don't count."""
    plain = tuple(node for node in functions if not node.is_async)
    return _effect_paths(
        plain,
        lambda node: _direct_io(
            node, first_party, lambda e: e.blocks, lambda c: is_blocking_call(c, allowlist)
        ),
    )


def sharing_functions(functions: Iterable[FunctionNode]) -> MappingProxyType[str, IoPath]:
    """The functions that change shared state (`Effect.shares`), directly or through a
    callee in the graph, each with the shortest call chain that shows it.

    Narrower than `Impure`: I/O is not a change to shared state, and library calls don't
    count, since nothing is known about what they change."""
    return _effect_paths(
        tuple(functions),
        lambda node: next((effect.what for effect in node.effects if effect.shares), None),
    )


def outward_functions(
    functions: Iterable[FunctionNode],
    allowlist: Allowlist,
    first_party: frozenset[str],
    io_modules: frozenset[str],
) -> MappingProxyType[str, IoPath]:
    """The functions with an effect outside the call, directly or through a callee in the
    graph: I/O, output, logging, or a change to shared state. Being `async`, awaiting, and
    changing an argument don't count: they are effects only on the caller's terms."""

    def into_io(callee: str) -> bool:
        return not allowlist.allows(callee) and any(is_within(callee, m) for m in io_modules)

    return _effect_paths(
        tuple(functions),
        lambda node: _direct_io(
            node, first_party, lambda e: e.is_io or e.outputs or e.shares, into_io
        ),
    )


def is_blocking_call(callee: str, allowlist: Allowlist) -> bool:
    """A library call that waits on I/O: into `BLOCKING_MODULES`, but not their async APIs
    or what is known to be pure (building a `urllib.request.Request` sends nothing)."""
    return (
        any(is_within(callee, m) for m in BLOCKING_MODULES)
        and not any(is_within(callee, m) for m in ASYNC_SUBMODULES)
        and not allowlist.allows(callee)
    )


def _effect_paths(
    nodes: tuple[FunctionNode, ...], direct: Callable[[FunctionNode], str | None]
) -> MappingProxyType[str, IoPath]:
    """Each function with a `direct` effect, or a callee in `nodes` with one, and the
    shortest call chain to it."""
    seeds = {
        node.fullname: IoPath((node.fullname,), what)
        for node in nodes
        if (what := direct(node)) is not None
    }
    return spread_to_callers(
        nodes,
        seeds,
        lambda caller, _call, _callee, path: IoPath((caller.fullname, *path.names), path.what),
    )


def _direct_io(
    node: FunctionNode,
    first_party: frozenset[str],
    counts: Callable[[Effect], bool],
    into_io: Callable[[str], bool],
) -> str | None:
    """What `node` itself does that is I/O, if anything: an effect that `counts`, or a call
    to a library function `into_io` accepts."""
    effect = next((effect for effect in node.effects if counts(effect)), None)
    if effect is not None:
        return effect.what
    call = next(
        (
            call.callee
            for call in node.calls
            if call.callee is not None
            and call.callee.split(".", maxsplit=1)[0] not in first_party
            and into_io(call.callee)
        ),
        None,
    )
    return None if call is None else f"calls `{call}`"


@final
@dataclass(frozen=True, slots=True)
class PurityTable:
    """Verdicts for the project, plus what is needed to judge calls outside it."""

    verdicts: MappingProxyType[str, Verdict]
    allowlist: Allowlist
    first_party: frozenset[str]
    pure_zone_functions: frozenset[str] = frozenset()
    """Functions in core and kernel. Their own effects are reported where they happen."""
    ambient: PurityTable | None = None
    """The same project with ambient modules (logging) counted as pure: for judging work
    sent to threads, which may log. None means this table already is that."""
    io: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's functions that do I/O (`io_functions`)."""
    blocking: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's plain functions that wait on I/O (`blocking_functions`)."""
    sharing: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's functions that change shared state (`sharing_functions`)."""
    outward: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's functions with an effect outside the call (`outward_functions`)."""
    checking: frozenset[str] = frozenset()
    """The project's functions that raise or assert, themselves or through a callee: called
    for the check, perhaps, rather than for their result."""
    changing: frozenset[str] = frozenset()
    """The project's methods that change their own object (`methods_changing_self`)."""
    returns: MappingProxyType[str, Returns | None] = MappingProxyType({})
    """What each of the project's functions returns, relative to its parameters, with the
    project calls it returns resolved (`resolve_returns`)."""
    cleaning_generators: frozenset[str] = frozenset()
    """The project's async generators that clean up after a `yield` (`cleans_up`)."""

    def resolve(self, owner: Owner) -> Owner:
        """`owner`, with a project call's result replaced by what the call returns."""
        return resolve(owner, self.returns)

    @property
    def with_ambient(self) -> PurityTable:
        """The verdicts that let logging pass (see `ambient`)."""
        return self if self.ambient is None else self.ambient

    def of_call(self, site: CallSite) -> Verdict:
        """The verdict for one call site."""
        if site.callee is None:
            return Unknown(f"no type information for `{site.shown}`", site.span)
        callee = unwrap(site.callee, self.verdicts)
        if callee is None:
            return PURE
        return callee_verdict(callee, self.verdicts, self.allowlist, self.first_party, site.span)

    def explain(self, site: CallSite) -> str:
        """Why a call is impure: the callee's reason chain, or the call itself."""
        verdict = self.of_call(site)
        callee = None if site.callee is None else unwrap(site.callee, self.verdicts)
        if callee is not None and callee in self.verdicts:
            return reason_chain(callee, self.verdicts)
        match verdict:
            case Impure(reason=reason) | Unknown(reason=reason):
                return reason
            case Pure():
                return "pure"


def build_purity_table(
    functions: Iterable[FunctionNode],
    allowlist: Allowlist,
    first_party: frozenset[str],
    *,
    io_modules: frozenset[str],
    pure_zone_functions: frozenset[str],
) -> PurityTable:
    """Everything the graph rules need, worked out together from the project's functions.

    What each function returns is worked out first, so changes to values that project
    calls returned can be judged. Then calls that change a parameter's or shared object
    (`tree.relabel()`) become effects, so every property after that sees them.
    """
    given = resolve_wrappers(functions)
    returns = MappingProxyType(resolve_returns({node.fullname: node.returns for node in given}))
    raw = tuple(_with_results(node, returns) for node in given)
    changing = methods_changing_self(raw)
    nodes = with_receiver_effects(raw, changing)
    ambient_allowlist = dataclasses.replace(
        allowlist, prefixes=(*allowlist.prefixes, *(f"{m}." for m in sorted(AMBIENT_MODULES)))
    )
    ambient = PurityTable(
        verdicts=infer_purity(nodes, ambient_allowlist, first_party),
        allowlist=ambient_allowlist,
        first_party=first_party,
        pure_zone_functions=pure_zone_functions,
    )
    return PurityTable(
        verdicts=infer_purity(nodes, allowlist, first_party),
        allowlist=allowlist,
        first_party=first_party,
        pure_zone_functions=pure_zone_functions,
        ambient=ambient,
        io=io_functions(nodes, allowlist, first_party, io_modules),
        blocking=blocking_functions(nodes, allowlist, first_party),
        sharing=sharing_functions(nodes),
        outward=outward_functions(nodes, allowlist, first_party, io_modules),
        checking=raising_functions(nodes),
        changing=changing,
        returns=returns,
        cleaning_generators=frozenset(node.fullname for node in given if node.cleans_up),
    )


def unwrap(callee: str, known: Container[str]) -> str | None:
    """What a decorator's call edge (`app.retry.<wrapper>`) stands for, given the functions
    `known` in the graph: the wrapper's node if the decorator returns functions of its own;
    None if the decorator is known and returns none (it registers what it is given, or
    returns it as it is), so the decorator adds nothing to the call; and the decorator
    itself if it is outside the graph, so a library decorator is judged like any library
    call. Other callees stay as they are."""
    if WRAPPER not in callee or callee in known:
        return callee
    decorator = callee.split(f".{WRAPPER}", maxsplit=1)[0]
    return None if decorator in known else decorator


def resolve_wrappers(functions: Iterable[FunctionNode]) -> tuple[FunctionNode, ...]:
    """The functions, with each decorator's call edge resolved by `unwrap`."""
    nodes = tuple(functions)
    known = frozenset(node.fullname for node in nodes)
    return tuple(_unwrapped(node, known) for node in nodes)


def _unwrapped(node: FunctionNode, known: frozenset[str]) -> FunctionNode:
    if not any(call.callee is not None and WRAPPER in call.callee for call in node.calls):
        return node
    calls = tuple(
        call if call.callee is None else dataclasses.replace(call, callee=callee)
        for call in node.calls
        if call.callee is None or (callee := unwrap(call.callee, known)) is not None
    )
    return dataclasses.replace(node, calls=calls)


def _with_results(node: FunctionNode, returns: Mapping[str, Returns | None]) -> FunctionNode:
    """The node, with its changes to values project calls returned judged: a change to its
    caller's object or to shared state is an effect, a change to `self`'s makes it a
    changing method. Its method calls on such values get their receivers."""
    if not node.result_changes and all(call.result_receiver is None for call in node.calls):
        return node
    effects = list(node.effects)
    changes_self = node.changes_self
    for change in node.result_changes:
        owner = resolve(change.owner, returns)
        match receiver_for(owner):
            case Receiver.SELF:
                changes_self = True
            case Receiver.SHARED:
                what = f"{change.what}, which outlives the call"
                effects.append(Effect(what, change.span, shares=True))
            case Receiver.PARAMETER if changes_parameter(owner):
                effects.append(Effect(f"{change.what}, mutating a parameter", change.span))
            case Receiver.PARAMETER | None:
                pass  # a nested function's parameter, or the function's own value
    calls = tuple(
        call
        if call.result_receiver is None
        else dataclasses.replace(
            call, receiver=receiver_for(resolve(call.result_receiver, returns))
        )
        for call in node.calls
    )
    return dataclasses.replace(node, effects=tuple(effects), changes_self=changes_self, calls=calls)


def callee_verdict(
    callee: str,
    verdicts: MappingProxyType[str, Verdict],
    allowlist: Allowlist,
    first_party: frozenset[str],
    span: Span,
) -> Verdict:
    """The verdict for calling `callee`, whether or not it is in the graph."""
    known = verdicts.get(callee)
    if known is not None:
        return known
    return _external(callee, allowlist, first_party, span)


def reason_chain(name: str, verdicts: MappingProxyType[str, Verdict]) -> str:
    """`total → apply_discount → log_event: calls logging.info` for an impure function."""
    names: list[str] = []
    current: str | None = name
    final_reason = ""
    while current is not None and current not in names:
        names.append(current)
        verdict = verdicts.get(current)
        match verdict:
            case Impure(reason=reason, via=via) | Unknown(reason=reason, via=via):
                final_reason = reason
                current = via
            case Pure() | None:
                current = None
    shown = " → ".join(_short(n) for n in names)
    return f"{shown}: {final_reason}" if final_reason else shown


def _local_verdict(
    node: FunctionNode,
    in_graph: Mapping[str, FunctionNode],
    allowlist: Allowlist,
    first_party: frozenset[str],
) -> Verdict:
    if node.effects:
        effect = node.effects[0]
        return Impure(effect.what, effect.span)
    outside = tuple(
        (call, _external_or_missing(call, allowlist, first_party))
        for call in node.calls
        if call.callee is None or call.callee not in in_graph
    )
    impure = tuple((call, v) for call, v in outside if isinstance(v, Impure))
    if impure:
        return impure[0][1]
    unknown = tuple((call, v) for call, v in outside if isinstance(v, Unknown))
    if unknown:
        return unknown[0][1]
    return PURE


def _external_or_missing(
    call: CallSite, allowlist: Allowlist, first_party: frozenset[str]
) -> Verdict:
    if call.callee is None:
        return Unknown(f"no type information for `{call.shown}`", call.span)
    return _external(call.callee, allowlist, first_party, call.span)


def _external(
    callee: str, allowlist: Allowlist, first_party: frozenset[str], span: Span
) -> Verdict:
    if allowlist.allows(callee):
        return PURE
    is_first_party = callee.split(".", maxsplit=1)[0] in first_party
    if is_first_party and callee.endswith(".__init__"):
        return PURE  # no `__init__` of its own: object's, or one generated by dataclasses
    if is_first_party:
        return Unknown(f"`{callee}` is outside the files being checked", span)
    return Impure(f"calls `{callee}`, which is not known to be pure", span)


def _short(fullname: str) -> str:
    """`pkg.module.Class.method` gives `Class.method`; a plain function gives its name; a
    decorator's wrapper gives `@retry`."""
    if WRAPPER in fullname:
        return f"@{_short(fullname.split(f'.{WRAPPER}', maxsplit=1)[0])}"
    parts = fullname.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 and parts[-2][:1].isupper() else parts[-1]
