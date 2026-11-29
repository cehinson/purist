"""Inferring library I/O modules from their imports: the core rule, and reading them."""

import importlib
import sys
from pathlib import Path

import pytest

from strictpy.check import Source, imported_tops
from strictpy.io.packages import read_library_imports
from strictpy.semantic.io_inference import infer_io_modules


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
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    tops = ("fakenet", "fakeone", "myapp", "missing_lib_q", "os")
    imports = read_library_imports(tops, frozenset({"myapp"}))
    assert dict(imports) == {
        "fakenet": (),
        "fakenet.client": ("socket",),
        "fakenet.errors": ("typing.TYPE_CHECKING", "json"),
        "fakenet.sub": ("ssl.SSLContext",),
        "fakeone": ("fakenet.client", "subprocess"),
    }
    assert sorted(infer_io_modules(imports)) == ["fakenet.client", "fakenet.sub", "fakeone"]


def test_read_library_imports_compiled_and_odd_specs_give_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A top-level name whose spec has no Python source, like a compiled extension.
    monkeypatch.setattr(sys, "stdlib_module_names", frozenset())
    assert read_library_imports(("_socket", "itertools"), frozenset()) == {}

    def fails(name: str) -> None:
        raise ValueError(name)

    monkeypatch.setattr(importlib.util, "find_spec", fails)
    assert read_library_imports(("anything",), frozenset()) == {}


def test_imported_tops_absolute_imports_of_parsable_files() -> None:
    def source(text: str) -> Source:
        return Source(path="m.py", module="m", is_package=False, is_core_test=False, text=text)

    sources = (source("import a.b, x\nfrom c.d import e\nfrom . import f\n"), source("def (:\n"))
    assert imported_tops(sources) == {"a", "c", "x"}
