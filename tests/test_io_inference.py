"""Inferring library I/O modules from their imports: the core rule, and reading them."""

import importlib.machinery
import sys
from pathlib import Path

import pytest

from purist.check import Source, imported_tops
from purist.io import packages, read_library_imports
from purist.io.environment import running_environment
from purist.semantic import infer_io_modules


def test_infer_io_only_modules_importing_a_primitive_themselves() -> None:
    imports = {
        "net.client": ("json", "socket"),
        "net.pool": ("net.client.Client",),
        "net.tls": ("ssl.SSLContext",),
        "net.http": ("http.client.HTTPConnection",),
        "net.httpish": ("http.cookies",),
        "net.constants": ("_socket",),
        "net.paths": ("os", "pathlib.Path"),
    }
    assert dict(infer_io_modules(imports)) == {
        "net.client": "imports `socket`",
        "net.http": "imports `http.client.HTTPConnection`",
        "net.tls": "imports `ssl.SSLContext`",
    }


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_read_library_imports_from_installed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(
        tmp_path,
        {
            "fakenet/__init__.py": "from .client import Client\nfrom . import errors\n",
            "fakenet/client.py": "import socket\nfrom .errors import Failed\n",
            "fakenet/errors.py": (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import subprocess\n"
                "else:\n    import json\n"
            ),
            "fakenet/sub/__init__.py": "from ssl import SSLContext\n",
            "fakenet/my-script.py": "import subprocess\n",
            "fakenet/broken.py": "def (:\n",
            "fakeone.py": "import fakenet.client\nimport subprocess\n",
            "myapp/__init__.py": "import socket\n",
        },
    )
    tops = ("fakenet", "fakeone", "myapp", "missing_lib_q", "os")
    imports = read_library_imports(tops, frozenset({"myapp"}), (tmp_path,))
    assert dict(imports) == {
        "fakenet": (),
        "fakenet.client": ("socket",),
        "fakenet.errors": ("typing.TYPE_CHECKING", "json"),
        "fakenet.sub": ("ssl.SSLContext",),
        "fakeone": ("fakenet.client", "subprocess"),
    }
    assert sorted(infer_io_modules(imports)) == ["fakenet.client", "fakenet.sub", "fakeone"]


def test_read_library_imports_caches_until_a_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    libraries, project = tmp_path / "site", tmp_path / "project"
    project.mkdir()
    _write(libraries, {"cachednet/__init__.py": "import socket\n", "cachednet/x.py": ""})
    first = read_library_imports(("cachednet",), frozenset(), (libraries,), cache=project)
    assert dict(first) == {"cachednet": ("socket",), "cachednet.x": ()}
    cache = project / ".purist_cache"
    assert (cache / ".gitignore").read_text(encoding="utf-8").endswith("*\n")
    written = (cache / "library-imports.json").stat().st_mtime_ns

    # Unchanged: taken from the cache, which is not written again.
    parsed: list[Path] = []
    original = packages._module

    def counted(path: Path, top: str, roots: tuple[Path, ...]) -> packages.Modules:
        parsed.append(path)
        return original(path, top, roots)

    monkeypatch.setattr(packages, "_module", counted)
    assert read_library_imports(("cachednet",), frozenset(), (libraries,), cache=project) == first
    assert parsed == []
    assert (cache / "library-imports.json").stat().st_mtime_ns == written

    # A changed file: read again.
    (libraries / "cachednet" / "x.py").write_text("import subprocess  # now longer\n")
    again = read_library_imports(("cachednet",), frozenset(), (libraries,), cache=project)
    assert again["cachednet.x"] == ("subprocess",)


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"format": 0, "libraries": {}}',
        '{"format": 1, "libraries": []}',
        '{"format": 1, "libraries": {"cachednet": {"key": 1}}}',
        '{"format": 1, "libraries": {"cachednet": {"key": "k", "modules": {"m": [1]}}}}',
        "[]",
    ],
)
def test_read_library_imports_ignores_a_bad_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    libraries, project = tmp_path / "site", tmp_path / "project"
    _write(libraries, {"cachednet.py": "import ssl\n"})
    (project / ".purist_cache").mkdir(parents=True)
    (project / ".purist_cache" / "library-imports.json").write_text(content)
    imports = read_library_imports(("cachednet",), frozenset(), (libraries,), cache=project)
    assert dict(imports) == {"cachednet": ("ssl",)}


def test_read_library_imports_survives_an_unwritable_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    libraries = tmp_path / "site"
    _write(libraries, {"cachednet.py": "import ssl\n"})
    project = tmp_path / "project"
    project.write_text("a file, not a directory")
    imports = read_library_imports(("cachednet",), frozenset(), (libraries,), cache=project)
    assert dict(imports) == {"cachednet": ("ssl",)}


def test_fingerprint_skips_files_that_vanish(tmp_path: Path) -> None:
    present = tmp_path / "a.py"
    present.write_text("")
    assert packages._fingerprint((present, tmp_path / "gone.py")) == packages._fingerprint(
        (present,)
    )


def test_read_library_imports_compiled_and_odd_specs_give_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A compiled extension has no source; a built-in module isn't on the search path.
    # Both made here: whether `_socket` is either depends on how Python was built.
    (tmp_path / f"fakeext{importlib.machinery.EXTENSION_SUFFIXES[0]}").write_bytes(b"")
    monkeypatch.setattr(sys, "stdlib_module_names", frozenset())
    search_path = (tmp_path, *running_environment().search_path)
    assert read_library_imports(("fakeext", "itertools"), frozenset(), search_path) == {}

    def fails(name: str, path: list[str]) -> None:
        raise ValueError(name)

    monkeypatch.setattr(importlib.machinery.PathFinder, "find_spec", fails)
    assert read_library_imports(("anything",), frozenset(), search_path) == {}


def test_read_library_imports_looks_only_on_the_search_path(tmp_path: Path) -> None:
    # purist's own environment has mypy; a project's environment without it doesn't.
    elsewhere, here = tmp_path / "elsewhere", tmp_path / "here"
    _write(elsewhere, {"onlythere.py": "import socket\n"})
    here.mkdir()
    assert read_library_imports(("onlythere", "mypy"), frozenset(), (here,)) == {}
    assert dict(read_library_imports(("onlythere",), frozenset(), (elsewhere,))) == {
        "onlythere": ("socket",)
    }


def test_imported_tops_absolute_imports_of_parsable_files() -> None:
    def source(text: str) -> Source:
        return Source(path="m.py", module="m", is_package=False, is_core_test=False, text=text)

    sources = (source("import a.b, x\nfrom c.d import e\nfrom . import f\n"), source("def (:\n"))
    assert imported_tops(sources) == {"a", "c", "x"}
