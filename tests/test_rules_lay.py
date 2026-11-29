import unittest

from strictpy.config.model import Config, Zone
from strictpy.syntax.engine import run_syntax_rules
from strictpy.syntax.rules import lay
from tests.support import RuleTestCase, make_context, run


class Lay001Test(RuleTestCase):
    rules = lay.RULES

    def test_lay001_fix_names_the_module_to_add_to_core(self) -> None:
        source = (
            "import app.adapters.db\n"
            "from app.adapters.db import Repo\n"
            "from ..adapters import http\n"
            "from ..missing.deeper.still import x\n"
        )
        found = run(source, self.rules, config=Config(core=("app.domain",)))
        hint = " If `{}` is pure, add it to `core` (or `kernel`)."
        self.assertEqual(
            [d.fix.removeprefix(lay.LAY001.fix) for d in found if d.rule_id == "LAY001"],
            [
                hint.format("app.adapters.db"),
                hint.format("app.adapters.db"),
                hint.format("app.adapters"),
                hint.format("app.missing.deeper.still"),
            ],
        )

    def test_core_importing_shell(self) -> None:
        self.assert_marks(
            """
            import app.adapters.db  # E: LAY001
            from app.adapters.db import Repo  # E: LAY001
            from ..adapters import http  # E: LAY001
            from app.domain.money import Money
            from app.numerics import fft
            from . import sibling
            import json
            """,
        )

    def test_shell_may_import_anything_but_root(self) -> None:
        self.assert_marks(
            """
            from app.adapters.db import Repo
            from app.domain.money import Money
            """,
            zone=Zone.SHELL,
        )


class Lay002Test(RuleTestCase):
    rules = lay.RULES

    def test_importing_root(self) -> None:
        self.assert_marks(
            """
            from app.main import container  # E: LAY002
            import app.main  # E: LAY002
            """,
            zone=Zone.SHELL,
        )

    def test_lay002_tests_may_import_root(self) -> None:
        ctx = make_context("from app.main import build\n", zone=Zone.SHELL, is_test=True)
        self.assertEqual(run_syntax_rules(ctx, self.rules), ())

    def test_root_may_import_itself(self) -> None:
        self.assert_marks("from app.main import helpers\n", zone=Zone.ROOT)


class Lay003Test(RuleTestCase):
    rules = lay.RULES

    def test_effect_modules(self) -> None:
        self.assert_marks(
            """
            import os  # E: LAY003
            import logging.config  # E: LAY003
            from time import time  # E: LAY003
            from concurrent.futures import ThreadPoolExecutor  # E: LAY003
            import urllib.request  # E: LAY003
            import urllib.parse
            from datetime import datetime
            import osmosis
            """,
        )

    def test_lay003_project_named_like_effect_module_not_reported(self) -> None:
        self.assert_marks(
            """
            from ._exceptions import InvalidURL
            from httpx._models import URL
            import socket  # E: LAY003
            """,
            module="httpx._urlparse",
            config=Config(core=("httpx",)),
        )

    def test_lay003_sys_for_interpreter_constants_is_fine(self) -> None:
        self.assert_marks(
            """
            import sys
            from sys import maxsize, version_info

            NEW: bool = sys.version_info >= (3, 13) and sys.maxsize > 2**32
            """
        )
        self.assert_marks(
            """
            import sys as system  # E: LAY003
            from sys import argv, version_info  # E: LAY003

            NEW: bool = system.version_info >= (3, 13)
            ARGS: list[str] = system.argv
            """
        )
        self.assert_marks(
            """
            import sys  # E: LAY003

            def stream() -> object:
                return sys
            """
        )

    def test_lay003_io_modules_are_effect_modules_too(self) -> None:
        self.assert_marks(
            """
            import vendorbus.client  # E: LAY003
            import vendorbus_types
            """,
            config=Config(core=("app.domain",), io_modules=frozenset({"vendorbus"})),
        )

    def test_kernel_too(self) -> None:
        self.assert_marks("import random  # E: LAY003\n", zone=Zone.KERNEL)

    def test_shell_is_free(self) -> None:
        self.assert_marks("import os\n", zone=Zone.SHELL)


class Lay004Test(RuleTestCase):
    rules = lay.RULES

    def test_async_def(self) -> None:
        self.assert_marks(
            """
            async def fetch():  # E: LAY004
                pass

            def plain():
                pass
            """,
        )

    def test_shell_may_be_async(self) -> None:
        self.assert_marks("async def fetch():\n    pass\n", zone=Zone.SHELL)


if __name__ == "__main__":
    unittest.main()
