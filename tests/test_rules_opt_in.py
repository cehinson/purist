import dataclasses
import unittest
from typing import Final

from purist.config.load import parse_config
from purist.config.model import Config
from purist.output.formats import render_rule
from purist.syntax.rules import eff, err
from tests.support import DEFAULT_CONFIG, RuleTestCase

ENABLED: Final = dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"ERR005", "EFF009"}))


class Err005Test(RuleTestCase):
    rules = tuple(rule for rule in err.RULES if rule.meta.id == "ERR005")

    def test_err005_hidden_raises_reported_when_enabled(self) -> None:
        source = """
            from collections import Counter, defaultdict
            from collections.abc import Iterator, Mapping

            class Shelf:
                def index(self, name: str) -> int:
                    return len(name)

            def pick(
                shelf: Shelf,
                flag: bool,
                table: Mapping[str, int],
                counts: Counter[str],
                groups: defaultdict[str, int],
                items: Iterator[int],
                text: str,
                names: tuple[str, ...],
                number: float,
                either: list[str] | str,
            ) -> int:
                a = table["k"]  # E: ERR005
                b = table["k"] if "k" in table else 0
                if "j" in table:
                    a += table["j"]
                c = counts["k"] + groups["k"] + names[0]
                d = next(items)  # E: ERR005
                e = next(items, 0)
                f = int(text)  # E: ERR005
                g = int(number) + float(text)  # E: ERR005
                h = text.index("x") + names.index("y")  # E: ERR005, ERR005
                i = text.find("x") + len(names) + shelf.index("y") + either.index("x")
                if flag and len(names) > 1:
                    i += table["z"]  # E: ERR005
                if "y" not in table:
                    i += table["y"]  # E: ERR005
                return a + b + c + d + e + f + g + h + i
            """
        self.assert_typed_marks(source, config=ENABLED)
        self.assert_typed_marks(
            source.replace("# E: ERR005, ERR005", "").replace("# E: ERR005", "")
        )

    def test_err005_on_lines_with_non_ascii_characters(self) -> None:
        source = """
            from collections.abc import Mapping

            def price(table: Mapping[str, int], text: str) -> str:
                total = table["café"] + int("→" + text)  # E: ERR005, ERR005
                return f"Total → {table['日本語']} €"  # E: ERR005
            """
        self.assert_typed_marks(source, config=ENABLED)

    def test_err005_messages_name_the_exception(self) -> None:
        from tests.support import run_typed  # noqa: PLC0415

        found = run_typed(
            "def f(d: dict[str, int], xs: list[int]) -> int:\n    return d['k'] + xs.index(1)\n",
            self.rules,
            config=ENABLED,
        )
        self.assertEqual(
            [d.what for d in found],
            [
                "`d['k']` raises `KeyError` when the key is missing",
                "`.index()` raises `ValueError` when the item isn't there",
            ],
        )


class Eff009Test(RuleTestCase):
    rules = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF009")

    def test_eff009_ordered_results_from_unstable_sets_reported(self) -> None:
        self.assert_typed_marks(
            """
            from typing import Any

            def show(
                names: frozenset[str],
                ids: set[int],
                things: set[object],
                anything: set[Any],
                pairs: set[tuple[str, int]],
            ) -> tuple[object, ...]:
                a = tuple(names)  # E: EFF009
                b = ", ".join(names)  # E: EFF009
                c = [n.upper() for n in names]  # E: EFF009
                d = tuple(n for n in things)  # E: EFF009
                e = list([n for n in names])  # E: EFF009
                f = tuple(sorted(names)) + tuple(ids) + tuple(anything)
                g = sorted([n for n in names])
                h = len(names) + sum(1 for _ in names)
                i = list(pairs)  # E: EFF009
                return (a, b, c, d, e, f, g, h, i)
            """,
            config=ENABLED,
        )


class OptInTest(unittest.TestCase):
    def test_enable_reads_from_config_and_explain_says_opt_in(self) -> None:
        config = parse_config({"enable": ["ERR005"]})
        self.assertIsInstance(config, Config)
        assert isinstance(config, Config)
        self.assertEqual(config.enable, frozenset({"ERR005"}))
        self.assertIn('turn it on with `enable = ["ERR005"]`', render_rule(err.ERR005))
        self.assertNotIn("Off by default", render_rule(err.ERR002))


if __name__ == "__main__":
    unittest.main()
