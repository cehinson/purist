# strictpy

An opinionated Python linter that enforces a **functional core, imperative shell** design:
pure, immutable, exhaustively typed domain logic, with all I/O and wiring at the edges.

- Design: [docs/DESIGN.md](docs/DESIGN.md)
- Rules: [docs/RULES.md](docs/RULES.md)

`strictpy` has no runtime dependencies. It uses only the Python standard library.

## Development

```sh
make install   # uv sync: ruff and mypy into .venv
make format    # ruff format + safe fixes
make check     # lint (ruff, mypy) + tests
make help      # all targets
```
