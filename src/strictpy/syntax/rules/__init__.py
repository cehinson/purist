"""All syntax-tier rules, grouped by prefix."""

from typing import Final

from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.rules import di, eff, err, imm, lay, mod, par, res, sumtypes, tst

ALL_RULES: Final[tuple[SyntaxRule, ...]] = (
    *lay.RULES,
    *eff.RULES,
    *imm.RULES,
    *mod.RULES,
    *di.RULES,
    *sumtypes.RULES,
    *err.RULES,
    *par.RULES,
    *res.RULES,
    *tst.RULES,
)
