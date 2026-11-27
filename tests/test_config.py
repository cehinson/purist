import unittest
from typing import Final

from strictpy.config.load import parse_config
from strictpy.config.model import Config, ConfigError, Zone, zone_of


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

    def test_unknown_key_is_an_error(self) -> None:
        self.assertIsInstance(parse_config({"cores": ["x"]}), ConfigError)

    def test_wrong_type_is_an_error(self) -> None:
        self.assertIsInstance(parse_config({"core": [1, 2]}), ConfigError)
        self.assertIsInstance(parse_config({"composition_root": 3}), ConfigError)
        self.assertIsInstance(parse_config({"baseline": ["a"]}), ConfigError)


if __name__ == "__main__":
    unittest.main()
