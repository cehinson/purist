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


def read_baseline(path: Path) -> frozenset[str] | BaselineError | None:
    """The baseline's fingerprints, None if the file doesn't exist, or an error."""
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
        case 2:
            problems = document.get("problems")
            found = (
                [p.get("fingerprint") if isinstance(p, dict) else None for p in problems]
                if isinstance(problems, list)
                else None
            )
        case _:
            return BaselineError(f"{path} is not a purist baseline (version 1 or {FORMAT_VERSION})")
    if not isinstance(found, list) or not all(isinstance(f, str) for f in found):
        return BaselineError(f"{path}: each entry needs a fingerprint string")
    return frozenset(str(fingerprint) for fingerprint in found)


def write_baseline(path: Path, recorded: tuple[Entry, ...]) -> BaselineError | None:
    """Write the baseline file."""
    try:
        path.write_text(render(recorded), encoding="utf-8")
    except OSError as error:
        return BaselineError(f"cannot write {path}: {error}")
    return None
