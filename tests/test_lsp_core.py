"""The language server's pure parts: positions in the editor's units, and which findings
are shown while a file is edited."""

import re
from pathlib import Path
from types import MappingProxyType
from typing import Final

from strictpy.catalog import RULES_BY_ID
from strictpy.lsp.positions import Position, Range, to_position, to_range, units
from strictpy.lsp.results import FileFindings, by_path, changed, typed_only, while_editing
from strictpy.model.diagnostics import Diagnostic, Span

RULES_DOC: Final = Path(__file__).parent.parent / "docs" / "RULES.md"


def finding(rule_id: str, line: int = 1, path: str = "a.py") -> Diagnostic:
    return Diagnostic(rule_id, Span(path, line, 0, line, 1), "what", "why", "fix")


# --- positions --------------------------------------------------------------------------


def test_units_count_utf8_bytes_utf16_units_and_code_points() -> None:
    text = "aä😀"  # 1 + 2 + 4 bytes; 1 + 1 + 2 UTF-16 units; 3 code points
    assert (units(text, "utf-8"), units(text, "utf-16"), units(text, "utf-32")) == (7, 4, 3)


def test_position_converts_a_byte_column_after_non_ascii_text() -> None:
    lines = ('x = "😀"  # end',)
    byte_col = len('x = "😀"'.encode())
    assert to_position(1, byte_col, lines, "utf-16") == Position(0, 8)
    assert to_position(1, byte_col, lines, "utf-8") == Position(0, byte_col)
    assert to_position(1, byte_col, lines, "utf-32") == Position(0, 7)


def test_position_past_the_last_line_is_the_end_of_the_text() -> None:
    assert to_position(3, 0, ("a", "b"), "utf-16") == Position(2, 0)


def test_range_never_ends_before_it_starts() -> None:
    lines = ("abc",)
    assert to_range(Span("a.py", 1, 2, 1, 1), lines, "utf-16") == Range(
        Position(0, 2), Position(0, 2)
    )
    assert to_range(Span("a.py", 1, 0, 1, 3), lines, "utf-16") == Range(
        Position(0, 0), Position(0, 3)
    )


# --- results ----------------------------------------------------------------------------


def test_by_path_pairs_findings_with_text_and_lists_clean_files() -> None:
    found = by_path((finding("MOD002"),), {"a.py": "x = 1\n", "b.py": ""})
    assert found["a.py"] == FileFindings("x = 1\n", (finding("MOD002"),))
    assert found["b.py"] == FileFindings("", ())


def test_typed_only_is_what_the_check_without_types_missed() -> None:
    both, typed = finding("MOD002"), finding("RES001")
    assert typed_only((both, typed, both), (both,)) == (typed, both)


def test_while_editing_keeps_typed_findings_as_stale_until_saved() -> None:
    saved = FileFindings("old\n", (finding("MOD002"), finding("RES001")))
    edited = FileFindings("new\n", (finding("MOD002", 2),))
    shown = while_editing(saved, (finding("RES001"),), edited)
    assert shown == FileFindings("new\n", (finding("MOD002", 2),), (finding("RES001"),))
    assert shown.shown == (finding("MOD002", 2), finding("RES001"))
    # undone back to the saved text: the saved findings, fixes and all
    assert while_editing(saved, (finding("RES001"),), FileFindings("old\n", ())) == saved


def test_changed_lists_files_to_publish_and_to_clear() -> None:
    old = MappingProxyType(
        {"a.py": FileFindings("", (finding("MOD002"),)), "b.py": FileFindings("", ())}
    )
    new = MappingProxyType(
        {"b.py": FileFindings("", ()), "c.py": FileFindings("", (finding("MOD002"),))}
    )
    assert changed(old, new) == ("a.py", "c.py")


# --- links to the rules -----------------------------------------------------------------


def test_every_rule_links_to_its_heading_in_the_rules_doc() -> None:
    from strictpy.lsp.server import _anchor  # noqa: PLC0415 (needs pygls)

    headings = re.findall(r"^#{2,3} (.+)$", RULES_DOC.read_text(encoding="utf-8"), re.MULTILINE)
    anchors = frozenset(_anchor(heading) for heading in headings)
    missing = [
        rule_id
        for rule_id, meta in RULES_BY_ID.items()
        if _anchor(f"{meta.id} — {meta.title}") not in anchors
    ]
    assert missing == []
    assert "mypy-type-errors" in anchors
