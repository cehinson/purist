"""All syntax-tier rules, grouped by prefix."""

from typing import Final

from purist.syntax.engine import SyntaxRule
from purist.syntax.rules import (
    aio,
    api,
    coverage,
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
    states,
    sumtypes,
    tst,
    use,
    variants,
)

ALL_RULES: Final[tuple[SyntaxRule, ...]] = (
    *lay.RULES,
    *api.RULES,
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
    *coverage.RULES,
    *states.RULES,
)
