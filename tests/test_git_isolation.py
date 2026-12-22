"""The tests that run git must not touch the repository of whoever runs them."""

import os
import subprocess
import sys
from pathlib import Path

GIT_TESTS = (
    "tests/test_diff.py::DiffModeCliTest",
    "tests/test_shell_paths.py::test_changed_lines_git_missing_or_failing",
)


def snapshot(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_git_tests_with_inherited_git_dir_leave_that_repository_unchanged(
    tmp_path: Path,
) -> None:
    caller = tmp_path / "caller"
    subprocess.run(["git", "init", "-q", str(caller)], check=True)
    (caller / "kept.txt").write_text("kept\n", encoding="utf-8")
    commit = ["git", "-C", str(caller), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*commit, "add", "."], check=True)
    subprocess.run([*commit, "commit", "-q", "-m", "x"], check=True)
    before = snapshot(caller)
    # What a git hook (the pre-push test run) inherits from a linked worktree.
    hook_env = {
        **os.environ,
        "GIT_DIR": str(caller / ".git"),
        "GIT_WORK_TREE": str(caller),
        "GIT_INDEX_FILE": str(caller / ".git" / "index"),
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *GIT_TESTS],
        cwd=Path(__file__).parent.parent,
        env=hook_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert snapshot(caller) == before
    assert result.returncode == 0, result.stdout + result.stderr
