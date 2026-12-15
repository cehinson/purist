"""Per-file facts that rules share: zone, parents, imports, and name resolution. Core."""

import ast
import dataclasses
from collections.abc import Iterable
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from purist.config import Config, Zone
from purist.model import Autofix, Diagnostic, Edit, RuleMeta, Span
from purist.semantic import SemanticView
from purist.syntax.index import EMPTY_INDEX, ProjectIndex
from purist.syntax.scopes import FunctionScope, function_scope

type FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef
type ScopeNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef


@final
@dataclass(frozen=True, slots=True)
class FileContext:
    """Everything a syntax rule may ask about the file it is checking."""

    path: str
    module: str
    is_package: bool
    zone: Zone
    is_core_test: bool
    config: Config
    tree: ast.Module
    parents: MappingProxyType[ast.AST, ast.AST]
    imports: MappingProxyType[str, str]
    bound_names: frozenset[str]
    index: ProjectIndex = EMPTY_INDEX
    semantic: SemanticView | None = None
    """Types for this file; None when the type tier is not running."""
    is_test: bool = False
    """The file is under one of the configured test directories."""
    scopes: MappingProxyType[ast.AST, FunctionScope] = MappingProxyType({})
    """Each function's scope, built once (`with_scopes`) for the files the type tier checks."""
    whole_project: bool = True
    """Every file of the project is being checked, not only some paths."""

    def scope(self, func: FunctionNode) -> FunctionScope:
        """`func`'s names and the nodes that run with it."""
        known = self.scopes.get(func)
        if known is not None:
            return known
        return function_scope(
            func,
            is_method=self.is_method(func),
            on_instance=self.on_instance(func),
            view=self.semantic,
            qualified=self.qualified_name,
        )

    def on_instance(self, func: FunctionNode) -> bool:
        """A method that runs on an instance: not a staticmethod or classmethod."""
        return self.is_method(func) and not any(
            self.qualified_name(decorator) == "builtins.classmethod"
            for decorator in func.decorator_list
        )

    def parent(self, node: ast.AST) -> ast.AST | None:
        """The node's parent, or None for the module."""
        return self.parents.get(node)

    def ancestors(self, node: ast.AST) -> tuple[ast.AST, ...]:
        """Parents from the nearest up to the module."""
        chain: list[ast.AST] = []
        current = self.parent(node)
        while current is not None:
            chain.append(current)
            current = self.parent(current)
        return tuple(chain)

    def enclosing_scope(self, node: ast.AST) -> ScopeNode | None:
        """The nearest function, lambda, or class around `node`."""
        for ancestor in self.ancestors(node):
            if isinstance(
                ancestor, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef
            ):
                return ancestor
        return None

    def enclosing_function(self, node: ast.AST) -> FunctionNode | None:
        """The nearest `def` around `node`."""
        for ancestor in self.ancestors(node):
            if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
                return ancestor
        return None

    def class_fullname(self, node: ast.ClassDef) -> str | None:
        """`module.Outer.Inner` for classes nested only in classes; None inside functions."""
        names = [node.name]
        for ancestor in self.ancestors(node):
            match ancestor:
                case ast.ClassDef(name=name):
                    names.append(name)
                case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.Lambda():
                    return None
                case _:
                    pass
        return ".".join((self.module, *reversed(names)))

    def is_method(self, func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        """True for a function defined directly in a class body, other than a staticmethod."""
        if not isinstance(self.parent(func), ast.ClassDef):
            return False
        return not any(
            self.qualified_name(decorator) == "builtins.staticmethod"
            for decorator in func.decorator_list
        )

    def is_module_level(self, node: ast.AST) -> bool:
        """True if `node` runs at import time (not inside a function, lambda, or class)."""
        return self.enclosing_scope(node) is None

    def qualified_name(self, expr: ast.expr) -> str | None:
        """Resolve `name` or `a.b.c` to a full name with the import table: unbound names
        to `builtins.<name>`, locally bound ones to None."""
        match expr:
            case ast.Name(id=name):
                if name in self.imports:
                    return self.imports[name]
                if name in self.bound_names:
                    return None
                return f"builtins.{name}"
            case ast.Attribute(value=value, attr=attr):
                base = self.qualified_name(value)
                return None if base is None else f"{base}.{attr}"
            case _:
                return None

    def is_typing_name(self, expr: ast.expr, *names: str) -> bool:
        """Whether `expr` names one of typing's `names`, from any module: projects import
        `TypeAlias` or `Final` through a compatibility module of their own."""
        full = self.qualified_name(expr)
        return full is not None and full.rpartition(".")[2] in names

    def resolve_import(self, module: str | None, level: int) -> str | None:
        """Absolute module name for an import, resolving relative imports."""
        if level == 0:
            return module
        parts = self.module.split(".") if self.is_package else self.module.split(".")[:-1]
        keep = len(parts) - (level - 1)
        if keep <= 0:
            return None
        base = ".".join(parts[:keep])
        return base if module is None else f"{base}.{module}"

    def span(self, node: ast.AST) -> Span:
        """The source span of a node."""
        line = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        end_line = getattr(node, "end_lineno", None)
        end_col = getattr(node, "end_col_offset", None)
        return Span(
            path=self.path,
            line=line,
            col=col,
            end_line=line if end_line is None else end_line,
            end_col=col if end_col is None else end_col,
        )

    def diagnostic(  # noqa: PLR0913
        self,
        meta: RuleMeta,
        node: ast.AST,
        what: str,
        fix: str | None = None,
        autofix: Autofix | None = None,
        *,
        distinct: str | None = None,
        related: tuple[Span, ...] = (),
    ) -> Diagnostic:
        """A diagnostic for `node`, using the rule's default explanation and fix."""
        return Diagnostic(
            rule_id=meta.id,
            span=self.span(node),
            what=what,
            why=meta.why,
            fix=meta.fix if fix is None else fix,
            autofix=autofix,
            distinct=distinct,
            related=related,
        )

    def insert_at_end(self, node: ast.AST, text: str) -> Edit:
        """An edit inserting `text` right after `node`."""
        span = self.span(node)
        end = Span(self.path, span.end_line, span.end_col, span.end_line, span.end_col)
        return Edit(end, text)

    def insert_at_start(self, node: ast.AST, text: str) -> Edit:
        """An edit inserting `text` right before `node`."""
        span = self.span(node)
        return Edit(Span(self.path, span.line, span.col, span.line, span.col), text)


def is_main_guard(test: ast.expr) -> bool:
    """`__name__ == "__main__"`, the test of a script's entry-point block."""
    match test:
        case ast.Compare(
            left=ast.Name(id="__name__"), ops=[ast.Eq()], comparators=[ast.Constant("__main__")]
        ):
            return True
        case _:
            return False


def main_guard_lines(tree: ast.Module) -> frozenset[int]:
    """Lines of the module's top-level `if __name__ == "__main__":` blocks, not their
    `else`: they run only as a script, so they are composition-root code in any zone."""
    return frozenset(
        line
        for stmt in tree.body
        if isinstance(stmt, ast.If) and is_main_guard(stmt.test)
        for line in range(stmt.lineno, (stmt.body[-1].end_lineno or stmt.lineno) + 1)
    )


def build_context(  # noqa: PLR0913
    tree: ast.Module,
    *,
    path: str,
    module: str,
    is_package: bool,
    config: Config,
    zone: Zone,
    is_core_test: bool,
    index: ProjectIndex = EMPTY_INDEX,
) -> FileContext:
    """Precompute parents, imports, and bound names for one file."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    partial = FileContext(
        path=path,
        module=module,
        is_package=is_package,
        zone=zone,
        is_core_test=is_core_test,
        config=config,
        tree=tree,
        parents=MappingProxyType(parents),
        imports=MappingProxyType({}),
        bound_names=frozenset(),
    )
    return FileContext(
        path=path,
        module=module,
        is_package=is_package,
        zone=zone,
        is_core_test=is_core_test,
        config=config,
        tree=tree,
        parents=partial.parents,
        imports=MappingProxyType(dict(import_bindings(ast.walk(tree), partial))),
        bound_names=_bound_names(tree),
        index=index,
    )


def with_scopes(ctx: FileContext) -> FileContext:
    """The context with every function's scope worked out once, for rules that ask often."""
    scopes: dict[ast.AST, FunctionScope] = {
        node: ctx.scope(node)
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    return dataclasses.replace(ctx, scopes=MappingProxyType(scopes))


def import_bindings(nodes: Iterable[ast.AST], ctx: FileContext) -> tuple[tuple[str, str], ...]:
    """(local name, qualified name) for every import among `nodes`."""
    bindings: list[tuple[str, str]] = []
    for node in nodes:
        match node:
            case ast.Import(names=aliases):
                for alias in aliases:
                    if alias.asname is None:
                        top = alias.name.split(".")[0]
                        bindings.append((top, top))
                    else:
                        bindings.append((alias.asname, alias.name))
            case ast.ImportFrom(module=module, names=aliases, level=level):
                base = ctx.resolve_import(module, level)
                if base is not None:
                    bindings.extend(
                        (alias.asname or alias.name, f"{base}.{alias.name}")
                        for alias in aliases
                        if alias.name != "*"
                    )
            case _:
                pass
    return tuple(bindings)


def _bound_names(tree: ast.Module) -> frozenset[str]:
    """Every name the file binds anywhere (assignments, defs, parameters, imports)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        match node:
            case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
                names.add(name)
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                names.add(name)
            case ast.ClassDef(name=name):
                names.add(name)
            case ast.arg(arg=name):
                names.add(name)
            case ast.alias(name=name, asname=asname):
                names.add(asname or name.split(".")[0])
            case ast.MatchAs(name=str() as name) | ast.MatchStar(name=str() as name):
                names.add(name)
            case _:
                pass
    return frozenset(names)
