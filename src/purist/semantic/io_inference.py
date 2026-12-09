"""Infer which library modules do I/O from their imports. Core.

A module that itself imports a stdlib I/O primitive (`socket`, `ssl`, `subprocess`, ...)
does I/O: `redis.connection` imports `socket`. Only direct imports count; following them
marks nearly everything (64 of pydantic's 106 modules reach `subprocess`). Compiled
libraries have nothing to read, so `EFFECT_MODULES` lists them.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from purist.config import is_within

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
