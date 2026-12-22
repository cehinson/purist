import unittest

from purist.config import Zone
from purist.syntax.rules import eff
from tests.support import RuleTestCase, run


class Eff001Test(RuleTestCase):
    rules = eff.RULES

    def test_eff001_fix_matches_the_kind_of_effect(self) -> None:
        found = run(
            """
            import gc
            import uuid
            from datetime import datetime

            def f(x):
                print(x)
                datetime.now()
                uuid.uuid4()
                open(x)
                exit(1)
                gc.collect()
                eval(x)
                breakpoint()
            """,
            eff.RULES,
        )
        fixes = [d.fix for d in found if d.rule_id == "EFF001"]
        self.assertEqual(
            fixes,
            [
                "return what to report as a value; the shell prints, logs or warns.",
                "add a `now: datetime` parameter; the shell reads the clock.",
                "take the value, or a `random.Random`, as a parameter; the shell makes it.",
                "do the I/O in the shell and pass the data in as a value.",
                "return a value that says what should happen; the shell controls the process.",
                "return a value that says what should happen; the shell controls the process.",
                "call functions and set attributes directly, by name.",
                "remove the debugging call.",
            ],
        )

    def test_effectful_calls(self) -> None:
        self.assert_marks(
            """
            import datetime as dt
            from datetime import date, datetime
            from uuid import uuid4

            def f(x):
                print(x)  # E: EFF001
                a = datetime.now()  # E: EFF001
                b = dt.datetime.utcnow()  # E: EFF001
                c = date.today()  # E: EFF001
                d = uuid4()  # E: EFF001
                return datetime(2020, 1, 1)
            """,
        )

    def test_shadowed_builtin_is_not_flagged(self) -> None:
        self.assert_marks(
            """
            def print(x):
                return x

            def f():
                return print(1)
            """,
        )

    def test_shell_may_print(self) -> None:
        self.assert_marks("print(1)\n", zone=Zone.SHELL)


class Eff003Test(RuleTestCase):
    rules = eff.RULES

    def test_nonlocal_reported_and_global_left_to_ruff(self) -> None:
        self.assert_marks(
            """
            def outer():
                x = 1
                def inner():
                    nonlocal x  # E: EFF003
                    x += 1
                global y
            """,
            zone=Zone.KERNEL,
        )


class Eff005Test(RuleTestCase):
    rules = eff.RULES

    def test_returning_local_mutable(self) -> None:
        self.assert_marks(
            """
            def evens(xs):
                out = []
                for x in xs:
                    if x % 2 == 0:
                        out.append(x)
                return out  # E: EFF005
            """,
        )

    def test_returning_immutable_copy_is_fine(self) -> None:
        self.assert_marks(
            """
            def evens(xs):
                out = []
                for x in xs:
                    out.append(x)
                return tuple(out)
            """,
        )

    def test_rebinding_to_immutable_clears_taint(self) -> None:
        self.assert_marks(
            """
            def f(xs):
                out = list(xs)
                out.sort()
                out = tuple(out)
                return out
            """,
        )

    def test_taint_from_one_branch(self) -> None:
        self.assert_marks(
            """
            def f(flag):
                if flag:
                    out = []
                else:
                    out = ()
                return out  # E: EFF005
            """,
        )

    def test_fresh_mutable_return_and_alias(self) -> None:
        self.assert_marks(
            """
            def f(xs):
                a = {}
                b = a
                if xs:
                    return [x for x in xs]  # E: EFF005
                if not xs:
                    return sorted(xs)  # E: EFF005
                return (b, 1)  # E: EFF005
            """,
        )

    def test_mutable_returned_through_a_walrus(self) -> None:
        self.assert_marks(
            """
            def f(xs):
                out = []
                if xs:
                    return (found := [])  # E: EFF005
                return (last := out)  # E: EFF005
            """,
        )

    def test_yield_and_store(self) -> None:
        self.assert_marks(
            """
            def gen(holder):
                acc = []
                yield acc  # E: EFF005
                holder.items = acc  # E: EFF005
                groups = {}
                groups["k"] = []
                return frozenset(groups)
            """,
        )

    def test_tainted_late_in_loop(self) -> None:
        self.assert_marks(
            """
            def f(xs):
                prev = ()
                for x in xs:
                    if prev:
                        return prev  # E: EFF005
                    prev = [x]
                return ()
            """,
        )

    def test_lambda(self) -> None:
        self.assert_marks("make = lambda: []  # E: EFF005\n")

    def test_not_in_kernel(self) -> None:
        self.assert_marks("def f():\n    out = []\n    return out\n", zone=Zone.KERNEL)


class Eff006Test(RuleTestCase):
    rules = eff.RULES

    def test_returning_parameter_or_view(self) -> None:
        self.assert_marks(
            """
            import numpy as np
            from numpy.typing import NDArray

            def scale(a: NDArray[np.float64], k: float, n: int) -> NDArray[np.float64]:
                if k == 1:
                    return a  # E: EFF006
                if k == 2:
                    return a[1:]  # E: EFF006
                if k == 3:
                    return n
                b = a
                if k == 4:
                    return b.T  # E: EFF006
                b = a.copy()
                return b
            """,
            zone=Zone.KERNEL,
        )

    def test_loop_variable_aliases(self) -> None:
        self.assert_marks(
            """
            def first(rows: list[list[int]]) -> list[int]:
                for row in rows:
                    return row  # E: EFF006
                return []
            """,
            zone=Zone.KERNEL,
        )


if __name__ == "__main__":
    unittest.main()
