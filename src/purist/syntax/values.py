"""Writes: the values the project puts into its classes' fields. Core.

A field's domain is the join of every value written into it: constructor arguments,
`dataclasses.replace`, attribute assignment and defaults. The closed-world assumption is
only as good as the writes purist can see, so anything that builds an instance where
purist can't look opens the field: a library that builds the class (pydantic, an ORM),
the class object passed around as a value, `**kwargs`, `setattr` by a name purist can't
read.
"""

import ast
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.model.diagnostics import Span
from purist.semantic.domains import (
    Construction,
    Domain,
    EnumMember,
    FieldValues,
    Value,
    domain_of_type,
)
from purist.semantic.facts import ClassFacts, NamedT, as_class_object, as_named
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext

REPLACERS: Final = frozenset({"dataclasses.replace", "copy.replace", "attr.evolve", "attrs.evolve"})
LIBRARY_BUILT: Final = (
    "sqlalchemy.",
    "django.db.",
    "peewee.",
    "tortoise.",
    "mongoengine.",
    "pydantic.",
    "msgspec.",
)
"""Bases of classes a library builds from stored rows or parsed input, so the fields hold
whatever comes in. A pydantic model without pydantic's mypy plugin isn't marked as one."""
FIELD_TYPES: Final = frozenset({NamedT("builtins.str"), NamedT("builtins.int")})


@final
@dataclass(frozen=True, slots=True)
class Write:
    """A value, or what purist knows of it, put into a field."""

    field: str
    """The field's full name, by the class that declares it: `app.Order.status`."""
    domain: Domain
    span: Span
    is_default: bool = False
    """The value a class body gives the field, which no code may ever change."""


def declaring_field(owner: str, name: str, view: SemanticView) -> str | None:
    """`app.Order.status` for the field `name` of `owner`, by the project class that
    declares it first (a base before its subclass), if it is a `str` or `int` field."""
    facts = view.class_facts(owner)
    if facts is None:
        return None
    judge = view.judge
    for candidate in reversed((owner, *facts.ancestors)):
        declaring = judge.classes.get(candidate)
        if declaring is None or not _first_party(declaring, view):
            continue
        variables = (*declaring.fields, *declaring.class_attributes, *declaring.attributes)
        if any(v.name == name and v.type in FIELD_TYPES for v in variables):
            return f"{candidate}.{name}"
    return None


def field_of(expr: ast.expr, view: SemanticView) -> str | None:
    """The field an expression reads, as `declaring_field` names it: `order.status`."""
    if not isinstance(expr, ast.Attribute):
        return None
    owner = as_named(view.type_of(expr.value))
    return None if owner is None else declaring_field(owner.fullname, expr.attr, view)


def _first_party(facts: ClassFacts, view: SemanticView) -> bool:
    return facts.module.split(".", 1)[0] in view.judge.first_party


def module_constants(ctx: FileContext) -> Iterator[tuple[str, Value]]:
    """Module-level constants set to a literal once: (`app.config.MODE`, `"fast"`)."""
    counts: dict[str, int] = {}
    found: dict[str, Value] = {}
    for stmt in ctx.tree.body:
        match stmt:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ):
                counts[name] = counts.get(name, 0) + 1
                literal = literal_value(value)
                if literal is not None and name.isupper():
                    found[name] = literal
            case _:
                pass
    for name, constant in found.items():
        if counts[name] == 1:
            yield f"{ctx.module}.{name}", constant


def literal_value(expr: ast.expr) -> Value | None:
    match expr:
        case ast.Constant(value=float() as raw) if not math.isfinite(raw):
            return None
        case ast.Constant(value=bool() | int() | float() | str() | None as raw):
            return Value.of(raw)
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=int() | float() as raw)) if (
            not isinstance(raw, bool) and math.isfinite(raw)
        ):
            return Value.of(-raw)
        case _:
            return None


@final
@dataclass(frozen=True, slots=True)
class Callee:
    """A module-level function whose callers purist can list: its parameters by position,
    and what each is given when a call leaves it out."""

    name: str
    params: tuple[str, ...]
    defaults: MappingProxyType[str, Domain]


def callees(
    ctx: FileContext, view: SemanticView, constants: MappingProxyType[str, Value]
) -> Iterator[Callee]:
    """The file's module-level functions that take plain parameters and aren't decorated
    (a decorator may register them to be called from elsewhere)."""
    reader = WriteReader(ctx, view, constants)
    for stmt in ctx.tree.body:
        if not isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) or stmt.decorator_list:
            continue
        args = stmt.args
        if args.vararg is not None or args.kwarg is not None:
            continue
        positional = (*args.posonlyargs, *args.args)
        every = (*positional, *args.kwonlyargs)
        defaults = dict(
            zip((a.arg for a in reversed(positional)), reversed(args.defaults), strict=False)
        )
        defaults.update(
            (a.arg, d) for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True) if d
        )
        yield Callee(
            f"{ctx.module}.{stmt.name}",
            tuple(a.arg for a in every),
            MappingProxyType({name: reader.value_of(value) for name, value in defaults.items()}),
        )


def parameter(function: str, name: str) -> str:
    """The location of a parameter: `app.render(fmt)`."""
    return f"{function}({name})"


@final
@dataclass(frozen=True, slots=True)
class WriteReader:
    """Finds the writes in one file."""

    _ctx: FileContext
    _view: SemanticView
    _constants: MappingProxyType[str, Value]
    _functions: MappingProxyType[str, Callee] = MappingProxyType({})

    def writes(self) -> Iterator[Write]:
        for node in ast.walk(self._ctx.tree):
            match node:
                case ast.Call():
                    yield from self._call(node)
                case ast.Assign(targets=targets, value=value):
                    for target in targets:
                        yield from self._store(target, value)
                case ast.AnnAssign(target=target, value=ast.expr() as value):
                    yield from self._store(target, value)
                case ast.AugAssign(target=target):
                    yield from self._store(target, None)
                case ast.ClassDef():
                    yield from self._defaults(node)
                case ast.Name() | ast.Attribute():
                    yield from self._class_as_value(node)
                    yield from self._function_as_value(node)
                case _:
                    pass

    def value_of(self, expr: ast.expr) -> Domain:
        """What an expression may put into a field."""
        literal = literal_value(expr)
        if literal is not None:
            return Domain(frozenset({literal}))
        match expr:
            case ast.IfExp(body=body, orelse=orelse):
                return self.value_of(body).join(self.value_of(orelse))
            case ast.Attribute(value=owner, attr=name) if self._is_enum(owner):
                return Domain(frozenset({Value.of(EnumMember(self._enum_name(owner), name))}))
            case ast.Name() | ast.Attribute():
                constant = self._constant(expr)
                if constant is not None:
                    return Domain(frozenset({constant}))
            case _:
                pass
        where = f"{self._ctx.path}:{expr.lineno}"
        found = self._view.type_of(expr)
        domain = None if found is None else domain_of_type(found, self._view.judge)
        if domain is None:
            return Domain(opened_by=(where,))
        return Domain(domain.values, domain.numbers, (where,) if domain.opened_by else ())

    def _constant(self, expr: ast.Name | ast.Attribute) -> Value | None:
        name = self._ctx.qualified_name(expr)
        if name is None and isinstance(expr, ast.Name):
            name = f"{self._ctx.module}.{expr.id}"
        return None if name is None else self._constants.get(name)

    def _is_enum(self, owner: ast.expr) -> bool:
        found = as_class_object(self._view.type_of(owner))
        facts = None if found is None else self._view.class_facts(found.fullname)
        return facts is not None and facts.is_enum

    def _enum_name(self, owner: ast.expr) -> str:
        found = as_class_object(self._view.type_of(owner))
        assert found is not None  # checked by _is_enum
        return found.fullname

    def _call(self, node: ast.Call) -> Iterator[Write]:
        callee = self._functions.get(self._view.definition_of(node.func) or "")
        if callee is not None:
            yield from self._passed(callee, node)
            return
        constructed = self._constructed(node)
        if constructed is not None:
            yield from self._arguments(constructed, node, skip=0)
            return
        name = self._ctx.qualified_name(node.func)
        if name in REPLACERS and node.args:
            owner = as_named(self._view.type_of(node.args[0]))
            if owner is not None:
                yield from self._arguments(owner.fullname, node, skip=None)
        elif name == "builtins.setattr" and len(node.args) == 3:
            yield from self._setattr(node)

    def _passed(self, callee: Callee, node: ast.Call) -> Iterator[Write]:
        """What a call passes each parameter, and the defaults of those it leaves out."""
        if any(isinstance(a, ast.Starred) for a in node.args) or any(
            k.arg is None for k in node.keywords
        ):
            yield from self._open_parameters(callee, node, "unpacked arguments")
            return
        given = dict(zip(callee.params, node.args, strict=False))
        given.update((k.arg, k.value) for k in node.keywords if k.arg is not None)
        for name in callee.params:
            value = given.get(name)
            domain = self.value_of(value) if value is not None else callee.defaults.get(name)
            if domain is not None:
                span = self._ctx.span(value if value is not None else node)
                yield Write(parameter(callee.name, name), domain, span)

    def _open_parameters(self, callee: Callee, node: ast.AST, reason: str) -> Iterator[Write]:
        where = f"{self._ctx.path}:{getattr(node, 'lineno', 1)} ({reason})"
        span = self._ctx.span(node)
        for name in callee.params:
            yield Write(parameter(callee.name, name), Domain(opened_by=(where,)), span)

    def _function_as_value(self, node: ast.Name | ast.Attribute) -> Iterator[Write]:
        """A function passed on rather than called: its callers can't be listed."""
        callee = self._functions.get(self._view.definition_of(node) or "")
        if callee is None or not isinstance(node.ctx, ast.Load):
            return
        parent = self._ctx.parent(node)
        if isinstance(parent, ast.Call) and parent.func is node:
            return
        yield from self._open_parameters(callee, node, "passed on as a value")

    def _constructed(self, node: ast.Call) -> str | None:
        """The project class a call builds: `Order(...)`, or `cls(...)` in its methods."""
        found = as_class_object(self._view.type_of(node.func))
        return None if found is None else found.fullname

    def _arguments(self, owner: str, node: ast.Call, *, skip: int | None) -> Iterator[Write]:
        """Writes from a call's arguments: keywords by name, and positional arguments by
        field order (`skip` None: positional arguments aren't fields)."""
        facts = self._view.class_facts(owner)
        fields = () if facts is None else tuple(v.name for v in facts.fields)
        opened = any(isinstance(a, ast.Starred) for a in node.args) or any(
            k.arg is None for k in node.keywords
        )
        if opened or (skip is not None and len(node.args) > len(fields)):
            yield from self._open_all(owner, node, "built from unpacked arguments")
            return
        named = [(k.arg, k.value) for k in node.keywords if k.arg is not None]
        if skip is not None:
            named.extend(zip(fields, node.args, strict=False))
        for name, value in named:
            field = declaring_field(owner, name, self._view)
            if field is not None:
                yield Write(field, self.value_of(value), self._ctx.span(value))

    def constructions(self) -> Iterator[tuple[str, Construction]]:
        """Calls that build a project dataclass, giving every field explicitly."""
        for node in ast.walk(self._ctx.tree):
            if not isinstance(node, ast.Call):
                continue
            owner = as_class_object(self._view.type_of(node.func))
            facts = None if owner is None else self._view.class_facts(owner.fullname)
            if owner is None or facts is None or not facts.fields:
                continue
            span = self._ctx.span(node)
            if any(isinstance(a, ast.Starred) for a in node.args) or any(
                k.arg is None for k in node.keywords
            ):
                yield owner.fullname, Construction((), span)
                continue
            names = tuple(v.name for v in facts.fields)
            given = dict(zip(names, node.args, strict=False))
            given.update((k.arg, k.value) for k in node.keywords if k.arg is not None)
            if set(given) != set(names):
                yield owner.fullname, Construction((), span)
                continue
            shapes = tuple((name, self._shape(given[name])) for name in names)
            yield owner.fullname, Construction(shapes, span)

    def _shape(self, expr: ast.expr) -> Value | None:
        found = self.value_of(expr)
        if found.is_closed and len(found.values) == 1:
            return next(iter(found.values))
        return None

    def _setattr(self, node: ast.Call) -> Iterator[Write]:
        target, name, value = node.args
        owner = as_named(self._view.type_of(target))
        if owner is None:
            return
        match name:
            case ast.Constant(value=str(attr)):
                field = declaring_field(owner.fullname, attr, self._view)
                if field is not None:
                    yield Write(field, self.value_of(value), self._ctx.span(value))
            case _:
                yield from self._open_all(owner.fullname, node, "set by `setattr`")

    def _store(self, target: ast.expr, value: ast.expr | None) -> Iterator[Write]:
        match target:
            case ast.Attribute(value=owner_expr, attr=name):
                owner = as_named(self._view.type_of(owner_expr))
                field = None if owner is None else declaring_field(owner.fullname, name, self._view)
                if field is None:
                    return
                domain = (
                    self.value_of(value)
                    if value is not None
                    else Domain(opened_by=(f"{self._ctx.path}:{target.lineno}",))
                )
                yield Write(field, domain, self._ctx.span(target))
            case ast.Tuple(elts=items) | ast.List(elts=items):
                for item in items:
                    yield from self._store(item, None)
            case _:
                return

    def _defaults(self, node: ast.ClassDef) -> Iterator[Write]:
        """Values a class body gives its fields: `status: str = "open"`."""
        owner = self._ctx.class_fullname(node)
        if owner is None:
            return
        facts = self._view.class_facts(owner)
        if facts is not None and facts.is_enum:
            return  # members, not fields
        if facts is not None and (facts.is_model or self._built_by_library(facts)):
            reason = "built by a library"
            yield from self._open_all(owner, node, reason)
        for stmt in node.body:
            match stmt:
                case (
                    ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
                    | ast.Assign(targets=[ast.Name(id=name)], value=value)
                ):
                    field = declaring_field(owner, name, self._view)
                    if field is not None:
                        domain = self._default_value(value)
                        yield Write(field, domain, self._ctx.span(value), is_default=True)
                case _:
                    pass

    def _default_value(self, value: ast.expr) -> Domain:
        match value:
            case ast.Call(keywords=keywords) if self._ctx.qualified_name(value.func) in {
                "dataclasses.field",
                "attr.ib",
                "attrs.field",
                "attr.field",
            }:
                default = next((k.value for k in keywords if k.arg == "default"), None)
                if default is None:
                    return Domain(opened_by=(f"{self._ctx.path}:{value.lineno}",))
                return self.value_of(default)
            case _:
                return self.value_of(value)

    def _built_by_library(self, facts: ClassFacts) -> bool:
        return facts.has_unknown_base or any(a.startswith(LIBRARY_BUILT) for a in facts.ancestors)

    def _class_as_value(self, node: ast.Name | ast.Attribute) -> Iterator[Write]:
        """A project class used other than by calling it, testing for it, or reading its
        attributes: whoever receives it can build instances purist doesn't see."""
        if not isinstance(node.ctx, ast.Load):
            return
        found = as_class_object(self._view.type_of(node))
        if found is None:
            return
        parent = self._ctx.parent(node)
        match parent:
            case ast.Call(func=func) if func is node:
                return
            case ast.Call(func=func) if self._ctx.qualified_name(func) in {
                "builtins.isinstance",
                "builtins.issubclass",
                "typing.cast",
            }:
                return
            case ast.Tuple() if self._tests_class(parent):
                return
            case ast.Attribute() | ast.ClassDef() | ast.Subscript() | ast.BinOp():
                return  # members, bases, `type[C]`, `A | B`
            case _:
                yield from self._open_all(found.fullname, node, "passed on as a value")

    def _tests_class(self, items: ast.Tuple) -> bool:
        """`isinstance(x, (A, B))`."""
        match self._ctx.parent(items):
            case ast.Call(func=func):
                return self._ctx.qualified_name(func) in {
                    "builtins.isinstance",
                    "builtins.issubclass",
                }
            case _:
                return False

    def _open_all(self, owner: str, node: ast.AST, reason: str) -> Iterator[Write]:
        facts = self._view.class_facts(owner)
        if facts is None:
            return
        where = f"{self._ctx.path}:{getattr(node, 'lineno', 1)} ({reason})"
        names = {v.name for v in (*facts.fields, *facts.class_attributes, *facts.attributes)}
        for name in sorted(names):
            field = declaring_field(owner, name, self._view)
            if field is not None:
                yield Write(field, Domain(opened_by=(where,)), self._ctx.span(node))


def collect_field_values(writes: Iterable[Write]) -> MappingProxyType[str, FieldValues]:
    """Every field's domain, from all the writes into it."""
    domains: dict[str, Domain] = {}
    first: dict[str, dict[Value, Span]] = {}
    set_by_code: set[str] = set()
    for write in writes:
        if not write.is_default:
            set_by_code.add(write.field)
        domains[write.field] = domains.get(write.field, Domain()).join(write.domain)
        seen = first.setdefault(write.field, {})
        for value in write.domain.values:
            seen.setdefault(value, write.span)
    return MappingProxyType(
        {
            field: FieldValues(
                domain, MappingProxyType(first.get(field, {})), set_by_code=field in set_by_code
            )
            for field, domain in domains.items()
        }
    )
