"""DI: dependency injection. Services are built in the root and passed in. Core."""

import ast
from collections.abc import Sequence
from typing import Final

from purist.config.model import ALL_ZONES, NOT_ROOT, PURE_ZONES, ProjectKind, Zone, zone_of
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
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
)
from purist.semantic.properties import TypeJudge
from purist.semantic.purity import PurityTable
from purist.semantic.view import SemanticView
from purist.syntax.callgraph import function_fullname
from purist.syntax.classes import ancestry, extends_base, methods
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on_graph, on_typed
from purist.syntax.scopes import parameters

DI001: Final = RuleMeta(
    id="DI001",
    title="Services are built only in the composition root",
    in_tests=False,
    zones=NOT_ROOT,
    level=Level.TYPED,
    why="a class that builds its own collaborators can't be configured or tested without patching.",
    fix="take the service as a constructor parameter; build it in the composition root.",
)
DI002: Final = RuleMeta(
    id="DI002",
    title="Dependencies are Protocols",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="depending on a concrete class couples the service to one implementation.",
    fix="type the parameter as a Protocol or ABC that the concrete class implements.",
)
DI003: Final = RuleMeta(
    id="DI003",
    title="Core and kernel take values, not services",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="a service inside core is an effect that was passed in.",
    fix="pass the value the service would produce; let the shell call the service.",
)
DI004: Final = RuleMeta(
    id="DI004",
    title="Effects are passed in, not chosen by subclassing",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.GRAPH,
    why="a subclass that only replaces where a base method's effect goes (a log, a file, a "
    "clock) picks a dependency by inheritance: each new target needs a new class, and the "
    "choice is fixed in code instead of the composition root.",
    fix="take the effect as a constructor parameter (a callable or a Protocol) and pass the "
    "one you want from the composition root.",
)


def _first_party(facts: ClassFacts, judge: TypeJudge) -> bool:
    return facts.module.split(".", maxsplit=1)[0] in judge.first_party


def _service(t: TypeRef, judge: TypeJudge, *, concrete: bool) -> ClassFacts | None:
    """The first-party service class `t` refers to, looking inside unions.

    With `concrete`, interfaces (abstract classes) don't count.
    """
    match t:
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            if facts is None or not judge.is_service(name):
                return None
            return None if concrete and judge.is_interface(name) else facts
        case UnionT(members=members):
            found = tuple(
                f for f in (_service(m, judge, concrete=concrete) for m in members) if f is not None
            )
            return found[0] if found else None
        case (
            TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return None


def _shell_protocol(t: TypeRef, judge: TypeJudge, ctx: FileContext) -> ClassFacts | None:
    """A first-party Protocol defined in the shell or root, looking inside unions."""
    match t:
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            if facts is None or not facts.is_protocol or not _first_party(facts, judge):
                return None
            zone = zone_of(facts.module, ctx.config)
            return facts if zone in {Zone.SHELL, Zone.ROOT} else None
        case UnionT(members=members):
            found = tuple(
                f for f in (_shell_protocol(m, judge, ctx) for m in members) if f is not None
            )
            return found[0] if found else None
        case (
            TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return None


def _built_from_scoped_resource(node: ast.Call, ctx: FileContext) -> bool:
    """`Repo(connection)` inside `with engine.begin() as connection:`.

    A service bound to a resource the function opens (a transaction, a request) can't be
    built in the composition root, because the resource doesn't exist yet. This is the
    unit-of-work pattern.
    """
    function = ctx.enclosing_function(node)
    if function is None:
        return False
    opened = frozenset(
        name.id
        for block in ast.walk(function)
        if isinstance(block, ast.With | ast.AsyncWith)
        for item in block.items
        if item.optional_vars is not None
        for name in ast.walk(item.optional_vars)
        if isinstance(name, ast.Name)
    )
    arguments = (*node.args, *(keyword.value for keyword in node.keywords))
    return any(isinstance(a, ast.Name) and a.id in opened for a in arguments)


def _users_compose(ctx: FileContext) -> bool:
    """Library code outside core: its users are its composition root, so it builds its own
    objects and wires them together concretely (`Capture(console)`)."""
    return ctx.config.kind is ProjectKind.LIBRARY and ctx.zone not in PURE_ZONES


def _check_construction(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if _users_compose(ctx):
        return ()
    judge = view.judge
    callee = as_class_object(view.type_of(node.func))
    if callee is None:
        return ()
    facts = judge.classes.get(callee.fullname)
    if facts is None or not judge.is_service(callee.fullname):
        return ()
    private_here = facts.module == ctx.module and callee.fullname.rsplit(".", 1)[-1].startswith("_")
    # `with Client(...) as client:` opens a resource for this block; the function owns it.
    entered = isinstance(ctx.parent(node), ast.withitem)
    if private_here or entered or _built_from_scoped_resource(node, ctx):
        return ()
    name = callee.fullname.rsplit(".", 1)[-1]
    message = f"builds service `{name}` outside the composition root"
    io = judge.io_reason(callee.fullname)
    if io is not None:
        message += f"; it does I/O: {io}"
    return (ctx.diagnostic(DI001, node, message),)


def _check_dependencies(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if _users_compose(ctx):
        return ()
    judge = view.judge
    fullname = ctx.class_fullname(node)
    if fullname is None or not judge.is_service(fullname):
        return ()
    found: list[Diagnostic] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.FunctionDef) or stmt.name != "__init__":
            continue
        signature = view.signature(stmt)
        if signature is None:
            continue
        args = {arg.arg: arg for arg in parameters(stmt)}
        for param in signature.params[1:]:
            dependency = _service(param.type, judge, concrete=True)
            if dependency is not None:
                shown = dependency.fullname.rsplit(".", 1)[-1]
                what = f"`{node.name}` depends on concrete service `{shown}` (`{param.name}`)"
                found.append(ctx.diagnostic(DI002, args.get(param.name, stmt), what))
    return tuple(found)


def _check_core_params(
    node: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    judge = view.judge
    signature = view.signature(node)
    if signature is None:
        return ()
    args = {arg.arg: arg for arg in parameters(node)}
    found: list[Diagnostic] = []
    params = signature.params[1:] if ctx.is_method(node) else signature.params
    for param in params:
        service = _service(param.type, judge, concrete=False) or _shell_protocol(
            param.type, judge, ctx
        )
        if service is not None:
            shown = service.fullname.rsplit(".", 1)[-1]
            what = f"parameter `{param.name}` is the service type `{shown}`"
            found.append(ctx.diagnostic(DI003, args.get(param.name, node), what))
    return tuple(found)


def _check_swapped_effects(
    node: ast.ClassDef, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    """A class whose every method replaces a project base method that has an effect with
    another effect, and which adds no state: it exists only to send the effect elsewhere."""
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    own = methods(node)
    if _users_compose(ctx) or facts is None or facts.has_state or not own:
        return ()
    inherited = dict(facts.inherited_methods)
    logic = {entry.qualname: entry.logic_methods for entry in ancestry(node, ctx)}
    swapped: list[str] = []
    for method in own:
        base = inherited.get(method.name)
        name = function_fullname(method, ctx)
        # A hook or abstract method in the base is an interface to implement.
        if base is None or name is None or method.name not in logic.get(base, ()):
            return ()
        outward = f"{base}.{method.name}" in purity.outward and name in purity.outward
        if not outward or extends_base(method):
            return ()
        swapped.append(method.name)
    bases = sorted({inherited[name].rsplit(".", 1)[-1] for name in swapped})
    what = (
        f"`{node.name}` subclasses {_listed(bases)} only to change the effect of {_listed(swapped)}"
    )
    return (ctx.diagnostic(DI004, node, what),)


def _listed(names: Sequence[str]) -> str:
    """`a`, `a` and `b`, or `a`, `b` and `c`."""
    shown = [f"`{name}`" for name in names]
    return " and ".join(filter(None, (", ".join(shown[:-1]), shown[-1])))


RULES: Final = (
    on_typed(DI001, ast.Call, _check_construction),
    on_typed(DI002, ast.ClassDef, _check_dependencies),
    on_typed(DI003, ast.FunctionDef, _check_core_params),
    on_typed(DI003, ast.AsyncFunctionDef, _check_core_params),
    on_graph(DI004, ast.ClassDef, _check_swapped_effects),
)
