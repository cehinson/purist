"""All syntax-tier rules, grouped by prefix."""

from types import MappingProxyType
from typing import Final

from strictpy.model.rules import RuleMeta
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.rules import eff, err, imm, lay, mod, sumtypes, tst

ALL_RULES: Final[tuple[SyntaxRule, ...]] = (
    *lay.RULES,
    *eff.RULES,
    *imm.RULES,
    *mod.RULES,
    *sumtypes.RULES,
    *err.RULES,
    *tst.RULES,
)

RULES_BY_ID: Final = MappingProxyType({rule.meta.id: rule.meta for rule in ALL_RULES})


def rule_meta(rule_id: str) -> RuleMeta | None:
    """Metadata for a rule ID, or None if it does not exist."""
    return RULES_BY_ID.get(rule_id)
