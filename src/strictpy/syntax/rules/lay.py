"""LAY: layering. Imports only flow from the shell towards the core. Core."""

import ast
from typing import Final

from strictpy.config.model import NOT_ROOT, PURE_ZONES, Zone, is_within, zone_of
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.modules import EFFECT_MODULES
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import Diagnostics, on

LAY001: Final = RuleMeta(
    id="LAY001",
    title="Core and kernel do not import the shell",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="if core depends on I/O code, core is no longer pure.",
    fix="move what core needs into core, or have the shell pass the result in as a value.",
)
LAY002: Final = RuleMeta(
    id="LAY002",
    title="Nothing imports the composition root",
    in_tests=False,
    zones=NOT_ROOT,
    level=Level.SYNTAX,
    why="importing the root turns it into a service locator and hides dependencies.",
    fix="have the composition root pass the dependency in.",
)
LAY003: Final = RuleMeta(
    id="LAY003",
    title="No effect-only modules in core and kernel",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="these modules exist to do I/O, read the system, or coordinate threads.",
    fix="do the effect in the shell and pass the result in as a value.",
)
LAY004: Final = RuleMeta(
    id="LAY004",
    title="No async in core and kernel",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="async exists to wait on effects; concurrency belongs in the shell.",
    fix=(
        "make this a plain function; the shell awaits I/O and passes the results in. "
        "If logic needs more data partway through, return a 'need X' variant."
    ),
)


type ImportNode = ast.Import | ast.ImportFrom

SYS_CONSTANTS: Final = frozenset(
    {
        "byteorder",
        "float_info",
        "hexversion",
        "implementation",
        "int_info",
        "intern",
        "maxsize",
        "platform",
        "version_info",
    }
)
"""What `sys` offers that is fixed while the interpreter runs, so core may read it. Not
`argv`, `path`, `modules`, the streams, or `exit`."""


def import_targets(node: ImportNode, ctx: FileContext) -> tuple[str, ...]:
    """Fully qualified names an import statement refers to."""
    match node:
        case ast.Import(names=aliases):
            return tuple(alias.name for alias in aliases)
        case ast.ImportFrom(module=module, names=aliases, level=level):
            base = ctx.resolve_import(module, level)
            if base is None:
                return ()
            return tuple(base if alias.name == "*" else f"{base}.{alias.name}" for alias in aliases)


def _is_first_party(module: str, ctx: FileContext) -> bool:
    top = module.split(".", maxsplit=1)[0]
    return top in ctx.config.first_party or top == ctx.module.split(".")[0]


def _first_party_in_zone(node: ImportNode, ctx: FileContext, zone: Zone) -> tuple[str, ...]:
    return tuple(
        target
        for target in import_targets(node, ctx)
        if _is_first_party(target, ctx) and zone_of(target, ctx.config) is zone
    )


def _check_shell_import(node: ImportNode, ctx: FileContext) -> Diagnostics:
    shell = _first_party_in_zone(node, ctx, Zone.SHELL)
    if not shell:
        return ()
    module = _imported_module(node, ctx) or shell[0]
    fix = f"{LAY001.fix} If `{module}` is pure, add it to `core` (or `kernel`)."
    what = f"{ctx.zone.value} module imports shell module `{shell[0]}`"
    return (ctx.diagnostic(LAY001, node, what, fix=fix),)


def _imported_module(node: ImportNode, ctx: FileContext) -> str | None:
    """The module an import statement reads: `a.b` for `from a.b import c` or `import a.b`."""
    match node:
        case ast.ImportFrom(module=module, level=level):
            return ctx.resolve_import(module, level)
        case ast.Import(names=aliases):
            return aliases[0].name


def _check_root_import(node: ImportNode, ctx: FileContext) -> Diagnostics:
    root = _first_party_in_zone(node, ctx, Zone.ROOT)
    if not root:
        return ()
    return (ctx.diagnostic(LAY002, node, f"imports the composition root `{root[0]}`"),)


def _reads_interpreter_constants(target: str, node: ImportNode, ctx: FileContext) -> bool:
    """`sys` used only for what is fixed while the interpreter runs: `sys.version_info`."""
    match node:
        case ast.ImportFrom():
            return target.removeprefix("sys.") in SYS_CONSTANTS
        case ast.Import(names=aliases):
            if target != "sys":
                return False
            bound = {alias.asname or alias.name for alias in aliases if alias.name == "sys"}
            uses = (n for n in ast.walk(ctx.tree) if isinstance(n, ast.Name) and n.id in bound)
            return all(_constant_read(use, ctx) for use in uses)


def _constant_read(name: ast.Name, ctx: FileContext) -> bool:
    parent = ctx.parent(name)
    return isinstance(parent, ast.Attribute) and parent.attr in SYS_CONSTANTS


def _check_effect_module(node: ImportNode, ctx: FileContext) -> Diagnostics:
    # The project's own modules are layered by LAY001, even when their name is on the list
    # (httpx's own `from ._exceptions import ...`).
    hits = tuple(
        effect
        for target in import_targets(node, ctx)
        if not _is_first_party(target, ctx) and not _reads_interpreter_constants(target, node, ctx)
        for effect in sorted(EFFECT_MODULES | ctx.config.io_modules)
        if is_within(target, effect)
    )
    if not hits:
        return ()
    return (
        ctx.diagnostic(LAY003, node, f"{ctx.zone.value} module imports effect module `{hits[0]}`"),
    )


def _check_async(node: ast.AsyncFunctionDef, ctx: FileContext) -> Diagnostics:
    return (ctx.diagnostic(LAY004, node, f"`async def {node.name}` in {ctx.zone.value} code"),)


RULES: Final = (
    on(LAY001, ast.Import, _check_shell_import),
    on(LAY001, ast.ImportFrom, _check_shell_import),
    on(LAY002, ast.Import, _check_root_import),
    on(LAY002, ast.ImportFrom, _check_root_import),
    on(LAY003, ast.Import, _check_effect_module),
    on(LAY003, ast.ImportFrom, _check_effect_module),
    on(LAY004, ast.AsyncFunctionDef, _check_async),
)
