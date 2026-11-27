"""DI: dependency injection. Services are built in the root and passed in. Core."""

import ast
from typing import Final

from strictpy.config.model import ALL_ZONES, PURE_ZONES, Zone, zone_of
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import (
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
)
from strictpy.semantic.properties import TypeJudge
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.patterns import parameters

DI001: Final = RuleMeta(
    id="DI001",
    title="Services are built only in the composition root",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a class that builds its own collaborators can't be configured or tested without patching.",
    fix="take the service as a constructor parameter; build it in the composition root.",
)
DI002: Final = RuleMeta(
    id="DI002",
    title="Dependencies are Protocols",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="depending on a concrete class couples the service to one implementation.",
    fix="type the parameter as a Protocol that the concrete class satisfies.",
)
DI003: Final = RuleMeta(
    id="DI003",
    title="Core and kernel take values, not services",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="a service inside core is an effect that was passed in.",
    fix="pass the value the service would produce; let the shell call the service.",
)


def _judge(ctx: FileContext) -> TypeJudge | None:
    return None if ctx.semantic is None else ctx.semantic.judge


def _first_party(facts: ClassFacts, judge: TypeJudge) -> bool:
    return facts.module.split(".", maxsplit=1)[0] in judge.first_party


def _service(t: TypeRef, judge: TypeJudge) -> ClassFacts | None:
    """The first-party service class `t` refers to, looking inside unions."""
    match t:
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            if facts is not None and facts.is_service and _first_party(facts, judge):
                return facts
            return None
        case UnionT(members=members):
            found = tuple(f for f in (_service(m, judge) for m in members) if f is not None)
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


def _check_construction(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    judge = _judge(ctx)
    view = ctx.semantic
    if judge is None or view is None or ctx.zone is Zone.ROOT or ctx.is_test:
        return ()
    if not isinstance(node, ast.Call):
        return ()
    callee = view.type_of(node.func)
    if not isinstance(callee, TypeObjT):
        return ()
    facts = judge.classes.get(callee.fullname)
    if facts is None or not facts.is_service or not _first_party(facts, judge):
        return ()
    private_here = facts.module == ctx.module and callee.fullname.rsplit(".", 1)[-1].startswith("_")
    if private_here:
        return ()
    name = callee.fullname.rsplit(".", 1)[-1]
    return (ctx.diagnostic(DI001, node, f"builds service `{name}` outside the composition root"),)


def _check_dependencies(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    judge = _judge(ctx)
    view = ctx.semantic
    if judge is None or view is None or not isinstance(node, ast.ClassDef):
        return ()
    fullname = ctx.class_fullname(node)
    owner = None if fullname is None else judge.classes.get(fullname)
    if owner is None or not owner.is_service:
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
            dependency = _service(param.type, judge)
            if dependency is not None:
                shown = dependency.fullname.rsplit(".", 1)[-1]
                what = f"`{node.name}` depends on concrete service `{shown}` (`{param.name}`)"
                found.append(ctx.diagnostic(DI002, args.get(param.name, stmt), what))
    return tuple(found)


def _check_core_params(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    judge = _judge(ctx)
    view = ctx.semantic
    if judge is None or view is None:
        return ()
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return ()
    signature = view.signature(node)
    if signature is None:
        return ()
    args = {arg.arg: arg for arg in parameters(node)}
    found: list[Diagnostic] = []
    params = signature.params[1:] if ctx.is_method(node) else signature.params
    for param in params:
        service = _service(param.type, judge) or _shell_protocol(param.type, judge, ctx)
        if service is not None:
            shown = service.fullname.rsplit(".", 1)[-1]
            what = f"parameter `{param.name}` is the service type `{shown}`"
            found.append(ctx.diagnostic(DI003, args.get(param.name, node), what))
    return tuple(found)


RULES: Final = (
    SyntaxRule(meta=DI001, node_types=(ast.Call,), check=_check_construction),
    SyntaxRule(meta=DI002, node_types=(ast.ClassDef,), check=_check_dependencies),
    SyntaxRule(
        meta=DI003, node_types=(ast.FunctionDef, ast.AsyncFunctionDef), check=_check_core_params
    ),
)
