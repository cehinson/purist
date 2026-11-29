"""Infer which library modules do I/O from their imports. Core.

A library that talks to a network, a database or another process has a module that
imports one of a few stdlib primitives (`socket`, `ssl`, `subprocess`, `sqlite3`, ...).
So besides the libraries `EFFECT_MODULES` lists, strictpy reads the installed libraries'
imports (the shell does that, without importing them) and marks the modules that import
a primitive themselves: `redis.connection` imports `socket`.

Only direct imports count. Following imports further marks nearly everything: measured
on pydantic, 64 of its 106 modules reach `subprocess` through the one that runs `git`,
and through `typing_extensions` (which imports `_socket`) almost all of them do. Directly,
it is that one module. Compiled libraries have no imports to read; the list covers them.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from strictpy.config.model import is_within

PRIMITIVE_IO_MODULES: Final = frozenset(
    {
        "ftplib",
        "http.client",
        "imaplib",
        "poplib",
        "select",
        "selectors",
        "smtplib",
        "socket",
        "sqlite3",
        "ssl",
        "subprocess",
        "urllib.request",
    }
)
"""What I/O libraries are built on: networks, databases and processes. Not `os` or
`pathlib`, which nearly every library imports for paths, and not the C modules under them
(`_socket`), which libraries import to look at constants."""


def infer_io_modules(imports: Mapping[str, tuple[str, ...]]) -> MappingProxyType[str, str]:
    """The modules that import an I/O primitive, each with the primitive:
    `redis.connection` → "imports `socket`". `imports` maps a module to the absolute
    names it imports (`from a import b` as `a.b`)."""
    found: dict[str, str] = {}
    for name, imported in sorted(imports.items()):
        primitive = next((m for m in imported if _is_primitive(m)), None)
        if primitive is not None:
            found[name] = f"imports `{primitive}`"
    return MappingProxyType(found)


def _is_primitive(module: str) -> bool:
    return any(is_within(module, primitive) for primitive in PRIMITIVE_IO_MODULES)
