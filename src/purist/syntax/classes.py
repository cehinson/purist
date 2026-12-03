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
    """An ABC whose methods are all abstract, an ABC with an abstract method and no state
    of its own (abstract hooks beside concrete methods built on them), or a class whose
    public methods all just `raise NotImplementedError`: the interface Python wrote before
    `abc`."""
    methods = tuple(s for s in cls.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef))
    public = tuple(method for method in methods if not method.name.startswith("_"))
    if public and all(only_raises_not_implemented(method.body, ctx) for method in public):
        return True
    markers = (
        *(base_name(base, ctx) for base in cls.bases),
        *(ctx.qualified_name(k.value) for k in cls.keywords if k.arg == "metaclass"),
    )
    if not any(name in ABC_MARKERS for name in markers):
        return False
    abstract = tuple(
        any(ctx.qualified_name(d) in ABSTRACT_DECORATORS for d in method.decorator_list)
        for method in methods
    )
    return bool(methods) and (all(abstract) or (any(abstract) and not holds_state(cls)))


def holds_state(cls: ast.ClassDef) -> bool:
    """The class defines variables: in its body, or through `self.x = ...` in a method."""
    in_body = any(isinstance(s, ast.Assign | ast.AnnAssign | ast.AugAssign) for s in cls.body)
    return in_body or any(
        isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Store)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        for node in ast.walk(cls)
    )


def only_raises_not_implemented(body: Sequence[ast.stmt], ctx: FileContext) -> bool:
    """`raise NotImplementedError` or `raise NotImplementedError(...)`, after an optional
    docstring, and nothing else."""
    statements: Sequence[ast.stmt]
    match body:
        case [ast.Expr(value=ast.Constant(value=str())), *rest]:
            statements = rest
        case _:
            statements = body
    match statements:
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
        )
        for stmt in ctx.tree.body
        if isinstance(stmt, ast.ClassDef)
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
