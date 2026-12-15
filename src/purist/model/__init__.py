"""Shared data model: diagnostics and rule metadata."""

from purist.model.diagnostics import (
    Autofix,
    Diagnostic,
    Edit,
    Span,
    root_causes,
    sort_key,
)
from purist.model.environment import PythonEnvironment, PythonNotFound
from purist.model.examples import EXAMPLES
from purist.model.lines import source_lines, split_lines
from purist.model.rules import (
    Level,
    RuleMeta,
    is_selected,
)

__all__ = [
    "EXAMPLES",
    "Autofix",
    "Diagnostic",
    "Edit",
    "Level",
    "PythonEnvironment",
    "PythonNotFound",
    "RuleMeta",
    "Span",
    "is_selected",
    "root_causes",
    "sort_key",
    "source_lines",
    "split_lines",
]
