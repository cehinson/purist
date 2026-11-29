"""Check strictpy against a pinned corpus of open-source projects, and compare two runs.

Usage (or `make corpus`, which compares the working tree with `main`):

    python scripts/corpus.py fetch                   # download the pinned sources
    python scripts/corpus.py run --src SRC --out DIR # check them with strictpy from SRC
    python scripts/corpus.py diff OLD NEW            # what changed between two runs
    python scripts/corpus.py clean                   # delete everything downloaded

Safety: nothing from these projects is executed. Each is downloaded as a source tarball
at a pinned commit into WORKDIR, extracted with the `data` filter (no links out of the
tree, no special files), and only its source and test directories are copied next to a
pyproject.toml written here. strictpy parses them and mypy reads them; the projects' own
configuration and mypy plugins are never used.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

WORKDIR: Final = Path(tempfile.gettempdir()) / "strictpy-corpus"


@dataclass(frozen=True)
class Project:
    """One project, pinned, and how strictpy is configured for it."""

    name: str
    repo: str
    commit: str
    copies: dict[str, str]
    """Directories to check: path in the repository, path in the checked copy."""
    kind: str = "application"
    core: tuple[str, ...] = ()
    root: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    extra: dict[str, str] = field(default_factory=dict)


LIBRARY: Final = "library"

PROJECTS: Final = (
    Project(
        "cosmic",
        "cosmicpython/code",
        "14c84797ffa77255d53cf1a02fe6aafda2b68aeb",
        {"src/allocation": "src/allocation", "tests": "tests"},
        core=("allocation.domain",),
        root=("allocation.bootstrap", "allocation.entrypoints"),
    ),
    Project(
        "fastapi-template",
        "fastapi/full-stack-fastapi-template",
        "f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd",
        {"backend/app": "src/app", "backend/tests": "tests"},
        root=("app.main",),
        exclude=("src/app/alembic",),
    ),
    Project(
        "microblog",
        "miguelgrinberg/microblog",
        "a975ef64864354867c88e0ed3a17ba7d17dca752",
        {"app": "app", "microblog.py": "microblog.py", "tests.py": "tests/test_app.py"},
        root=("microblog",),
    ),
    Project(
        "httpx",
        "encode/httpx",
        "e347fb5e93b91f7cf63a575f595f33db8d90fe20",
        {"httpx": "httpx", "tests": "tests"},
        LIBRARY,
        core=("httpx._urlparse",),
    ),
    Project(
        "click",
        "pallets/click",
        "08b803cf32ceb2ae6a772c62d5da42757a897d44",
        {"src/click": "src/click", "tests": "tests"},
        LIBRARY,
        exclude=("tests/typing",),
    ),
    Project(
        "attrs",
        "python-attrs/attrs",
        "af29c2a4a6f6a874a7b9c5873f5222d131a1f8d2",
        {"src/attr": "src/attr", "src/attrs": "src/attrs", "tests": "tests"},
        LIBRARY,
    ),
    Project(
        "rich",
        "Textualize/rich",
        "3a109ccdffe5b2d0e30684a304fbd388e99ce57b",
        {"rich": "rich", "tests": "tests"},
        LIBRARY,
        core=("rich.cells", "rich._wrap", "rich._ratio", "rich._loop"),
        exclude=("rich/_unicode_data",),
    ),
    Project(
        "requests",
        "psf/requests",
        "3c7baaa05ab4aa49cc819ce3a819d260de19c157",
        {"src/requests": "src/requests", "tests": "tests"},
        LIBRARY,
    ),
    Project(
        "httpie",
        "httpie/cli",
        "5b604c37c6c67e18e7c3e9aee6c88a8c22b98345",
        {"httpie": "httpie", "tests": "tests"},
        root=("httpie.__main__",),
    ),
    Project(
        "algorithms",
        "TheAlgorithms/Python",
        "30507bbe41397065728167fb09aa820f9fce8dc7",
        {
            d: d
            for d in (
                "sorts",
                "maths",
                "strings",
                "dynamic_programming",
                "graphs",
                "data_structures",
            )
        },
        LIBRARY,
        core=("sorts", "maths", "strings", "dynamic_programming"),
    ),
    Project(
        "jinja",
        "pallets/jinja",
        "5ef70112a1ff19c05324ff889dd30405b1002044",
        {"src/jinja2": "src/jinja2", "tests": "tests"},
        LIBRARY,
        core=("jinja2.lexer", "jinja2.parser", "jinja2.idtracking", "jinja2._identifier"),
    ),
    Project(
        "starlette",
        "encode/starlette",
        "c150aac30f5933b51147745f7810363676076db8",
        {"starlette": "starlette", "tests": "tests"},
        LIBRARY,
        core=("starlette.convertors", "starlette.status", "starlette.datastructures"),
    ),
    Project(
        "typer",
        "fastapi/typer",
        "6d6383fca42f7f451cc04c49b7bf828e18245a53",
        {"typer": "typer", "tests": "tests"},
        LIBRARY,
        core=("typer.models", "typer.colors"),
    ),
    Project(
        "marshmallow",
        "marshmallow-code/marshmallow",
        "215681db77147e43118ccd3b9269b7150ba545c9",
        {"src/marshmallow": "src/marshmallow", "tests": "tests"},
        LIBRARY,
        core=("marshmallow.validate", "marshmallow.utils", "marshmallow.error_store"),
    ),
    Project(
        "packaging",
        "pypa/packaging",
        "38b09627c236ace5fa663d59254d67374900e562",
        {"src/packaging": "src/packaging", "tests": "tests"},
        LIBRARY,
        core=tuple(
            f"packaging.{m}"
            for m in (
                "version",
                "specifiers",
                "markers",
                "requirements",
                "_parser",
                "_tokenizer",
                "utils",
                "_structures",
            )
        ),
    ),
    Project(
        "cattrs",
        "python-attrs/cattrs",
        "150d96fa9ed27bafd5e7be744e236e6e1efc214d",
        {"src/cattrs": "src/cattrs", "src/cattr": "src/cattr", "tests": "tests"},
        LIBRARY,
        core=("cattrs.fns", "cattrs.errors"),
    ),
    Project(
        "returns",
        "dry-python/returns",
        "d1fef657931438db9cfbd2f767bd2643c0892df6",
        {"returns": "returns", "tests": "tests"},
        LIBRARY,
        core=tuple(
            f"returns.{m}"
            for m in (
                "maybe",
                "result",
                "functions",
                "pipeline",
                "pointfree",
                "curry",
                "primitives",
                "methods",
                "iterables",
                "converters",
                "trampolines",
                "interfaces",
            )
        ),
    ),
    Project(
        "arrow",
        "arrow-py/arrow",
        "2224255c4acc594d734cef0bbc83360452a67983",
        {"arrow": "arrow", "tests": "tests"},
        LIBRARY,
        core=("arrow.formatter", "arrow.parser", "arrow.locales", "arrow.constants", "arrow.util"),
    ),
    Project(
        "black",
        "psf/black",
        "573c81eb4628d376165c6c4f6e2893801c150d0f",
        {
            "src/black": "src/black",
            "src/blib2to3": "src/blib2to3",
            "src/blackd": "src/blackd",
            "tests": "tests",
        },
        core=tuple(
            f"black.{m}"
            for m in (
                "linegen",
                "lines",
                "brackets",
                "comments",
                "strings",
                "nodes",
                "mode",
                "trans",
                "ranges",
                "numerics",
                "_width_table",
            )
        ),
        root=("black.__main__", "blackd.__main__"),
        exclude=("tests/data",),
    ),
    Project(
        "pipx",
        "pypa/pipx",
        "2f62ad629ce50acbd0604c43280fd8553439bb98",
        {"src/pipx": "src/pipx", "tests": "tests"},
        core=tuple(
            f"pipx.{m}"
            for m in (
                "package_specifier",
                "constants",
                "emojis",
                "colors",
                "redact",
                "requires_python",
            )
        ),
        root=("pipx.main", "pipx.__main__"),
    ),
    Project(
        "jrnl",
        "jrnl-org/jrnl",
        "90de4948d79a4fca8c7238dd2487b599f458c903",
        {"jrnl": "jrnl", "tests": "tests"},
        core=("jrnl.time", "jrnl.messages"),
        root=("jrnl.__main__", "jrnl.main"),
    ),
    Project(
        "copier",
        "copier-org/copier",
        "492e02e01950e9dd7a4ad9097a9377bfd29854f9",
        {"copier": "copier", "tests": "tests"},
        core=("copier._types", "copier.errors"),
        root=("copier.__main__", "copier._cli"),
    ),
    Project(
        "spotdl",
        "spotDL/spotify-downloader",
        "58ced9af69dce17d33ff280bafbcc917a9dba0aa",
        {"spotdl": "spotdl", "tests": "tests"},
        core=("spotdl.types",),
        root=("spotdl.__main__", "spotdl.console"),
    ),
    Project(
        "pip-tools",
        "jazzband/pip-tools",
        "52e0a3232d51c7186ed00b5c6e7a43aef4f08ba0",
        {"piptools": "piptools", "tests": "tests"},
        core=("piptools.utils",),
        root=("piptools.__main__", "piptools.scripts"),
    ),
    Project(
        "patterns",
        "faif/python-patterns",
        "0712925f8a4b3129e6e54f8ab3580c6f996aa359",
        {"patterns": "patterns", "tests": "tests"},
    ),
)


def fetch(projects: tuple[Project, ...]) -> None:
    """Download each project's source tarball at its pinned commit, once."""
    for project in projects:
        target = WORKDIR / "repos" / project.name
        if target.exists():
            continue
        url = f"https://codeload.github.com/{project.repo}/tar.gz/{project.commit}"
        with tempfile.TemporaryDirectory(dir=WORKDIR) as scratch:
            archive = Path(scratch) / "source.tar.gz"
            with urllib.request.urlopen(url, timeout=120) as response:
                archive.write_bytes(response.read())
            with tarfile.open(archive) as tar:
                tar.extractall(Path(scratch) / "x", filter="data")
            (top,) = (Path(scratch) / "x").iterdir()
            target.parent.mkdir(parents=True, exist_ok=True)
            top.rename(target)
        _say(f"fetched {project.name}")


def run(projects: tuple[Project, ...], src: Path, out: Path) -> None:
    """Check every project with the strictpy in `src`; one JSON file of findings each."""
    out.mkdir(parents=True, exist_ok=True)
    for project in projects:
        checked = _prepare(project)
        environment = {**os.environ, "PYTHONPATH": str(src.resolve())}
        result = subprocess.run(
            [sys.executable, "-m", "strictpy", "check", "--format", "json"],
            cwd=checked,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        (out / f"{project.name}.json").write_text(result.stdout or "[]", encoding="utf-8")
        crashed = "Traceback" in result.stderr
        found = len(json.loads(result.stdout or "[]")) if not crashed else 0
        _say(f"{project.name:18} {found:5} findings" + ("  CRASHED" if crashed else ""))
        if crashed:
            _say(result.stderr[-2000:])


def diff(old: Path, new: Path) -> None:
    """Findings per project and rule, before and after, then every finding that is new and
    every one no longer reported (each should be a false positive gone)."""
    totals: list[Counter[str]] = [Counter(), Counter()]
    added: list[str] = []
    dropped: list[str] = []
    for path in sorted(new.glob("*.json")):
        before = _load(old / path.name)
        after = _load(path)
        keys_before, keys_after = {_key(d) for d in before}, {_key(d) for d in after}
        added += [_shown(path.stem, d) for d in after if _key(d) not in keys_before]
        dropped += [_shown(path.stem, d) for d in before if _key(d) not in keys_after]
        _say(f"{path.stem:18} {len(before):5} -> {len(after):5}")
        totals[0].update(d["rule"] for d in before)
        totals[1].update(d["rule"] for d in after)
    _say(f"{'TOTAL':18} {sum(totals[0].values()):5} -> {sum(totals[1].values()):5}")
    for rule in sorted(set(totals[0]) | set(totals[1])):
        if totals[0][rule] != totals[1][rule]:
            _say(f"  {rule}: {totals[0][rule]} -> {totals[1][rule]}")
    _say(f"new findings: {len(added)}")
    for line in added:
        _say(line)
    _say(f"findings no longer reported: {len(dropped)}")
    for line in dropped:
        _say(line)


def _shown(project: str, diagnostic: dict[str, object]) -> str:
    return (
        f"  {project}: {diagnostic['path']}:{diagnostic['line']} {diagnostic['rule']} "
        f"{diagnostic['message']}"
    )


def _prepare(project: Project) -> Path:
    """A copy of the project's source and tests, with our own pyproject.toml."""
    source = WORKDIR / "repos" / project.name
    checked = WORKDIR / "checked" / project.name
    shutil.rmtree(checked, ignore_errors=True)
    checked.mkdir(parents=True)
    for origin, destination in project.copies.items():
        src, dst = source / origin, checked / destination
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)
        elif src.is_file():
            shutil.copy2(src, dst)
    lines = [
        "[tool.strictpy]",
        f'kind = "{project.kind}"',
        f"core = {json.dumps(list(project.core))}",
        f"composition_root = {json.dumps(list(project.root))}",
        f"exclude = {json.dumps(list(project.exclude))}",
        'disable = ["MYPY"]',
        "",
        "[tool.mypy]",
        "ignore_missing_imports = true",
    ]
    (checked / "pyproject.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return checked


def _load(path: Path) -> list[dict[str, object]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _key(diagnostic: dict[str, object]) -> tuple[object, ...]:
    return (diagnostic["path"], diagnostic["line"], diagnostic["rule"])


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch")
    runner = commands.add_parser("run")
    runner.add_argument("--src", type=Path, default=Path("src"))
    runner.add_argument("--out", type=Path, required=True)
    comparer = commands.add_parser("diff")
    comparer.add_argument("old", type=Path)
    comparer.add_argument("new", type=Path)
    commands.add_parser("clean")
    for command in (commands.choices["fetch"], runner):
        command.add_argument("names", nargs="*", help="projects to use (default: all)")
    args = parser.parse_args()
    wanted = tuple(p for p in PROJECTS if not getattr(args, "names", None) or p.name in args.names)
    WORKDIR.mkdir(exist_ok=True)
    match args.command:
        case "fetch":
            fetch(wanted)
        case "run":
            run(wanted, args.src, args.out)
        case "diff":
            diff(args.old, args.new)
        case _:
            shutil.rmtree(WORKDIR, ignore_errors=True)


if __name__ == "__main__":
    main()
