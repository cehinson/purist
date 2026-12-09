"""Find the project's Python environment. Shell: looks at the file system and runs the
interpreter it finds.

purist may run in an environment of its own (`uv tool install purist`), so the project's
libraries are not on its `sys.path`. The project's interpreter is asked for its own.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Final

from purist.model.environment import PythonEnvironment, PythonNotFound

PROBE: Final = (
    "import json, sys; print(json.dumps({'version': list(sys.version_info[:2]), 'path': sys.path}))"
)
"""Run by the project's interpreter. Old Pythons must run it too: no newer syntax."""
PROBE_TIMEOUT: Final = 30.0
"""Seconds: a cold interpreter on a slow disk, with room to spare."""
INTERPRETERS: Final = (Path("bin") / "python", Path("Scripts") / "python.exe")
"""Where a virtual environment keeps its interpreter: POSIX, then Windows."""


def find_environment(
    root: Path, *, requested: Path | None, active: Path | None
) -> PythonEnvironment | PythonNotFound:
    """The environment to check `root` against: `requested` (an interpreter or a virtual
    environment), else the `active` virtual environment, else the project's `.venv`, else
    the Python purist runs on."""
    match _interpreter(root, requested, active):
        case PythonNotFound() as not_found:
            return not_found
        case None:
            return running_environment()
        case Path() as executable if executable.absolute() == Path(sys.executable).absolute():
            return running_environment()
        case Path() as executable:
            return _probe(executable)


def running_environment() -> PythonEnvironment:
    """The environment purist itself runs in."""
    return PythonEnvironment(
        executable=Path(sys.executable),
        version=(sys.version_info.major, sys.version_info.minor),
        search_path=tuple(Path(entry) for entry in sys.path if entry),
    )


def _interpreter(
    root: Path, requested: Path | None, active: Path | None
) -> Path | PythonNotFound | None:
    """The interpreter chosen, None for purist's own. A choice without a Python is an
    error, not a reason to look further: checking against the wrong libraries would give
    quietly wrong results."""
    if requested is not None:
        return _executable_in(requested) or PythonNotFound(
            f"--python {requested}: no Python there; give an interpreter or a virtual environment"
        )
    if active is not None:
        return _executable_in(active) or PythonNotFound(
            f"the active virtual environment ({active}) has no Python; deactivate it, or "
            "choose one with --python"
        )
    project_venv = root / ".venv"
    if project_venv.is_dir():
        return _executable_in(project_venv) or PythonNotFound(
            f"{project_venv} has no Python; recreate it (`uv sync`), or choose one with --python"
        )
    return None


def _executable_in(path: Path) -> Path | None:
    """`path` if it is an interpreter, or the interpreter of the virtual environment at
    `path`. Absolute but not resolved: a virtual environment's `python` is a link to the
    base interpreter, which doesn't see the environment's libraries."""
    if path.is_file():
        return path.absolute()
    found = (path / candidate for candidate in INTERPRETERS)
    return next((candidate.absolute() for candidate in found if candidate.is_file()), None)


def _probe(executable: Path) -> PythonEnvironment | PythonNotFound:
    """Ask `executable` for its version and `sys.path`."""
    try:
        completed = subprocess.run(
            [str(executable), "-c", PROBE],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return PythonNotFound(f"cannot run {executable}: {error}")
    if completed.returncode != 0:
        why = completed.stderr.strip().splitlines()[-1:] or [f"exit {completed.returncode}"]
        return PythonNotFound(f"cannot run {executable}: {why[0]}")
    return _parse_probe(executable, completed.stdout)


def _parse_probe(executable: Path, output: str) -> PythonEnvironment | PythonNotFound:
    try:
        data = json.loads(output)
    except ValueError:
        data = None
    match data:
        case {"version": [int(major), int(minor)], "path": list(entries)} if all(
            isinstance(entry, str) for entry in entries
        ):
            # `-c` puts the current directory first, as an empty entry: not the project's
            # environment, and mypy leaves it out too.
            return PythonEnvironment(
                executable=executable,
                version=(major, minor),
                search_path=tuple(Path(entry) for entry in entries if entry),
            )
        case _:
            return PythonNotFound(f"{executable} did not answer like a Python interpreter")
