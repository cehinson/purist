"""The syntax tier: rules that need only the stdlib `ast` tree."""

from purist.syntax.callgraph import function_nodes
from purist.syntax.classes import class_entries, config_constants, registered_names
from purist.syntax.context import FileContext, build_context, with_scopes
from purist.syntax.engine import (
    PARSE_ERROR_ID,
    SyntaxRule,
    parse_source,
    run_syntax_rules,
    unchecked_rule_ids,
)
from purist.syntax.index import PackageEntry, ProjectIndex, build_index
from purist.syntax.packages import package_entry
from purist.syntax.rules import ALL_RULES
from purist.syntax.rules.coverage import code_tests, numeric_uses, threshold_sites
from purist.syntax.rules.variants import string_tests
from purist.syntax.uses import outside_uses
from purist.syntax.values import WriteReader, callees, collect_field_values, module_constants
from purist.syntax.writes import overriding_names, written_names

__all__ = [
    "ALL_RULES",
    "PARSE_ERROR_ID",
    "FileContext",
    "PackageEntry",
    "ProjectIndex",
    "SyntaxRule",
    "WriteReader",
    "build_context",
    "build_index",
    "callees",
    "class_entries",
    "code_tests",
    "collect_field_values",
    "config_constants",
    "function_nodes",
    "module_constants",
    "numeric_uses",
    "outside_uses",
    "overriding_names",
    "package_entry",
    "parse_source",
    "registered_names",
    "run_syntax_rules",
    "string_tests",
    "threshold_sites",
    "unchecked_rule_ids",
    "with_scopes",
    "written_names",
]
