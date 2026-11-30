import unittest
from typing import Final

from strictpy.config.load import parse_config
from strictpy.config.model import (
    Config,
    ConfigError,
    ProjectKind,
    RaisePolicy,
    Zone,
    is_test_path,
    zone_of,
)


class ZoneOfTest(unittest.TestCase):
    config: Final = Config(
        core=("app.domain",),
        kernel=("app.domain.numerics",),
        composition_root=("app.main", "app.__main__"),
    )

    def test_unlisted_module_is_shell(self) -> None:
        self.assertEqual(zone_of("app.adapters.http", self.config), Zone.SHELL)

    def test_prefix_matches_submodules(self) -> None:
        self.assertEqual(zone_of("app.domain.pricing", self.config), Zone.CORE)

    def test_prefix_does_not_match_similar_names(self) -> None:
        self.assertEqual(zone_of("app.domainx", self.config), Zone.SHELL)

    def test_longest_prefix_wins(self) -> None:
        self.assertEqual(zone_of("app.domain.numerics.fft", self.config), Zone.KERNEL)

    def test_composition_root(self) -> None:
        self.assertEqual(zone_of("app.main", self.config), Zone.ROOT)
        self.assertEqual(zone_of("app.__main__", self.config), Zone.ROOT)

    def test_first_party(self) -> None:
        self.assertEqual(self.config.first_party, frozenset({"app"}))


class IsTestPathTest(unittest.TestCase):
    def test_by_convention(self) -> None:
        for path in (
            "tests/test_app.py",
            "tests/helpers.py",
            "mkdocs/tests/build_tests.py",
            "src/pkg/test/fixtures.py",
            "pkg/test_util.py",
            "pkg/util_test.py",
            "conftest.py",
            "pkg/conftest.py",
        ):
            self.assertTrue(is_test_path(path, ("tests",)), path)

    def test_production_code(self) -> None:
        for path in ("src/pkg/testing.py", "pkg/contest.py", "pkg/attest.py", "testsuite.py"):
            self.assertFalse(is_test_path(path, ("tests",)), path)

    def test_configured_directories(self) -> None:
        self.assertTrue(is_test_path("checks/unit/a.py", ("checks/",)))
        self.assertTrue(is_test_path("checks", ("checks",)))
        self.assertFalse(is_test_path("checksum.py", ("checks",)))


class ParseConfigTest(unittest.TestCase):
    def test_empty_table_gives_defaults(self) -> None:
        self.assertEqual(parse_config({}), Config())

    def test_full_table(self) -> None:
        result = parse_config(
            {
                "core": ["app.domain"],
                "kernel": "app.num",
                "composition_root": "app.main",
                "disable": ["MOD002"],
            }
        )
        self.assertEqual(
            result,
            Config(
                core=("app.domain",),
                kernel=("app.num",),
                composition_root=("app.main",),
                disable=frozenset({"MOD002"}),
            ),
        )

    def test_library_kind_presets_the_raise_policy(self) -> None:
        library = parse_config({"kind": "library"})
        self.assertEqual(
            library,
            Config(kind=ProjectKind.LIBRARY, raise_policy=RaisePolicy.PRECONDITIONS),
        )
        strict = parse_config({"kind": "library", "raise_policy": "values"})
        self.assertEqual(strict, Config(kind=ProjectKind.LIBRARY, raise_policy=RaisePolicy.VALUES))
        app = parse_config({"raise_policy": "preconditions"})
        self.assertEqual(app, Config(raise_policy=RaisePolicy.PRECONDITIONS))

    def test_allowed_raises_bare_names_are_builtins(self) -> None:
        result = parse_config({"allowed_raises": ["LookupError", "mylib.errors.Invalid"]})
        expected = frozenset({"builtins.LookupError", "mylib.errors.Invalid"})
        self.assertEqual(result, Config(allowed_raises=expected))

    def test_io_modules(self) -> None:
        result = parse_config({"io_modules": ["asyncpg_extras", "vendor.bus"]})
        self.assertEqual(result, Config(io_modules=frozenset({"asyncpg_extras", "vendor.bus"})))

    def test_unknown_choice_is_an_error(self) -> None:
        self.assertEqual(
            parse_config({"kind": "app"}),
            ConfigError('`kind` must be "application" or "library"'),
        )
        self.assertIsInstance(parse_config({"raise_policy": "lenient"}), ConfigError)

    def test_unknown_key_is_an_error(self) -> None:
        self.assertIsInstance(parse_config({"cores": ["x"]}), ConfigError)

    def test_wrong_type_is_an_error(self) -> None:
        self.assertIsInstance(parse_config({"core": [1, 2]}), ConfigError)
        self.assertIsInstance(parse_config({"composition_root": 3}), ConfigError)
        self.assertIsInstance(parse_config({"baseline": ["a"]}), ConfigError)


if __name__ == "__main__":
    unittest.main()
