"""Every rule purist knows, for lookups by ID. Core."""

from types import MappingProxyType
from typing import Final

from purist.model.rules import RuleMeta
from purist.suppress.comments import SUPPRESSION_RULES
from purist.syntax.rules import ALL_RULES

RULES_BY_ID: Final = MappingProxyType(
    {
        meta.id: meta
        for meta in sorted(
            (*(rule.meta for rule in ALL_RULES), *SUPPRESSION_RULES), key=lambda m: m.id
        )
    }
)
KNOWN_IDS: Final = frozenset(RULES_BY_ID)


def rule_meta(rule_id: str) -> RuleMeta | None:
    """Metadata for a rule ID, or None if it does not exist."""
    return RULES_BY_ID.get(rule_id.upper())
