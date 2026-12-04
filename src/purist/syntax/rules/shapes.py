"""SUM008, SUM009 and SUM011: values that should be sum types. Core. Off by default.

A sum type can't be seen where a value is declared, only where it is used: code that
tells cases apart by subclass, by a flag, or by a tag key is handling a closed set of
cases the type checker doesn't know about.
"""

import ast
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.config.model import ALL_ZONES
from purist.model.rules import Level, RuleMeta
from purist.semantic.domains import Construction, Value
from purist.semantic.facts import (
    AnyT,
    CallableT,
    ClassFacts,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    as_class_object,
    as_named,
    as_union,
)
from purist.semantic.properties import TypeJudge
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on_typed

SUM008: Final = RuleMeta(
    id="SUM008",
    title="Dispatch on a class hierarchy is a union",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    opt_in=True,
    why="an `isinstance` chain over a base class's subclasses treats them as a closed set of "
    "cases, but the type says any subclass may come: a new one falls through unnoticed.",
    fix="name the cases as a union (`type Event = Placed | Cancelled`), take that type, and "
    "`match` on it.",
)
SUM009: Final = RuleMeta(
    id="SUM009",
    title="A flag that says which fields are set is a union",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    opt_in=True,
    why="a `bool` that says whether an optional field holds a value is a hand-written tag: "
    "nothing stops the flag and the field from disagreeing, and every reader must check "
    "both.",
    fix="make each case its own class with its fields required (`Ok(value)`, "
    "`Failed(error)`), and use a union of them.",
)
SUM011: Final = RuleMeta(
    id="SUM011",
    title="A dict dispatched on a tag key is a union",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    opt_in=True,
    why='a dict whose `"type"` key decides what else it holds is one of several shapes, '
    "and nothing checks that each branch reads the keys its shape has.",
    fix="parse it once, where it comes in, into a union of dataclasses (or `TypedDict`s "
    "with a `Literal` tag), one per value, and `match` on that.",
)
MIN_BRANCHES: Final = 2
MIN_CONSTRUCTIONS: Final = 3
"""A pattern needs at least this many calls building the class: one is no pattern."""
NAMES_SHOWN: Final = 4
ISINSTANCE: Final = "builtins.isinstance"
BOOL: Final = NamedT("builtins.bool")


# --- shared -----------------------------------------------------------------------------


def _is_elif(node: ast.If, ctx: FileContext) -> bool:
    parent = ctx.parent(node)
    return isinstance(parent, ast.If) and parent.orelse == [node]


def _chain(node: ast.If) -> Iterator[ast.If]:
    """The `if` and each `elif` after it."""
    current: ast.If | None = node
    while current is not None:
        yield current
        match current.orelse:
            case [ast.If() as nested]:
                current = nested
            case _:
                current = None


def _first_party(name: str, judge: TypeJudge) -> ClassFacts | None:
    facts = judge.classes.get(name)
    if facts is None or facts.module.split(".", 1)[0] not in judge.first_party:
        return None
    return facts


def _listed(names: Sequence[str]) -> str:
    shown = ", ".join(f"`{n}`" for n in names[:NAMES_SHOWN])
    return shown + (f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else "")


def _short(fullname: str) -> str:
    return fullname.rsplit(".", 1)[-1]


# --- SUM008: isinstance over a class hierarchy ------------------------------------------


@final
@dataclass(frozen=True, slots=True)
class _Test:
    """One branch's test of `subject`, by its source text."""

    subject: ast.expr
    argument: ast.expr


def _call_tests(node: ast.If, name: str, ctx: FileContext) -> tuple[_Test, ...]:
    """Each branch of the chain whose test is `name(subject, argument)`, maybe under `not`."""
    found: list[_Test] = []
    for branch in _chain(node):
        test = branch.test
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            test = test.operand
        match test:
            case ast.Call(func=func, args=[subject, argument]) if ctx.qualified_name(func) == name:
                found.append(_Test(subject, argument))
            case _:
                pass
    return tuple(found)


def _by_subject(tests: tuple[_Test, ...]) -> MappingProxyType[str, tuple[_Test, ...]]:
    subjects = dict.fromkeys(ast.unparse(t.subject) for t in tests)
    return MappingProxyType(
        {s: tuple(t for t in tests if ast.unparse(t.subject) == s) for s in subjects}
    )


def _classes_named(argument: ast.expr, view: SemanticView) -> tuple[str, ...]:
    """The classes `isinstance` tests for: `C`, `(A, B)` or `A | B`."""
    found = (
        as_class_object(view.type_of(e)) for e in ast.walk(argument) if isinstance(e, ast.expr)
    )
    return tuple(dict.fromkeys(t.fullname for t in found if t is not None))


def _check_hierarchy_dispatch(node: ast.If, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if _is_elif(node, ctx):
        return ()
    judge = view.judge
    found = []
    for subject, tests in _by_subject(_call_tests(node, ISINSTANCE, ctx)).items():
        if len(tests) < MIN_BRANCHES:
            continue
        base = as_named(view.type_of(tests[0].subject))
        facts = None if base is None else _first_party(base.fullname, judge)
        if base is None or facts is None or facts.is_final or facts.is_enum:
            continue
        tested = [c for t in tests for c in _classes_named(t.argument, view)]
        if not tested or not all(_is_subclass(c, base.fullname, judge) for c in tested):
            continue
        if _overrides(node, ctx, judge):
            continue  # the parameter's type is the overridden method's to choose
        covered = _related(tested, judge)
        untested = [n for n in _subclasses(base.fullname, judge) if n not in covered]
        if len(tested) < len(untested) and not _ends_in_raise(node):
            continue  # a few special cases, not a dispatch over the cases
        what = (
            f"`isinstance` chain on `{subject}` tests subclasses of `{_short(base.fullname)}` "
            f"({_listed([_short(c) for c in tested])}): they are the cases of a union"
        )
        if untested:
            what += f"; not tested: {_listed(untested)}"
        found.append(ctx.diagnostic(SUM008, node, what))
    return tuple(found)


def _related(tested: Sequence[str], judge: TypeJudge) -> frozenset[str]:
    """Short names of the tested classes, their subclasses (which `isinstance` matches
    too) and their bases between them and the base (no case of their own)."""
    below = (
        name
        for name, facts in judge.classes.items()
        if any(t in facts.ancestors[1:] for t in tested)
    )
    above = (
        name
        for t in tested
        if (facts := judge.classes.get(t)) is not None
        for name in facts.ancestors[1:]
    )
    return frozenset(_short(n) for n in (*tested, *below, *above))


def _overrides(node: ast.AST, ctx: FileContext, judge: TypeJudge) -> bool:
    """`node` is in a method that a base class also defines."""
    function = next(
        (a for a in ctx.ancestors(node) if isinstance(a, ast.FunctionDef | ast.AsyncFunctionDef)),
        None,
    )
    owner = None if function is None else ctx.parent(function)
    if function is None or not isinstance(owner, ast.ClassDef):
        return False
    fullname = ctx.class_fullname(owner)
    facts = None if fullname is None else judge.classes.get(fullname)
    return facts is not None and any(
        function.name in base.methods
        for name in facts.ancestors[1:]
        if (base := judge.classes.get(name)) is not None
    )


def _subclasses(base: str, judge: TypeJudge) -> tuple[str, ...]:
    """The project's subclasses of `base` by short name, leaving out classes defined in
    tests or inside functions (`Local@12`): they are no case the code must handle."""
    names = (
        _short(name)
        for name, facts in sorted(judge.classes.items())
        if base in facts.ancestors[1:]
        and "@" not in name
        and not _is_test_module(facts.module)
        and _first_party(name, judge) is not None
    )
    return tuple(dict.fromkeys(names))


def _is_test_module(module: str) -> bool:
    return any(
        part in {"tests", "test", "conftest"} or part.startswith("test_") or part.endswith("_test")
        for part in module.split(".")
    )


def _ends_in_raise(node: ast.If) -> bool:
    """The chain's `else` raises: anything else is an error, so the tests are every case."""
    *_, last = _chain(node)
    match last.orelse:
        case [*_, ast.Raise()]:
            return True
        case _:
            return False


def _is_subclass(name: str, base: str, judge: TypeJudge) -> bool:
    facts = _first_party(name, judge)
    return facts is not None and base in facts.ancestors[1:]


# --- SUM009: a bool flag over optional fields -------------------------------------------


def _fields(owner: NamedT, view: SemanticView) -> MappingProxyType[str, TypeRef]:
    """The fields and class attributes of a project class, by name."""
    facts = _first_party(owner.fullname, view.judge)
    variables = () if facts is None else (*facts.fields, *facts.class_attributes)
    return MappingProxyType({v.name: v.type for v in variables})


def _is_optional(t: TypeRef) -> bool:
    union = as_union(t)
    return union is not None and NoneT() in union.members


def _check_flag(node: ast.If, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """`if r.ok: use(r.value) else: show(r.error)`: a `bool` field whose two sides read
    different optional fields of the same object. A flag both sides read the same fields
    under (`if smtp.ssl:` with the password either way) chooses behavior; it is no tag."""
    negated = isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
    test = node.test.operand if isinstance(node.test, ast.UnaryOp) else node.test
    if not isinstance(test, ast.Attribute):
        return ()
    owner = as_named(view.type_of(test.value))
    fields = MappingProxyType({}) if owner is None else _fields(owner, view)
    if owner is None or fields.get(test.attr) != BOOL:
        return ()
    optional = frozenset(name for name, t in fields.items() if _is_optional(t))
    holder = ast.unparse(test.value)
    then, otherwise = node.body, node.orelse or _after_exit(node, ctx)
    when_set, when_not = (otherwise, then) if negated else (then, otherwise)
    set_reads = _reads(when_set, holder, optional)
    unset_reads = _reads(when_not, holder, optional)
    only_set, only_unset = sorted(set_reads - unset_reads), sorted(unset_reads - set_reads)
    if not only_set or not only_unset:
        return ()
    flag = f"{holder}.{test.attr}"
    what = (
        f"`{flag}` decides which fields hold values ({_listed(only_set)} when true, "
        f"{_listed(only_unset)} when false): `{_short(owner.fullname)}` is a union written "
        "as a flag"
    )
    return (ctx.diagnostic(SUM009, node.test, what),)


def _reads(body: Sequence[ast.stmt], holder: str, optional: frozenset[str]) -> frozenset[str]:
    return frozenset(
        n.attr
        for statement in body
        for n in ast.walk(statement)
        if isinstance(n, ast.Attribute) and n.attr in optional and ast.unparse(n.value) == holder
    )


def _after_exit(node: ast.If, ctx: FileContext) -> tuple[ast.stmt, ...]:
    """The statements after an `if` whose body leaves: they run only when the test fails."""
    match node.body:
        case [*_, ast.Return() | ast.Raise() | ast.Continue() | ast.Break()]:
            pass
        case _:
            return ()
    block = next(
        (
            b
            for field in ("body", "orelse", "finalbody")
            if isinstance(b := getattr(ctx.parent(node), field, None), list) and node in b
        ),
        [],
    )
    return tuple(block[block.index(node) + 1 :]) if node in block else ()


def _check_flag_tuple(
    node: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    """`-> tuple[bool, str | None]`: a flag returned next to a value it vouches for."""
    signature = view.signature(node)
    if signature is None or node.returns is None:
        return ()
    if not _is_flag_tuple(signature.returns):
        return ()
    what = (
        f"`{node.name}` returns a flag next to optional values "
        f"(`{ast.unparse(node.returns)}`): a union written as a tuple"
    )
    return (ctx.diagnostic(SUM009, node.returns, what),)


def _is_flag_tuple(t: TypeRef) -> bool:
    match t:
        case TupleT(items=items, variadic=False):
            return BOOL in items and any(_is_optional(item) for item in items)
        case (
            TupleT()
            | NamedT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return False


# --- SUM011: dicts dispatched on a tag key ----------------------------------------------


@final
@dataclass(frozen=True, slots=True)
class _Tag:
    """`msg["type"]` or `msg.get("type")`: the dict, as written, and the key."""

    holder: str
    key: str


def _tag(expr: ast.expr) -> _Tag | None:
    match expr:
        case ast.Subscript(value=holder, slice=ast.Constant(value=str(key))):
            return _Tag(ast.unparse(holder), key)
        case ast.Call(
            func=ast.Attribute(value=holder, attr="get"), args=[ast.Constant(value=str(key)), *_]
        ):
            return _Tag(ast.unparse(holder), key)
        case _:
            return None


def _keys_read(body: Sequence[ast.stmt], tag: _Tag) -> frozenset[str]:
    """The other keys of the tagged dict a branch reads."""
    found = (_tag(n) for statement in body for n in ast.walk(statement) if isinstance(n, ast.expr))
    return frozenset(
        t.key for t in found if t is not None and t.holder == tag.holder and t.key != tag.key
    )


def _compared_strings(test: ast.expr) -> tuple[ast.expr, tuple[str, ...]] | None:
    match test:
        case ast.Compare(left=left, ops=[ast.Eq()], comparators=[ast.Constant(value=str(s))]):
            return left, (s,)
        case ast.Compare(
            left=left, ops=[ast.In()], comparators=[ast.Tuple(elts=items) | ast.Set(elts=items)]
        ):
            strings = tuple(
                i.value for i in items if isinstance(i, ast.Constant) and isinstance(i.value, str)
            )
            return (left, strings) if len(strings) == len(items) else None
        case _:
            return None


def _is_open_string(t: TypeRef | None) -> bool:
    """A `str` or untyped tag. A `Literal` one makes the dict a tagged union already."""
    match t:
        case NamedT(fullname=name):
            return name == "builtins.str"
        case UnionT(members=members):
            return any(_is_open_string(m) for m in members)
        case AnyT() | UnknownT() | None:
            return True
        case TupleT() | LiteralT() | CallableT() | TypeObjT() | NoneT() | TypeVarT():
            return False


@final
@dataclass(frozen=True, slots=True)
class _TagBranch:
    tag: _Tag
    expr: ast.expr
    values: tuple[str, ...]
    body: tuple[ast.stmt, ...]


def _tag_branches(node: ast.If | ast.Match, ctx: FileContext) -> Iterator[_TagBranch]:
    match node:
        case ast.If():
            if _is_elif(node, ctx):
                return
            for branch in _chain(node):
                compared = _compared_strings(branch.test)
                tag = None if compared is None else _tag(compared[0])
                if compared is not None and tag is not None:
                    yield _TagBranch(tag, compared[0], compared[1], tuple(branch.body))
        case ast.Match(subject=subject, cases=cases):
            tag = _tag(subject)
            if tag is None:
                return
            for case in cases:
                match case.pattern:
                    case ast.MatchValue(value=ast.Constant(value=str(value))):
                        yield _TagBranch(tag, subject, (value,), tuple(case.body))
                    case _:
                        pass


def _check_tag_dispatch(
    node: ast.If | ast.Match, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    """Two or more branches on a dict's tag key that read different other keys of it: the
    dict has a different shape per tag. Branches that only pass the dict on route it; they
    don't depend on its shape."""
    branches = tuple(_tag_branches(node, ctx))
    found = []
    for tag in dict.fromkeys(b.tag for b in branches):
        mine = [b for b in branches if b.tag == tag]
        words = [v for b in mine for v in b.values if any(c.isalpha() for c in v)]
        if len(words) < MIN_BRANCHES or not _is_open_string(view.type_of(mine[0].expr)):
            continue
        shapes = {b.values[0]: keys for b in mine if (keys := _keys_read(b.body, tag))}
        if len(shapes) < MIN_BRANCHES or len(set(shapes.values())) < MIN_BRANCHES:
            continue
        shown = "; ".join(
            f'"{value}" reads {", ".join(sorted(keys)[:NAMES_SHOWN])}'
            for value, keys in list(shapes.items())[:NAMES_SHOWN]
        )
        what = f"`{ast.unparse(mine[0].expr)}` decides what else the dict holds ({shown})"
        found.append(ctx.diagnostic(SUM011, node, what))
    return tuple(found)


# --- SUM009: a field that decides which other fields are set --------------------------


def _check_construction_pattern(
    node: ast.ClassDef, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    """Every call that builds the class gives the same optional fields a value for each
    value of one field: that field is a tag, and each case is a class of its own."""
    owner = ctx.class_fullname(node)
    calls = () if owner is None else view.constructions.get(owner, ())
    facts = None if owner is None else view.class_facts(owner)
    if facts is None or len(calls) < MIN_CONSTRUCTIONS or not ctx.whole_project:
        return ()
    if any(not call.shapes for call in calls) or facts.is_model:
        return ()  # some calls can't be read: the pattern may not hold
    optional = tuple(v.name for v in facts.fields if _is_optional(v.type))
    tags = tuple(
        v.name for v in facts.fields if v.name not in optional and view.judge.is_closed(v.type)
    )
    for tag in tags:
        cases = _cases(calls, tag, optional)
        if cases is None or len(cases) < 2 or len(set(cases.values())) < 2:
            continue
        shown = "; ".join(
            f"{value} sets {_set_fields(optional, pattern)}"
            for value, pattern in sorted(cases.items(), key=lambda item: str(item[0]))
        )
        what = f"`{node.name}.{tag}` decides which of {_listed(optional)} are set: {shown}"
        return (ctx.diagnostic(SUM009, node, what),)
    return ()


def _set_fields(optional: Sequence[str], pattern: tuple[bool, ...]) -> str:
    named = tuple(name for name, is_set in zip(optional, pattern, strict=True) if is_set)
    return _listed(named) if named else "none"


def _cases(
    calls: Sequence[Construction], tag: str, optional: Sequence[str]
) -> MappingProxyType[Value, tuple[bool, ...]] | None:
    """For each value the tag is given, which optional fields are set; None when one
    value comes with two patterns, or a call gives the tag something other than a
    literal."""
    found: dict[Value, tuple[bool, ...]] = {}
    for call in calls:
        shapes = dict(call.shapes)
        value = shapes.get(tag)
        if value is None:
            return None
        pattern = tuple(shapes.get(name) != Value.of(None) for name in optional)
        if found.setdefault(value, pattern) != pattern:
            return None
    return MappingProxyType(found)


RULES: Final = (
    on_typed(SUM008, ast.If, _check_hierarchy_dispatch),
    on_typed(SUM009, ast.If, _check_flag),
    on_typed(SUM009, ast.FunctionDef, _check_flag_tuple),
    on_typed(SUM009, ast.ClassDef, _check_construction_pattern),
    on_typed(SUM009, ast.AsyncFunctionDef, _check_flag_tuple),
    on_typed(SUM011, ast.If, _check_tag_dispatch),
    on_typed(SUM011, ast.Match, _check_tag_dispatch),
)
