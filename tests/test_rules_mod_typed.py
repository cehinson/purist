import unittest
from typing import Final

from purist.config.model import Zone
from purist.syntax.rules import mod
from tests.support import RuleTestCase

MOD001_RULES: Final = tuple(rule for rule in mod.RULES if rule.meta.id == "MOD001")


class Mod001TypedTest(RuleTestCase):
    rules = MOD001_RULES

    def test_mod001_typed_mutable_module_values_reported(self) -> None:
        self.assert_typed_marks(
            """
            import logging
            from types import MappingProxyType
            from typing import Final

            def load() -> dict[str, int]:
                return {}

            class Registry:
                def __init__(self) -> None:
                    self.names: list[str] = []

            class Stateless:
                def name(self) -> str:
                    return "x"

            SETTINGS: Final = load()  # E: MOD001
            STATELESS: Final = Stateless()
            REGISTRY: Final = Registry()  # E: MOD001
            NAMES: Final = ["a"]  # E: MOD001
            CODES: Final = frozenset({1, 2})
            TABLE: Final = MappingProxyType({"a": 1})
            logger: Final = logging.getLogger(__name__)
            """,
            zone=Zone.SHELL,
        )

    def test_mod001_test_data_is_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            from typing import Final

            def load() -> dict[str, int]:
                return {}

            class Runner:
                pass

            runner: Final = Runner()
            SETTINGS: Final = load()
            NAMES: Final = ["a"]
            CASES = [("a", 1), ("b", 2)]
            LIMIT = 3
            """,
            zone=Zone.SHELL,
            is_test=True,
        )


if __name__ == "__main__":
    unittest.main()
