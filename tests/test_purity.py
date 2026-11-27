import unittest
from typing import Final

from strictpy.model.diagnostics import Span
from strictpy.semantic.allowlist import build_allowlist
from strictpy.semantic.purity import (
    CallSite,
    Effect,
    FunctionNode,
    Impure,
    Pure,
    Unknown,
    infer_purity,
    reason_chain,
)

SPAN: Final = Span("f.py", 1, 0, 1, 1)
ALLOW: Final = build_allowlist(("builtins.len", "math.*"))
FIRST_PARTY: Final = frozenset({"app"})


def node(name: str, *callees: str | None, effects: tuple[str, ...] = ()) -> FunctionNode:
    return FunctionNode(
        fullname=name,
        span=SPAN,
        effects=tuple(Effect(what, SPAN) for what in effects),
        calls=tuple(CallSite(callee, str(callee), SPAN) for callee in callees),
    )


class InferPurityTest(unittest.TestCase):
    def test_infer_purity_allowlisted_calls_pure(self) -> None:
        verdicts = infer_purity([node("app.f", "builtins.len", "math.sqrt")], ALLOW, FIRST_PARTY)
        self.assertIsInstance(verdicts["app.f"], Pure)

    def test_infer_purity_direct_effect_impure(self) -> None:
        verdicts = infer_purity([node("app.f", effects=("calls print()",))], ALLOW, FIRST_PARTY)
        self.assertEqual(verdicts["app.f"], Impure("calls print()", SPAN))

    def test_infer_purity_unlisted_library_call_impure(self) -> None:
        verdicts = infer_purity([node("app.f", "requests.get")], ALLOW, FIRST_PARTY)
        self.assertIsInstance(verdicts["app.f"], Impure)

    def test_infer_purity_spreads_through_callers(self) -> None:
        verdicts = infer_purity(
            [
                node("app.total", "app.discount"),
                node("app.discount", "app.log"),
                node("app.log", effects=("calls logging.info()",)),
                node("app.clean", "app.helper"),
                node("app.helper", "builtins.len"),
            ],
            ALLOW,
            FIRST_PARTY,
        )
        self.assertIsInstance(verdicts["app.total"], Impure)
        self.assertIsInstance(verdicts["app.clean"], Pure)
        self.assertEqual(
            reason_chain("app.total", verdicts), "total → discount → log: calls logging.info()"
        )

    def test_infer_purity_recursion_terminates(self) -> None:
        verdicts = infer_purity(
            [node("app.even", "app.odd"), node("app.odd", "app.even", "builtins.len")],
            ALLOW,
            FIRST_PARTY,
        )
        self.assertIsInstance(verdicts["app.even"], Pure)
        cyclic = infer_purity(
            [node("app.a", "app.b"), node("app.b", "app.a", effects=("global",))],
            ALLOW,
            FIRST_PARTY,
        )
        self.assertIsInstance(cyclic["app.a"], Impure)
        self.assertEqual(reason_chain("app.a", cyclic), "a → b: global")

    def test_infer_purity_missing_information_unknown_not_impure(self) -> None:
        verdicts = infer_purity(
            [node("app.f", None), node("app.g", "app.elsewhere"), node("app.h", "app.f")],
            ALLOW,
            FIRST_PARTY,
        )
        self.assertIsInstance(verdicts["app.f"], Unknown)
        self.assertIsInstance(verdicts["app.g"], Unknown)
        self.assertIsInstance(verdicts["app.h"], Unknown)

    def test_infer_purity_impure_wins_over_unknown(self) -> None:
        verdicts = infer_purity([node("app.f", None, "requests.get")], ALLOW, FIRST_PARTY)
        self.assertIsInstance(verdicts["app.f"], Impure)


if __name__ == "__main__":
    unittest.main()
