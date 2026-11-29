"""MOD: module-level state and import-time behavior. Core."""

import ast
import dataclasses
from collections import Counter
from typing import Final

from strictpy.config.model import ALL_ZONES, NOT_ROOT, PURE_ZONES
from strictpy.model.diagnostics import Autofix, Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import NamedT, TypeRef
from strictpy.semantic.properties import with_reason
from strictpy.semantic.purity import Impure, PurityTable
from strictpy.semantic.view import SemanticView
from strictpy.syntax.callgraph import call_site
from strictpy.syntax.context import FileContext, is_main_guard
from strictpy.syntax.effects import EFFECTFUL_CALLS
from strictpy.syntax.engine import Diagnostics, on, on_graph, on_typed
from strictpy.syntax.patterns import is_fresh_mutable

TEST_SETUP_CALLS: Final = frozenset({"pytest.importorskip", "_pytest.outcomes.importorskip"})
"""Calls a test module makes at import time by design: skip it if a dependency is absent."""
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

NESTED_SCOPES: Final = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)
"""Their bodies bind names in their own scope, not the module's."""

TYPE_FORMS: Final = frozenset(
    {
        *(
            f"{module}.{name}"
            for module in ("typing", "typing_extensions")
            for name in ("Annotated", "Union", "Optional", "Literal", "Callable", "Type")
        ),
        "collections.abc.Callable",
        *(f"builtins.{name}" for name in ("dict", "list", "set", "frozenset", "tuple", "type")),
    }
)
"""Subscripted, these build types: `X = Annotated[...]` is a type alias, not a constant."""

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
    fix="annotate it: `NAME: Final = ...` (for a type alias, `Name: TypeAlias = ...`).",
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
    in_tests=False,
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
        case ast.If(test=test, orelse=orelse) if is_main_guard(test) or _is_type_checking(test):
            return tuple(inner for part in orelse for inner in _flatten(part))
        case ast.If(body=body, orelse=orelse):
            return tuple(inner for part in (*body, *orelse) for inner in _flatten(part))
        case ast.Try(body=body, handlers=handlers, orelse=orelse, finalbody=final):
            parts = (*body, *(s for h in handlers for s in h.body), *orelse, *final)
            return tuple(inner for part in parts for inner in _flatten(part))
        case _:
            return (stmt,)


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


def _check_mutable_module_values(node: ast.Module, ctx: FileContext) -> Diagnostics:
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


def _is_type_expression(value: ast.expr, ctx: FileContext) -> bool:
    """`Annotated[...]`, `dict[str, int]`, `int | None`: the right side of a type alias."""
    match value:
        case ast.Subscript(value=form):
            return ctx.qualified_name(form) in TYPE_FORMS
        case ast.BinOp(left=left, op=ast.BitOr(), right=right):
            return any(
                (isinstance(side, ast.Constant) and side.value is None)
                or _is_type_expression(side, ctx)
                for side in (left, right)
            )
        case _:
            return False


def _rebound_names(tree: ast.Module) -> frozenset[str]:
    """Module-level names bound more than once, or declared `global` anywhere.

    `Final` on these would be a type error, so MOD002 offers no autofix for them.
    """
    counts = Counter(name for node in _module_scope(tree) for name in _bound_by(node))
    declared = {
        name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names
    }
    return frozenset({name for name, count in counts.items() if count > 1} | declared)


def _module_scope(node: ast.AST) -> tuple[ast.AST, ...]:
    """Nodes whose bindings land in the module's namespace (not inside defs or classes)."""
    return tuple(
        found
        for child in ast.iter_child_nodes(node)
        for found in (
            (child,) if isinstance(child, NESTED_SCOPES) else (child, *_module_scope(child))
        )
    )


def _bound_by(node: ast.AST) -> tuple[str, ...]:
    match node:
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
            return (name,)
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
            return (name,)
        case ast.alias(name=name, asname=asname):
            return (asname or name.split(".")[0],)
        case _:
            return ()


def _add_final(stmt: ast.Assign | ast.AnnAssign, ctx: FileContext) -> Autofix | None:
    """`X = v` to `X: Final = v`, or `X: T = v` to `X: Final[T] = v`. None if `Final` can't
    be named here."""
    named = _typing_name("Final", ctx)
    if named is None:
        return None
    written, imports = named
    if isinstance(stmt, ast.AnnAssign):
        edits = (
            ctx.insert_at_start(stmt.annotation, f"{written}["),
            ctx.insert_at_end(stmt.annotation, "]"),
        )
        return Autofix(edits, imports)
    return Autofix((ctx.insert_at_end(stmt.targets[0], f": {written}"),), imports)


def _typing_name(name: str, ctx: FileContext) -> tuple[str, frozenset[str]] | None:
    """How to write `typing.<name>` in this file, and what must be imported for it."""
    wanted = {f"typing.{name}", f"typing_extensions.{name}"}
    for local, target in sorted(ctx.imports.items()):
        if target in wanted:
            return local, frozenset()
    for local, target in sorted(ctx.imports.items()):
        if target in {"typing", "typing_extensions"}:
            return f"{local}.{name}", frozenset()
    if name in ctx.bound_names:
        return None  # the plain name means something else here
    return name, frozenset({f"typing.{name}"})


def _declared_for_type_checking(tree: ast.Module) -> frozenset[str]:
    """Names bound in a top-level `if TYPE_CHECKING:` body.

    `if TYPE_CHECKING: import x` / `else: x = load()` gives the checker a type for a value
    built at runtime; `Final` on the runtime binding would clash with the import.
    """
    return frozenset(
        name
        for stmt in tree.body
        if isinstance(stmt, ast.If) and _is_type_checking(stmt.test)
        for inner in stmt.body
        for node in (inner, *_module_scope(inner))
        for name in _bound_by(node)
    )


def _check_final(node: ast.Module, ctx: FileContext) -> Diagnostics:
    rebound = _rebound_names(node)
    declared = _declared_for_type_checking(node)
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        if not isinstance(stmt, ast.Assign | ast.AnnAssign) or _is_exempt_binding(stmt, ctx):
            continue
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        match targets:
            case [ast.Name(id=name)] if _is_dunder(name) or name in declared:
                pass
            case [ast.Name(id=name)] if stmt.value is not None and _is_type_expression(
                stmt.value, ctx
            ):
                found.append(
                    ctx.diagnostic(
                        MOD002,
                        stmt,
                        f"module-level type alias `{name}` is implicit",
                        fix=f"write `{name}: TypeAlias = ...`, or `type {name} = ...` where "
                        "your libraries accept it (`Final` would stop it being a type).",
                        # No autofix: `type` can change runtime behavior (FastAPI, pydantic),
                        # and ruff's UP040 flags `TypeAlias` on Python 3.12+.
                    )
                )
            case [ast.Name(id=name)]:
                what = f"module-level `{name}` is not `Final`"
                autofix = None if name in rebound else _add_final(stmt, ctx)
                found.append(ctx.diagnostic(MOD002, stmt, what, autofix=autofix))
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


def _built_here(tree: ast.Module) -> frozenset[str]:
    """Module-level names this module assigns from a call: `router = APIRouter()`."""
    return frozenset(
        name
        for stmt in module_statements(tree)
        for name, value in _assigned_values(stmt)
        if isinstance(value, ast.Call)
    )


def _configured_object(call: ast.Call, built: frozenset[str]) -> ast.Name | None:
    """`router` in `router.include_router(...)`, when this module built `router`."""
    target = call.func
    while isinstance(target, ast.Attribute):
        target = target.value
    if call.func is target or not isinstance(target, ast.Name) or target.id not in built:
        return None
    return target


def _check_import_time(node: ast.Module, ctx: FileContext) -> Diagnostics:
    built = _built_here(node)
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        match stmt:
            case ast.Expr(value=ast.Call() as call) if _configured_object(call, built) is not None:
                pass  # configuring an object built here: the typed check decides
            case ast.Expr(value=ast.Call(func=func)) if (
                ctx.is_test and ctx.qualified_name(func) in TEST_SETUP_CALLS
            ):
                pass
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


def _check_environment(node: ast.Name | ast.Attribute, ctx: FileContext) -> Diagnostics:
    name = ctx.qualified_name(node)
    if name not in ENVIRONMENT_READS:
        return ()
    return (ctx.diagnostic(MOD004, node, f"`{name}` read outside the composition root"),)


MOD001_TYPED: Final = dataclasses.replace(MOD001, level=Level.TYPED)


def _check_typed_module_values(
    node: ast.Module, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        for name, value in _assigned_values(stmt)[:1]:
            variable = view.variable(name)
            if variable is None or _is_dunder(name) or _is_sentinel(value, ctx):
                continue
            # The value's own type: an annotation such as `str | Sequence[str] | None = None`
            # is wider than what is stored.
            t = view.type_of(value) or variable.type
            reason = view.judge.mutable_reason(t, framework_ok=ctx.zone not in PURE_ZONES)
            # A test module's `runner = CliRunner()` is a tool; a shared list leaks between tests.
            if reason is None or (ctx.is_test and not view.judge.is_mutable_container(t)):
                continue
            what = f"module-level `{name}` has mutable type `{view.judge.describe(t)}`"
            found.append(ctx.diagnostic(MOD001_TYPED, stmt, with_reason(what, reason)))
    return tuple(found)


def _is_sentinel(value: ast.expr, ctx: FileContext) -> bool:
    """`MISSING = object()`: a bare `object` has no attributes to change."""
    return isinstance(value, ast.Call) and ctx.qualified_name(value.func) == "builtins.object"


MOD003_TYPED: Final = dataclasses.replace(MOD003, level=Level.TYPED)


def _check_configuration(node: ast.Module, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """`router.include_router(...)` on a router built here is wiring; on anything else it is
    an import-time effect. Without types it is not reported: Unknown is never an error."""
    built = _built_here(node)
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
            continue
        receiver = _configured_object(stmt.value, built)
        t = None if receiver is None else view.type_of(receiver)
        if t is None or _builds_framework_global_type(t, ctx, view):
            continue
        what = f"module-level call `{ast.unparse(stmt.value.func)}(...)` runs at import time"
        found.append(ctx.diagnostic(MOD003_TYPED, stmt, what, fix=_declaration_hint(t, ctx)))
    return tuple(found)


def _declaration_hint(t: TypeRef, ctx: FileContext) -> str | None:
    """The fix, plus how to declare the receiver's class a framework global, in the shell:
    a CLI spec or registry filled at import time may be a declaration that does no I/O."""
    if not isinstance(t, NamedT) or ctx.zone in PURE_ZONES:
        return None
    short = t.fullname.rsplit(".", 1)[-1]
    return (
        f"{MOD003.fix} If `{short}` only records declarations, like a router or a parser "
        f'spec, list it: `framework_globals = ["{t.fullname}"]`.'
    )


def _builds_framework_global_type(t: TypeRef, ctx: FileContext, view: SemanticView) -> bool:
    return ctx.zone not in PURE_ZONES and view.judge.is_framework_global(t)


MOD003_GRAPH: Final = dataclasses.replace(MOD003, level=Level.GRAPH)


def _builds_framework_global(value: ast.expr, ctx: FileContext, view: SemanticView) -> bool:
    """`router = APIRouter(...)`, `users = Table(...)`: a declaration the framework expects."""
    t = view.type_of(value)
    return t is not None and _builds_framework_global_type(t, ctx, view)


def _check_impure_initializers(
    node: ast.Module, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    found: list[Diagnostic] = []
    for stmt in module_statements(node):
        match stmt:
            case (
                ast.Assign(value=value)
                | ast.AnnAssign(value=ast.expr() as value)
                | ast.AugAssign(value=value)
            ) if not _builds_framework_global(value, ctx, view):
                calls = tuple(c for c in ast.walk(value) if isinstance(c, ast.Call))
            case _:
                calls = ()
        for call in calls:
            site = call_site(call, frozenset(), ctx, view)
            if site is not None and ctx.is_test and site.callee in TEST_SETUP_CALLS:
                continue
            if site is not None and isinstance(purity.of_call(site), Impure):
                what = f"`{site.shown}(...)` runs at import time and is impure: "
                found.append(ctx.diagnostic(MOD003_GRAPH, stmt, what + purity.explain(site)))
                break
    return tuple(found)


RULES: Final = (
    on(MOD001, ast.Module, _check_mutable_module_values),
    on_typed(MOD001_TYPED, ast.Module, _check_typed_module_values),
    on(MOD002, ast.Module, _check_final),
    on(MOD003, ast.Module, _check_import_time),
    on_typed(MOD003_TYPED, ast.Module, _check_configuration),
    on_graph(MOD003_GRAPH, ast.Module, _check_impure_initializers),
    on(MOD004, ast.Name, _check_environment),
    on(MOD004, ast.Attribute, _check_environment),
)
