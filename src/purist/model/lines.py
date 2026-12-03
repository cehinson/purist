"""The lines of a source file, split where Python splits them. Core.

`str.splitlines` also splits at form feeds, `\\x1c`-`\\x1e`, `\\x85`, `\\u2028` and `\\u2029`,
which Python treats as part of a line: a file with one of them, in a comment or a string,
would have its lines numbered differently from `ast` and `tokenize`, and an edit or a
suppression would land on the wrong line."""

import re
from itertools import pairwise
from typing import Final

LINE_BREAK: Final = re.compile(r"\r\n|\r|\n")


def split_lines(text: str) -> tuple[str, ...]:
    """The lines with their endings, as `str.splitlines(keepends=True)` gives them but
    split only at `\\r\\n`, `\\r` and `\\n`."""
    starts = (0, *(match.end() for match in LINE_BREAK.finditer(text)), len(text))
    return tuple(text[start:end] for start, end in pairwise(starts) if start < end)


def source_lines(text: str) -> tuple[str, ...]:
    """The lines without their endings; text after the last line break is one more line,
    empty when the text ends with one."""
    return tuple(LINE_BREAK.split(text))
