"""Ask git what a change touched. Shell."""

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import final

from purist.suppress.diff import ChangedLines, parse_unified_diff


@final
@dataclass(frozen=True, slots=True)
class GitError:
    """git could not answer (not a repository, unknown ref, git missing)."""

    message: str


def changed_lines(root: Path, ref: str) -> ChangedLines | GitError:
    """Lines changed since `ref` in the working tree, plus untracked files, under `root`."""
    # Checked first: for an unknown ref, `git diff` says to separate paths with `--`, which
    # is advice about git's command line, not purist's.
    found = _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if isinstance(found, GitError):
        known = _git(root, "rev-parse", "--git-dir")
        return known if isinstance(known, GitError) else GitError(_no_ref(ref))
    diff = _git(root, "diff", "--relative", "--unified=0", "--no-color", "--no-ext-diff", ref)
    if isinstance(diff, GitError):
        return diff
    untracked = _git(root, "ls-files", "--others", "--exclude-standard")
    if isinstance(untracked, GitError):
        return untracked
    return parse_unified_diff(diff, frozenset(untracked.splitlines()))


def _git(root: Path, *args: str) -> str | GitError:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return GitError("git is not installed")
    if result.returncode != 0:
        said = result.stderr.strip().removeprefix("fatal: ").splitlines()
        return GitError(said[0] if said else f"git {args[0]} failed")
    return result.stdout


def _no_ref(ref: str) -> str:
    return f"no branch, tag or commit named `{ref}` (try `git fetch` if it is on a remote)"
