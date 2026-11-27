"""MOD: module-level state and import-time behavior. Core."""

import ast
import dataclasses
from typing import Final

from strictpy.config.model import ALL_ZONES, NOT_ROOT
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import NamedT
from strictpy.semantic.purity import Impure
from strictpy.syntax.callgraph import call_site
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import EFFECTFUL_CALLS
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.patterns import is_fresh_mutable

IMPORT_TIME_EFFECTS: Final = EFFECTFUL_CALLS | frozenset(
    {
        "asyncio.get_event_loop",
        "asyncio.new_event_loop",
        "asyncio.run",
        "atexit.register",
        "boto3.client",
        "boto3.resource",
        "dotenv.load_dotenv",
        "httpx.AsyncClient",
        "httpx.Client",
        "httpx.get",
        "httpx.post",
        "logging.basicConfig",
        "logging.config.dictConfig",
        "logging.config.fileConfig",
        "os.chdir",
        "os.listdir",
        "os.makedirs",
        "os.mkdir",
        "os.scandir",
        "os.system",
        "os.walk",
        "psycopg.connect",
        "psycopg2.connect",
        "random.choice",
        "random.randint",
        "random.random",
        "random.seed",
        "redis.Redis",
        "requests.Session",
        "requests.delete",
        "requests.get",
        "requests.post",
        "requests.put",
        "requests.request",
        "signal.signal",
        "socket.create_connection",
        "socket.socket",
        "sqlalchemy.create_engine",
        "sqlite3.connect",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "subprocess.run",
        "tempfile.NamedTemporaryFile",
        "tempfile.TemporaryDirectory",
        "tempfile.mkdtemp",
        "tempfile.mkstemp",
        "threading.Thread",
        "threading.Timer",
        "time.monotonic",
        "time.sleep",
        "time.time",
        "urllib.request.urlopen",
    }
)
PATH_IO_METHODS: Final = frozenset(
    {
        "exists",
        "glob",
        "is_dir",
        "is_file",
        "iterdir",
        "mkdir",
        "open",
        "read_bytes",
        "read_text",
        "resolve",
        "rglob",
        "stat",
        "touch",
        "unlink",
        "write_bytes",
        "write_text",
    }
)
ENVIRONMENT_READS: Final = frozenset(
    {
        "dotenv.dotenv_values",
        "dotenv.find_dotenv",
        "dotenv.load_dotenv",
        "os.environ",
        "os.environb",
        "os.getenv",
        "os.getenvb",
        "os.putenv",
        "os.unsetenv",
        "sys.argv",
        "sys.orig_argv",
    }
)
TYPE_VARIABLE_FACTORIES: Final = frozenset(
    f"{module}.{name}"
    for module in ("typing", "typing_extensions")
    for name in ("TypeVar", "ParamSpec", "TypeVarTuple", "NewType")
)

MOD001: Final = RuleMeta(
    id="MOD001",
    title="Module-level values are immutable",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a mutable module-level value is a global variable.",
    fix="use an immutable value: `tuple(...)`, `frozenset(...)`, or `MappingProxyType(...)`.",
)
MOD002: Final = RuleMeta(
    id="MOD002",
    title="Module-level constants are Final",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="without `Final`, a constant can be reassigned and becomes a global.",
    fix="annotate it: `NAME: Final = ...` (for a type alias, use `type Name = ...`).",
)
MOD003: Final = RuleMeta(
    id="MOD003",
    title="No side effects at import time",
    zones=NOT_ROOT,
    level=Level.SYNTAX,
    why="import-time effects run in every importer, test, and tool, and hide dependencies.",
    fix="do it in the composition root, or inside a function the root calls.",
)
MOD004: Final = RuleMeta(
    id="MOD004",
    title="Environment and argv only in the composition root",
    zones=NOT_ROOT,
    level=Level.SYNTAX,
    why="config read from the environment in many places is hidden input.",
    fix="read it in the composition root, parse it into a frozen Settings value, and pass it in.",
)


def module_statements(tree: ast.Module) -> tuple[ast.stmt, ...]:
    """Statements that run at import time, without `__main__` and `TYPE_CHECKING` blocks."""
    return tuple(stmt for top in tree.body for stmt in _flatten(top))


def _flatten(stmt: ast.stmt) -> tuple[ast.stmt, ...]:
    match stmt:
        case ast.If(test=test) if _is_main_guard(test) or _is_type_checking(test):
            return ()
        case ast.If(body=body, orelse=orelse):
            return tuple(inner for part in (*body, *orelse) for inner in _flatten(part))
        case ast.Try(body=body, handlers=handlers, orelse=orelse, finalbody=final):
            parts = (*body, *(s for h in handlers for s in h.body), *orelse, *final)
            return tuple(inner for part in parts for inner in _flatten(part))
        case _:
            return (stmt,)


def _is_main_guard(test: ast.expr) -> bool:
    match test:
        case ast.Compare(
            left=ast.Name(id="__name__"), ops=[ast.Eq()], comparators=[ast.Constant("__main__")]
        ):
            return True
        case _:
            return False


def _is_type_checking(test: ast.expr) -> bool:
    match test:
        case ast.Name(id="TYPE_CHECKING") | ast.Attribute(attr="TYPE_CHECKING"):
            return True
        case _:
            return False


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _assigned_values(stmt: ast.stmt) -> tuple[tuple[str, ast.expr], ...]:
    match stmt:
        case ast.Assign(targets=targets, value=value):
            return tuple(
                (name.id, value)
                for target in targets
                for name in ast.walk(target)
                if isinstance(name, ast.Name)
            )
        case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
            return ((name, value),)
        case _:
            return ()


def _check_mutable_module_values(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not isinstance(node, ast.Module):
        return ()
    return tuple(
        ctx.diagnostic(MOD001, stmt, f"module-level `{name}` is a mutable value")
        for stmt in module_statements(node)
        for name, value in _assigned_values(stmt)[:1]
        if not _is_dunder(name) and is_fresh_mutable(value, ctx)
    )


def _is_final(annotation: ast.expr, ctx: FileContext) -> bool:
    target = annotation.value if isinstance(annotation, ast.Subscript) else annotation
    return ctx.qualified_name(target) in {"typing.Final", "typing_extensions.Final"}


def _is_exempt_binding(stmt: ast.Assign | ast.AnnAssign, ctx: FileContext) -> bool:
    match stmt:
        case ast.AnnAssign(annotation=annotation, value=None):
            return True
        case ast.AnnAssign(annotation=annotation):
            name = ctx.qualified_name(annotation)
            return _is_final(annotation, ctx) or name in {
                "typing.TypeAlias",
                "typing_extensions.TypeAlias",
            }
        case ast.Assign(value=ast.Call(func=func)):
            return ctx.qualified_name(func) in TYPE_VARIABLE_FACTORIES
        case _:
            return False


def _check_final(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not isinstance(node, ast.Module):
        return ()
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        if not isinstance(stmt, ast.Assign | ast.AnnAssign) or _is_exempt_binding(stmt, ctx):
            continue
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        match targets:
            case [ast.Name(id=name)] if _is_dunder(name):
                pass
            case [ast.Name(id=name)]:
                found.append(ctx.diagnostic(MOD002, stmt, f"module-level `{name}` is not `Final`"))
            case _:
                found.append(
                    ctx.diagnostic(
                        MOD002,
                        stmt,
                        "module-level assignment cannot be `Final`",
                        fix="assign each name separately as `NAME: Final = ...`.",
                    )
                )
    return tuple(found)


def _effect_calls(expr: ast.AST, ctx: FileContext) -> tuple[str, ...]:
    return tuple(
        name for node in ast.walk(expr) for name in (_effect_name(node, ctx),) if name is not None
    )


def _effect_name(node: ast.AST, ctx: FileContext) -> str | None:
    match node:
        case ast.Call(func=ast.Attribute(value=ast.Call(func=receiver), attr=method)) if (
            method in PATH_IO_METHODS and ctx.qualified_name(receiver) == "pathlib.Path"
        ):
            return f"Path(...).{method}"
        case ast.Call(func=func):
            name = ctx.qualified_name(func)
            return name.removeprefix("builtins.") if name in IMPORT_TIME_EFFECTS else None
        case _:
            return None


def _check_import_time(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not isinstance(node, ast.Module):
        return ()
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        match stmt:
            case ast.Expr(value=ast.Call() as call):
                what = f"module-level call `{ast.unparse(call.func)}(...)` runs at import time"
                found.append(ctx.diagnostic(MOD003, stmt, what))
            case (
                ast.Assign(value=value)
                | ast.AnnAssign(value=ast.expr() as value)
                | ast.AugAssign(value=value)
            ):
                found.extend(
                    ctx.diagnostic(MOD003, stmt, f"`{name}()` runs at import time")
                    for name in _effect_calls(value, ctx)[:1]
                )
            case _:
                pass
    return tuple(found)


def _check_environment(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if ctx.is_test:
        return ()  # tests read their own settings, such as a test database URL
    match node:
        case ast.Name() | ast.Attribute():
            name = ctx.qualified_name(node)
            if name in ENVIRONMENT_READS:
                return (
                    ctx.diagnostic(MOD004, node, f"`{name}` read outside the composition root"),
                )
            return ()
        case _:
            return ()


MOD001_TYPED: Final = dataclasses.replace(MOD001, level=Level.TYPED)
MUTABLE_BY_DESIGN: Final = frozenset({"logging.Logger"})
"""Module-level objects the design allows despite being mutable."""


def _check_typed_module_values(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    view = ctx.semantic
    if view is None or not isinstance(node, ast.Module):
        return ()
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        for name, _ in _assigned_values(stmt)[:1]:
            variable = view.variable(name)
            if variable is None or _is_dunder(name):
                continue
            exempt = isinstance(variable.type, NamedT) and variable.type.fullname in (
                MUTABLE_BY_DESIGN
            )
            if exempt or view.judge.is_deeply_immutable(variable.type):
                continue
            shown = view.judge.describe(variable.type)
            what = f"module-level `{name}` has mutable type `{shown}`"
            found.append(ctx.diagnostic(MOD001_TYPED, stmt, what))
    return tuple(found)


MOD003_GRAPH: Final = dataclasses.replace(MOD003, level=Level.GRAPH)
ALLOWED_AT_IMPORT: Final = frozenset({"logging.getLogger"})


def _check_impure_initializers(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    view = ctx.semantic
    purity = None if view is None else view.purity
    if view is None or purity is None or not isinstance(node, ast.Module):
        return ()
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        match stmt:
            case (
                ast.Assign(value=value)
                | ast.AnnAssign(value=ast.expr() as value)
                | ast.AugAssign(value=value)
            ):
                calls = tuple(c for c in ast.walk(value) if isinstance(c, ast.Call))
            case _:
                calls = ()
        for call in calls:
            if ctx.qualified_name(call.func) in ALLOWED_AT_IMPORT:
                continue
            site = call_site(call, frozenset(), ctx, view)
            if site is not None and isinstance(purity.of_call(site), Impure):
                what = f"`{site.shown}(...)` runs at import time and is impure: "
                found.append(ctx.diagnostic(MOD003_GRAPH, stmt, what + purity.explain(site)))
                break
    return tuple(found)


RULES: Final = (
    SyntaxRule(meta=MOD001, node_types=(ast.Module,), check=_check_mutable_module_values),
    SyntaxRule(meta=MOD003_GRAPH, node_types=(ast.Module,), check=_check_impure_initializers),
    SyntaxRule(meta=MOD001_TYPED, node_types=(ast.Module,), check=_check_typed_module_values),
    SyntaxRule(meta=MOD002, node_types=(ast.Module,), check=_check_final),
    SyntaxRule(meta=MOD003, node_types=(ast.Module,), check=_check_import_time),
    SyntaxRule(meta=MOD004, node_types=(ast.Name, ast.Attribute), check=_check_environment),
)
