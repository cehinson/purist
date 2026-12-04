"""Text output: the full format with code snippets, the concise format, and SARIF messages."""

import dataclasses
import json
from typing import Final

from purist.catalog import RULES_BY_ID
from purist.model.diagnostics import Autofix, Diagnostic, Span
from purist.output.formats import (
    Style,
    render_concise,
    render_json,
    render_rule,
    render_sarif,
    render_text,
)

NO_EDITS: Final = Autofix(edits=())


def _diagnostic(
    rule_id: str = "EFF001",
    *,
    line: int = 3,
    col: int = 4,
    end_line: int | None = None,
    end_col: int = 11,
    why: str = "time is an input",
    fix: str = "pass it in",
    fixable: bool = False,
) -> Diagnostic:
    span = Span("app/x.py", line, col, line if end_line is None else end_line, end_col)
    autofix = NO_EDITS if fixable else None
    return Diagnostic(rule_id, span, "core code calls `print()`", why, fix, autofix=autofix)


def test_render_text_underlines_the_span_and_gives_why_and_fix() -> None:
    found = ((_diagnostic(), "    print(x)"),)
    assert render_text(found) == (
        "app/x.py:3:5: EFF001 core code calls `print()`\n"
        "  |\n"
        "3 |     print(x)\n"
        "  |     ^^^^^^^\n"
        "  = why: time is an input\n"
        "  = fix: pass it in\n"
        "\n"
    )


def test_render_text_shows_a_rules_why_once_and_a_different_why_again() -> None:
    first = _diagnostic(line=3)
    again = _diagnostic(line=4)
    other = _diagnostic(line=5, why="calls `log`, which prints")
    text = render_text(((first, "    print(x)"), (again, "    print(y)"), (other, "    f(z)")))
    assert text.count("why: time is an input") == 1
    assert text.count("why: calls `log`, which prints") == 1
    assert text.count("fix: pass it in") == 3


def test_render_text_without_why_or_fix_shows_only_the_code() -> None:
    mypy = _diagnostic("MYPY", why="", fix="")
    text = render_text(((mypy, "    print(x)"),))
    assert "why:" not in text
    assert "fix:" not in text
    assert text.endswith("  |     ^^^^^^^\n\n")


def test_render_text_without_the_line_shows_no_snippet() -> None:
    text = render_text(((_diagnostic(), ""),))
    assert text == (
        "app/x.py:3:5: EFF001 core code calls `print()`\n"
        "  = why: time is an input\n"
        "  = fix: pass it in\n"
        "\n"
    )


def test_render_text_columns_are_bytes_and_tabs_kept_under_the_code() -> None:
    # `é` is two bytes in UTF-8: the span's byte columns 6..13 are characters 5..12.
    found = ((_diagnostic(col=6, end_col=13), "\té = print(x)"),)
    assert "\n  | \t    ^^^^^^^\n" in render_text(found)


def test_render_text_span_over_lines_underlined_to_end_of_first() -> None:
    found = ((_diagnostic(col=4, end_line=5, end_col=1), "    if x:  "),)
    assert "  |     ^^^^^\n" in render_text(found)


def test_render_text_empty_span_gets_one_caret() -> None:
    found = ((_diagnostic(col=4, end_col=4), "    print(x)"),)
    assert "  |     ^\n" in render_text(found)


def test_render_text_in_color_paints_location_rule_and_underline() -> None:
    text = render_text(((_diagnostic(fixable=True), "    print(x)"),), Style(color=True))
    assert "\033[1mapp/x.py:3:5:\033[0m \033[1;31mEFF001\033[0m \033[36m[*]\033[0m" in text
    assert "\033[1;31m    ^^^^^^^\033[0m" in text


def test_render_concise_one_line_each_with_fixable_mark() -> None:
    found = (_diagnostic(), _diagnostic("MOD002", line=7, col=0, fixable=True))
    assert render_concise(found) == (
        "app/x.py:3:5: EFF001 core code calls `print()`\n"
        "app/x.py:7:1: MOD002 [*] core code calls `print()`\n"
    )


def test_render_sarif_message_leaves_out_empty_why_and_fix() -> None:
    found = (_diagnostic(), _diagnostic("MYPY", why="", fix=""))
    document = json.loads(render_sarif(found, RULES_BY_ID, "test"))
    messages = [r["message"]["text"] for r in document["runs"][0]["results"]]
    assert messages == [
        "core code calls `print()`. Why: time is an input. Fix: pass it in",
        "core code calls `print()`",
    ]


def test_render_rule_says_what_it_needs_and_shows_the_example() -> None:
    graph = render_rule(RULES_BY_ID["EFF002"])
    assert "Needs: types from mypy and the call graph; skipped by --fast\n" in graph
    assert "\nExample:\n\n    from app.adapters.rates import current_rate" in graph
    assert "Needs: types from mypy; skipped by --fast\n" in render_rule(RULES_BY_ID["IMM005"])
    assert "Needs: the code only; runs with --fast\n" in render_rule(RULES_BY_ID["EFF001"])
    assert "Example:" not in render_rule(RULES_BY_ID["SUP004"])


def test_every_format_points_at_related_places() -> None:
    write = Span("app/billing.py", 88, 4, 88, 20)
    found = dataclasses.replace(_diagnostic("CAS004"), related=(write,))
    text = render_text(((found, "    print(x)"),))
    assert "  = note: see app/billing.py:88\n" in text
    document = json.loads(render_sarif((found,), RULES_BY_ID, "test"))
    (result,) = document["runs"][0]["results"]
    (related,) = result["relatedLocations"]
    assert related["physicalLocation"]["artifactLocation"]["uri"] == "app/billing.py"
    assert related["physicalLocation"]["region"]["startLine"] == 88
    assert (
        "relatedLocations"
        not in json.loads(render_sarif((_diagnostic(),), RULES_BY_ID, "test"))["runs"][0][
            "results"
        ][0]
    )
    (listed,) = json.loads(render_json((found,)))
    assert listed["related"] == [{"path": "app/billing.py", "line": 88}]
