"""The CLI, config loading, and file access, run in-process with their failure paths."""

import importlib.metadata
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from typing import Final

import pytest

from purist import cli, runner
from purist.config import Config, ConfigError
from purist.io import (
    BaselineError,
    GitError,
    changed_lines,
    discover,
    find_pyproject,
    git,
    load_config,
    load_sources,
    module_name,
    read_baseline,
    relative_display,
    write_baseline,
)
from purist.io.config_file import parse_config
from purist.io.environment import running_environment
from purist.model import is_selected
from purist.semantic import TypeFacts, TypesStopped
from purist.suppress import Entry

CORE_CODE: Final = "def total(xs: tuple[int, ...]) -> int:\n    print(xs)\n    return sum(xs)\n"


def make_project(root: Path, table: str = 'core = ["app"]\nbaseline = "base.json"\n') -> Path:
    (root / "pyproject.toml").write_text(f"[tool.purist]\n{table}", encoding="utf-8")
    package = root / "src" / "app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "calc.py").write_text(CORE_CODE, encoding="utf-8")
    return root


def run_cli(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, str, str]:
    monkeypatch.chdir(root)
    code = cli.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --- CLI ----------------------------------------------------------------------------


def test_cli_rules_lists_every_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys, "rules")
    assert code == 0
    assert "EFF001" in out and "SUP004" in out


def test_cli_invalid_config_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, "core = 3\n")
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert code == 2
    assert "`core` must be" in err


def test_cli_no_python_files_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert code == 0
    assert "no Python files found" in err


def test_cli_without_pyproject_uses_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "mod.py").write_text("x = []\n", encoding="utf-8")
    monkeypatch.setattr(runner, "find_pyproject", lambda _start: None)
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert code == 1
    assert "MOD001" in out


def test_cli_hook_clean_exits_0_silently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    clean = "from typing import Final\n\nX: Final = 1\n"
    (tmp_path / "src" / "app" / "calc.py").write_text(clean, encoding="utf-8")
    code, out, err = run_cli(
        tmp_path, monkeypatch, capsys, "check", "--format", "hook", "--no-baseline"
    )
    assert (code, out, err) == (0, "", "")


def test_cli_broken_baseline_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    (tmp_path / "base.json").write_text("not json", encoding="utf-8")
    for command in (("check",), ("baseline",)):
        code, _, err = run_cli(tmp_path, monkeypatch, capsys, *command)
        assert code == 2
        assert "not valid JSON" in err


def test_cli_baseline_needs_a_configured_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app"]\n')
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "baseline")
    assert code == 2
    assert "set `baseline" in err


def test_cli_baseline_write_failure_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app"]\nbaseline = "missing/dir/base.json"\n')
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "baseline")
    assert code == 2
    assert "cannot write" in err


def test_cli_baseline_shrinks_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    run_cli(tmp_path, monkeypatch, capsys, "baseline")
    calc = tmp_path / "src" / "app" / "calc.py"
    calc.write_text(CORE_CODE.replace("print(xs)", "print(xs, 1)"), encoding="utf-8")
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys, "baseline")
    assert code == 1
    assert "Removed 1 fixed problem from base.json." in out
    assert "1 new problem not in base.json." in out
    assert "src/app/calc.py:" in out  # the new problem, listed
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys, "baseline", "--add")
    assert (code, out) == (0, "Added 1 new problem to base.json.\n")
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys, "baseline")
    assert (code, out) == (0, "base.json is up to date: 1 problem.\n")


def test_cli_baseline_when_types_stop_keeps_problems_of_the_rules_that_need_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    typed = Entry("IMM005", "src/app/calc.py", "m", "t:0")  # needs types
    retired = Entry("MYPY", "src/app/calc.py", "m", "r:0")  # no longer a rule
    write_baseline(tmp_path / "base.json", (typed, retired))

    def stops(*_args: object) -> TypeFacts:
        raise TypesStopped("no types")

    monkeypatch.setattr(runner, "_analyze", stops)
    _, out, err = run_cli(tmp_path, monkeypatch, capsys, "baseline", "--add")
    assert "the type tier stopped: no types; running syntax rules only" in err
    assert "Removed 1 fixed problem from base.json." in out
    assert "Kept 1 problem this run didn't check." in out
    recorded = json.loads((tmp_path / "base.json").read_text(encoding="utf-8"))["problems"]
    assert [problem["rule"] for problem in recorded] == ["EFF001", "IMM005"]


def test_cli_interrupt_exits_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(_args: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", interrupted)
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "rules")
    assert code == 130
    assert "interrupted" in err


def test_cli_server_without_pygls_says_how_to_install_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: None if name == "pygls" else real(name)
    )
    assert cli.main(["server"]) == cli.EXIT_ERROR
    assert "the `lsp` extra" in capsys.readouterr().err


def test_version_without_metadata_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert runner.version() == "unknown"


# --- Config -------------------------------------------------------------------------


def test_find_pyproject_none_when_absent() -> None:
    assert find_pyproject(Path("/")) is None


def test_load_config_failures_and_defaults(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text("[tool\n", encoding="utf-8")
    assert isinstance(load_config(path), ConfigError)
    path.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    assert load_config(path) == Config()
    path.write_text("[tool]\npurist = 1\n", encoding="utf-8")
    assert load_config(path) == ConfigError("[tool.purist] must be a table")
    assert isinstance(load_config(tmp_path / "missing.toml"), ConfigError)


def test_parse_config_suppression_budget() -> None:
    assert parse_config({"suppression_budget": 2}) == Config(suppression_budget=2)
    for bad in (-1, True, "3"):
        assert isinstance(parse_config({"suppression_budget": bad}), ConfigError)


# --- Files, baseline, git -----------------------------------------------------------


def test_discover_files_hidden_dirs_and_single_files(tmp_path: Path) -> None:
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "a.py").write_text("", encoding="utf-8")
    (tmp_path / "b.py").write_text("", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")
    found = discover((tmp_path, tmp_path / "b.py", tmp_path / "notes.txt"), tmp_path, Config())
    assert [p.name for p in found] == ["b.py"]


def test_discover_named_files_still_honor_exclude(tmp_path: Path) -> None:
    # pre-commit names every changed file; excluded ones must stay unchecked.
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen" / "made.py").write_text("", encoding="utf-8")
    (tmp_path / "kept.py").write_text("", encoding="utf-8")
    config = Config(exclude=("gen",))
    found = discover((tmp_path / "gen" / "made.py", tmp_path / "kept.py"), tmp_path, config)
    assert [p.name for p in found] == ["kept.py"]


def test_load_sources_unreadable_file_becomes_diagnostic(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_bytes(b"\xff\xfe\x00not utf-8")
    sources, errors = load_sources((bad,), tmp_path, Config())
    assert sources == ()
    assert [e.rule_id for e in errors] == ["E902"]


def test_relative_display_outside_root_keeps_path(tmp_path: Path) -> None:
    outside = Path("/usr/lib/python3/x.py")
    assert relative_display(outside, tmp_path) == outside.as_posix()


def test_baseline_file_failures(tmp_path: Path) -> None:
    assert isinstance(read_baseline(tmp_path), BaselineError)  # a directory
    path = tmp_path / "b.json"
    path.write_text("{", encoding="utf-8")
    assert isinstance(read_baseline(path), BaselineError)
    path.write_text('{"version": 1, "fingerprints": [1]}', encoding="utf-8")
    assert isinstance(read_baseline(path), BaselineError)
    assert isinstance(write_baseline(tmp_path / "no" / "b.json", ()), BaselineError)


def test_changed_lines_git_missing_or_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    assert changed_lines(tmp_path, "HEAD") == GitError("git is not installed")
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    real = git._git

    def ls_files_fails(root: Path, *args: str) -> str | GitError:
        return GitError("boom") if args[0] == "ls-files" else real(root, *args)

    no_repo = changed_lines(tmp_path, "HEAD")
    assert isinstance(no_repo, GitError)
    assert no_repo.message.startswith("not a git repository"), no_repo
    assert "\n" not in no_repo.message
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    commit = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*commit, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    assert changed_lines(tmp_path, "origin/nope") == GitError(
        "no branch, tag or commit named `origin/nope` (try `git fetch` if it is on a remote)"
    )
    monkeypatch.setattr(git, "_git", ls_files_fails)
    assert changed_lines(tmp_path, "HEAD") == GitError("boom")

    def diff_fails(root: Path, *args: str) -> str | GitError:
        return GitError("unable to read tree") if args[0] == "diff" else real(root, *args)

    monkeypatch.setattr(git, "_git", diff_fails)
    assert changed_lines(tmp_path, "HEAD") == GitError("unable to read tree")


def test_check_unresolved_imports_warned_by_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_project(tmp_path)
    (root / "src" / "app" / "store.py").write_text(
        "import json\nimport no_such_package_xyz.client\nimport sortedcontainers\n"
        "from app import calc\n",
        encoding="utf-8",
    )
    _, _, err = run_cli(root, monkeypatch, capsys, "check")
    assert (
        "mypy can't find 1 imported package: no_such_package_xyz. 1 package installed "
        "without type information: sortedcontainers (add their stubs, `types-...`)." in err
    )
    for command in ("baseline", "check"):
        (root / "src" / "app" / "store.py").write_text("import json\n", encoding="utf-8")
        _, _, err = run_cli(root, monkeypatch, capsys, command)
        assert "can't find" not in err


def test_check_unresolved_project_packages_not_warned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # `ghost` belongs to the project by its zones; that mypy can't find it is not news.
    root = make_project(tmp_path, 'core = ["app", "ghost.domain"]\n')
    (root / "src" / "app" / "uses.py").write_text("import ghost.domain\n", encoding="utf-8")
    _, _, err = run_cli(root, monkeypatch, capsys, "check")
    assert "can't find" not in err


def test_check_test_fixtures_on_the_path_are_not_missing_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Tests put `tests/apps` on sys.path and import `site_app`: it is the project's own.
    root = make_project(tmp_path)
    (root / "tests" / "apps").mkdir(parents=True)
    (root / "tests" / "apps" / "site_app.py").write_text("X = 1\n", encoding="utf-8")
    (root / "tests" / "test_apps.py").write_text("import site_app\n", encoding="utf-8")
    _, _, err = run_cli(root, monkeypatch, capsys, "check")
    assert "site_app" not in err


def test_cli_unknown_rule_ids_are_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app"]\ndisable = ["XYZ999", "mod002", "MYPY"]\n')
    code, _, err = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert code == 2
    assert "unknown rule(s) in `disable` or `enable`: MYPY (removed: purist no longer" in err
    assert "XYZ999, mod002 (write MOD002)" in err


def test_cli_warns_about_zone_entries_that_match_no_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app", "ap.domain"]\ncomposition_root = ["app.mian"]\n')
    _, _, err = run_cli(tmp_path, monkeypatch, capsys, "check")
    assert "`core` entry `ap.domain` matches no module" in err
    assert "`composition_root` entry `app.mian` matches no module" in err
    assert "`app`" not in err
    _, _, some = run_cli(tmp_path, monkeypatch, capsys, "check", "src/app")
    assert "matches no module" not in some  # checking some paths: the module may be elsewhere


def test_module_names_with_src_as_a_root_or_a_package(tmp_path: Path) -> None:
    file = tmp_path / "src" / "app" / "core.py"
    file.parent.mkdir(parents=True)
    file.write_text("", encoding="utf-8")
    (file.parent / "__init__.py").write_text("", encoding="utf-8")
    assert module_name(file, tmp_path, Config()) == ("app.core", False)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")  # `import src.app`
    assert module_name(file, tmp_path, Config()) == ("src.app.core", False)
    assert module_name(tmp_path / "src" / "__init__.py", tmp_path, Config()) == ("src", True)


def test_cli_without_a_command_prints_the_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(tmp_path, monkeypatch, capsys)
    assert code == 2
    assert out.startswith("usage: purist")
    assert "check     check files for problems" in out


def test_cli_zones_says_when_none_are_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, "")
    code, out, err = run_cli(tmp_path, monkeypatch, capsys, "zones")
    assert code == 0
    assert "shell   app.calc" in out
    assert "no zones are set, so every module is shell" in err
    (tmp_path / "pyproject.toml").write_text('[tool.purist]\ncore = ["app"]\n', "utf-8")
    _, _, err = run_cli(tmp_path, monkeypatch, capsys, "zones")
    assert "no zones are set" not in err


def test_is_selected_most_specific_match_wins() -> None:
    assert is_selected("EFF004", (), ())
    assert is_selected("EFF004", ("EFF",), ())
    assert not is_selected("MOD002", ("EFF",), ())
    assert not is_selected("EFF004", ("EFF",), ("EFF004",))
    assert is_selected("EFF004", ("EFF004",), ("EFF",))
    assert not is_selected("EFF004", (), ("EFF",))


def test_cli_select_ignore_and_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path, 'core = ["app"]\n')
    shell = tmp_path / "src" / "app" / "settings.py"
    shell.write_text("RETRIES = 3\n", encoding="utf-8")
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, "check", "--format", "json")
    assert {item["rule"] for item in json.loads(out)} == {"EFF001", "MOD002"}
    args = ("check", "--format", "json")
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, *args, "--select", "eff")
    assert {item["rule"] for item in json.loads(out)} == {"EFF001"}
    _, out, _ = run_cli(tmp_path, monkeypatch, capsys, *args, "--ignore", "MOD002")
    assert {item["rule"] for item in json.loads(out)} == {"EFF001"}
    code, _, _ = run_cli(tmp_path, monkeypatch, capsys, "check", "--exit-zero")
    assert code == 0
    run_cli(tmp_path, monkeypatch, capsys, "check", "--fix", "--select", "EFF")
    assert shell.read_text(encoding="utf-8") == "RETRIES = 3\n"  # MOD002 not selected
    with pytest.raises(SystemExit) as exited:
        run_cli(tmp_path, monkeypatch, capsys, "check", "--select", "XYZ")
    assert exited.value.code == 2
    assert "no rule starts with `XYZ`" in capsys.readouterr().err


def test_untyped_calls_counted_by_module(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    (root / "src" / "app" / "store.py").write_text(
        "import no_such_package_xyz\n\n\ndef save() -> None:\n    no_such_package_xyz.put(1)\n",
        encoding="utf-8",
    )
    project = runner.load_project(root)
    assert isinstance(project, runner.Project)
    files = discover((root,), root, project.config)
    sources, _ = load_sources(files, root, project.config)
    facts = runner.type_facts(files, project, running_environment()).facts
    calls = runner.check_project(project, sources, facts).analysis.untyped_calls()
    assert ("app.store", 1) in calls.by_module, calls
