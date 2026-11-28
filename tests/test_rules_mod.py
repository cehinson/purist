import unittest

from strictpy.config.model import Zone
from strictpy.syntax.engine import run_syntax_rules
from strictpy.syntax.rules import mod
from tests.support import RuleTestCase, make_context


class Mod001And002Test(RuleTestCase):
    rules = mod.RULES

    def test_module_level_values(self) -> None:
        self.assert_marks(
            """
            from typing import Final, TypeVar, TypeAlias

            __all__ = ["x"]
            RETRY_CODES = [500, 502]  # E: MOD001, MOD002
            HEADERS: Final = {"Accept": "json"}  # E: MOD001
            MAX_RETRIES = 3  # E: MOD002
            TIMEOUT: float = 1.5  # E: MOD002
            CODES: Final = frozenset({500, 502})
            LIMIT: Final[int] = 3
            T = TypeVar("T")
            Vector: TypeAlias = list[float]
            a, b = 1, 2  # E: MOD002
            name: str

            if True:
                FLAG = 1  # E: MOD002

            if __name__ == "__main__":
                args = []
            else:
                IMPORTED = []  # E: MOD001, MOD002

            if TYPE_CHECKING:
                import chardet
            else:
                chardet = detect()
                OTHER = detect()  # E: MOD002

            def f():
                local = []
                return local
            """,
            zone=Zone.SHELL,
        )


class Mod003Test(RuleTestCase):
    rules = mod.RULES

    def test_import_time_effects(self) -> None:
        self.assert_marks(
            """
            import logging
            import httpx
            from pathlib import Path
            from typing import Final
            from dotenv import load_dotenv

            load_dotenv()  # E: MOD003, MOD004
            logging.basicConfig()  # E: MOD003
            client: Final = httpx.Client()  # E: MOD003
            client.headers.update({"a": "b"})  # left to the typed check
            DATA: Final = Path("data.txt").read_text()  # E: MOD003
            logger: Final = logging.getLogger(__name__)
            HERE: Final = Path(__file__).parent

            if __name__ == "__main__":
                main()
            """,
            zone=Zone.SHELL,
        )

    def test_root_is_exempt(self) -> None:
        self.assert_marks("main()\n", zone=Zone.ROOT)


class Mod004Test(RuleTestCase):
    rules = mod.RULES

    def test_environment_reads(self) -> None:
        self.assert_marks(
            """
            import os
            import sys
            from os import environ, getenv

            def settings():
                a = os.environ["A"]  # E: MOD004
                b = os.getenv("B")  # E: MOD004
                c = environ.get("C")  # E: MOD004
                d = getenv("D")  # E: MOD004
                return sys.argv  # E: MOD004
            """,
            zone=Zone.SHELL,
        )

    def test_mod004_tests_may_read_environment(self) -> None:
        source = "import os\n\ndef url():\n    return os.environ['TEST_DATABASE_URL']\n"
        ctx = make_context(source, zone=Zone.SHELL, is_test=True)
        self.assertEqual(run_syntax_rules(ctx, self.rules), ())

    def test_root_may_read_environment(self) -> None:
        self.assert_marks("import os\n\ndef main():\n    return os.environ\n", zone=Zone.ROOT)


if __name__ == "__main__":
    unittest.main()
