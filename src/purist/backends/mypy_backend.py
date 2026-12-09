"""The mypy backend. Shell: runs the project's own mypy and lowers its results to facts.

mypy is not a dependency of purist. This module is only imported by the composition
root after it has checked that mypy is installed in the environment purist runs in.

mypy is compiled with mypyc, so its visitor classes can't be subclassed here. Expressions
come from `get_subexpressions`, and definitions from a small walk over statements.
"""

import configparser
import dataclasses
import importlib.util
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from fnmatch import fnmatch
from pathlib import Path
from types import MappingProxyType
from typing import Final, final

from mypy import build, defaults, errorcodes
from mypy.errors import CompileError
from mypy.lookup import lookup_fully_qualified
from mypy.main import process_options
from mypy.modulefinder import BuildSource
from mypy.nodes import (
    ARG_OPT,
    ARG_POS,
    ARG_STAR,
    ARG_STAR2,
    FUNC_NO_INFO,
    IS_ABSTRACT,
    AssignmentStmt,
    Block,
    CallExpr,
    ClassDef,
    Decorator,
    Expression,
    ExpressionStmt,
    FakeInfo,
    ForStmt,
    FuncDef,
    IfStmt,
    MatchStmt,
    MemberExpr,
    MypyFile,
    NameExpr,
    OverloadedFuncDef,
    RaiseStmt,
    Statement,
    StrExpr,
    TryStmt,
    TypeInfo,
    Var,
    WhileStmt,
    WithStmt,
)
from mypy.options import Options
from mypy.server.subexpr import get_subexpressions
from mypy.typeops import get_all_type_vars
from mypy.types import (
    AnyType,
    CallableType,
    Instance,
    LiteralType,
    NoneType,
    Overloaded,
    ParamSpecType,
    TupleType,
    Type,
    TypeAliasType,
    TypedDictType,
    TypeType,
    TypeVarTupleType,
    TypeVarType,
    UninhabitedType,
    UnionType,
    get_proper_type,
)

from purist.backends.columns import mypy_spans
from purist.io.files import is_under, named_from_roots, relative_display
from purist.model.diagnostics import Diagnostic, Span, unreachable_cause
from purist.model.environment import PythonEnvironment
from purist.model.lines import source_lines
from purist.model.rules import MYPY_RULE_ID
from purist.semantic.backend import TypesStopped
from purist.semantic.facts import (
    AnyT,
    CallableT,
    ClassFacts,
    LiteralT,
    ModuleTypes,
    NamedT,
    NoneT,
    Param,
    Signature,
    SpanKey,
    TupleT,
    TypeFacts,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    Variable,
)
from purist.semantic.ownership import LIMIT, SAME, Binds, Owner, Parameter, Returns

EXHAUSTIVE: Final = "exhaustive-match"
MISSING_IMPORTS: Final = frozenset({"import", "import-not-found", "import-untyped"})
"""mypy's errors for packages it can't find or that have no types. The coverage note names
those packages once, instead of one finding per import."""
MAX_BLOCKED: Final = 20
"""Files the type tier leaves out before it gives up: past this, the project's setup is
wrong (its source roots, say), not a few files."""
BLOCKING_LINE: Final = re.compile(r"^(?P<path>.+?\.pyi?)(?::\d+){0,2}: error: (?P<message>.*)$")
ERROR_LINE: Final = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+): error: "
    r"(?P<message>.*?)(?:  \[(?P<code>[\w-]+)\])?$"
)


@final
class MypyBackend:
    """Runs mypy once over the project, with the project's mypy configuration."""

    def analyze(
        self,
        files: tuple[Path, ...],
        root: Path,
        *,
        search_paths: tuple[Path, ...] = (),
        names: tuple[str, ...] = (),
        python: PythonEnvironment | None = None,
    ) -> TypeFacts:
        """Type-check `files` and lower mypy's results into facts. mypy's own errors are
        the project's only if it configures mypy: otherwise mypy is only where purist
        gets its types, and the project may check types some other way, or not at all."""
        config = _config_file(root)
        args = ["--show-column-numbers", "--no-error-summary", *_config_args(root, config)]
        found, options = process_options([*args, *(str(f) for f in files)])
        if python is not None:
            _use_environment(options, python, _configured_keys(config))
        options.plugins, unavailable = _importable_plugins(options.plugins)
        named = [_named_from_roots(source, search_paths) for source in found]
        sources, shadowed = _unique_modules(named, root)
        # SUM005 needs mypy's exhaustiveness check. Unless the project turned it on itself,
        # its errors are purist's to report, not the project's type errors.
        # The config's codes are still names here; mypy resolves them when the build starts.
        ours = EXHAUSTIVE not in options.enable_error_code
        options.enabled_error_codes.add(errorcodes.EXHAUSTIVE_MATCH)
        options.disabled_error_codes.discard(errorcodes.EXHAUSTIVE_MATCH)
        for source in sources:
            assert source.path is not None  # files given by path always have one
            source.text = Path(source.path).read_text(encoding="utf-8")
        options.export_types = True
        options.preserve_asts = True
        # Without the source roots, checking one file finds the project's own packages
        # installed in site-packages (an editable install) and skips them as untyped.
        options.mypy_path = [*options.mypy_path, *(str(p) for p in search_paths)]
        checked = frozenset(
            path
            for f in files
            if _in_mypy_scope(path := relative_display(f.resolve(), root), options, root)
        )
        result, sources, blocked = _build(sources, options, root)
        texts = {source.module: source.text or "" for source in sources}
        lowering = _Lowering(frozenset(texts))
        errors = _errors(result.errors, root)
        inexhaustive = _inexhaustive_matches(errors, sources, root)
        modules = {
            name: dataclasses.replace(
                lowering.module(tree, result.types, texts[name]),
                inexhaustive_matches=inexhaustive.get(name, frozenset()),
            )
            for name, tree in result.files.items()
            if name in texts
        }
        return TypeFacts(
            modules=MappingProxyType(modules),
            classes=MappingProxyType(dict(lowering.classes)),
            type_errors=tuple(
                e
                for e in errors
                if config is not None
                and e.span.path in checked
                and not (ours and _is_inexhaustive(e))
                and not _is_missing_import(e)
            ),
            canonical_names=MappingProxyType(_canonical_names(names, result.files)),
            unresolved=_unresolved(result, frozenset(texts)),
            returns=MappingProxyType(dict(lowering.returns)),
            notes=(
                *_plugins_note(unavailable),
                *_shadowed_note(shadowed),
                *_blocked_note(blocked),
            ),
        )


def _named_from_roots(source: BuildSource, roots: tuple[Path, ...]) -> BuildSource:
    """The file named the way purist names it (`module_name`): from the deepest source root
    that holds it. mypy's own way climbs through `__init__.py` files, which in a
    namespace package (`src/poetry/core/...` without `src/poetry/__init__.py`) gives
    `core...` for a file the project imports as `poetry.core...`: mypy then stops, as it
    finds one file under two names, and the types it has are under names purist doesn't
    look up."""
    named = None if source.path is None else named_from_roots(Path(source.path).resolve(), roots)
    if named is None:
        return source
    base, module, _ = named
    return BuildSource(source.path, module or source.module, source.text, str(base))


def _unique_modules(
    sources: list[BuildSource], root: Path
) -> tuple[list[BuildSource], tuple[tuple[str, str, str], ...]]:
    """One file per module name, and (module, left out, kept) for the rest. mypy stops at
    the first two files with one name (`examples/a/handlers.py` and `examples/b/handlers.py`,
    each run as a script), so the whole project would go without types. The shallowest
    file keeps the name."""
    by_module: dict[str, list[BuildSource]] = {}
    for source in sources:
        by_module.setdefault(source.module, []).append(source)
    kept: list[BuildSource] = []
    shadowed: list[tuple[str, str, str]] = []
    for module, group in by_module.items():
        ordered = sorted(group, key=lambda s: (len(Path(s.path or "").parts), s.path or ""))
        kept.append(ordered[0])
        shown = relative_display(Path(ordered[0].path or "").resolve(), root)
        shadowed.extend(
            (module, relative_display(Path(s.path or "").resolve(), root), shown)
            for s in ordered[1:]
        )
    return kept, tuple(shadowed)


def _shadowed_note(shadowed: tuple[tuple[str, str, str], ...]) -> tuple[str, ...]:
    if not shadowed:
        return ()
    module, left_out, kept = shadowed[0]
    more = f" and {len(shadowed) - 1} more" if len(shadowed) > 1 else ""
    return (
        f"{len(shadowed)} file(s) have a module name another file has, so the rules that "
        f"need types skip them: {left_out} is `{module}`, like {kept}{more}. Set "
        "`exclude` for scripts and examples, or add `__init__.py` files.",
    )


def _build(
    sources: list[BuildSource], options: Options, root: Path
) -> tuple[build.BuildResult, list[BuildSource], tuple[tuple[str, str], ...]]:
    """mypy's build, leaving out each file it stops on, with (file, why) for each. One
    file mypy can't take (found under two module names, a syntax error it can't skip)
    stops the whole build: without it, the rest of the project still gets types. The
    blocking error is the last one mypy reports. Raises `TypesStopped` when the error
    names no file being checked, or too many files block."""
    blocked: list[tuple[str, str]] = []
    while True:
        try:
            return build.build(sources, options), sources, tuple(blocked)
        except CompileError as error:
            path, reason = _blocking_error(error.messages)
            left = [s for s in sources if s.path is None or Path(s.path).resolve() != path]
            if path is None or len(left) == len(sources) or len(blocked) == MAX_BLOCKED:
                raise TypesStopped(_stop_reason(error.messages, root)) from error
            blocked.append((relative_display(path, root), reason))
            sources = left


def _blocking_error(messages: Sequence[str]) -> tuple[Path | None, str]:
    for message in reversed(messages):
        match = BLOCKING_LINE.match(message)
        if match is not None:
            return Path(match.group("path")).resolve(), match.group("message")
    return None, ""


def _blocked_note(blocked: tuple[tuple[str, str], ...]) -> tuple[str, ...]:
    if not blocked:
        return ()
    path, reason = blocked[0]
    more = f" and {len(blocked) - 1} more" if len(blocked) > 1 else ""
    return (
        f"mypy can't check {len(blocked)} file(s), so the rules that need types skip "
        f"them: {path} ({reason}){more}.",
    )


def _stop_reason(messages: Sequence[str], root: Path) -> str:
    """mypy's blocking error, with the project's paths made relative."""
    path, reason = _blocking_error(messages)
    if path is None:
        return messages[-1] if messages else "mypy reported a blocking error"
    return f"{relative_display(path, root)}: {reason}"


def _is_inexhaustive(error: Diagnostic) -> bool:
    return error.what.endswith(f"[{EXHAUSTIVE}]")


def _is_missing_import(error: Diagnostic) -> bool:
    return any(error.what.endswith(f"[{code}]") for code in MISSING_IMPORTS)


def _inexhaustive_matches(
    errors: tuple[Diagnostic, ...], sources: list[BuildSource], root: Path
) -> dict[str, frozenset[int]]:
    """For each checked module, the lines of the `match` statements that miss a case."""
    modules = {
        relative_display(Path(s.path).resolve(), root): s.module
        for s in sources
        if s.path is not None
    }
    found: dict[str, set[int]] = {}
    for error in errors:
        module = modules.get(error.span.path)
        if module is not None and _is_inexhaustive(error):
            found.setdefault(module, set()).add(error.span.line)
    return {module: frozenset(lines) for module, lines in found.items()}


def _unresolved(result: build.BuildResult, checked: frozenset[str]) -> frozenset[str]:
    """Top-level packages the checked modules import that mypy could not find: not
    installed, or installed without type information."""
    missing = result.manager.missing_modules
    return frozenset(
        top
        for module in checked
        if module in result.graph
        for dep in result.graph[module].suppressed
        if missing.get(dep) == build.SuppressionReason.NOT_FOUND
        and (top := dep.split(".", maxsplit=1)[0]) not in result.graph
    )


def _canonical_names(names: tuple[str, ...], files: dict[str, MypyFile]) -> dict[str, str]:
    """Where each name (or `prefix.*` pattern) is defined, for those defined elsewhere."""
    found: dict[str, str] = {}
    for name in names:
        pattern = name.endswith(".*")
        target = name.removesuffix(".*")
        canonical = _defined_as(target, files)
        if canonical is not None and canonical != target:
            found[name] = f"{canonical}.*" if pattern else canonical
    return found


def _defined_as(name: str, files: dict[str, MypyFile]) -> str | None:
    """The full name of what `name` refers to: a re-exported function or class, or a
    method inherited from a base (`socket.socket.close` is `_socket.socket.close`)."""
    node = lookup_fully_qualified(name, files, raise_on_missing=False)
    if node is not None and node.node is not None:
        return node.node.fullname
    owner, _, member = name.rpartition(".")
    found = lookup_fully_qualified(owner, files, raise_on_missing=False) if owner else None
    info = None if found is None else found.node
    if isinstance(info, TypeInfo):
        inherited = info.get(member)
        if inherited is not None and inherited.node is not None:
            return inherited.node.fullname
    return None


def _inherited_methods(info: TypeInfo) -> tuple[tuple[str, str], ...]:
    """Each method a base defines, with the nearest base that does, leaving out `object`."""
    found: dict[str, str] = {}
    for base in info.mro[1:]:
        if base.fullname == "builtins.object":
            continue
        for key, symbol in base.names.items():
            if isinstance(symbol.node, FuncDef | Decorator | OverloadedFuncDef):
                found.setdefault(key, base.fullname)
    return tuple(sorted(found.items()))


def _not_implemented_interface(info: TypeInfo) -> bool:
    """A class whose public methods all just `raise NotImplementedError`: an interface."""
    public = tuple(
        symbol.node.func if isinstance(symbol.node, Decorator) else symbol.node
        for key, symbol in info.names.items()
        if not key.startswith("_") and isinstance(symbol.node, FuncDef | Decorator)
    )
    return bool(public) and all(_raises_not_implemented(func) for func in public)


def _raises_not_implemented(func: FuncDef) -> bool:
    body = func.body.body
    match body:
        case [ExpressionStmt(expr=StrExpr()), *rest]:
            statements = rest
        case _:
            statements = body
    match statements:
        case [RaiseStmt(expr=CallExpr(callee=NameExpr() as raised) | (NameExpr() as raised))]:
            return raised.fullname == "builtins.NotImplementedError"
        case _:
            return False


def _config_file(root: Path) -> Path | None:
    """The project's mypy configuration, found as mypy finds it: `mypy.ini`, then
    `.mypy.ini`, then `[tool.mypy]` in `pyproject.toml`, then `[mypy]` in `setup.cfg`."""
    for name in ("mypy.ini", ".mypy.ini"):
        if (root / name).is_file():
            return root / name
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as file:
            if "mypy" in tomllib.load(file).get("tool", {}):
                return pyproject
    setup = root / "setup.cfg"
    if setup.is_file():
        parser = configparser.ConfigParser()
        parser.read(setup, encoding="utf-8")
        if parser.has_section("mypy"):
            return setup
    return None


def _configured_keys(config: Path | None) -> frozenset[str]:
    """The settings the project's mypy configuration sets, with `_` for `-`."""
    if config is None:
        return frozenset()
    if config.suffix == ".toml":
        with config.open("rb") as file:
            table = tomllib.load(file).get("tool", {}).get("mypy", {})
        keys = frozenset(table) if isinstance(table, dict) else frozenset()
    else:
        parser = configparser.ConfigParser()
        parser.read(config, encoding="utf-8")
        keys = frozenset(parser["mypy"]) if parser.has_section("mypy") else frozenset()
    return frozenset(key.replace("-", "_") for key in keys)


def _use_environment(
    options: Options, python: PythonEnvironment, configured: frozenset[str]
) -> None:
    """Point mypy at the project's interpreter: mypy asks it where its packages are, and
    checks for its version of Python. What the project's own mypy configuration says
    comes first, `no_site_packages` included."""
    if "python_executable" not in configured and not options.no_site_packages:
        options.python_executable = str(python.executable)
    if "python_version" not in configured and python.version >= defaults.PYTHON3_VERSION_MIN:
        options.python_version = python.version


def _importable_plugins(plugins: Sequence[str]) -> tuple[list[str], tuple[str, ...]]:
    """The configured mypy plugins purist can import, and those it can't. mypy imports
    plugins into the process it runs in, which is purist's: installed as a tool, purist
    doesn't have the project's packages, and a plugin mypy can't import stops it. Without
    the plugin, mypy still has every other type. Plugins named by file are mypy's to find."""
    usable: list[str] = []
    unavailable: list[str] = []
    for plugin in plugins:
        module = plugin.rsplit(":", 1)[0] if ":" in Path(plugin).name else plugin
        top = module.split(".", maxsplit=1)[0]
        by_file = module.endswith(".py") or "/" in module or "\\" in module
        if by_file or importlib.util.find_spec(top) is not None:
            usable.append(plugin)
        else:
            unavailable.append(plugin)
    return usable, tuple(unavailable)


def _plugins_note(unavailable: tuple[str, ...]) -> tuple[str, ...]:
    if not unavailable:
        return ()
    packages = " ".join(f"--with {name.split('.', maxsplit=1)[0]}" for name in unavailable)
    return (
        f"mypy plugin(s) {', '.join(unavailable)} not installed where purist runs; checking "
        "without them, so the types they add are missing. Install them next to purist, "
        f"e.g. `uv tool install 'purist[types]' {packages}`.",
    )


def _in_mypy_scope(path: str, options: Options, root: Path) -> bool:
    """Whether the project's own mypy run checks `path`: it is inside the config's `files`,
    when set, and matches none of its `exclude` patterns. purist gives mypy every file, for
    types, but only the errors in these are the project's."""
    files = tuple(relative_display((root / f).resolve(), root) for f in options.files or ())
    inside = not files or is_under(path, files) or any(fnmatch(path, f) for f in files)
    return inside and not any(re.search(pattern, path) for pattern in options.exclude)


def _config_args(root: Path, config: Path | None) -> tuple[str, ...]:
    """Point mypy at the project's configuration. Without one, `pyproject.toml` still
    stops mypy from reading settings from the user's home folder."""
    pyproject = root / "pyproject.toml"
    chosen = config if config is not None else pyproject if pyproject.is_file() else None
    return () if chosen is None else ("--config-file", str(chosen))


def _errors(lines: list[str], root: Path) -> tuple[Diagnostic, ...]:
    found: list[Diagnostic] = []
    for line in lines:
        match = ERROR_LINE.match(line)
        if match is None:
            continue
        number, col = int(match.group("line")), max(int(match.group("col")) - 1, 0)
        code = match.group("code")
        span = Span(
            path=relative_display(Path(match.group("path")).resolve(), root),
            line=number,
            col=col,
            end_line=number,
            end_col=col,
        )
        found.append(
            Diagnostic(
                rule_id=MYPY_RULE_ID,
                span=span,
                what=match.group("message") + (f"  [{code}]" if code else ""),
                why="",
                fix="",
                cause=unreachable_cause(span) if code == "unreachable" else None,
            )
        )
    return tuple(found)


class _Lowering:
    """Lowers mypy types to `TypeRef`s, collecting facts for every class it meets."""

    def __init__(self, project: frozenset[str] = frozenset()) -> None:
        self.classes: dict[str, ClassFacts] = {}
        self.returns: dict[str, tuple[Returns, ...]] = {}
        """Library functions whose result may point into an argument (`TypeFacts.returns`).
        The project's own functions are followed through their code instead."""
        self._project = project
        self._seen: set[str] = set()
        self._pending: set[str] = set()
        self._aliases: set[str] = set()

    def _in_project(self, name: str) -> bool:
        parts = name.split(".")
        return any(".".join(parts[:i]) in self._project for i in range(1, len(parts)))

    def module(self, tree: MypyFile, types: Mapping[Expression, Type], text: str) -> ModuleTypes:
        expressions: dict[SpanKey, TypeRef] = {}
        definitions: dict[SpanKey, str] = {}
        lines = source_lines(text)
        spanned = tuple(
            ((expr.line, expr.column, expr.end_line, expr.end_column), expr)
            for expr in get_subexpressions(tree)
            if expr.end_line is not None and expr.end_column is not None
        )
        translated = mypy_spans(text, ((key, type(expr).__name__) for key, expr in spanned))
        for mypy_key, expr in spanned:
            found = types.get(expr)
            if found is None:
                continue
            if _is_ascii(lines, mypy_key[0]) and _is_ascii(lines, mypy_key[2]):
                key = mypy_key
            elif (ast_key := translated.get(mypy_key)) is not None:
                key = ast_key
            else:
                continue  # an expression that doesn't line up with one `ast` has
            expressions.setdefault(key, self.type(found))
            target = _definition(found)
            if target is not None:
                definitions.setdefault(key, target)
                if target not in self._seen and not self._in_project(target):
                    self._seen.add(target)
                    alternatives = _alternatives(found)
                    if any(returns.sources for returns in alternatives):
                        self.returns[target] = alternatives
        functions = {
            (func.line, func.name): signature
            for func in _functions(tree.defs)
            if (signature := self._signature(func)) is not None
        }
        variables = {
            name: Variable(name, self.type(node.type), is_final=node.is_final)
            for name, symbol in tree.names.items()
            if isinstance(node := symbol.node, Var)
            and node.type is not None
            and node.fullname == f"{tree.fullname}.{name}"
        }
        for definition in _classes(tree.defs):
            # A class in code mypy finds unreachable is never analyzed; its info is a stub.
            if not isinstance(definition.info, FakeInfo):
                self.record(definition.info)
        return ModuleTypes(
            module=tree.fullname,
            expressions=MappingProxyType(expressions),
            functions=MappingProxyType(functions),
            variables=MappingProxyType(variables),
            definitions=MappingProxyType(definitions),
        )

    def type(self, t: Type) -> TypeRef:
        """Lower a type, keeping alias names for messages and stopping at the second visit of
        a recursive alias (e.g. JSON)."""
        if not isinstance(t, TypeAliasType) or t.alias is None:
            return self._proper(t)
        name = t.alias.fullname
        short = name.rsplit(".", 1)[-1]
        if name in self._aliases:
            return UnknownT(short)  # the recursive reference inside the alias
        self._aliases.add(name)
        try:
            lowered = self._proper(t)
        finally:
            self._aliases.discard(name)
        match lowered:
            case NamedT() | UnionT():
                return dataclasses.replace(lowered, alias=short)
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
                return lowered  # spelled out in messages; their parts keep alias names

    def _proper(self, t: Type) -> TypeRef:  # noqa: PLR0912 (one case per mypy type)
        proper = get_proper_type(t)
        match proper:
            case Instance(type=info) if info.fullname == "builtins.tuple":
                item = self.type(proper.args[0]) if proper.args else AnyT()
                return TupleT((item,), variadic=True)
            case Instance(type=info):
                self.record(info)
                return NamedT(info.fullname, tuple(self.type(arg) for arg in proper.args))
            case TupleType(partial_fallback=fallback) if fallback.type.fullname != "builtins.tuple":
                self.record(fallback.type)
                return NamedT(fallback.type.fullname)
            case TupleType(items=items):
                return TupleT(tuple(self.type(item) for item in items), variadic=False)
            case UnionType(items=items):
                return UnionT(tuple(self.type(item) for item in items))
            case LiteralType(fallback=fallback):
                self.record(fallback.type)
                return LiteralT(fallback.type.fullname, proper.value_repr())
            case CallableType() | Overloaded() if proper.is_type_obj():
                info = proper.type_object()
                self.record(info)
                return TypeObjT(info.fullname)
            case CallableType() | Overloaded():
                return CallableT()
            case TypeType(item=Instance(type=info)):
                self.record(info)
                return TypeObjT(info.fullname)
            case TypeType():
                return TypeObjT("builtins.object")  # type[T] for a type variable or union
            case NoneType():
                return NoneT()
            case TypeVarType(name=name) | ParamSpecType(name=name) | TypeVarTupleType(name=name):
                return TypeVarT(name)
            case AnyType():
                return AnyT()
            case TypedDictType(fallback=Instance(type=info)) if info.typeddict_type is not None:
                self.record(info)
                return NamedT(info.fullname)  # a named TypedDict keeps its name
            case TypedDictType():
                return NamedT("builtins.dict")
            case UninhabitedType():
                return UnknownT("Never")
            case _:
                return UnknownT(str(proper))

    def record(self, info: TypeInfo) -> None:
        """Collect facts for a class, once."""
        name = info.fullname
        if name in self.classes or name in self._pending:
            return
        self._pending.add(name)
        dataclass = info.metadata.get("dataclass")
        attrs = info.metadata.get("attrs")
        pydantic = info.metadata.get("pydantic-mypy-metadata")
        record_meta = dataclass if dataclass is not None else attrs
        frozen = None if record_meta is None else bool(record_meta.get("frozen", False))
        config_ref = None
        if pydantic is not None:
            literal = pydantic.get("config", {}).get("frozen")
            frozen = literal if isinstance(literal, bool) else None
            config_ref = _model_config_ref(info)
        is_named_tuple = info.tuple_type is not None and name != "builtins.tuple"
        variables = _own_variables(info)
        is_record = record_meta is not None or is_named_tuple or pydantic is not None
        if record_meta is not None:
            field_names = frozenset(a["name"] for a in record_meta.get("attributes", ()))
        elif pydantic is not None:
            field_names = frozenset(pydantic.get("fields", {}))
        else:
            field_names = frozenset(key for key, _, _ in variables if not key.startswith("_"))
        fields = tuple(
            Variable(key, self.type(var_type), is_final=node.is_final)
            for key, node, var_type in variables
            if is_record and key in field_names and not node.is_classvar
        )
        class_attributes = tuple(
            Variable(key, self.type(var_type), is_final=node.is_final)
            for key, node, var_type in variables
            if node.is_initialized_in_class
            and not (is_record and key in field_names and not node.is_classvar)
        )
        self.classes[name] = ClassFacts(
            fullname=name,
            module=info.module_name,
            ancestors=tuple(base.fullname for base in info.mro),
            is_protocol=info.is_protocol,
            is_enum=info.is_enum,
            is_final=info.is_final,
            is_abstract=info.is_abstract or _not_implemented_interface(info),
            is_exception=info.has_base("builtins.BaseException"),
            is_named_tuple=is_named_tuple,
            is_newtype=info.is_newtype,
            frozen_record=frozen,
            fields=fields,
            class_attributes=class_attributes,
            is_model=pydantic is not None,
            config_ref=config_ref,
            is_typed_dict=info.typeddict_type is not None,
            attributes=tuple(
                Variable(key, self.type(var_type), is_final=node.is_final)
                for key, node, var_type in variables
            ),
            has_unknown_base=info.fallback_to_any,
            has_state=any(
                isinstance(symbol.node, Var)
                and "-" not in key
                and not _is_dunder(key)
                and not symbol.node.is_final
                and not (symbol.node.is_classvar and not symbol.node.has_explicit_value)
                for key, symbol in info.names.items()
            ),
            abstract_methods=frozenset(
                name for name, status in info.abstract_attributes if status == IS_ABSTRACT
            ),
            is_abc=info.metaclass_type is not None
            and info.metaclass_type.type.has_base("abc.ABCMeta"),
            is_stdlib=info.module_name.split(".", maxsplit=1)[0] in sys.stdlib_module_names,
            methods=frozenset(
                key
                for base in info.mro
                for key, symbol in base.names.items()
                if isinstance(symbol.node, FuncDef | Decorator | OverloadedFuncDef)
            ),
            inherited_methods=_inherited_methods(info),
        )
        self._pending.discard(name)

    def _signature(self, func: FuncDef) -> Signature | None:
        callable_type = func.type
        if not isinstance(callable_type, CallableType):
            return None
        params = tuple(
            Param(name, self.type(arg_type))
            for name, arg_type in zip(callable_type.arg_names, callable_type.arg_types, strict=True)
            if name is not None
        )
        return Signature(params=params, returns=self.type(callable_type.ret_type))


def _is_ascii(lines: tuple[str, ...], line: int) -> bool:
    """Whether a line is plain ASCII, where mypy's columns are `ast`'s. On other lines they
    are neither bytes nor characters, and `mypy_spans` translates them."""
    return 0 < line <= len(lines) and lines[line - 1].isascii()


DEEP_COPIES: Final = frozenset({"copy.deepcopy"})
"""Their signatures say they return their argument's type, but they share nothing."""
NEW: Final = Returns(())
TAKES_FUNCTION: Final = -1
"""`_depth` of a type variable inside a callable: the result may come from that function."""


def _alternatives(t: Type) -> tuple[Returns, ...]:
    """What a library function's result is made of, from its declared signature: one
    `Returns` per overload (`ownership.apply_any` picks those a call fits)."""
    return tuple(_signature_returns(item) for item in _callables(t))


def _signature_returns(item: CallableType) -> Returns:
    """The result is a type variable `T`: it comes from the parameters whose types hold a
    `T`, a copy of one typed `T`, or an item of one typed `list[T]`. Anything else, or a
    `T` that a function passed in could make, is a new value."""
    match item.definition:
        case FuncDef(type=CallableType() as declared) as definition:
            pass
        case Decorator(func=definition, var=Var(type=CallableType() as declared)):
            pass  # an overload, or a staticmethod or classmethod
        case _:
            return NEW
    kinds = declared.arg_kinds
    positional = (
        sum(1 for kind in kinds if kind == ARG_POS),
        None if ARG_STAR in kinds else sum(1 for kind in kinds if kind in {ARG_POS, ARG_OPT}),
    )
    if definition.is_static or definition.info is FUNC_NO_INFO:
        binds = Binds.FUNCTION
    else:
        binds = Binds.CLASS if definition.is_class else Binds.INSTANCE
    variables = _result_variables(declared.ret_type)
    if definition.fullname in DEEP_COPIES or not variables:
        return Returns((), binds, positional)
    sources: list[Owner] = []
    for variable in variables:
        found = tuple(
            (i, name, kind, depth)
            for i, (name, kind, arg_type) in enumerate(
                zip(declared.arg_names, kinds, declared.arg_types, strict=True)
            )
            if (depth := _depth(arg_type, variable)) is not None
        )
        if not found or any(
            depth == TAKES_FUNCTION or kind == ARG_STAR2 for _, _, kind, depth in found
        ):
            return Returns((), binds, positional)
        for i, name, kind, depth in found:
            layers = SAME.copied() if depth == 0 else SAME
            for _ in range(depth):
                layers = layers.inside()
            position = i if kind in {ARG_POS, ARG_OPT, ARG_STAR} else None
            parameter = Parameter(name or "", position, variadic=kind == ARG_STAR)
            sources.append(Owner(parameter, layers))
    return Returns(tuple(sources), binds, positional)


def _result_variables(t: Type) -> tuple[TypeVarType, ...]:
    """The type variables a result type is made of (`T`, `T | None`, `K | V`); empty if
    it is anything else."""
    proper = get_proper_type(t)
    parts = proper.items if isinstance(proper, UnionType) else [proper]
    found: list[TypeVarType] = []
    for part in parts:
        match get_proper_type(part):
            case NoneType():
                pass
            case TypeVarType() as variable:
                found.append(variable)
            case _:
                return ()
    return tuple(found)


def _depth(t: Type, variable: TypeVarType, budget: int = LIMIT) -> int | None:
    """How many layers into a value of type `t` a `variable` is: 0 for `T`, 1 for
    `list[T]`; None if it isn't there; `TAKES_FUNCTION` inside a callable or `type[T]`.
    Only `budget` levels down, so a recursive alias (`Json = list[Json] | ...`) ends."""
    if budget == 0:
        return None
    proper = get_proper_type(t)
    match proper:
        case TypeVarType(id=found) if found == variable.id:
            return 0
        case Instance(args=parts) | TupleType(items=parts):
            inner = _depths(parts, variable, budget - 1)
            return inner if inner is None or inner == TAKES_FUNCTION else inner + 1
        case UnionType(items=parts):
            return _depths(parts, variable, budget - 1)
        case CallableType(ret_type=made) | TypeType(item=made):
            # A function passed in may make a `T`; one that only takes `T`s (a sort key)
            # can't. `type[T]` makes them.
            mentioned = any(found.id == variable.id for found in get_all_type_vars(made))
            return TAKES_FUNCTION if mentioned else None
        case _:
            return None


def _depths(parts: Sequence[Type], variable: TypeVarType, budget: int) -> int | None:
    found = tuple(depth for part in parts if (depth := _depth(part, variable, budget)) is not None)
    if TAKES_FUNCTION in found:
        return TAKES_FUNCTION
    return min(found, default=None)


def _definition(t: Type) -> str | None:
    """Full name of the function a callable type comes from, if mypy knows it."""
    items = _callables(t)
    definition = items[0].definition if items else None
    return None if definition is None else definition.fullname


def _callables(t: Type) -> tuple[CallableType, ...]:
    """A function's signatures: one, or one per overload. None for a class."""
    proper = get_proper_type(t)
    match proper:
        case CallableType() if not proper.is_type_obj():
            return (proper,)
        case Overloaded() if not proper.is_type_obj():
            return tuple(proper.items)
        case _:
            return ()


def _model_config_ref(info: TypeInfo) -> str | None:
    """For `model_config = STRICT` in a pydantic model's body, the full name of `STRICT`.

    mypy's pydantic plugin only understands an inline `ConfigDict(...)`, so purist
    resolves named configs itself from the project's own module-level constants.
    """
    for stmt in info.defn.defs.body:
        match stmt:
            case AssignmentStmt(lvalues=[NameExpr(name="model_config")], rvalue=rvalue) if (
                isinstance(rvalue, NameExpr | MemberExpr) and rvalue.fullname
            ):
                return rvalue.fullname
            case _:
                pass
    return None


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _own_variables(info: TypeInfo) -> tuple[tuple[str, Var, Type], ...]:
    """Typed variables a class defines itself, without dunders or mypy's internal names."""
    found: list[tuple[str, Var, Type]] = []
    for key, symbol in info.names.items():
        node = symbol.node
        if not isinstance(node, Var) or node.type is None or "-" in key:
            continue
        if _is_dunder(key):
            continue
        found.append((key, node, node.type))
    return tuple(found)


def _children(stmt: Statement) -> tuple[Statement, ...]:
    """Statements nested directly inside a compound statement."""
    match stmt:
        case ClassDef(defs=block) | FuncDef(body=block):
            return tuple(block.body)
        case Decorator(func=func):
            return (func,)
        case OverloadedFuncDef(items=items):
            return tuple(items)
        case IfStmt(body=bodies, else_body=else_body):
            return _blocks((*bodies, else_body))
        case ForStmt(body=body, else_body=else_body) | WhileStmt(body=body, else_body=else_body):
            return _blocks((body, else_body))
        case WithStmt(body=body):
            return tuple(body.body)
        case TryStmt(body=body, handlers=handlers, else_body=else_body, finally_body=final):
            return _blocks((body, *handlers, else_body, final))
        case MatchStmt(bodies=bodies):
            return _blocks(tuple(bodies))
        case _:
            return ()


def _blocks(blocks: tuple[Block | None, ...]) -> tuple[Statement, ...]:
    return tuple(stmt for block in blocks if block is not None for stmt in block.body)


def _walk(stmts: list[Statement] | tuple[Statement, ...]) -> tuple[Statement, ...]:
    found: list[Statement] = []
    pending = list(stmts)
    while pending:
        stmt = pending.pop()
        found.append(stmt)
        pending.extend(_children(stmt))
    return tuple(found)


def _functions(stmts: list[Statement]) -> tuple[FuncDef, ...]:
    return tuple(stmt for stmt in _walk(stmts) if isinstance(stmt, FuncDef))


def _classes(stmts: list[Statement]) -> tuple[ClassDef, ...]:
    return tuple(stmt for stmt in _walk(stmts) if isinstance(stmt, ClassDef))
