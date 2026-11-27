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

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from strictpy.model.diagnostics import Span
from strictpy.semantic.allowlist import Allowlist


@final
@dataclass(frozen=True, slots=True)
class Effect:
    """Something a function does directly: print, mutate a parameter, use `global`, ..."""

    what: str
    span: Span


@final
@dataclass(frozen=True, slots=True)
class CallSite:
    """A call in a function body. `callee` is None when its target is not known."""

    callee: str | None
    shown: str
    span: Span


@final
@dataclass(frozen=True, slots=True)
class FunctionNode:
    """One function in the call graph."""

    fullname: str
    span: Span
    effects: tuple[Effect, ...]
    calls: tuple[CallSite, ...]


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
class PurityTable:
    """Verdicts for the project, plus what is needed to judge calls outside it."""

    verdicts: MappingProxyType[str, Verdict]
    allowlist: Allowlist
    first_party: frozenset[str]
    pure_zone_functions: frozenset[str] = frozenset()
    """Functions in core and kernel. Their own effects are reported where they happen."""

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
