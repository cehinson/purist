"""SUM010 and SUM012: states the code decides between that should be one closed type. Core.

Both are read off decisions (`syntax.decisions`). SUM010: a branch that rejects a
combination of flags says the flags aren't independent, so they are one value with fewer
states. SUM012: a dispatch in core on a value that arrives as an open `str` means the
parsing into a closed type that belongs in the shell never happened.
"""

import ast
from collections.abc import Sequence
from math import prod
from typing import Final

from purist.config.model import PURE_ZONES
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
from purist.semantic.coverage import (
    Columns,
    Eq,
    Point,
    Row,
    conditions,
    locations,
    witnesses,
)
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.decisions import Decision, location_key
from purist.syntax.engine import Diagnostics
from purist.syntax.rules.coverage import DISPATCH, is_combination, per_scope, per_scope_typed
from purist.syntax.values import field_of

SUM010: Final = RuleMeta(
    id="SUM010",
    title="Flags that exclude each other are one Enum",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    in_tests=False,
    why="flags that may not be set together allow a combination the code has to reject "
    "at run time; as one value, the invalid combination can't be written at all.",
    fix="replace the flags with one `Literal` or `Enum` naming each valid combination.",
    opt_in=True,
)
SUM012: Final = RuleMeta(
    id="SUM012",
    title="Core doesn't dispatch on raw values from outside",
    zones=PURE_ZONES,
    level=Level.TYPED,
    in_tests=False,
    why="core picks a branch by comparing a raw string from outside with known values: "
    "anything else that arrives falls through, and nothing checks the cases are all handled.",
    fix="parse the value into a `Literal` or `Enum` where it enters, in the shell, and "
    "reject anything else there.",
    opt_in=True,
    whole_project=True,
)


def _rejected_combinations(decision: Decision, ctx: FileContext) -> Diagnostics:
    """A branch that only raises, taken by a combination of two or more flags."""
    found: list[Diagnostic] = []
    columns = decision.table.columns
    for index, branch in enumerate(decision.branches):
        if not _only_raises(branch.body) or not is_combination(branch.when):
            continue
        tested = locations(branch.when)
        if len(tested) < 2 or not all(_is_flag(columns, name) for name in tested):
            continue
        rows = decision.table.branches[index]
        sizes = [len(columns.partitions[columns.locations.index(n)]) for n in tested]
        total = prod(sizes)
        kept = _states_left(columns, tested, rows)
        if kept in {0, total}:
            continue
        names = " and ".join(f"`{n}`" for n in tested)
        what = f"{names} exclude each other: {kept} valid states held in a type that allows {total}"
        found.append(ctx.diagnostic(SUM010, branch.node, what))
    return tuple(found)


def _states_left(columns: Columns, tested: Sequence[str], rows: Sequence[Row]) -> int:
    """How many combinations of the tested locations the rejected rows leave. The rows
    come from the branch's own test, so they restrict only those locations."""
    full = columns.full()
    indexes = [columns.locations.index(n) for n in tested]
    return sum(prod(len(w[i]) for i in indexes) for w in witnesses(rows, full))


def _is_flag(columns: Columns, name: str) -> bool:
    partitions = columns.partitions[columns.locations.index(name)]
    return all(isinstance(p, Point) for p in partitions)


def _only_raises(body: Sequence[ast.stmt]) -> bool:
    return bool(body) and all(isinstance(stmt, ast.Raise) for stmt in body)


def _raw_dispatch(decision: Decision, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """A dispatch on a field that is set from an open `str` somewhere."""
    if len(decision.tested) != 1:
        return ()
    location = decision.tested[0]
    field = field_of(_first_read(decision, location), view)
    values = None if field is None else view.field_values.get(field)
    if values is None or not values.domain.opened_by:
        return ()
    named = {
        c.test.value
        for b in decision.branches
        for c in conditions(b.when)
        if isinstance(c.test, Eq) and isinstance(c.test.value.raw, str)
    }
    if len(named) < DISPATCH:
        return ()
    source = values.domain.opened_by[0]
    what = f"`{location}` is dispatched on here, but it can hold any string: it is set at {source}"
    return (ctx.diagnostic(SUM012, decision.node, what),)


def _first_read(decision: Decision, location: str) -> ast.expr:
    """Where the decision reads the location: a `match` reads its subject; an `if` reads
    each location its tests name."""
    if isinstance(decision.node, ast.Match):
        return decision.node.subject
    return next(
        node
        for branch in decision.branches
        for node in ast.walk(branch.node)
        if isinstance(node, ast.expr) and location_key(node) == location
    )


RULES: Final = (
    per_scope(SUM010, _rejected_combinations),
    per_scope_typed(SUM012, _raw_dispatch),
)
