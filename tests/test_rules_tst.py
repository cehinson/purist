import unittest
from typing import Final

from strictpy.config.model import Zone
from strictpy.syntax.rules import tst
from tests.support import RuleTestCase

SOURCE: Final = """
from unittest.mock import patch  # E: TST001
import unittest.mock  # E: TST001

def test_checkout(mocker):  # E: TST001
    pass

def test_env(monkeypatch, tmp_path):  # E: TST001
    pass

def test_plain():
    assert 1 + 1 == 2
"""


class Tst001Test(RuleTestCase):
    rules = tst.RULES

    def test_core_tests(self) -> None:
        self.assert_marks(SOURCE, zone=Zone.SHELL, module="tests.domain.test_x", is_core_test=True)

    def test_other_tests_may_mock(self) -> None:
        self.assert_marks(
            SOURCE.replace("# E: TST001", ""), zone=Zone.SHELL, module="tests.adapters.test_x"
        )


if __name__ == "__main__":
    unittest.main()
