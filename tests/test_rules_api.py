"""API: imports go through what a package offers, and private names stay private."""

import dataclasses
import textwrap
import unittest

from purist.config import Config, ProjectKind, Zone
from purist.fixes import fix_source
from purist.model import Diagnostic
from purist.syntax import (
    ProjectIndex,
    build_index,
    outside_uses,
    package_entry,
    run_syntax_rules,
)
from purist.syntax.rules import api
from tests.support import make_context

EXTRACT_INIT = """\
from app.extract import sql
from app.extract.alembic import AlembicReader, in_history_order
from app.extract.sql import apply_migration
from app.extract.sql.dialects import Dialect
from app.extract.code import CodeExtractor as Extractor

__all__ = ["AlembicReader", "Dialect", "Extractor", "apply_migration", "sql"]
"""

UNDECLARED_INIT = "from app.store.facts import FactStore\n"


def index_of(*packages: tuple[str, str]) -> ProjectIndex:
    entries = (
        package_entry(make_context(source, zone=Zone.SHELL, module=name, is_package=True))
        for name, source in packages
    )
    return build_index((), packages=(entry for entry in entries if entry is not None))


INDEX = index_of(("app.extract", EXTRACT_INIT), ("app.store", UNDECLARED_INIT))


def check(source: str, module: str, *, is_package: bool = False) -> tuple[Diagnostic, ...]:
    ctx = make_context(source, zone=Zone.SHELL, module=module, is_package=is_package, index=INDEX)
    return run_syntax_rules(ctx, api.RULES)


def marks(source: str, module: str, *, is_package: bool = False) -> list[tuple[int, str]]:
    return [(d.span.line, d.rule_id) for d in check(source, module, is_package=is_package)]


def fixed(source: str, module: str) -> str:
    text = textwrap.dedent(source)
    return fix_source("test.py", text, check(text, module), frozenset()).text


class PackageIndexTest(unittest.TestCase):
    def test_a_package_records_what_it_imports_and_lists(self) -> None:
        entry = INDEX.packages["app.extract"]
        self.assertEqual(entry.sources["Extractor"], "app.extract.code")
        self.assertEqual(entry.sources["in_history_order"], "app.extract.alembic")
        self.assertEqual(
            entry.exports,
            frozenset({"AlembicReader", "Dialect", "Extractor", "apply_migration", "sql"}),
        )
        self.assertIsNone(INDEX.packages["app.store"].exports)

    def test_only_a_literal_all_counts_and_modules_are_not_packages(self) -> None:
        computed = make_context(
            "__all__ = names()\n", zone=Zone.SHELL, module="app.x", is_package=True
        )
        annotated = make_context(
            "__all__: list[str] = ['a', 1]\n", zone=Zone.SHELL, module="app.y", is_package=True
        )
        module = make_context("__all__ = ['a']\n", zone=Zone.SHELL, module="app.z")
        self.assertIsNone(_exports(computed))
        self.assertEqual(_exports(annotated), frozenset({"a"}))
        self.assertIsNone(package_entry(module))


def _exports(ctx: object) -> frozenset[str] | None:
    from purist.syntax import FileContext  # noqa: PLC0415

    assert isinstance(ctx, FileContext)
    entry = package_entry(ctx)
    assert entry is not None
    return entry.exports


class Api001Test(unittest.TestCase):
    def test_outside_a_package_its_exported_names_come_from_it(self) -> None:
        source = """\
            from app.extract.alembic import AlembicReader
            from app.extract.alembic import in_history_order
            from app.extract.sql.dialects import Dialect
            from app.extract.code import CodeExtractor
            from app.store.facts import FactStore
            from app.extract import AlembicReader
            from app.extract.alembic import sql
        """
        self.assertEqual(marks(textwrap.dedent(source), "app.scan"), [(1, "API001"), (3, "API001")])

    def test_the_package_itself_and_its_modules_are_inside(self) -> None:
        source = "from app.extract.alembic import AlembicReader\n"
        self.assertEqual(marks(source, "app.extract", is_package=True), [])
        self.assertEqual(marks(source, "app.extract.django"), [])

    def test_tests_are_outside(self) -> None:
        source = "from app.extract.alembic import AlembicReader\n"
        self.assertEqual(marks(source, "tests.test_alembic"), [(1, "API001")])

    def test_the_fix_imports_from_the_package(self) -> None:
        source = """\
            from app.extract.alembic import AlembicReader as Reader
            def scan():
                from app.extract.sql import apply_migration
        """
        self.assertEqual(
            fixed(source, "app.scan"),
            "from app.extract import AlembicReader as Reader\n"
            "def scan():\n"
            "    from app.extract import apply_migration\n",
        )

    def test_a_relative_import_stays_relative(self) -> None:
        self.assertEqual(
            fixed("from .extract.alembic import AlembicReader\n", "app.scan"),
            "from .extract import AlembicReader\n",
        )

    def test_names_the_package_does_not_export_leave_the_statement_unfixed(self) -> None:
        source = "from app.extract.alembic import AlembicReader, in_history_order\n"
        (found,) = check(source, "app.scan")
        self.assertEqual(
            found.what,
            "imports `AlembicReader` from `app.extract.alembic`, which `app.extract` exports",
        )
        self.assertIsNone(found.autofix)

    def test_unresolvable_relative_imports_are_skipped(self) -> None:
        self.assertEqual(marks("from .... import x\n", "app.scan"), [])


class Api002Test(unittest.TestCase):
    def test_inside_a_package_names_come_from_their_modules(self) -> None:
        source = """\
            from app.extract import apply_migration
            from . import AlembicReader, sql
            from app.extract import Extractor
            from app.store import FactStore
            from app import extract
        """
        self.assertEqual(
            marks(textwrap.dedent(source), "app.extract.django"),
            [(1, "API002"), (2, "API002"), (3, "API002")],
        )

    def test_a_subpackage_is_inside_too(self) -> None:
        source = "from app.extract import AlembicReader\n"
        self.assertEqual(marks(source, "app.extract.sql.dialects"), [(1, "API002")])
        self.assertEqual(marks(source, "app.extract.sql", is_package=True), [(1, "API002")])

    def test_a_package_without_an_index_entry_and_the_source_itself_are_skipped(self) -> None:
        self.assertEqual(marks("from app.other import x\n", "app.other.mod"), [])
        self.assertEqual(marks("from app.extract import apply_migration\n", "app.extract.sql"), [])
        self.assertEqual(marks("from app.extract import apply_migration\n", "app.extract"), [])

    def test_the_fix_imports_each_name_from_its_module(self) -> None:
        source = """\
            if True:
                from . import AlembicReader, apply_migration, sql, Extractor as E
        """
        self.assertEqual(
            fixed(source, "app.extract.django"),
            "if True:\n"
            "    from .alembic import AlembicReader\n"
            "    from .sql import apply_migration\n"
            "    from . import sql\n"
            "    from .code import Extractor as E\n",
        )

    def test_the_fix_takes_a_name_from_where_api001_would(self) -> None:
        # `app.extract.sql` offers `Dialect`, from its `dialects` module.
        index = index_of(
            ("app.extract", EXTRACT_INIT),
            (
                "app.extract.sql",
                "from app.extract.sql.dialects import Dialect\n__all__ = ['Dialect']\n",
            ),
        )
        ctx = make_context(
            "from app.extract import Dialect\n",
            zone=Zone.SHELL,
            module="app.extract.django",
            index=index,
        )
        text = "from app.extract import Dialect\n"
        found = run_syntax_rules(ctx, api.RULES)
        self.assertEqual(
            fix_source("test.py", text, found, frozenset()).text,
            "from app.extract.sql import Dialect\n",
        )

    def test_an_absolute_import_stays_absolute(self) -> None:
        self.assertEqual(
            fixed("from app.extract import apply_migration\n", "app.extract.django"),
            "from app.extract.sql import apply_migration\n",
        )


class Api003Test(unittest.TestCase):
    def test_private_names_of_other_modules(self) -> None:
        source = """\
            from app.money import _round, Money, __version__, _
            from app.extract._impl import Reader
            import app._internal.tools
            from os import _exit
            from app.money import public
        """
        self.assertEqual(
            marks(textwrap.dedent(source), "app.billing"),
            [(1, "API003"), (2, "API003")],
        )

    def test_a_private_module_imported_from_outside_its_package(self) -> None:
        self.assertEqual(marks("import app._internal.tools\n", "tests.test_tools"), [(1, "API003")])

    def test_a_private_module_is_open_to_its_own_package(self) -> None:
        source = "from app.extract._impl import Reader\n"
        self.assertEqual(marks(source, "app.extract.django"), [])
        self.assertEqual(marks(source, "app.extract", is_package=True), [])
        self.assertEqual(marks("from _private import x\n", "_private_user"), [])

    def test_tests_count(self) -> None:
        self.assertEqual(
            marks("from app.money import _round\n", "tests.test_money"), [(1, "API003")]
        )

    def test_type_checking_imports_are_skipped(self) -> None:
        source = """\
            from typing import TYPE_CHECKING
            import typing
            if TYPE_CHECKING:
                from app.money import _Cents
            if typing.TYPE_CHECKING:
                from app.money import _Cents
            if DEBUG:
                from app.money import _Cents
        """
        self.assertEqual(marks(textwrap.dedent(source), "app.billing"), [(8, "API003")])

    def test_first_party_comes_from_the_config_too(self) -> None:
        ctx = make_context(
            "from lib.core import _helper\n",
            zone=Zone.SHELL,
            module="app.billing",
            config=Config(core=("lib.core",)),
        )
        self.assertEqual([d.rule_id for d in run_syntax_rules(ctx, api.RULES)], ["API003"])

    def test_the_message_names_the_private_names(self) -> None:
        (found,) = check("from app.money import _round, _cents\n", "app.billing")
        self.assertEqual(found.what, "imports `_round`, `_cents`, private to `app.money`")


def uses_of(source: str, module: str = "app.user") -> frozenset[tuple[str, str]]:
    ctx = make_context(textwrap.dedent(source), zone=Zone.SHELL, module=module)
    return outside_uses(ctx)


class OutsideUsesTest(unittest.TestCase):
    def test_imported_names_and_modules(self) -> None:
        source = """\
            from app.money import Money, round_cents as rc
            from .orders import Order
            import app.store.facts
            from app.billing import *
        """
        self.assertEqual(
            uses_of(source),
            {
                ("app.money", "Money"),
                ("app.money", "round_cents"),
                ("app.orders", "Order"),
                ("app", "store"),
                ("app.store", "facts"),
                ("app.billing", "*"),
            },
        )

    def test_attributes_read_of_imported_modules(self) -> None:
        source = """\
            import app.store.facts
            import app.money as money
            from app import orders
            app.store.facts.FactStore()
            money.Money.ZERO
            orders.place(local.attribute)
        """
        self.assertLessEqual(
            {
                ("app.store.facts", "FactStore"),
                ("app.money", "Money"),
                ("app.money.Money", "ZERO"),
                ("app.orders", "place"),
            },
            uses_of(source),
        )
        self.assertNotIn(("local", "attribute"), {use[:2] for use in uses_of(source)})

    def test_a_module_passed_as_a_value_is_used_whole(self) -> None:
        source = """\
            from app.cli import serve, worker
            for module in (serve, worker):
                module.register()
            worker.handle()
        """
        uses = uses_of(source)
        self.assertIn(("app.cli.serve", "*"), uses)
        self.assertIn(("app.cli.worker", "*"), uses)
        self.assertNotIn(("app.cli", "*"), uses)

    def test_strings_that_name_objects(self) -> None:
        source = """\
            ROOT_URLCONF = "app.urls"
            entry = "app.cli:main"
            sentence = "not a path."
        """
        self.assertEqual(uses_of(source), {("app", "urls"), ("app.cli", "main")})

    def test_the_file_s_own_names_are_not_outside_uses(self) -> None:
        source = """\
            from app.user import helper
            from .... import nothing
        """
        self.assertEqual(uses_of(source), frozenset())


API004_ON = Config(enable=frozenset({"API004"}))
LEDGER = textwrap.dedent("""\
    from dataclasses import dataclass
    import typing

    def post(entry: "Entry", *, amount: Amount) -> Receipt: ...
    def helper(): ...
    class Receipt(Base):
        total: Cents
        def line(self) -> Line: ...
    class Cents: ...
    class Line: ...
    class Base: ...
    class Entry: ...
    @dataclass(frozen=True)
    class Record: ...
    @app.get("/ledger")
    def page(): ...
    @handlers["refund"]
    def refund(): ...
    type Amount = int | Cents
    type Unused = int
    CONSTANT: Final[Shown] = 1
    class Shown: ...
    def main(): ...
    def _private(): ...
    def __getattr__(name): ...
""")
"""`post` is used elsewhere: what it shows, and what that shows, stays public."""


def unused_public(
    source: str = LEDGER,
    *,
    uses: frozenset[tuple[str, str]] = frozenset({("app.ledger", "post")}),
    config: Config = API004_ON,
    whole_project: bool = True,
) -> list[str]:
    ctx = make_context(
        textwrap.dedent(source),
        zone=Zone.SHELL,
        module="app.ledger",
        config=config,
        index=build_index((), uses=uses),
    )
    ctx = dataclasses.replace(ctx, whole_project=whole_project)
    return [d.what.split("`")[1] for d in run_syntax_rules(ctx, api.RULES)]


class Api004Test(unittest.TestCase):
    def test_public_names_no_other_module_uses(self) -> None:
        self.assertEqual(unused_public(), ["helper", "Record", "Unused"])

    def test_used_and_listed_names_are_kept(self) -> None:
        uses = frozenset({("app.ledger", "helper"), ("app.ledger", "post")})
        listed = LEDGER + "__all__ = ['Record']\n"
        self.assertEqual(unused_public(listed, uses=uses), ["Unused"])

    def test_the_message_says_how_to_fix_it(self) -> None:
        ctx = make_context(
            "def helper(): ...\n",
            zone=Zone.SHELL,
            module="app.ledger",
            config=API004_ON,
            index=build_index((), uses=[("app.ledger", "other")]),
        )
        (found,) = run_syntax_rules(ctx, api.RULES)
        self.assertEqual(found.what, "`helper` is public, but no other module uses it")
        self.assertEqual(
            found.fix, "rename it `_helper`, or list it in `__all__` if it is meant for others."
        )

    def test_modules_it_cannot_judge_are_skipped(self) -> None:
        library = dataclasses.replace(API004_ON, kind=ProjectKind.LIBRARY)
        script = LEDGER + "if __name__ == '__main__':\n    main()\n"
        not_a_main_test = LEDGER + "if __name__ != '__main__':\n    main()\nif DEBUG:\n    pass\n"
        self.assertEqual(unused_public(config=library), [])
        self.assertEqual(unused_public(uses=frozenset({("app.ledger", "*")})), [])
        self.assertEqual(unused_public(script), [])
        self.assertEqual(unused_public(not_a_main_test), ["helper", "Record", "Unused"])
        self.assertEqual(unused_public(uses=frozenset()), [])
        self.assertEqual(
            # Imported, but `post` is not used: it and all it shows are reported.
            unused_public(uses=frozenset({("app", "ledger")})),
            [
                "post",
                "helper",
                "Receipt",
                "Cents",
                "Line",
                "Base",
                "Entry",
                "Record",
                "Amount",
                "Unused",
            ],
        )
        self.assertEqual(unused_public(whole_project=False), [])
        self.assertEqual(unused_public(config=Config()), [])


if __name__ == "__main__":
    unittest.main()
