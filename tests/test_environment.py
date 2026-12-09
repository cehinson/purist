"""Checking a project against its own Python environment, not the one purist runs in:
purist installed as a tool (`uv tool install purist`) sees none of the project's
libraries on its own `sys.path`."""

import json
import os
import subprocess
import sys
import textwrap
import venv
from pathlib import Path
from typing import Final

import pytest

from purist import cli
from purist.backends.mypy_backend import MypyBackend
from purist.io import environment
from purist.io.environment import find_environment, running_environment
from purist.lsp.server import saved_check
from purist.model.environment import PythonEnvironment, PythonNotFound
from purist.runner import Project, load_project

pytestmark = pytest.mark.skipif(os.name == "nt", reason="fake interpreters are shell scripts")

LIBRARY: Final = "envonlylib"
"""Installed only in the test's virtual environment, never in purist's."""
OLD_SYNTAX: Final = (3, 10)
"""A Python older than the `type` statement (3.12)."""


@pytest.fixture(scope="module")
def project_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A virtual environment with a typed library that does I/O installed in it."""
    path = tmp_path_factory.mktemp("env") / "venv"
    venv.create(path, with_pip=False, symlinks=True)
    site = _site_packages(path)
    package = site / LIBRARY
    package.mkdir()
    (package / "__init__.py").write_text(
        "import socket\n\n\ndef fetch(host: str) -> bytes:\n    return host.encode()\n",
        encoding="utf-8",
    )
    (package / "py.typed").write_text("", encoding="utf-8")
    return path


def _site_packages(path: Path) -> Path:
    found = subprocess.run(
        [
            str(path / "bin" / "python"),
            "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(found.stdout.strip())


def _fake_python(path: Path, script: str) -> Path:
    path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _found(result: PythonEnvironment | PythonNotFound) -> PythonEnvironment:
    assert isinstance(result, PythonEnvironment), result
    return result


def _not_found(result: PythonEnvironment | PythonNotFound) -> str:
    assert isinstance(result, PythonNotFound), result
    return result.message


# --- finding the environment -----------------------------------------------------------


def test_find_environment_requested_venv_gives_its_own_search_path(
    project_venv: Path, tmp_path: Path
) -> None:
    found = _found(find_environment(tmp_path, requested=project_venv, active=None))
    # Not resolved: the link's target, the base interpreter, can't see the venv's packages.
    assert found.executable == project_venv / "bin" / "python"
    assert found.version == (sys.version_info.major, sys.version_info.minor)
    assert _site_packages(project_venv) in found.search_path
    assert Path() not in found.search_path  # `-c` adds the current directory; not kept
    assert not any(LIBRARY in str(p) for p in running_environment().search_path)


def test_find_environment_requested_interpreter_file(project_venv: Path, tmp_path: Path) -> None:
    executable = project_venv / "bin" / "python"
    found = _found(find_environment(tmp_path, requested=executable, active=None))
    assert found.executable == executable


def test_find_environment_order_requested_then_active_then_dot_venv(
    project_venv: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    (other / "bin").mkdir(parents=True)
    _fake_python(other / "bin" / "python", "exit 9")
    (tmp_path / ".venv").symlink_to(project_venv)
    dot_venv = _found(find_environment(tmp_path, requested=None, active=None))
    assert dot_venv.executable == tmp_path / ".venv" / "bin" / "python"
    assert "exit 9" in _not_found(find_environment(tmp_path, requested=None, active=other))
    requested = find_environment(tmp_path, requested=project_venv, active=other)
    assert _found(requested).executable == project_venv / "bin" / "python"


def test_find_environment_without_any_is_purists_own(tmp_path: Path) -> None:
    assert find_environment(tmp_path, requested=None, active=None) == running_environment()


def test_find_environment_running_interpreter_is_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_subprocess(*args: object, **kwargs: object) -> None:
        raise AssertionError("ran a subprocess")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    found = find_environment(tmp_path, requested=Path(sys.executable), active=None)
    assert found == running_environment()


def test_find_environment_choices_without_a_python_are_errors(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "--python" in _not_found(find_environment(tmp_path, requested=empty, active=None))
    assert "active virtual environment" in _not_found(
        find_environment(tmp_path, requested=None, active=empty)
    )
    (tmp_path / ".venv").mkdir()
    assert "uv sync" in _not_found(find_environment(tmp_path, requested=None, active=None))


@pytest.mark.parametrize(
    ("script", "said"),
    [
        ("echo 'it broke' >&2; exit 1", "it broke"),
        ("exit 3", "exit 3"),
        ("echo hello", "did not answer like a Python interpreter"),
        ("""echo '{"version": [3, 12], "path": [1]}'""", "did not answer like"),
    ],
)
def test_find_environment_interpreter_that_misbehaves(
    tmp_path: Path, script: str, said: str
) -> None:
    fake = _fake_python(tmp_path / "python", script)
    assert said in _not_found(find_environment(tmp_path, requested=fake, active=None))


def test_find_environment_interpreter_that_cannot_run_or_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_executable = tmp_path / "python"
    not_executable.write_text("", encoding="utf-8")
    message = _not_found(find_environment(tmp_path, requested=not_executable, active=None))
    assert message.startswith(f"cannot run {not_executable}")
    hangs = _fake_python(tmp_path / "slow", "sleep 5")
    monkeypatch.setattr(environment, "PROBE_TIMEOUT", 0.1)
    assert "timed out" in _not_found(find_environment(tmp_path, requested=hangs, active=None))


# --- mypy runs for the project's Python ----------------------------------------------------


def _uses_type_statement(root: Path, mypy_config: tuple[str, str]) -> tuple[str, ...]:
    name, text = mypy_config
    (root / name).write_text(text, encoding="utf-8")
    (root / "m.py").write_text("type Alias = int\n", encoding="utf-8")
    python = PythonEnvironment(Path(sys.executable), OLD_SYNTAX, ())
    facts = MypyBackend().analyze((root / "m.py",), root, python=python)
    return tuple(error.what for error in facts.type_errors)


@pytest.mark.parametrize(
    "mypy_config",
    [("pyproject.toml", "[tool.mypy]\nstrict = true\n"), ("mypy.ini", "[other]\n")],
)
def test_mypy_checks_for_the_environments_python_version(
    tmp_path: Path, mypy_config: tuple[str, str]
) -> None:
    (message,) = _uses_type_statement(tmp_path, mypy_config)
    assert "3.12" in message


@pytest.mark.parametrize(
    "mypy_config",
    [
        ("pyproject.toml", '[tool.mypy]\npython-version = "3.12"\n'),
        ("mypy.ini", "[mypy]\npython_version = 3.12\n"),
    ],
)
def test_mypy_python_version_the_project_sets_wins(
    tmp_path: Path, mypy_config: tuple[str, str]
) -> None:
    assert _uses_type_statement(tmp_path, mypy_config) == ()


def test_mypy_ignores_a_version_it_cannot_check_for(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
    (tmp_path / "m.py").write_text("type Alias = int\n", encoding="utf-8")
    python = PythonEnvironment(Path(sys.executable), (2, 7), ())
    assert MypyBackend().analyze((tmp_path / "m.py",), tmp_path, python=python).type_errors == ()


@pytest.mark.parametrize(
    "setting", [f"python_executable = {json.dumps(sys.executable)}", "no_site_packages = true"]
)
def test_mypy_executable_settings_the_project_sets_win(tmp_path: Path, setting: str) -> None:
    # The environment's interpreter doesn't exist: mypy would fail if it ran it.
    (tmp_path / "pyproject.toml").write_text(f"[tool.mypy]\n{setting}\n", encoding="utf-8")
    (tmp_path / "m.py").write_text("x: int = 1\n", encoding="utf-8")
    python = PythonEnvironment(tmp_path / "missing" / "python", (3, 12), ())
    assert MypyBackend().analyze((tmp_path / "m.py",), tmp_path, python=python).type_errors == ()


# --- end to end ------------------------------------------------------------------------


def _project_using_library(root: Path) -> Path:
    (root / "pyproject.toml").write_text('[tool.purist]\ncore = ["app"]\n', encoding="utf-8")
    (root / "app.py").write_text(
        textwrap.dedent(
            f"""\
            import {LIBRARY}


            def get(host: str) -> bytes:
                return {LIBRARY}.fetch(host)
            """
        ),
        encoding="utf-8",
    )
    return root


def _check(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, list[str], str]:
    monkeypatch.chdir(root)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    code = cli.main(["check", "--format", "json", *args])
    captured = capsys.readouterr()
    return code, [item["rule"] for item in json.loads(captured.out or "[]")], captured.err


def test_cli_check_against_the_projects_venv_sees_its_libraries(
    project_venv: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _project_using_library(tmp_path)
    # In purist's own environment the library is missing: no types, no inferred I/O.
    _, rules, err = _check(root, monkeypatch, capsys)
    assert f"mypy can't find 1 imported package: {LIBRARY}" in err
    assert "LAY003" not in rules
    # With the project's environment: typed, and seen to do I/O (it imports `socket`).
    (root / ".venv").symlink_to(project_venv)
    _, rules, err = _check(root, monkeypatch, capsys)
    assert "can't find" not in err, err
    assert "LAY003" in rules


def test_cli_python_option_names_the_environment(
    project_venv: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _project_using_library(tmp_path)
    _, rules, err = _check(root, monkeypatch, capsys, "--python", str(project_venv))
    assert "can't find" not in err, err
    assert "LAY003" in rules


@pytest.mark.parametrize("command", ["check", "baseline"])
def test_cli_python_without_a_python_is_a_usage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.purist]\nbaseline = "b.json"\n')
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert cli.main([command, "--python", "nowhere"]) == cli.EXIT_ERROR
    assert "--python nowhere: no Python there" in capsys.readouterr().err


def test_language_server_says_when_the_projects_venv_has_no_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    (tmp_path / ".venv").mkdir()
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    project = load_project(tmp_path)
    assert isinstance(project, Project)
    result = saved_check(project)
    assert isinstance(result, str)
    assert "uv sync" in result


# --- mypy plugins ------------------------------------------------------------------------


def test_mypy_runs_without_plugins_purist_cannot_import(tmp_path: Path) -> None:
    (tmp_path / "local_plugin.py").write_text(
        "from mypy.plugin import Plugin\n\n\ndef plugin(version: str) -> type[Plugin]:\n"
        "    return Plugin\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[tool.mypy]\n"
        'plugins = ["no_such_plugin_pkg.mypy", "pydantic.mypy:plugin", "local_plugin.py"]\n',
        encoding="utf-8",
    )
    (tmp_path / "m.py").write_text('x: int = "no"\n', encoding="utf-8")
    facts = MypyBackend().analyze((tmp_path / "m.py",), tmp_path, python=running_environment())
    (error,) = facts.type_errors  # the build ran, with the plugins it could load
    assert "incompatible types" in error.what.lower()
    (note,) = facts.notes
    assert note.startswith("mypy plugin(s) no_such_plugin_pkg.mypy not installed")
    assert "--with no_such_plugin_pkg`" in note
