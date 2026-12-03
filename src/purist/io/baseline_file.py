"""Read and write the baseline file. Shell."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import final

from purist.suppress.baseline import FORMAT_VERSION, Entry, render


@final
@dataclass(frozen=True, slots=True)
class BaselineError:
    """The baseline file exists but can't be used."""

    message: str


@final
@dataclass(frozen=True, slots=True)
class Listed:
    """A version 2 baseline: each problem with its rule, file and message."""

    entries: tuple[Entry, ...]


@final
@dataclass(frozen=True, slots=True)
class Hashed:
    """A version 1 baseline: fingerprints only."""

    fingerprints: frozenset[str]


type Recorded = Listed | Hashed


def read_baseline(path: Path) -> frozenset[str] | BaselineError | None:
    """The baseline's fingerprints, None if the file doesn't exist, or an error."""
    match read_recorded(path):
        case Listed(entries=listed):
            return frozenset(e.fingerprint for e in listed)
        case Hashed(fingerprints=found):
            return found
        case BaselineError() | None as other:
            return other


def read_recorded(path: Path) -> Recorded | BaselineError | None:
    """The baseline as written, None if the file doesn't exist, or an error."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        return BaselineError(f"cannot read {path}: {error}")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        return BaselineError(f"{path} is not valid JSON: {error}")
    version = document.get("version") if isinstance(document, dict) else None
    match version:
        case 1:
            found = document.get("fingerprints")
            if not isinstance(found, list) or not all(isinstance(f, str) for f in found):
                return BaselineError(f"{path}: each entry needs a fingerprint string")
            return Hashed(frozenset(str(f) for f in found))
        case 2:
            return _listed(document.get("problems"), path)
        case _:
            return BaselineError(f"{path} is not a purist baseline (version 1 or {FORMAT_VERSION})")


def _listed(problems: object, path: Path) -> Listed | BaselineError:
    fields = ("rule", "path", "message", "fingerprint")
    if not isinstance(problems, list) or not all(
        isinstance(p, dict) and all(isinstance(p.get(f), str) for f in fields) for p in problems
    ):
        return BaselineError(f"{path}: each problem needs a rule, path, message and fingerprint")
    return Listed(
        tuple(Entry(p["rule"], p["path"], p["message"], p["fingerprint"]) for p in problems)
    )


def write_baseline(path: Path, recorded: tuple[Entry, ...]) -> BaselineError | None:
    """Write the baseline file."""
    try:
        path.write_text(render(recorded), encoding="utf-8")
    except OSError as error:
        return BaselineError(f"cannot write {path}: {error}")
    return None
