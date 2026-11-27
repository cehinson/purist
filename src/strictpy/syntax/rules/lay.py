"""LAY: layering. Imports only flow from the shell towards the core. Core."""

import ast
from typing import Final

from strictpy.config.model import NOT_ROOT, PURE_ZONES, Zone, is_within, zone_of
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule

EFFECT_MODULES: Final = frozenset(
    {
        "aiohttp",
        "asyncio",
        "atexit",
        "boto3",
        "concurrent",
        "ctypes",
        "dotenv",
        "fileinput",
        "ftplib",
        "getpass",
        "glob",
        "http.client",
        "http.server",
        "httpx",
        "imaplib",
        "io",
        "locale",
        "logging",
        "mmap",
        "multiprocessing",
        "os",
        "platform",
        "poplib",
        "psycopg",
        "psycopg2",
        "pymysql",
        "random",
        "redis",
        "requests",
        "sched",
        "secrets",
        "select",
        "selectors",
        "shutil",
        "signal",
        "smtplib",
        "socket",
        "socketserver",
        "sqlalchemy",
        "sqlite3",
        "ssl",
        "subprocess",
        "sys",
        "tempfile",
        "threading",
        "time",
        "urllib.request",
        "urllib3",
        "webbrowser",
    }
)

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


def import_targets(node: ast.AST, ctx: FileContext) -> tuple[str, ...]:
    """Fully qualified names an import statement refers to."""
    match node:
        case ast.Import(names=aliases):
            return tuple(alias.name for alias in aliases)
        case ast.ImportFrom(module=module, names=aliases, level=level):
            base = ctx.resolve_import(module, level)
            if base is None:
                return ()
            return tuple(base if alias.name == "*" else f"{base}.{alias.name}" for alias in aliases)
        case _:
            return ()


def _is_first_party(module: str, ctx: FileContext) -> bool:
    top = module.split(".", maxsplit=1)[0]
    return top in ctx.config.first_party or top == ctx.module.split(".")[0]


def _first_party_in_zone(node: ast.AST, ctx: FileContext, zone: Zone) -> tuple[str, ...]:
    return tuple(
        target
        for target in import_targets(node, ctx)
        if _is_first_party(target, ctx) and zone_of(target, ctx.config) is zone
    )


def _check_shell_import(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    shell = _first_party_in_zone(node, ctx, Zone.SHELL)
    if not shell:
        return ()
    return (
        ctx.diagnostic(LAY001, node, f"{ctx.zone.value} module imports shell module `{shell[0]}`"),
    )


def _check_root_import(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if ctx.is_test:
        return ()  # tests wire real objects through the root's builders
    root = _first_party_in_zone(node, ctx, Zone.ROOT)
    if not root:
        return ()
    return (ctx.diagnostic(LAY002, node, f"imports the composition root `{root[0]}`"),)


def _check_effect_module(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    hits = tuple(
        effect
        for target in import_targets(node, ctx)
        for effect in sorted(EFFECT_MODULES)
        if is_within(target, effect)
    )
    if not hits:
        return ()
    return (
        ctx.diagnostic(LAY003, node, f"{ctx.zone.value} module imports effect module `{hits[0]}`"),
    )


def _check_async(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.AsyncFunctionDef(name=name):
            return (ctx.diagnostic(LAY004, node, f"`async def {name}` in {ctx.zone.value} code"),)
        case _:
            return ()


_IMPORTS: Final = (ast.Import, ast.ImportFrom)

RULES: Final = (
    SyntaxRule(meta=LAY001, node_types=_IMPORTS, check=_check_shell_import),
    SyntaxRule(meta=LAY002, node_types=_IMPORTS, check=_check_root_import),
    SyntaxRule(meta=LAY003, node_types=_IMPORTS, check=_check_effect_module),
    SyntaxRule(meta=LAY004, node_types=(ast.AsyncFunctionDef,), check=_check_async),
)
