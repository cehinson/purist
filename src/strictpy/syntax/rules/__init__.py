"""All syntax-tier rules, grouped by prefix."""

from typing import Final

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
