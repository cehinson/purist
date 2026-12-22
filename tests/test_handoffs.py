"""Checks purist leaves to ruff and mypy: the rules they replaced, reading a project's ruff
configuration, and what a run says when a check is left off."""

import re
from pathlib import Path

import pytest

from purist.catalog import KNOWN_IDS
from purist.config import (
    HANDOFFS,
    NoRuffConfig,
    RuffSelection,
    Tool,
    UnreadRuffConfig,
    handoff_note,
    removed_rule,
    ruff_note,
)
from purist.config.handoffs import HANDED_OFF_RULES, REMOVED_RULES
from purist.io import read_ruff_config
from tests.test_shell_paths import make_project, run_cli

RUFF_CODES = ("BLE001", "E722", "PLW0602", "PLW0603")
RUFF_ON = '[tool.ruff.lint]\nextend-select = ["BLE001", "PLW"]\n'
MYPY_ON = '[tool.mypy]\nenable_error_code = ["exhaustive-match"]\n'


# --- the table ----------------------------------------------------------------------


def test_removed_rules_are_gone_and_say_what_reports_them_now() -> None:
    assert set(REMOVED_RULES).isdisjoint(KNOWN_IDS)
    assert removed_rule("err001") == "ruff's `BLE001` and `E722` report this instead"
    assert removed_rule("INH006") == "mypy's `abstract` error code reports this instead"
    assert removed_rule("EFF003") is None  # narrowed, not removed
    assert removed_rule("XYZ999") is None


def test_every_handed_off_rule_is_replaced_by_a_check() -> None:
    replaced = {rule for handoff in HANDOFFS for rule in handoff.replaces}
    assert set(HANDED_OFF_RULES) <= replaced


def test_rules_doc_lists_every_handoff() -> None:
    rules_doc = (Path(__file__).resolve().parents[1] / "docs" / "RULES.md").read_text()
    table = rules_doc.split("## Left to ruff and mypy", 1)[1].split("## Contents", 1)[0]
    for handoff in HANDOFFS:
        assert f"`{handoff.code}`" in table, handoff.code
    for rule in HANDED_OFF_RULES:
        assert re.search(rf"\b{rule}\b", table), rule


# --- ruff's selection ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("select", "ignore", "on"),
    [
        (("E4", "E7", "E9", "F"), (), True),  # ruff's default has E722
        (("B",), (), False),  # bugbear, not BLE
        (("ALL",), (), True),
        (("BLE",), ("BLE001",), False),  # the more specific selector wins
        (("BLE001",), ("BLE",), True),
        (("BLE001",), ("BLE001",), False),  # at the same specificity, ignore wins
        (("PL",), (), True),
    ],
)
def test_ruff_selection_decides_like_ruff(
    select: tuple[str, ...], ignore: tuple[str, ...], *, on: bool
) -> None:
    code = "PLW0603" if select == ("PL",) else "E722" if "E7" in select else "BLE001"
    assert RuffSelection(select, ignore).enables(code) is on


def test_ruff_note_names_only_checks_never_turned_on() -> None:
    every = RuffSelection(select=("ALL",))
    assert ruff_note(every) is None
    assert ruff_note(RuffSelection(select=("ALL",), ignore=("BLE", "E722", "PLW"))) is None
    assert ruff_note(UnreadRuffConfig()) is None
    default = ruff_note(RuffSelection())
    assert default == (
        "purist leaves catch-alls and `global` to ruff, but its configuration here doesn't "
        "turn on `BLE001`, `PLW0602` and `PLW0603`: add them to `extend-select` in "
        "`[tool.ruff.lint]`."
    )
    missing = ruff_note(NoRuffConfig())
    assert missing is not None
    assert "found no configuration to turn on `BLE001`, `E722`, `PLW0602` and `PLW0603`" in missing


def test_handoff_note_for_one_check() -> None:
    (exhaustive,) = (h for h in HANDOFFS if h.code == "exhaustive-match")
    assert handoff_note((exhaustive,)) == (
        "purist leaves matches that miss a case to mypy, but its configuration here doesn't "
        "turn on `exhaustive-match`: add it to `enable_error_code` in `[tool.mypy]`."
    )
    assert handoff_note(()) is None
    assert {h.tool for h in HANDOFFS} == set(Tool)


# --- reading ruff's configuration -----------------------------------------------------


def test_read_ruff_config_without_one(tmp_path: Path) -> None:
    assert read_ruff_config(tmp_path) == NoRuffConfig()
    (tmp_path / "pyproject.toml").write_text("[tool.purist]\n", encoding="utf-8")
    assert read_ruff_config(tmp_path) == NoRuffConfig()


def test_read_ruff_config_from_pyproject_lint_table_over_older_keys(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.ruff]\nselect = ["E"]\nextend-ignore = ["E501"]\n'
        '[tool.ruff.lint]\nselect = ["F"]\nextend-select = ["BLE"]\nignore = ["F401"]\n',
        encoding="utf-8",
    )
    assert read_ruff_config(tmp_path) == RuffSelection(select=("F", "BLE"), ignore=("E501", "F401"))


def test_read_ruff_config_older_keys_and_defaults(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.ruff]\nselect = ["E"]\n[tool.ruff.lint]\nselect = "not a list"\n',
        encoding="utf-8",
    )
    assert read_ruff_config(tmp_path) == RuffSelection(select=("E",))
    (tmp_path / "pyproject.toml").write_text(
        '[tool.ruff]\nline-length = 100\n[tool.ruff.lint]\nextend-select = ["BLE"]\n',
        encoding="utf-8",
    )
    assert read_ruff_config(tmp_path) == RuffSelection(select=(*RuffSelection().select, "BLE"))


def test_read_ruff_config_prefers_ruffs_own_files(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nselect = ["E"]\n', encoding="utf-8")
    (tmp_path / "ruff.toml").write_text('[lint]\nselect = ["F"]\n', encoding="utf-8")
    assert read_ruff_config(tmp_path) == RuffSelection(select=("F",))
    (tmp_path / ".ruff.toml").write_text('extend = "../ruff.toml"\n', encoding="utf-8")
    assert read_ruff_config(tmp_path) == UnreadRuffConfig()
    (tmp_path / ".ruff.toml").write_text("[lint\n", encoding="utf-8")
    assert read_ruff_config(tmp_path) == UnreadRuffConfig()


# --- what a run says ----------------------------------------------------------------


def test_cli_check_advises_turning_on_what_purist_leaves_to_ruff_and_mypy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, "check", "--no-baseline")
    assert "purist leaves catch-alls, bare `except:` and `global` to ruff" in out
    assert "doesn't turn on `exhaustive-match`" in out
    with (tmp_path / "pyproject.toml").open("a", encoding="utf-8") as pyproject:
        pyproject.write(RUFF_ON + MYPY_ON)
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, "check", "--no-baseline")
    assert "purist leaves" not in out


def test_cli_hook_says_nothing_of_handoffs_on_a_clean_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    clean = "from typing import Final\n\nX: Final = 1\n"
    (tmp_path / "src" / "app" / "calc.py").write_text(clean, encoding="utf-8")
    result = run_cli(tmp_path, monkeypatch, capsys, "check", "--format", "hook", "--no-baseline")
    assert result == (0, "", "")


def test_cli_explain_a_removed_rule_names_its_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "explain", "err004")
    assert code == 2
    assert err == (
        "purist: `ERR004` is no longer a rule: ruff's `BLE001` and `E722` report this instead\n"
    )


def test_cli_config_naming_a_removed_rule_says_what_replaced_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app"]\ndisable = ["INH006"]\n')
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert code == 2
    assert (
        "INH006 (removed: mypy's `abstract` error code reports this instead; delete this entry)"
        in err
    )


def test_cli_fix_deletes_a_suppression_of_a_removed_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    source = (
        "def total(xs: tuple[int, ...]) -> int:\n"
        "    try:\n"
        "        return sum(xs)\n"
        '    except Exception:  # purist: allow[ERR001] reason="old"\n'
        "        return 0\n"
    )
    calc = tmp_path / "src" / "app" / "calc.py"
    calc.write_text(source, encoding="utf-8")
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, "check", "--no-baseline")
    assert "SUP002 [*] `ERR001` is no longer a purist rule: ruff's `BLE001` and `E722`" in out
    run_cli(tmp_path, monkeypatch, capsys, "check", "--no-baseline", "--fix")
    assert "    except Exception:\n" in calc.read_text(encoding="utf-8")
