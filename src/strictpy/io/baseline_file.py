"""Read and write the baseline file. Shell."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import final

from strictpy.suppress.baseline import FORMAT_VERSION, render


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
    if not isinstance(document, dict) or document.get("version") != FORMAT_VERSION:
        return BaselineError(f"{path} is not a version {FORMAT_VERSION} strictpy baseline")
    entries = document.get("fingerprints")
    if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
        return BaselineError(f"{path}: `fingerprints` must be a list of strings")
    return frozenset(str(entry) for entry in entries)


def write_baseline(path: Path, baseline: frozenset[str]) -> BaselineError | None:
    """Write the baseline file."""
    try:
        path.write_text(render(baseline), encoding="utf-8")
    except OSError as error:
        return BaselineError(f"cannot write {path}: {error}")
    return None
