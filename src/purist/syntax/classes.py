"""Classify class definitions from syntax: value classes, protocols, exceptions. Core."""

import ast
import builtins
from collections.abc import Sequence
from typing import Final

from purist.syntax.context import FileContext
from purist.syntax.index import ClassEntry, Kind

BUILTIN_EXCEPTIONS: Final = frozenset(
    f"builtins.{name}"
    for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, BaseException)
)

ENUM_BASES: Final = frozenset(
    f"enum.{name}" for name in ("Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum")
)
PROTOCOL_BASES: Final = frozenset({"typing.Protocol", "typing_extensions.Protocol"})
NAMED_TUPLE_BASES: Final = frozenset({"typing.NamedTuple", "typing_extensions.NamedTuple"})
TYPED_DICT_BASES: Final = frozenset({"typing.TypedDict", "typing_extensions.TypedDict"})
PYDANTIC_BASES: Final = frozenset({"pydantic.BaseModel", "pydantic.main.BaseModel"})
CONFIG_DICTS: Final = frozenset({"pydantic.ConfigDict", "pydantic.config.ConfigDict"})
NEUTRAL_BASES: Final = frozenset(
    {
        "builtins.object",
        "typing.Generic",
        "typing_extensions.Generic",
        "abc.ABC",
        *TYPED_DICT_BASES,
        "builtins.dict",
        "builtins.list",
        "builtins.set",
    }
)

DATACLASS_DECORATORS: Final = frozenset({"dataclasses.dataclass"})
ATTRS_ALWAYS_FROZEN: Final = frozenset({"attr.frozen", "attrs.frozen"})
ATTRS_NEEDS_FLAG: Final = frozenset(
    {"attr.s", "attr.attrs", "attr.define", "attrs.define", "attr.mutable", "attrs.mutable"}
)


ABSTRACT_DECORATORS: Final = frozenset({"abc.abstractmethod"})
ABC_MARKERS: Final = frozenset({"abc.ABC", "abc.ABCMeta"})
FINAL_DECORATORS: Final = frozenset({"typing.final", "typing_extensions.final"})
FINAL_ANNOTATIONS: Final = frozenset({"typing.Final", "typing_extensions.Final"})
CLASSVAR_ANNOTATIONS: Final = frozenset({"typing.ClassVar", "typing_extensions.ClassVar"})


def base_name(base: ast.expr, ctx: FileContext) -> str | None:
    """Qualified name of a base class expression (`Protocol[T]` gives `typing.Protocol`)."""
    match base:
        case ast.Subscript(value=value):
            return ctx.qualified_name(value)
        case _:
            return ctx.qualified_name(base)


def record_decorator(cls: ast.ClassDef, ctx: FileContext) -> tuple[ast.expr, bool] | None:
    """The dataclass or attrs decorator on `cls` and whether it makes the class frozen."""
    for decorator in cls.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = ctx.qualified_name(target)
        if name in ATTRS_ALWAYS_FROZEN:
            return decorator, True
        if name in DATACLASS_DECORATORS or name in ATTRS_NEEDS_FLAG:
            return decorator, _has_true_keyword(decorator, "frozen")
    return None


def is_pydantic_frozen(cls: ast.ClassDef, ctx: FileContext) -> bool | None:
    """Whether a pydantic model is frozen; None if its config can't be resolved.

    Handles `frozen=True` class keywords, an inline `model_config = ConfigDict(...)`, and
    `model_config = NAME` where NAME is a project config constant in the index.
    """
    if any(_is_true_keyword(keyword, "frozen") for keyword in cls.keywords):
        return True
    for stmt in cls.body:
        match stmt:
            case (
                ast.Assign(targets=[ast.Name(id="model_config")], value=value)
                | ast.AnnAssign(target=ast.Name(id="model_config"), value=ast.expr() as value)
            ):
                return _config_value_frozen(value, ctx)
            case _:
                pass
    return False


def config_constants(ctx: FileContext) -> tuple[tuple[str, bool], ...]:
    """Module-level `NAME = ConfigDict(...)` constants: (full name, sets frozen=True)."""
    found: list[tuple[str, bool]] = []
    for stmt in ctx.tree.body:
        match stmt:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ) if _is_config_literal(value, ctx):
                found.append((f"{ctx.module}.{name}", _config_is_frozen(value)))
            case _:
                pass
    return tuple(found)


def _is_config_literal(value: ast.expr, ctx: FileContext) -> bool:
    match value:
        case ast.Call(func=func):
            return ctx.qualified_name(func) in CONFIG_DICTS
        case ast.Dict():
            return True
        case _:
            return False


def _config_value_frozen(value: ast.expr, ctx: FileContext) -> bool | None:
    match value:
        case ast.Name(id=name) if name not in ctx.imports:
            return ctx.index.frozen_configs.get(f"{ctx.module}.{name}")
        case ast.Name() | ast.Attribute():
            reference = ctx.qualified_name(value)
            return None if reference is None else ctx.index.frozen_configs.get(reference)
        case _:
            return _config_is_frozen(value)


def classify(cls: ast.ClassDef, ctx: FileContext, local_exceptions: frozenset[str]) -> Kind:
    """The kind of `cls`. `local_exceptions` are exception classes defined in the same file."""
    record = record_decorator(cls, ctx)
    if record is not None:
        return Kind.FROZEN_VALUE if record[1] else Kind.MUTABLE_RECORD
    bases = tuple(base_name(base, ctx) for base in cls.bases)
    if any(name in PYDANTIC_BASES for name in bases):
        match is_pydantic_frozen(cls, ctx):
            case True:
                return Kind.FROZEN_VALUE
            case False:
                return Kind.MUTABLE_RECORD
            case None:
                return Kind.UNKNOWN
    if any(name in ENUM_BASES for name in bases):
        return Kind.ENUM
    if any(name in NAMED_TUPLE_BASES for name in bases):
        return Kind.NAMED_TUPLE
    if any(name in PROTOCOL_BASES for name in bases):
        return Kind.PROTOCOL
    if any(name in TYPED_DICT_BASES for name in bases):
        return Kind.TYPED_DICT
    if any(
        _is_exception_base(base, name, local_exceptions)
        for base, name in zip(cls.bases, bases, strict=True)
    ):
        return Kind.EXCEPTION
    if all(name in NEUTRAL_BASES for name in bases) and not _has_metaclass(cls):
        return Kind.PLAIN
    return Kind.UNKNOWN


def local_exception_names(tree: ast.Module, ctx: FileContext) -> frozenset[str]:
    """Names of exception classes defined at module level, following local inheritance."""
    classes = tuple(stmt for stmt in tree.body if isinstance(stmt, ast.ClassDef))
    found: frozenset[str] = frozenset()
    changed = True
    while changed:
        grown = found | frozenset(
            cls.name
            for cls in classes
            if any(_is_exception_base(base, base_name(base, ctx), found) for base in cls.bases)
        )
        changed = grown != found
        found = grown
    return found


def is_interface(cls: ast.ClassDef, ctx: FileContext) -> bool:
    """An ABC with an abstract method and no state of its own (or only frozen fields
    shared by its variants), or a class whose public methods all just `raise
    NotImplementedError`: the interface Python wrote before `abc`."""
    methods = _methods(cls)
    public = tuple(method for method in methods if not method.name.startswith("_"))
    if public and all(only_raises_not_implemented(method.body, ctx) for method in public):
        return True
    if not is_abc_marked(cls, ctx) or not abstract_methods(cls, ctx):
        return False
    record = record_decorator(cls, ctx)
    return not holds_state(cls, ctx) or (record is not None and record[1])


def is_abc_marked(cls: ast.ClassDef, ctx: FileContext) -> bool:
    """`ABC` among the class's own bases, or `ABCMeta` as its metaclass."""
    markers = (
        *(base_name(base, ctx) for base in cls.bases),
        *(ctx.qualified_name(k.value) for k in cls.keywords if k.arg == "metaclass"),
    )
    return any(name in ABC_MARKERS for name in markers)


def abstract_methods(cls: ast.ClassDef, ctx: FileContext) -> frozenset[str]:
    """The methods the class itself marks `@abstractmethod`."""
    return frozenset(
        method.name for method in _methods(cls) if _decorated(method, ABSTRACT_DECORATORS, ctx)
    )


def holds_state(cls: ast.ClassDef, ctx: FileContext) -> bool:
    """The class defines variables: in its body, or through `self.x = ...` in a method.
    A `Final` constant isn't state, nor is a `ClassVar` declared without a value (an
    attribute each subclass must set)."""
    return any(_is_state(stmt, ctx) for stmt in cls.body) or any(
        _sets_self(method) for method in _methods(cls)
    )


def init_sets(cls: ast.ClassDef, ctx: FileContext) -> frozenset[str]:
    """What creating the class sets on the instance by itself: the attributes its own
    `__init__` sets on `self`, or the fields its dataclass or attrs decorator makes."""
    if record_decorator(cls, ctx) is not None:
        return frozenset(ast.unparse(stmt.target) for stmt in declared_fields(cls, ctx))
    return frozenset(
        name for method in _methods(cls) if method.name == "__init__" for name in self_sets(method)
    )


def class_names(cls: ast.ClassDef) -> frozenset[str]:
    """Names the class body assigns a value to: class attributes, and each instance's
    default for that attribute."""
    return frozenset(
        target.id
        for stmt in cls.body
        for target in (
            stmt.targets
            if isinstance(stmt, ast.Assign)
            else (stmt.target,)
            if isinstance(stmt, ast.AnnAssign) and stmt.value is not None
            else ()
        )
        if isinstance(target, ast.Name)
    )


def self_sets(method: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """The attributes `method` sets on `self`."""
    return frozenset(
        node.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Store)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def self_reads(method: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """The attributes `method` reads from `self`."""
    return frozenset(
        node.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def logic_methods(cls: ast.ClassDef, ctx: FileContext) -> frozenset[str]:
    """Methods with logic a subclass could replace: not dunders, not abstract, not
    `@final`, and not an empty hook (`pass`, `...`, a constant, `raise
    NotImplementedError`)."""
    return frozenset(
        method.name
        for method in _methods(cls)
        if not (method.name.startswith("__") and method.name.endswith("__"))
        and not _decorated(method, ABSTRACT_DECORATORS | FINAL_DECORATORS, ctx)
        and not is_hook_body(method.body, ctx)
    )


def is_hook_body(body: Sequence[ast.stmt], ctx: FileContext) -> bool:
    """An empty default: `pass`, `...`, `return`, a returned constant, or `raise
    NotImplementedError`, after an optional docstring."""
    match _without_docstring(body):
        case [] | [ast.Pass()] | [ast.Expr(value=ast.Constant(value=builtins.Ellipsis))]:
            return True
        case [ast.Return(value=None | ast.Constant())]:
            return True
        case statements:
            return only_raises_not_implemented(statements, ctx)


def resolve_base(base: ast.expr, ctx: FileContext) -> str | None:
    """The full name of a base class expression, including classes of this file."""
    target = base.value if isinstance(base, ast.Subscript) else base
    if isinstance(target, ast.Name) and target.id not in ctx.imports:
        return f"{ctx.module}.{target.id}"
    return base_name(base, ctx)


def _methods(cls: ast.ClassDef) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, ...]:
    return tuple(s for s in cls.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef))


def _decorated(
    method: ast.FunctionDef | ast.AsyncFunctionDef, names: frozenset[str], ctx: FileContext
) -> bool:
    return any(ctx.qualified_name(d) in names for d in method.decorator_list)


def _is_state(stmt: ast.stmt, ctx: FileContext) -> bool:
    match stmt:
        case ast.AnnAssign(annotation=annotation, value=value):
            head = base_name(annotation, ctx)
            return not (
                head in FINAL_ANNOTATIONS or (head in CLASSVAR_ANNOTATIONS and value is None)
            )
        case ast.Assign() | ast.AugAssign():
            return True
        case _:
            return False


def _sets_self(method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return bool(self_sets(method))


def _without_docstring(body: Sequence[ast.stmt]) -> tuple[ast.stmt, ...]:
    match body:
        case [ast.Expr(value=ast.Constant(value=str())), *rest]:
            return tuple(rest)
        case _:
            return tuple(body)


def only_raises_not_implemented(body: Sequence[ast.stmt], ctx: FileContext) -> bool:
    """`raise NotImplementedError` or `raise NotImplementedError(...)`, after an optional
    docstring, and nothing else."""
    match _without_docstring(body):
        case [ast.Raise(exc=ast.Call(func=raised) | raised)] if raised is not None:
            return ctx.qualified_name(raised) == "builtins.NotImplementedError"
        case _:
            return False


def class_entries(ctx: FileContext) -> tuple[ClassEntry, ...]:
    """Index entries for the module-level classes of a file."""
    exceptions = local_exception_names(ctx.tree, ctx)
    return tuple(
        ClassEntry(
            qualname=f"{ctx.module}.{stmt.name}",
            kind=classify(stmt, ctx, exceptions),
            is_interface=is_interface(stmt, ctx),
            bases=tuple(name for base in stmt.bases if (name := resolve_base(base, ctx))),
            abc_marked=is_abc_marked(stmt, ctx)
            or any(base_name(base, ctx) in PROTOCOL_BASES for base in stmt.bases),
            is_record=record_decorator(stmt, ctx) is not None,
            holds_state=holds_state(stmt, ctx),
            init_sets=init_sets(stmt, ctx),
            class_names=class_names(stmt),
            reads=tuple((method.name, self_reads(method)) for method in _methods(stmt)),
            logic_methods=logic_methods(stmt, ctx),
        )
        for stmt in ctx.tree.body
        if isinstance(stmt, ast.ClassDef)
    )


def ancestry(cls: ast.ClassDef, ctx: FileContext) -> tuple[ClassEntry, ...]:
    """The project's classes `cls` inherits from, nearest first, as the index knows them
    (this file's included). Bases outside the project end the walk up that branch."""
    index = ctx.index.merged(class_entries(ctx))
    found: dict[str, ClassEntry] = {}
    pending = [name for base in cls.bases if (name := resolve_base(base, ctx)) is not None]
    while pending:
        entry = index.classes.get(pending.pop(0))
        if entry is not None and entry.qualname not in found:
            found[entry.qualname] = entry
            pending.extend(entry.bases)
    return tuple(found.values())


def record_base(cls: ast.ClassDef, ctx: FileContext) -> ClassEntry | None:
    """The dataclass or attrs class `cls` inherits from without being one itself: its
    annotated attributes then aren't fields."""
    if record_decorator(cls, ctx) is not None:
        return None
    return next((entry for entry in ancestry(cls, ctx) if entry.is_record), None)


def declared_fields(cls: ast.ClassDef, ctx: FileContext) -> tuple[ast.AnnAssign, ...]:
    """Annotated attributes that would be fields in a dataclass: not `ClassVar` or
    `Final`."""
    return tuple(
        stmt
        for stmt in cls.body
        if isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and base_name(stmt.annotation, ctx) not in FINAL_ANNOTATIONS | CLASSVAR_ANNOTATIONS
    )


def methods(cls: ast.ClassDef) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, ...]:
    """The methods defined in the class body."""
    return _methods(cls)


def extends_base(method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The override calls the base's version, `super().name(...)`: it adds to it rather
    than replacing it."""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == method.name
        and isinstance(node.func.value, ast.Call)
        and isinstance(node.func.value.func, ast.Name)
        and node.func.value.func.id == "super"
        for node in ast.walk(method)
    )


def registered_names(ctx: FileContext) -> tuple[str, ...]:
    """What `X.register(...)` or `@X.register` names in this file, resolved: the classes
    among them are ABCs given virtual subclasses."""
    return tuple(
        name
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.Attribute) and node.attr == "register"
        if (name := resolve_base(node.value, ctx)) is not None
    )


def _is_exception_base(base: ast.expr, name: str | None, local: frozenset[str]) -> bool:
    if name in BUILTIN_EXCEPTIONS:
        return True
    return isinstance(base, ast.Name) and base.id in local


def _has_metaclass(cls: ast.ClassDef) -> bool:
    return any(keyword.arg == "metaclass" for keyword in cls.keywords)


def _has_true_keyword(decorator: ast.expr, name: str) -> bool:
    match decorator:
        case ast.Call(keywords=keywords):
            return any(_is_true_keyword(keyword, name) for keyword in keywords)
        case _:
            return False


def _is_true_keyword(keyword: ast.keyword, name: str) -> bool:
    match keyword:
        case ast.keyword(arg=arg, value=ast.Constant(value=True)):
            return arg == name
        case _:
            return False


def _config_is_frozen(value: ast.expr) -> bool:
    match value:
        case ast.Call(keywords=keywords):
            return any(_is_true_keyword(keyword, "frozen") for keyword in keywords)
        case ast.Dict(keys=keys, values=values):
            return any(
                isinstance(key, ast.Constant)
                and key.value == "frozen"
                and isinstance(item, ast.Constant)
                and item.value is True
                for key, item in zip(keys, values, strict=True)
            )
        case _:
            return False
