import unittest
from typing import Final

from strictpy.config.model import Zone
from strictpy.syntax.rules import err
from tests.support import RuleTestCase


class Err001And004Test(RuleTestCase):
    rules = err.RULES

    SOURCE: Final = """
        def f():
            try:
                pass
            except Exception:  # E: {code}
                pass
            try:
                pass
            except:  # E: {code}
                pass
            try:
                pass
            except (KeyError, BaseException):  # E: {code}
                pass
            try:
                pass
            except KeyError:
                pass
        """

    def test_core(self) -> None:
        self.assert_marks(self.SOURCE.format(code="ERR001"), zone=Zone.CORE)

    def test_shell(self) -> None:
        self.assert_marks(self.SOURCE.format(code="ERR004"), zone=Zone.SHELL)

    def test_root_may_catch_all(self) -> None:
        self.assert_marks(self.SOURCE.replace("# E: {code}", ""), zone=Zone.ROOT)


class Err002Test(RuleTestCase):
    rules = err.RULES

    def test_raises_in_core(self) -> None:
        self.assert_marks(
            """
            class Order:
                def __post_init__(self):
                    if self.total < 0:
                        raise ValueError("negative")

            def withdraw(acct, amount):
                if amount > acct.balance:
                    raise InsufficientFunds()  # E: ERR002
                if amount < 0:
                    raise ValueError("negative")  # E: ERR002
                assert amount >= 0
                raise AssertionError("unreachable")

            def handle():
                try:
                    pass
                except KeyError:
                    raise
            """,
        )


class Err003Test(RuleTestCase):
    rules = err.RULES

    def test_import_fallback(self) -> None:
        self.assert_marks(
            """
            try:  # E: ERR003
                import orjson as json
            except ImportError:
                import json

            try:  # E: ERR003
                from tomllib import loads
            except (ModuleNotFoundError, ValueError):
                loads = None

            try:
                value = compute()
            except ImportError:
                value = None
            """,
            zone=Zone.SHELL,
        )


if __name__ == "__main__":
    unittest.main()
