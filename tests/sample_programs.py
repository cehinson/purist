"""Print a few generated programs: `uv run python -m tests.sample_programs`."""

import ast

from tests.strategies import programs


def main() -> None:
    parsed = 0
    for index in range(40):
        text = programs().example()
        try:
            ast.parse(text)
            parsed += 1
        except SyntaxError:
            pass
        if index < 2:
            print(text, "-" * 40, sep="\n")  # noqa: T201
    print(f"{parsed}/40 parse")  # noqa: T201


if __name__ == "__main__":
    main()
