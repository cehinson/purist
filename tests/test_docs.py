"""The docs, the shipped hook, and the baseline format stay in step with the code."""

import re
import shlex
import tomllib
from pathlib import Path
from typing import Final

from purist import cli
from purist.catalog import RULES_BY_ID
from purist.config.load import KNOWN_KEYS
from purist.model.diagnostics import Diagnostic, Span
from purist.model.examples import EXAMPLES
from purist.suppress.baseline import fingerprints


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


HEADING: Final = re.compile(r"^### ([A-Z]+\d{3}) — ", re.MULTILINE)


def _rules_doc() -> str:
    return (_root() / "docs" / "RULES.md").read_text(encoding="utf-8")


def _section(text: str, rule_id: str) -> str:
    start = text.index(f"### {rule_id} — ")
    end = text.find("\n### ", start + 1)
    return text[start : None if end == -1 else end]


def test_rules_doc_has_every_rule_and_no_other() -> None:
    assert sorted(HEADING.findall(_rules_doc())) == sorted(RULES_BY_ID)


def test_rules_doc_gives_each_rule_its_level_and_opt_in() -> None:
    text = _rules_doc()
    for rule_id, meta in RULES_BY_ID.items():
        if rule_id.startswith("SUP"):
            continue  # about suppressions themselves: no zones or level
        section = _section(text, rule_id)
        # Some rules work at several levels (`S (literals), T (other values)`); the one
        # in the code, which decides when the rule runs, must be among them.
        level = re.search(r"\*\*Level:\*\* ([^·\n]+)", section)
        assert level is not None, rule_id
        assert meta.level.value in re.findall(r"\b[STG]\b", level.group(1)), rule_id
        assert ("off by default" in section) == meta.opt_in, rule_id
        zones = re.search(r"\*\*Zones:\*\* ([^·\n]+)", section)
        assert zones is not None, rule_id
        assert ("not in tests" in zones.group(1)) == (not meta.in_tests), rule_id


def test_readme_lists_every_setting() -> None:
    readme = (_root() / "README.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `([a-z_]+)` +\|", readme, re.MULTILINE))
    assert documented == set(KNOWN_KEYS)


def test_changelog_starts_with_the_current_version() -> None:
    # Changes since the last release go under `## Unreleased`, above it; `make release`
    # refuses to build while that heading is there.
    project = tomllib.loads((_root() / "pyproject.toml").read_text(encoding="utf-8"))
    changelog = (_root() / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = re.findall(r"^## (\S+)", changelog, re.MULTILINE)
    released = headings[1:] if headings[:1] == ["Unreleased"] else headings
    assert released[:1] == [project["project"]["version"]]


def test_pre_commit_hooks_run_valid_commands() -> None:
    hooks = (_root() / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    entries = re.findall(r"^\s+entry: (.+)$", hooks, re.MULTILINE)
    assert entries
    for entry in entries:
        command, *args = shlex.split(entry)
        assert command == "purist"
        cli._parser().parse_args([*args, "file.py"])


def test_baseline_fingerprints_never_change() -> None:
    # Users' baseline files hold these. A change here breaks every existing baseline: it
    # needs a new FORMAT_VERSION and a way to read the old one.
    first = Diagnostic("MOD002", Span("app/x.py", 3, 0, 3, 5), "what", "why", "fix")
    second = Diagnostic("EFF001", Span("app/x.py", 9, 4, 9, 9), "what", "why", "fix")
    found = fingerprints(((first, "  LIMIT = 3  "), (first, "LIMIT = 3"), (second, "print(x)")))
    assert found == (
        "d84b53a9ab3a9b8c17a2:0",
        "d84b53a9ab3a9b8c17a2:1",
        "dc3de20f83f607d538f3:0",
    )


def test_every_rule_has_an_example_and_it_matches_the_rules_doc() -> None:
    text = _rules_doc()
    assert set(EXAMPLES) <= set(RULES_BY_ID)
    for rule_id in RULES_BY_ID:
        if rule_id in {"SUP003", "SUP004"}:
            continue  # about what a run reports, not about code
        section = _section(text, rule_id)
        first = re.search(r"```python\n(.*?)```", section, re.DOTALL)
        assert first is not None, rule_id
        assert EXAMPLES.get(rule_id) == first.group(1), rule_id
