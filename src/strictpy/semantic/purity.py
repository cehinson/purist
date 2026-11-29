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

import dataclasses
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, final

from strictpy.config.model import is_within
from strictpy.model.diagnostics import Span
from strictpy.semantic.allowlist import Allowlist
from strictpy.semantic.modules import AMBIENT_MODULES, ASYNC_SUBMODULES, BLOCKING_MODULES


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


@final
@dataclass(frozen=True, slots=True)
class CallSite:
    """A call in a function body. `callee` is None when its target is not known."""

    callee: str | None
    shown: str
    span: Span
    receiver: "Receiver | None" = None
    """For a method call, whose object it runs on; None for a value the function made
    itself, or a call that isn't on an object."""


class Receiver(Enum):
    """Whose object a method call runs on, as seen from the calling function."""

    SELF = "self"
    """The caller's own `self` (or something inside it)."""
    PARAMETER = "parameter"
    """An object the caller was given."""
    SHARED = "shared"
    """A module-level object, a class, or an imported module's state: it outlives the call."""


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
    acts: bool = False
    """Raises or asserts, or changes something outside its own locals (`self.x = ...`,
    `REGISTRY[name] = cls`): it may be called for that rather than for its result."""
    changes_self: bool = False
    """A method that changes its own object (`self.n += 1`, `self.items.append(x)`). Not an
    effect by itself: it is one for a caller whose object that is not its own."""


def methods_changing_self(functions: Iterable[FunctionNode]) -> frozenset[str]:
    """The methods that change their own object, directly or by calling such a method on
    `self` (`self.reset()`). A constructor counts too, but is called as `Tree()`: no
    receiver changes."""
    nodes = tuple(functions)
    changing = {node.fullname for node in nodes if node.changes_self}
    grown = True
    while grown:  # `self.reset()` in a method that `reset` changes: it changes self too
        before = len(changing)
        changing |= {
            node.fullname
            for node in nodes
            if any(c.receiver is Receiver.SELF and c.callee in changing for c in node.calls)
        }
        grown = len(changing) != before
    return frozenset(changing)


def with_receiver_effects(
    functions: Iterable[FunctionNode], changing: frozenset[str]
) -> tuple[FunctionNode, ...]:
    """The functions, with an effect for each call to a `changing` method on an object
    the caller doesn't own: `tree.relabel()` on a parameter, `REGISTRY.add(x)` on a
    module global. On `self` it makes the caller a changing method instead; on an object
    the function made itself it is no effect."""
    return tuple(_with_changes(node, changing) for node in functions)


CONSTRUCTORS: Final = (".__init__", ".__post_init__", ".__new__")
"""What a constructor changes is the object it is building."""


def _with_changes(node: FunctionNode, changing: frozenset[str]) -> FunctionNode:
    added = tuple(
        Effect(f"calls `{call.shown}()`, which changes {_whose(call.receiver)}", call.span)
        for call in node.calls
        if call.callee in changing and call.receiver in {Receiver.PARAMETER, Receiver.SHARED}
    )
    if not added:
        return node
    return dataclasses.replace(node, effects=(*node.effects, *added))


def _whose(receiver: "Receiver | None") -> str:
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


def infer_purity(
    functions: Iterable[FunctionNode], allowlist: Allowlist, first_party: frozenset[str]
) -> MappingProxyType[str, Verdict]:
    """A verdict for every function in the graph."""
    nodes = {node.fullname: node for node in functions}
    verdicts = {
        name: _local_verdict(node, nodes.keys(), allowlist, first_party)
        for name, node in nodes.items()
    }
    changed = True
    while changed:
        changed = False
        for name, node in nodes.items():
            updated = _spread(verdicts[name], node, verdicts)
            if updated != verdicts[name]:
                verdicts[name] = updated
                changed = True
    return MappingProxyType(verdicts)


@final
@dataclass(frozen=True, slots=True)
class IoPath:
    """How a function does I/O: the call chain from it to the I/O, and what that is."""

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
    """
    modules = io_modules - AMBIENT_MODULES

    def into_io(callee: str) -> bool:
        return not allowlist.allows(callee) and any(is_within(callee, m) for m in modules)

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
    found: dict[str, IoPath] = {}
    for node in nodes:
        what = direct(node)
        if what is not None:
            found[node.fullname] = IoPath((node.fullname,), what)
    added = True
    while added:  # one call level per round, so each chain found is a shortest one
        known = dict(found)
        for node in nodes:
            via = next((c.callee for c in node.calls if c.callee in known), None)
            if node.fullname not in found and via is not None:
                path = known[via]
                found[node.fullname] = IoPath((node.fullname, *path.names), path.what)
        added = len(found) != len(known)
    return MappingProxyType(found)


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
    ambient: "PurityTable | None" = None
    """The same project with ambient modules (logging) counted as pure: for judging work
    sent to threads, which may log. None means this table already is that."""
    io: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's functions that do I/O (`io_functions`)."""
    blocking: MappingProxyType[str, IoPath] = MappingProxyType({})
    """The project's plain functions that wait on I/O (`blocking_functions`)."""
    acting: frozenset[str] = frozenset()
    """The project's functions that raise or change outside state (`FunctionNode.acts`)."""
    changing: frozenset[str] = frozenset()
    """The project's methods that change their own object (`methods_changing_self`)."""

    @property
    def with_ambient(self) -> "PurityTable":
        """The verdicts that let logging pass (see `ambient`)."""
        return self if self.ambient is None else self.ambient

    def of_call(self, site: CallSite) -> Verdict:
        """The verdict for one call site."""
        if site.callee is None:
            return Unknown(f"no type information for `{site.shown}`", site.span)
        return callee_verdict(
            site.callee, self.verdicts, self.allowlist, self.first_party, site.span
        )

    def explain(self, site: CallSite) -> str:
        """Why a call is impure: the callee's reason chain, or the call itself."""
        verdict = self.of_call(site)
        if site.callee is not None and site.callee in self.verdicts:
            return reason_chain(site.callee, self.verdicts)
        match verdict:
            case Impure(reason=reason) | Unknown(reason=reason):
                return reason
            case Pure():
                return "pure"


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
    analyzed: Iterable[str],
    allowlist: Allowlist,
    first_party: frozenset[str],
) -> Verdict:
    if node.effects:
        effect = node.effects[0]
        return Impure(effect.what, effect.span)
    in_graph = frozenset(analyzed)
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


def _spread(current: Verdict, node: FunctionNode, verdicts: Mapping[str, Verdict]) -> Verdict:
    if isinstance(current, Impure):
        return current
    for call in node.calls:
        callee = None if call.callee is None else verdicts.get(call.callee)
        if isinstance(callee, Impure) and call.callee is not None:
            return Impure(f"calls `{_short(call.callee)}`", call.span, via=call.callee)
    if isinstance(current, Unknown):
        return current
    for call in node.calls:
        callee = None if call.callee is None else verdicts.get(call.callee)
        if isinstance(callee, Unknown) and call.callee is not None:
            return Unknown(f"calls `{_short(call.callee)}`", call.span, via=call.callee)
    return current


def _short(fullname: str) -> str:
    """`pkg.module.Class.method` gives `Class.method`; a plain function gives its name."""
    parts = fullname.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 and parts[-2][:1].isupper() else parts[-1]
