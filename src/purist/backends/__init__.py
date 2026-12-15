"""Type backends. Each one turns a type checker's results into `TypeFacts`.

`MypyBackend` is not exported: mypy is slow to import, so it is imported from
`purist.backends.mypy_backend` only when the type tier runs."""

from purist.backends.support import is_supported, mypy_requirement

__all__ = [
    "is_supported",
    "mypy_requirement",
]
