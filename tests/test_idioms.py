"""Common idioms purist accepts, next to the near misses it still reports.

Each idiom is accepted for a precise reason; the near miss shows where the reason stops.
"""

import textwrap
import unittest
from typing import Final

from purist.check import Source, check_sources, source_zone
from purist.config import Config, Zone
from purist.io import with_library_defaults
from purist.model import Diagnostic
from purist.syntax import build_index, class_entries, run_syntax_rules
from purist.syntax.rules import di, imm, mod, par, sumtypes
from tests.support import RuleTestCase, make_context, run, run_typed

FRAMEWORK_CONFIG: Final = Config(
    core=("app.domain",),
    framework_globals=frozenset({"app.adapters.mod.Router", "app.domain.mod.Router"}),
)


class TestCodeTest(RuleTestCase):
    rules = (*imm.RULES, *sumtypes.RULES, *mod.RULES)

    SOURCE: Final = """
        from dataclasses import dataclass

        @dataclass{imm}
        class FakeClock:
            now: float = 0.0

        class Sweeps:
            def __init__(self) -> None:
                self.count = 0

        class RacedSweeps(Sweeps):{sum}
            pass

        LIMIT = 3{mod}
        """

    def test_test_doubles_and_test_data_may_keep_state_and_subclass(self) -> None:
        source = self.SOURCE.format(imm="", sum="", mod="")
        self.assert_marks(source, zone=Zone.SHELL, is_test=True)

    def test_same_code_outside_tests_is_reported(self) -> None:
        source = self.SOURCE.format(imm="  # E: IMM002", sum="  # E: SUM004", mod="  # E: MOD002")
        self.assert_marks(source, zone=Zone.SHELL)


class ScopedServiceTest(RuleTestCase):
    rules = di.RULES

    def test_di001_service_built_from_a_resource_the_function_opens(self) -> None:
        self.assert_typed_marks(
            """
            import time
            from contextlib import AbstractContextManager
            from typing import Protocol

            class Connection(Protocol):
                def run(self, sql: str) -> None: ...

            class Engine(Protocol):
                def begin(self) -> AbstractContextManager[Connection]: ...

            class Repo:
                def __init__(self, connection: Connection) -> None:
                    self._connection = connection

                def save(self) -> None:
                    self._connection.run("insert")

            class UnitOfWork:
                def __init__(self, engine: Engine) -> None:
                    self._engine = engine

                def save(self) -> None:
                    with self._engine.begin() as connection:
                        Repo(connection).save()
                        Repo(connection=connection).save()

                def handed_in(self, connection: Connection) -> Repo:
                    return Repo(connection)  # E: DI001

            class Clock(Protocol):
                def now(self) -> float: ...

            class SystemClock(Clock):
                def now(self) -> float:
                    return time.time()

            SYSTEM_CLOCK = SystemClock()  # E: DI001
            """,
            zone=Zone.SHELL,
        )


class TypeAliasTest(unittest.TestCase):
    def test_mod002_implicit_type_alias_gets_alias_advice(self) -> None:
        found = run(
            """
            import typing
            from typing import Annotated, Optional

            UserId = Annotated[int, "user"]
            Maybe = int | None
            Pair = tuple[int, int]
            Old = typing.Optional[str]
            FLAGS = 1 | 2
            """,
            mod.RULES,
            zone=Zone.SHELL,
        )
        messages = {d.span.line: (d.what, d.why, d.fix) for d in found if d.rule_id == "MOD002"}
        for line, name in ((5, "UserId"), (6, "Maybe"), (7, "Pair"), (8, "Old")):
            message, why, fix = messages[line]
            self.assertEqual(message, f"module-level type alias `{name}` is implicit")
            self.assertNotIn("Final", why)  # the rule's why says to add it, which is wrong here
            self.assertIn(f"`{name}: TypeAlias = ...`", fix)
        self.assertEqual(messages[9][:2], ("module-level `FLAGS` is not `Final`", mod.MOD002.why))

    SOURCE: Final = """
        import datetime
        import re
        from collections.abc import Mapping
        from enum import Enum
        from typing import TYPE_CHECKING, NewType, TypeAlias, cast

        from untyped import Thing

        class A: ...
        class B: ...
        class Box[T]: ...
        class Color(Enum):
            RED = 1
        type Declared = int
        def helper(): ...
        UserId = NewType("UserId", int)
        Json: TypeAlias = dict[str, int]
        Quoted: "TypeAlias" = int
        Kind: type[A] = A  # final

        Union2 = A | B  # alias
        Builtins = int | str  # alias
        Abc = Mapping[str, int]  # alias
        Generic = Box[int]  # alias
        Plain = A  # alias
        Nested = Union2 | Builtins  # alias
        OfJson = Json | B  # alias
        OfDeclared = Declared | B  # alias
        Ids = UserId | UserId  # {unsure}
        Stamp = datetime.datetime  # {unsure}
        Pattern = re.Pattern[str]  # {unsure}
        Untyped = Thing  # unsure
        FLAGS = re.I | re.M  # {flags}
        CHECKING = TYPE_CHECKING  # {flags}
        RED = Color.RED  # final
        RED_TOO = Color["RED"]  # final
        MASK = 1 | 2  # final
        OF_KIND = Kind  # final
        RUN = helper  # final
        SHOW = print  # final
        CAST = cast  # final
        """

    def assert_readings(self, source: str, found: tuple[Diagnostic, ...]) -> None:
        """Each `# alias`, `# final` (has an autofix) and `# unsure` (has none) comment."""
        said = {
            d.span.line: "alias" if "alias" in d.what else "final" if d.autofix else "unsure"
            for d in found
            if d.rule_id == "MOD002"
        }
        lines = enumerate(textwrap.dedent(source).splitlines(), start=1)
        self.assertEqual(said, {n: line.split("# ")[1] for n, line in lines if "# " in line})

    def test_mod002_tells_aliases_from_constants_without_types(self) -> None:
        source = self.SOURCE.format(unsure="unsure", flags="unsure")
        index = build_index(class_entries(make_context(source, zone=Zone.SHELL)))
        ctx = make_context(source, zone=Zone.SHELL, index=index)
        self.assert_readings(source, run_syntax_rules(ctx, mod.RULES))

    def test_mod002_asks_the_type_checker_where_syntax_cannot_tell(self) -> None:
        source = self.SOURCE.format(unsure="alias", flags="final")
        self.assert_readings(source, run_typed(source, mod.RULES, zone=Zone.SHELL))


class FrameworkGlobalsTest(RuleTestCase):
    rules = mod.RULES

    SOURCE: Final = """
        import contextvars
        import logging
        from dataclasses import dataclass
        from typing import Final

        class Router:
            def __init__(self) -> None:
                self.routes: list[str] = []

            def add(self, path: str) -> None:
                self.routes.append(path)

        def _build() -> Router:
            print("building")
            return Router()

        router: Final = Router()
        built: Final = _build()
        routers: Final = (router, router)
        logger: Final = logging.getLogger(__name__)
        request_id: Final[contextvars.ContextVar[str]] = contextvars.ContextVar("request_id")
        registry: Final = {"main": router}  # E: MOD001
        noisy: Final = (router, _build())  # E: MOD003
        router.add("/health")

        @dataclass(frozen=True)
        class Cache:
            size: int

            def warm(self) -> None:
                print("warming")

        cache: Final = Cache(3)
        cache.warm()  # E: MOD003
        """

    def test_shell_may_declare_framework_objects_at_module_level(self) -> None:
        self.assert_typed_marks(self.SOURCE, zone=Zone.SHELL, config=FRAMEWORK_CONFIG)

    def test_shell_may_declare_a_command_line_parser_but_not_parse(self) -> None:
        self.assert_typed_marks(
            """
            import argparse
            from typing import Final

            parser: Final = argparse.ArgumentParser(prog="tool")
            parser.add_argument("--verbose", action="store_true")
            network: Final = parser.add_argument_group("network")
            network.add_argument("--timeout", type=float)
            commands: Final = parser.add_subparsers(dest="command")
            serve: Final = commands.add_parser("serve")
            serve.add_argument("--port", type=int)
            args: Final = parser.parse_args()  # E: MOD001, MOD003
            """,
            zone=Zone.SHELL,
        )

    def test_mod003_configuring_an_object_suggests_declaring_its_class(self) -> None:
        source = """
            from typing import Final

            class Spec:
                def __init__(self) -> None:
                    self.flags: list[str] = []

                def add(self, flag: str) -> None:
                    self.flags.append(flag)

            spec: Final = Spec()
            spec.add("--verbose")
            pair: Final = divmod(7, 2)
            pair.count(1)
            """

        def fixes(zone: Zone) -> dict[str, str]:
            found = run_typed(source, self.rules, zone=zone)
            return {d.what: d.fix for d in found if d.rule_id == "MOD003"}

        shell = fixes(Zone.SHELL)
        self.assertEqual(
            shell["module-level call `spec.add(...)` runs at import time"],
            f"{mod.MOD003.fix} If `Spec` only records declarations, like a router or a parser "
            'spec, list it: `framework_globals = ["app.adapters.mod.Spec"]`.',
        )
        self.assertEqual(
            shell["module-level call `pair.count(...)` runs at import time"], mod.MOD003.fix
        )
        core = fixes(Zone.CORE)
        self.assertEqual(
            core["module-level call `spec.add(...)` runs at import time"], mod.MOD003.fix
        )

    def test_core_may_not(self) -> None:
        found = run_typed(self.SOURCE, self.rules, zone=Zone.CORE, config=FRAMEWORK_CONFIG)
        messages = {d.what for d in found if d.rule_id == "MOD001"}
        self.assertIn(
            "module-level `router` has mutable type `Router`: `Router` is not a frozen value class",
            messages,
        )

    def test_mod001_judges_the_value_not_the_wider_annotation(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Sequence
            from typing import Final

            branch_labels: Final[str | Sequence[str] | None] = None
            tags: Final[Sequence[str]] = ["a"]  # E: MOD001
            MISSING: Final = object()
            EMPTY: Final[object] = []  # E: MOD001
            """,
            zone=Zone.SHELL,
        )


class UnknownIsNotMutableTest(RuleTestCase):
    rules = (*par.RULES, *imm.RULES)

    def test_par002_any_is_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            from concurrent.futures import ThreadPoolExecutor
            from typing import Any

            def score(item: object) -> int:
                return 1

            def run(items: list[Any], loose: Any) -> None:
                with ThreadPoolExecutor() as pool:
                    pool.map(score, items)
                    pool.submit(score, loose)
                    pool.submit(score, items)  # E: PAR002
            """,
            zone=Zone.SHELL,
        )

    def test_imm003_message_names_the_field_that_makes_it_mutable(self) -> None:
        found = run_typed(
            """
            from collections.abc import Mapping
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Interval:
                credits: Mapping[str, int]

            @dataclass(frozen=True)
            class Snapshot:
                timeline: tuple[Interval, ...]
            """,
            imm.RULES,
            zone=Zone.CORE,
        )
        messages = [d.what for d in found if d.rule_id == "IMM003"]
        self.assertIn(
            "field `Snapshot.timeline` has mutable type `tuple[Interval, ...]`: "
            "`Interval.credits` has type `Mapping[str, int]`, which is read-only, "
            "but not immutable",
            messages,
        )


class TypedDictAndAliasTest(unittest.TestCase):
    def test_typed_dicts_are_mutable_and_shared_pydantic_configs_are_not(self) -> None:
        found = run_typed(
            """
            from typing import Final, TypedDict
            from pydantic import ConfigDict

            STRICT: Final = ConfigDict(frozen=True, extra="forbid")

            class Movie(TypedDict):
                title: str

            DEFAULT: Final = Movie(title="x")
            """,
            mod.RULES,
            zone=Zone.CORE,
            config=with_library_defaults(Config(core=("app.domain",))),
        )
        messages = [d.what for d in found if d.rule_id == "MOD001"]
        self.assertEqual(messages, ["module-level `DEFAULT` has mutable type `Movie`"])

    def test_messages_name_aliases_instead_of_expanding_them(self) -> None:
        found = run_typed(
            """
            type Json = dict[str, Json] | list[Json] | str | int | None
            Detail = str | int | None

            def parse(data: dict[str, Json], extra: list[Detail]) -> None:
                print(data, extra)
            """,
            imm.RULES,
            zone=Zone.CORE,
        )
        messages = [d.what for d in found if d.rule_id == "IMM005"]
        self.assertEqual(
            messages,
            [
                "parameter `data` has mutable type `dict[str, Json]`",
                "parameter `extra` has mutable type `list[Detail]`",
            ],
        )


class ConftestTest(unittest.TestCase):
    def test_conftest_is_the_test_suites_composition_root(self) -> None:
        text = "from hypothesis import settings\n\nsettings.register_profile('ci')\n"

        def rules_hit(module: str) -> tuple[str, ...]:
            source = Source(
                path=module.replace(".", "/") + ".py",
                module=module,
                is_package=False,
                is_core_test=False,
                text=text,
                is_test=True,
            )
            self.assertEqual(
                source_zone(source, Config()),
                Zone.ROOT if module.endswith("conftest") else Zone.SHELL,
            )
            return tuple(d.rule_id for d in check_sources((source,), Config()))

        self.assertEqual(rules_hit("tests.conftest"), ())
        self.assertEqual(rules_hit("tests.test_thing"), ("MOD003",))


class LibraryDefaultsTest(unittest.TestCase):
    def test_with_library_defaults_adds_shipped_entries_and_keeps_the_projects(self) -> None:
        config = with_library_defaults(
            Config(pure_functions=("vendor.*",), immutable_types=frozenset({"vendor.Money"}))
        )
        self.assertIn("fastapi.routing.APIRouter", config.framework_globals)
        self.assertIn("sqlalchemy.sql.schema.MetaData", config.framework_globals)
        self.assertIn("hypothesis.strategies.*", config.pure_functions)
        self.assertIn("vendor.*", config.pure_functions)
        self.assertIn("vendor.Money", config.immutable_types)
        self.assertEqual(config.core, ())


if __name__ == "__main__":
    unittest.main()
