"""INH rules: a subclass and its base that silently disagree. Core.

Inheritance is safe when a subclass fills in what its base leaves open and nothing else.
These rules find where that breaks without an error: a base whose attributes are never
set, fields that aren't fields, an override that overrides nothing, logic replaced under
the methods that rely on it, and abstract methods nothing enforces.
"""

import ast
from collections.abc import Sequence
from typing import Final

from purist.config.model import ALL_ZONES, ProjectKind
from purist.model.rules import Level, RuleMeta
from purist.semantic.view import SemanticView
from purist.syntax.classes import (
    PROTOCOL_BASES,
    abstract_methods,
    ancestry,
    base_name,
    class_names,
    declared_fields,
    extends_base,
    is_abc_marked,
    methods,
    record_base,
    resolve_base,
    self_reads,
    self_sets,
)
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on, on_typed
from purist.syntax.index import ClassEntry

INH001: Final = RuleMeta(
    id="INH001",
    title="`__init__` calls the base `__init__`",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="the base's `__init__` sets attributes its methods read; skipping it leaves them "
    "unset, and the first call of such a method raises `AttributeError`.",
    fix="call `super().__init__(...)` in the subclass's `__init__`.",
)
INH002: Final = RuleMeta(
    id="INH002",
    title="A dataclass's subclass is a dataclass",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="annotations in a subclass that isn't itself a dataclass are not fields: they are "
    "left out of `__init__`, `__eq__` and `__repr__`, and a default becomes a class "
    "attribute.",
    fix="decorate the subclass with `@dataclass(...)` too, with the same options as its "
    "base; mark a class constant `ClassVar` or `Final`.",
)
INH003: Final = RuleMeta(
    id="INH003",
    title="An override overrides",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a method whose name is a typo of a base method doesn't override it: the base's "
    "version still runs, and nothing says so.",
    fix="rename it to the base method's name, and mark overrides `@typing.override` so "
    "mypy checks that each one overrides something.",
)
INH004: Final = RuleMeta(
    id="INH004",
    title="Subclasses replace only abstract methods and hooks",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    opt_in=True,
    why="other methods of the base were written against its version; replacing it can "
    "break them, and nothing says which of the base's methods may be replaced.",
    fix="if subclasses must choose, make the base method abstract (or an empty hook); if "
    "they mustn't, mark it `@typing.final`; to add to it, call `super()` in the override.",
)
INH005: Final = RuleMeta(
    id="INH005",
    title="`@abstractmethod` is in an ABC",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="`@abstractmethod` only takes effect in a class whose metaclass is `ABCMeta`: "
    "elsewhere a subclass can leave the method out, and it runs the empty body.",
    fix="inherit from `abc.ABC`.",
)
INH006: Final = RuleMeta(
    id="INH006",
    title="A class leaves no abstract method unimplemented by accident",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    opt_in=True,
    why="a class that leaves abstract methods unimplemented can't be created, and no "
    "subclass completes it: the first code to create one raises `TypeError`.",
    fix="implement the missing methods. If the class is meant to stay abstract, list "
    "`ABC` among its bases to say so.",
)
NEUTRAL_BASES: Final = frozenset({"builtins.object", "typing.Generic", "typing_extensions.Generic"})
SHORT_NAMES: Final = 3
MIN_TYPO_LENGTH: Final = 5
"""Names shorter than this are too short to tell a typo from another word."""
MIN_LONG_TYPO_LENGTH: Final = 8
"""From this length on, two edits can still be a typo."""


def _short(name: str) -> str:
    return name.rsplit(".", maxsplit=1)[-1]


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _listed(names: Sequence[str]) -> str:
    return ", ".join(f"`{n}`" for n in names)


# --- INH001 -------------------------------------------------------------------------


def _check_init(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    init = next((m for m in methods(node) if m.name == "__init__"), None)
    if init is None or _calls_an_init(init):
        return ()
    own = frozenset(m.name for m in methods(node))
    bases = ancestry(node, ctx)
    # A method, property or class attribute of the subclass replaces the base's attribute.
    sets = frozenset(name for m in methods(node) for name in self_sets(m)) | class_names(node)
    defaults = frozenset(name for base in bases for name in base.class_names)
    reachable = _reachable(node, bases, own)
    for base in bases:
        unset = base.init_sets - sets - own - defaults
        reader = next(
            (
                (method, sorted(read & unset))
                for method, read in base.reads
                if method in reachable and read & unset
            ),
            None,
        )
        if reader is not None:
            method, names = reader
            what = (
                f"`{node.name}.__init__` doesn't call `super().__init__()`, so "
                f"{_listed(names[:SHORT_NAMES])} is never set, and "
                f"`{_short(base.qualname)}.{method}` reads it"
            )
            return (ctx.diagnostic(INH001, init, what),)
    return ()


def _reachable(
    node: ast.ClassDef, bases: Sequence[ClassEntry], own: frozenset[str]
) -> frozenset[str]:
    """The base methods that can run on an instance of the subclass.

    They start from the base's API the subclass keeps (public methods and dunders other
    than `__init__`) and from what the subclass's own methods use on `self`, then follow
    what each reads on `self`. A private helper whose only callers the subclass overrides
    never runs (a test double that replaces `tick`, the only caller of `_run_jobs`).
    """
    defined: dict[str, frozenset[str]] = {}
    for base in reversed(bases):  # the nearest base's version wins
        defined.update(base.reads)
    used = frozenset(name for m in methods(node) for name in self_reads(m))
    pending = [m for m in defined if m != "__init__" and (not m.startswith("_") or _is_dunder(m))]
    pending.extend(name for name in used if name in defined)
    seen: set[str] = set()
    while pending:
        method = pending.pop()
        if method in seen or method in own:
            continue
        seen.add(method)
        pending.extend(name for name in defined[method] if name in defined)
    return frozenset(seen)


def _calls_an_init(init: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """`super().__init__(...)`, `Base.__init__(self, ...)` or any other `__init__` call."""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "__init__"
        for node in ast.walk(init)
    )


# --- INH002 -------------------------------------------------------------------------


def _check_fields(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    base = record_base(node, ctx)
    if base is None:
        return ()
    return tuple(
        ctx.diagnostic(
            INH002,
            stmt,
            f"`{node.name}.{ast.unparse(stmt.target)}` is not a field: `{node.name}` "
            f"subclasses dataclass `{_short(base.qualname)}` without being one",
        )
        for stmt in declared_fields(node, ctx)
    )


# --- INH003 -------------------------------------------------------------------------


def _check_near_miss(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None:
        return ()
    inherited = dict(facts.inherited_methods)
    own = frozenset(m.name for m in methods(node))
    referred = frozenset(n.attr for n in ast.walk(ctx.tree) if isinstance(n, ast.Attribute))
    found = []
    for method in methods(node):
        if method.name in inherited or _is_dunder(method.name) or method.name in referred:
            continue  # a typo of an override is never called by its own name
        meant = next(
            (
                name
                for name in sorted(inherited)
                if name not in own and not _is_dunder(name) and is_near_miss(method.name, name)
            ),
            None,
        )
        if meant is not None:
            what = (
                f"`{node.name}.{method.name}` overrides nothing; "
                f"`{_short(inherited[meant])}.{meant}` is what it would override"
            )
            found.append(ctx.diagnostic(INH003, method, what))
    return tuple(found)


def is_near_miss(name: str, meant: str) -> bool:
    """`name` looks like a typo of `meant`: the same but for case (`setup`, `setUp`), or
    one edit apart (two for long names), past the first letter, with each word that
    differs mostly kept. A plural, a number, or a different word (`get_x` and `set_x`,
    `from_ai` and `from_zip`) is a different method."""
    if name == meant:
        return False
    low, other = name.lower(), meant.lower()
    if low == other:
        return True
    if low[:1] != other[:1] or low.rstrip("s") == other.rstrip("s"):
        return False
    if low.rstrip("0123456789") == other.rstrip("0123456789"):
        return False
    shortest = min(len(low), len(other))
    distance = _edits(low, other)
    close = (shortest >= MIN_TYPO_LENGTH and distance == 1) or (
        shortest >= MIN_LONG_TYPO_LENGTH and distance <= 2
    )
    return close and _words_kept(low.split("_"), other.split("_"))


def _words_kept(words: Sequence[str], others: Sequence[str]) -> bool:
    """Each word that differs keeps most of its letters: a typo, not another word."""
    if len(words) != len(others):
        return True  # a dropped or added underscore
    return all(
        _edits(word, other) * 3 <= max(len(word), len(other))
        for word, other in zip(words, others, strict=True)
        if word != other
    )


def _edits(a: str, b: str) -> int:
    """Edit distance, counting a swap of neighbours as one edit."""
    previous: list[int] = []
    row = list(range(len(b) + 1))
    for i, char in enumerate(a, start=1):
        before, previous, row = previous, row, [i]
        for j, other in enumerate(b, start=1):
            cost = 0 if char == other else 1
            best = min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and char == b[j - 2] and a[i - 2] == other:
                best = min(best, before[j - 2] + 1)
            row.append(best)
    return row[-1]


# --- INH004 -------------------------------------------------------------------------


def _check_replaced(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    bases = ancestry(node, ctx)
    found = []
    reported: set[str] = set()
    for method in methods(node):
        if _is_dunder(method.name) or extends_base(method) or method.name in reported:
            continue  # a property's getter and setter are one method
        base = next((e for e in bases if method.name in e.logic_methods), None)
        if base is not None:
            what = (
                f"`{node.name}.{method.name}` replaces `{_short(base.qualname)}.{method.name}`, "
                "which isn't abstract, a hook, or `@final`"
            )
            found.append(ctx.diagnostic(INH004, method, what))
            reported.add(method.name)
    return tuple(found)


# --- INH005 -------------------------------------------------------------------------


def _check_abstract_without_abc(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    abstract = abstract_methods(node, ctx)
    if not abstract or is_abc_marked(node, ctx) or _has_metaclass(node):
        return ()
    names = tuple(resolve_base(base, ctx) for base in node.bases)
    if any(base_name(base, ctx) in PROTOCOL_BASES for base in node.bases):
        return ()
    bases = ancestry(node, ctx)
    known = {entry.qualname for entry in bases}
    if any(name is None or (name not in known and name not in NEUTRAL_BASES) for name in names):
        return ()  # a base outside the project may be an ABC
    if any(entry.abc_marked for entry in bases) or any(
        b not in known and b not in NEUTRAL_BASES for e in bases for b in e.bases
    ):
        return ()
    what = (
        f"`@abstractmethod` on {_listed(sorted(abstract)[:SHORT_NAMES])} has no effect: "
        f"`{node.name}` isn't an `ABC`"
    )
    return (ctx.diagnostic(INH005, node, what),)


def _has_metaclass(node: ast.ClassDef) -> bool:
    return any(keyword.arg == "metaclass" for keyword in node.keywords)


# --- INH006 -------------------------------------------------------------------------


def _check_incomplete(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if ctx.config.kind is ProjectKind.LIBRARY:
        return ()  # users complete a library's abstract classes
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None or not facts.abstract_methods or facts.is_final or facts.is_protocol:
        return ()  # mypy reports a final class with abstract methods
    if not facts.is_abc or view.judge.has_unknown_base(facts) or _type_checking_only(node, ctx):
        return ()  # Python only enforces `@abstractmethod` under `ABCMeta`, and at runtime
    if abstract_methods(node, ctx) or is_abc_marked(node, ctx):
        return ()  # it says it is abstract
    if any(fullname in other.ancestors[1:] for other in view.judge.classes.values()):
        return ()
    missing = sorted(facts.abstract_methods)
    what = (
        f"`{node.name}` doesn't implement {_listed(missing[:SHORT_NAMES])}"
        f"{', …' if len(missing) > SHORT_NAMES else ''} and nothing subclasses it"
    )
    return (ctx.diagnostic(INH006, node, what),)


def _type_checking_only(node: ast.AST, ctx: FileContext) -> bool:
    """Under `if TYPE_CHECKING:`: a class for the type checker, never created."""
    return any(
        isinstance(a, ast.If)
        and isinstance(a.test, ast.Name | ast.Attribute)
        and (a.test.id if isinstance(a.test, ast.Name) else a.test.attr) == "TYPE_CHECKING"
        for a in ctx.ancestors(node)
    )


RULES: Final = (
    on(INH001, ast.ClassDef, _check_init),
    on(INH002, ast.ClassDef, _check_fields),
    on_typed(INH003, ast.ClassDef, _check_near_miss),
    on(INH004, ast.ClassDef, _check_replaced),
    on(INH005, ast.ClassDef, _check_abstract_without_abc),
    on_typed(INH006, ast.ClassDef, _check_incomplete),
)
