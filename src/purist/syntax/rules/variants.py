"""SUM006 and SUM007: fields that hold one of a few cases. Core.

A `str` field compared with a fixed set of strings, and two optional fields of which only
one may be set, are both a closed set of cases written in a way the type checker can't
see. As a `Literal`, an `Enum`, or a union of classes, a typo becomes a type error and every
`match` on it is checked for exhaustiveness.
"""

import ast
from collections.abc import Iterator, Sequence
from typing import Final

from purist.config.model import ALL_ZONES
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
from purist.semantic.domains import Value
from purist.semantic.facts import NamedT, as_named
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on, on_typed

SUM006: Final = RuleMeta(
    id="SUM006",
    title="A fixed set of strings is a Literal or an Enum",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a `str` field that the code compares with a few known strings is a closed set of "
    "cases the type checker can't see: a typo is never caught, and no `match` on it is "
    "checked for a missing case.",
    fix="type the field as a `Literal` of its values, or an `Enum`.",
)
SUM007: Final = RuleMeta(
    id="SUM007",
    title="Fields set one at a time are a union",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="optional fields that must not be set together (or not left out together) are "
    "cases of a sum type: the class allows combinations that are invalid, and every user "
    "must check which fields are set.",
    fix="make each case its own class with its fields required, and use a union of them.",
)

VALIDATORS: Final = frozenset({"__init__", "__post_init__", "__attrs_post_init__"})
"""Methods that check a class's fields as it is built; also any decorated `*validator`."""
SHOWN_LITERALS: Final = 6


def string_tests(ctx: FileContext) -> Iterator[tuple[str, str]]:
    """(field, literal) for each dispatch in the file on a project class's `str` field:
    an `if`/`elif` chain whose branches compare it with strings, or a `match` with string
    cases, with two or more strings in all, each a word. Picking out values is not
    dispatch: a filter (`rule.id in {"A", "B"}`) or a test (`assert rule.id == "A"`) looks
    at a few values of a field that may hold many. Neither is a dispatch whose fallback
    uses the value itself
    (`if token.value == "true": ... else: Name(token.value)`): the strings are special
    cases of a field that is open."""
    view = ctx.semantic
    if view is None or ctx.is_test:
        return
    for node in ast.walk(ctx.tree):
        match node:
            case ast.Match(subject=ast.Attribute() as field, cases=cases):
                tests = tuple((field, _case_literals(c.pattern)) for c in cases)
                fallback = tuple(s for c in cases if not _case_literals(c.pattern) for s in c.body)
            case ast.If() if not _is_elif(node, ctx):
                tests = _chain_tests(node)
                fallback = _chain_else(node)
            case _:
                continue
        reads = frozenset(
            ast.unparse(n)
            for statement in fallback
            for n in ast.walk(statement)
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)
        )
        branches: dict[str, list[tuple[str, ...]]] = {}
        for field, literals in tests:
            name = _declared_str_field(field, view) if literals else None
            if name is not None and ast.unparse(field) not in reads:
                branches.setdefault(name, []).append(literals)
        for name, found in branches.items():
            if len(found) >= 2 and all(_names_a_kind(s) for literals in found for s in literals):
                # one branch is a filter, two are a dispatch
                yield from ((name, literal) for literals in found for literal in literals)


def _names_a_kind(literal: str) -> bool:
    """`"active"`, `"websocket.send"`: a word. Punctuation (`"("`, `","`) is a piece of open
    text, like a token's."""
    return any(character.isalpha() for character in literal)


def _is_elif(node: ast.If, ctx: FileContext) -> bool:
    parent = ctx.parent(node)
    return isinstance(parent, ast.If) and parent.orelse == [node]


def _chain_tests(node: ast.If) -> tuple[tuple[ast.Attribute, tuple[str, ...]], ...]:
    """Each branch's test of a field against strings, down an `if`/`elif` chain."""
    found: list[tuple[ast.Attribute, tuple[str, ...]]] = []
    current: ast.If | None = node
    while current is not None:
        match current.test:
            case ast.Compare(left=ast.Attribute() as field, ops=ops, comparators=comparators):
                found.append((field, _compared_literals(ops, comparators)))
            case _:
                pass
        match current.orelse:
            case [ast.If() as nested]:
                current = nested
            case _:
                current = None
    return tuple(found)


def _chain_else(node: ast.If) -> tuple[ast.stmt, ...]:
    """The final `else` of an `if`/`elif` chain; empty if there is none."""
    current = node
    while True:
        match current.orelse:
            case [ast.If() as nested]:
                current = nested
            case rest:
                return tuple(rest)


def _compared_literals(
    ops: Sequence[ast.cmpop], comparators: Sequence[ast.expr]
) -> tuple[str, ...]:
    match ops, comparators:
        case [ast.Eq()], [ast.Constant(value=str(literal))]:
            return (literal,)
        case [ast.In()], [ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items)]:
            found = tuple(i.value for i in items if isinstance(i, ast.Constant))
            strings = tuple(s for s in found if isinstance(s, str))
            return strings if len(strings) == len(items) else ()
        case _:
            return ()


def _case_literals(pattern: ast.pattern) -> tuple[str, ...]:
    match pattern:
        case ast.MatchValue(value=ast.Constant(value=str(literal))):
            return (literal,)
        case ast.MatchOr(patterns=alternatives):
            return tuple(s for p in alternatives for s in _case_literals(p))
        case _:
            return ()


def _declared_str_field(field: ast.Attribute, view: SemanticView) -> str | None:
    """`app.Order.status` for `order.status`, where `Order` (or the base class that
    declares `status`) is the project's and the field's type is `str`."""
    if view.type_of(field) != NamedT("builtins.str"):
        return None
    owner = as_named(view.type_of(field.value))
    facts = None if owner is None else view.class_facts(owner.fullname)
    if owner is None or facts is None:
        return None  # not an instance: a module's or a class's own attribute
    judge = view.judge
    # Base first: a dataclass's facts list its inherited fields too, but the field is
    # written where it was first declared.
    for name in reversed((owner.fullname, *facts.ancestors)):
        declaring = judge.classes.get(name)
        if declaring is None or declaring.module.split(".", 1)[0] not in judge.first_party:
            continue
        variables = (*declaring.fields, *declaring.class_attributes)
        if any(v.name == field.attr and v.type == NamedT("builtins.str") for v in variables):
            return f"{name}.{field.attr}"
    return None


def _check_string_field(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    fullname = ctx.class_fullname(node)
    if fullname is None:
        return ()
    found = []
    for statement in node.body:
        if not isinstance(statement, ast.AnnAssign) or not isinstance(statement.target, ast.Name):
            continue
        name = f"{fullname}.{statement.target.id}"
        if name in view.int_codes and ctx.whole_project:
            found.append(_int_code(statement, node.name, name, ctx, view))
            continue
        compared = view.string_tests.get(name, frozenset())
        if len(compared) < 2:
            continue
        written = _written_strings(view, name) if ctx.whole_project else frozenset()
        literals = sorted(compared | written)
        shown = ", ".join(f'"{s}"' for s in literals[:SHOWN_LITERALS])
        more = ", ..." if len(literals) > SHOWN_LITERALS else ""
        what = f"`{node.name}.{statement.target.id}` is a `str` the code compares with " + (
            _shown(sorted(compared))
        )
        if written - compared:
            what += f", and sets to {_shown(sorted(written - compared))} as well"
        fix = f"type it as `Literal[{shown}{more}]`, or an `Enum`."
        found.append(ctx.diagnostic(SUM006, statement.annotation, what, fix=fix))
    return tuple(found)


def _int_code(
    statement: ast.AnnAssign, owner: str, field: str, ctx: FileContext, view: SemanticView
) -> Diagnostic:
    values = view.field_values[field].domain.values
    codes = sorted(str(v.raw) for v in values)
    target = statement.target
    assert isinstance(target, ast.Name)  # checked by the caller
    what = (
        f"`{owner}.{target.id}` is an `int` used only as a code: the project sets it to "
        f"{', '.join(codes)} and only compares it for equality"
    )
    fix = f"make it an `IntEnum`, or `Literal[{', '.join(codes)}]`, naming each code."
    group = constant_group(view, values)
    if group is not None:
        what += f"; the constants {group} name them"
        fix = f"make {group} the members of one `IntEnum`, and type the field with it."
    return ctx.diagnostic(SUM006, statement.annotation, what, fix=fix)


def constant_group(view: SemanticView, values: frozenset[Value]) -> str | None:
    """Constants of one module that share a prefix and hold exactly these values: an enum
    in disguise (`STATE_PENDING`, `STATE_RUNNING`, `STATE_DONE`)."""
    groups: dict[str, list[tuple[Value, str]]] = {}
    for name, value in view.constants.items():
        module, _, short = name.rpartition(".")
        if "_" in short:
            groups.setdefault(f"{module}.{short.rsplit('_', 1)[0]}", []).append((value, short))
    for members in groups.values():
        held = [value for value, _ in members]
        if len(held) == len(values) and set(held) == values:
            named = sorted(members, key=lambda member: str(member[0].raw))
            return ", ".join(f"`{short}`" for _, short in named)
    return None


def _shown(literals: Sequence[str]) -> str:
    more = ", ..." if len(literals) > SHOWN_LITERALS else ""
    return ", ".join(f'"{s}"' for s in literals[:SHOWN_LITERALS]) + more


def _written_strings(view: SemanticView, field: str) -> frozenset[str]:
    """Every string the project sets the field to, when those are all it sets."""
    values = view.field_values.get(field)
    if values is None or not values.domain.is_closed:
        return frozenset()
    return frozenset(v.raw for v in values.domain.values if isinstance(v.raw, str))


def _is_optional(annotation: ast.expr, ctx: FileContext) -> bool:
    """`X | None`, `None | X`, `Optional[X]`, or `Union[..., None]`, as written."""
    match annotation:
        case ast.BinOp(op=ast.BitOr(), left=left, right=right):
            return _is_none(left) or _is_none(right) or _is_optional(left, ctx)
        case ast.Subscript(value=value, slice=inner):
            name = ctx.qualified_name(value)
            if name in {"typing.Optional", "typing_extensions.Optional"}:
                return True
            members = inner.elts if isinstance(inner, ast.Tuple) else [inner]
            return name in {"typing.Union", "typing_extensions.Union"} and any(
                _is_none(m) for m in members
            )
        case _:
            return False


def _is_none(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is None


def _none_checked_fields(test: ast.expr, optional: frozenset[str]) -> frozenset[str] | None:
    """The optional fields a test checks, if the test is made of nothing but checks of
    whether they are `None` (`self.a is None and self.b is None`, `(self.a is None) !=
    (self.b is None)`, `not (...)`); None if it tests anything else."""
    parts: tuple[frozenset[str] | None, ...]
    match test:
        case ast.Compare(
            left=ast.Attribute(value=ast.Name(id="self"), attr=attr),
            ops=[ast.Is() | ast.IsNot()],
            comparators=[ast.Constant(value=None)],
        ) if attr in optional:
            return frozenset({attr})
        case ast.Compare(left=left, ops=[ast.Eq() | ast.NotEq()], comparators=[right]):
            parts = (_none_checked_fields(left, optional), _none_checked_fields(right, optional))
        case ast.BinOp(left=left, op=ast.BitXor(), right=right):
            parts = (_none_checked_fields(left, optional), _none_checked_fields(right, optional))
        case ast.BoolOp(values=values):
            parts = tuple(_none_checked_fields(v, optional) for v in values)
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            parts = (_none_checked_fields(operand, optional),)
        case _:
            return None
    known = tuple(p for p in parts if p is not None)
    return frozenset[str]().union(*known) if len(known) == len(parts) else None


def _validators(node: ast.ClassDef) -> Iterator[ast.FunctionDef]:
    for statement in node.body:
        if not isinstance(statement, ast.FunctionDef):
            continue
        decorated = any(
            ast.unparse(d.func if isinstance(d, ast.Call) else d).endswith("validator")
            for d in statement.decorator_list
        )
        if statement.name in VALIDATORS or decorated:
            yield statement


def _check_exclusive_fields(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    optional = frozenset(
        s.target.id
        for s in node.body
        if isinstance(s, ast.AnnAssign)
        and isinstance(s.target, ast.Name)
        and _is_optional(s.annotation, ctx)
    )
    if len(optional) < 2:
        return ()
    found = []
    for method in _validators(node):
        for check in ast.walk(method):
            if not isinstance(check, ast.If) or not any(
                isinstance(s, ast.Raise) for s in check.body
            ):
                continue
            fields = _none_checked_fields(check.test, optional)
            if fields is None or len(fields) < 2:
                continue
            shown = ", ".join(f"`{f}`" for f in sorted(fields))
            what = (
                f"`{node.name}` checks which of {shown} are set: they are cases of a union, "
                "not optional fields"
            )
            found.append(ctx.diagnostic(SUM007, check, what))
    return tuple(found)


RULES: Final = (
    on_typed(SUM006, ast.ClassDef, _check_string_field),
    on(SUM007, ast.ClassDef, _check_exclusive_fields),
)
