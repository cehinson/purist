"""All syntax-tier rules, grouped by prefix."""

from typing import Final

from purist.syntax.engine import SyntaxRule
from purist.syntax.rules import (
    aio,
    di,
    eff,
    err,
    imm,
    inheritance,
    lay,
    mod,
    par,
    res,
    shapes,
    sumtypes,
    tst,
    use,
    variants,
)

ALL_RULES: Final[tuple[SyntaxRule, ...]] = (
    *lay.RULES,
    *eff.RULES,
    *imm.RULES,
    *mod.RULES,
    *di.RULES,
    *sumtypes.RULES,
    *variants.RULES,
    *shapes.RULES,
    *inheritance.RULES,
    *err.RULES,
    *par.RULES,
    *res.RULES,
    *tst.RULES,
    *aio.RULES,
    *use.RULES,
)
