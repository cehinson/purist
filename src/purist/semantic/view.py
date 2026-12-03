"""The type information a rule can ask for while checking one file. Core."""

import ast
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from purist.semantic.facts import ClassFacts, ModuleTypes, Signature, TypeRef, Variable
from purist.semantic.ownership import Returns
from purist.semantic.properties import TypeJudge
from purist.semantic.purity import PurityTable


@final
@dataclass(frozen=True, slots=True)
class Picker:
    """A project function that picks variants out of a closed union, written once as a
    full `match`: `as_named(t: TypeRef) -> NamedT | None`."""

    name: str
    takes: frozenset[TypeRef]
    """The union's variants it accepts."""
    picks: frozenset[TypeRef]
    """The variants it returns; the rest give None."""


@final
@dataclass(frozen=True, slots=True)
class SemanticView:
    """Types for one module, plus the project-wide class facts."""

    types: ModuleTypes
    judge: TypeJudge
    purity: PurityTable | None = None
    """Purity verdicts for the project, once the call graph has been inferred."""
    string_tests: MappingProxyType[str, frozenset[str]] = MappingProxyType({})
    """For each `str` field of a project class, by full name (`app.Order.status`), the
    string literals the project compares it with, anywhere (SUM006)."""
    library_returns: MappingProxyType[str, tuple[Returns, ...]] = MappingProxyType({})
    """Library functions whose result may point into an argument, by their signatures
    (`TypeFacts.returns`)."""
    pickers: tuple[Picker, ...] = ()
    """The project's functions that pick variants out of a closed union (SUM002)."""

    def picker(self, subject: frozenset[TypeRef], picked: frozenset[TypeRef]) -> str | None:
        """The project function that picks `picked` out of a value whose variants are
        `subject`, if there is one."""
        return next(
            (p.name for p in self.pickers if p.picks == picked and subject <= p.takes), None
        )

    def type_of(self, expr: ast.expr) -> TypeRef | None:
        """The checker's type for an expression, if it has one."""
        if expr.end_lineno is None or expr.end_col_offset is None:
            return None
        key = (expr.lineno, expr.col_offset, expr.end_lineno, expr.end_col_offset)
        return self.types.expressions.get(key)

    def definition_of(self, expr: ast.expr) -> str | None:
        """Full name of the function an expression refers to (`len`, `obj.method`, ...)."""
        if expr.end_lineno is None or expr.end_col_offset is None:
            return None
        key = (expr.lineno, expr.col_offset, expr.end_lineno, expr.end_col_offset)
        return self.types.definitions.get(key)

    def signature(self, func: ast.FunctionDef | ast.AsyncFunctionDef) -> Signature | None:
        """The checked signature of a function definition."""
        return self.types.functions.get((func.lineno, func.name))

    def variable(self, name: str) -> Variable | None:
        """A module-level variable of this module."""
        return self.types.variables.get(name)

    def class_facts(self, fullname: str) -> ClassFacts | None:
        """Facts about any class the checker saw."""
        return self.judge.classes.get(fullname)
