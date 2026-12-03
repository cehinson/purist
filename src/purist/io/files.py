"""Find and read the files to check. Shell."""

from pathlib import Path, PurePosixPath
from typing import Final

from purist.check import Source
from purist.config.model import Config, is_test_path
from purist.model.diagnostics import Diagnostic, Span

SKIPPED_DIRECTORIES: Final = frozenset(
    {"__pycache__", "build", "dist", "node_modules", "site-packages", "venv"}
)
READ_ERROR_ID: Final = "E902"


def discover(paths: tuple[Path, ...], root: Path, config: Config) -> tuple[Path, ...]:
    """Python files under `paths`, skipping hidden, build, and excluded directories. A file
    named directly is skipped only if `exclude` covers it, so a pre-commit hook, which names
    every changed file, still leaves excluded code alone."""
    found: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved.is_file() and resolved.suffix == ".py":
            if not is_under(relative_display(resolved, root), config.exclude):
                found.add(resolved)
        elif resolved.is_dir():
            found.update(
                p for p in resolved.rglob("*.py") if not _skipped(p, resolved, root, config)
            )
    return tuple(sorted(found))


def load_sources(
    files: tuple[Path, ...], root: Path, config: Config
) -> tuple[tuple[Source, ...], tuple[Diagnostic, ...]]:
    """Read files into `Source`s. Unreadable files become diagnostics."""
    sources: list[Source] = []
    errors: list[Diagnostic] = []
    for file in files:
        display = relative_display(file, root)
        module, is_package = module_name(file, root, config)
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            span = Span(path=display, line=1, col=0, end_line=1, end_col=0)
            errors.append(Diagnostic(READ_ERROR_ID, span, f"cannot read file: {error}", "", ""))
            continue
        sources.append(
            Source(
                path=display,
                module=module,
                is_package=is_package,
                is_core_test=is_under(display, config.core_tests),
                text=text,
                is_test=is_test_path(display, config.tests),
            )
        )
    return tuple(sources), tuple(errors)


def write_source(file: Path, text: str) -> str | None:
    """Write fixed source back, keeping the file's line endings. An error message, or None.

    `text` has `\\n` line endings, as `read_text` gave it.
    """
    try:
        newline = "\r\n" if b"\r\n" in file.read_bytes() else "\n"
        file.write_text(text, encoding="utf-8", newline=newline)
    except OSError as error:
        return f"cannot write {file}: {error}"
    return None


def source_root_dirs(root: Path, config: Config) -> tuple[Path, ...]:
    """The `source_roots` folders that exist. A folder with an `__init__.py` is a package
    the project imports by name (`from src.app import x`), not a root to import from, so
    it isn't one; the project folder always is."""
    return tuple(
        directory
        for directory in ((root / name).resolve() for name in config.source_roots)
        if directory.is_dir()
        and (directory == root.resolve() or not (directory / "__init__.py").is_file())
    )


def module_name(file: Path, root: Path, config: Config) -> tuple[str, bool]:
    """Dotted module name for a file, from the most specific source root that contains it."""
    named = named_from_roots(file, source_root_dirs(root, config))
    return named[1:] if named is not None else named_from_base(file, file.parent)


def named_from_roots(file: Path, roots: tuple[Path, ...]) -> tuple[Path, str, bool] | None:
    """The deepest of `roots` that holds `file`, with the module name and whether it is a
    package, from there; None when no root holds it. The one way purist names modules:
    mypy is given the same names."""
    containing = tuple(r for r in roots if file.is_relative_to(r))
    if not containing:
        return None
    base = max(containing, key=lambda r: len(r.parts))
    return (base, *named_from_base(file, base))


def named_from_base(file: Path, base: Path) -> tuple[str, bool]:
    """`app.store` for `base/app/store.py`, and `app` (a package) for `base/app/__init__.py`."""
    parts = file.relative_to(base).with_suffix("").parts
    is_package = parts[-1:] == ("__init__",)
    return ".".join(parts[:-1] if is_package else parts), is_package


def relative_display(file: Path, root: Path) -> str:
    """POSIX path relative to the project root when possible."""
    try:
        return PurePosixPath(file.relative_to(root.resolve())).as_posix()
    except ValueError:
        return file.as_posix()


def is_under(display: str, prefixes: tuple[str, ...]) -> bool:
    """True if a project-relative path is one of `prefixes` or inside one of them."""
    return any(
        display == prefix.rstrip("/") or display.startswith(prefix.rstrip("/") + "/")
        for prefix in prefixes
    )


def _skipped(file: Path, start: Path, root: Path, config: Config) -> bool:
    parts = file.relative_to(start).parts[:-1]
    if any(part.startswith(".") or part in SKIPPED_DIRECTORIES for part in parts):
        return True
    return is_under(relative_display(file, root), config.exclude)
