"""Rules for common Python bug patterns: hidden I/O, lifetimes of threads and async
generators, locks across `await`, one-pass iterators, and collections changed under a loop."""

import dataclasses
import unittest

from purist.config.model import Zone
from purist.syntax.engine import SyntaxRule
from purist.syntax.rules import aio, eff, res, use
from tests.support import DEFAULT_CONFIG, RuleTestCase


def only(rules: tuple[SyntaxRule, ...], rule_id: str) -> tuple[SyntaxRule, ...]:
    return tuple(rule for rule in rules if rule.meta.id == rule_id)


class Eff010Test(RuleTestCase):
    rules = only(eff.RULES, "EFF010")

    def test_eff010_io_in_properties_and_dunders_reported(self) -> None:
        self.assert_typed_marks(
            """
            from pathlib import Path

            def read(path: Path) -> str:
                return path.read_text()

            class Report:
                def __init__(self, path: Path) -> None:
                    self.path = path

                @property
                def text(self) -> str:  # E: EFF010
                    return read(self.path)

                @text.setter
                def text(self, value: str) -> None:  # E: EFF010
                    self.path.write_text(value)

                @property
                def name(self) -> str:
                    return self.path.name  # a pure part of the path

                @property
                def present(self) -> bool:
                    return self.path.exists()  # I/O, but only a stat: no wait to speak of

                def __repr__(self) -> str:  # E: EFF010
                    return f"Report({read(self.path)!r})"

                def __eq__(self, other: object) -> bool:
                    return isinstance(other, Report) and other.path == self.path

                __hash__ = None  # type: ignore[assignment]

                def load(self) -> str:
                    return read(self.path)
            """,
            zone=Zone.SHELL,
        )


class PathIoTest(RuleTestCase):
    rules = only(eff.RULES, "EFF007")

    def test_path_methods_that_touch_the_disk_are_io(self) -> None:
        self.assert_typed_marks(
            """
            import functools
            from pathlib import Path

            @functools.cache
            def settings(path: Path) -> str:  # E: EFF007
                return path.read_text()

            @functools.cache
            def present(path: Path) -> bool:  # E: EFF007
                return path.exists()

            @functools.cache
            def stem(path: Path) -> str:
                return (path / "x").with_suffix(".toml").stem
            """,
            zone=Zone.SHELL,
            config=dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"EFF007"})),
        )


class Eff011Test(RuleTestCase):
    rules = only(eff.RULES, "EFF011")

    def test_eff011_resizing_while_looping_reported(self) -> None:
        self.assert_typed_marks(
            """
            def prune(xs: list[int], seen: set[int], ages: dict[str, int]) -> None:
                for x in xs:
                    if x < 0:
                        xs.remove(x)  # E: EFF011
                for x in seen:
                    seen.discard(x + 1)  # E: EFF011
                for name, age in ages.items():
                    if age > 99:
                        del ages[name]  # E: EFF011
                for name in ages:
                    ages[name] = 0  # same keys: no resize
                for x in list(xs):
                    xs.remove(x)  # a copy
                for x in xs:
                    if x == 0:
                        xs.remove(x)
                        break
                for x in xs:
                    def later() -> None:
                        xs.insert(0, 1)  # E: EFF011
                for x in xs:
                    if x > 0:
                        xs.append(x - 1)  # a worklist: the loop reaches it in turn
                for x in seen:
                    seen.add(x * 2)  # E: EFF011

            class Queue:
                def __init__(self) -> None:
                    self.items: list[int] = []

                def drain(self) -> None:
                    for item in self.items:
                        self.items.pop()  # E: EFF011
            """,
            zone=Zone.SHELL,
        )


class Eff012Test(RuleTestCase):
    rules = only(eff.RULES, "EFF012")

    def test_eff012_private_mutable_state_handed_out(self) -> None:
        self.assert_typed_marks(
            """
            class Cart:
                def __init__(self) -> None:
                    self._items: list[str] = []
                    self._total = 0
                    self.tags: list[str] = []

                def items(self) -> list[str]:
                    return self._items  # E: EFF012

                @property
                def lines(self) -> list[str]:
                    return self._items  # E: EFF012

                def snapshot(self) -> tuple[str, ...]:
                    return tuple(self._items)

                def total(self) -> int:
                    return self._total

                def all_tags(self) -> list[str]:
                    return self.tags

                def _internal(self) -> list[str]:
                    return self._items

                @staticmethod
                def empty() -> list[str]:
                    return []
            """,
            zone=Zone.SHELL,
            config=dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"EFF012"})),
        )


class Res005Test(RuleTestCase):
    rules = only(res.RULES, "RES005")

    def test_res005_threads_and_processes_joined(self) -> None:
        self.assert_typed_marks(
            """
            import multiprocessing
            import threading

            class Poller(threading.Thread):
                pass

            class Service:
                def __init__(self) -> None:
                    self.worker = threading.Thread(target=print)

                def start(self) -> None:
                    thread = threading.Thread(target=print)
                    self.threads = [thread]
                    thread.start()

            def dropped() -> None:
                threading.Thread(target=print).start()  # E: RES005

            def kept() -> None:
                thread = threading.Thread(target=print)  # E: RES005
                thread.name = "worker"
                thread.start()

            def daemons() -> None:
                threading.Thread(target=print, daemon=True).start()
                thread = threading.Thread(target=print)
                thread.daemon = True
                thread.start()

            def joined() -> None:
                thread = threading.Thread(target=print)
                thread.start()
                thread.join()

            def process() -> None:
                job = multiprocessing.Process(target=print)  # E: RES005
                job.start()

            def subclass() -> None:
                Poller().start()  # E: RES005

            def handed_back() -> threading.Thread:
                thread = threading.Thread(target=print)
                thread.start()
                return thread
            """,
            zone=Zone.SHELL,
        )


class Res006Test(RuleTestCase):
    rules = only(res.RULES, "RES006")

    def test_res006_async_generators_that_clean_up_are_closed(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import contextlib
            from collections.abc import AsyncIterator

            lock = asyncio.Lock()

            async def rows() -> AsyncIterator[int]:
                async with lock:
                    yield 1

            async def guarded() -> AsyncIterator[int]:
                try:
                    yield 1
                finally:
                    print("done")

            async def plain() -> AsyncIterator[int]:
                yield 1

            async def first() -> int | None:
                async for row in rows():  # E: RES006
                    return row
                return None

            async def until(limit: int) -> None:
                async for row in guarded():  # E: RES006
                    if row > limit:
                        break

            async def all_rows() -> list[int]:
                found = []
                async for row in rows():
                    for _ in range(row):
                        break  # leaves the inner loop only

                    def check() -> int:
                        return row  # returns from `check`, not the loop

                    found.append(check())
                return found

            async def closed() -> int | None:
                async with contextlib.aclosing(rows()) as items:
                    async for row in items:
                        return row
                return None

            async def simple() -> int | None:
                async for row in plain():
                    return row
                return None
            """,
            zone=Zone.SHELL,
        )


class Res007Test(RuleTestCase):
    rules = only(res.RULES, "RES007")

    def test_res007_finalizers_reported(self) -> None:
        self.assert_marks(
            """
            class Handle:
                def release(self) -> None:
                    pass

                def __del__(self) -> None:  # E: RES007
                    self.release()

            class Backstop:
                def close(self) -> None:
                    pass

                def __del__(self) -> None:
                    self.close()

            def __del__() -> None:
                pass
            """,
            zone=Zone.SHELL,
        )


class Aio002Test(RuleTestCase):
    rules = only(aio.RULES, "AIO002")

    def test_aio002_threading_locks_across_await(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import threading

            LOCK = threading.Lock()
            RLOCK = threading.RLock()
            ALOCK = asyncio.Lock()

            async def fetch() -> int:
                return 1

            async def held() -> int:
                with LOCK:  # E: AIO002
                    return await fetch()

            async def held_again() -> None:
                with RLOCK:  # E: AIO002
                    async with ALOCK:
                        pass

            async def released() -> int:
                with LOCK:
                    value = 1
                return value + await fetch()

            async def right() -> int:
                async with ALOCK:
                    return await fetch()

            def sync() -> None:
                with LOCK:
                    pass

            async def deferred() -> None:
                with LOCK:
                    async def later() -> int:
                        return await fetch()
            """,
            zone=Zone.SHELL,
        )


class Use003Test(RuleTestCase):
    rules = only(use.RULES, "USE003")

    def test_use003_one_pass_iterators_used_twice(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Iterator
            from itertools import groupby
            from pathlib import Path

            def numbers() -> Iterator[int]:
                yield 1

            def twice(lines: list[str]) -> int:
                rows = map(str.strip, lines)
                count = len(list(rows))
                for row in rows:  # E: USE003
                    count += len(row)
                return count

            def same_line(xs: list[int]) -> float:
                doubled = (x * 2 for x in xs)
                return sum(doubled) / len(tuple(doubled))  # E: USE003

            def in_loop(xs: list[int]) -> int:
                pairs = zip(xs, xs)
                total = 0
                for _ in range(3):
                    total += sum(a for a, _ in pairs)  # E: USE003
                return total

            def generator() -> list[int]:
                items = numbers()
                first = list(items)
                return first + sorted(items)  # E: USE003

            def once(lines: list[str]) -> list[str]:
                rows = map(str.strip, lines)
                return list(rows)

            def branches(lines: list[str], flag: bool) -> list[str]:
                rows = filter(None, lines)
                if flag:
                    return list(rows)
                return sorted(rows)

            def stepped(xs: list[int], ys: list[int]) -> int:
                it = iter(xs)
                total = 0
                for y in ys:
                    for x in it:  # a cursor on purpose: resumes where it stopped
                        if x == y:
                            break
                    total += sum(it)
                return total

            def all_equal(xs: list[int]) -> bool:
                pairs = groupby(xs)
                for _first in pairs:
                    for _second in pairs:  # the rest of the same iterator, on purpose
                        return False
                    return True
                return True

            def outer_again(xs: list[int]) -> int:
                pairs = groupby(xs)
                total = 0
                for _ in range(2):
                    for _first in pairs:  # E: USE003
                        for _second in pairs:
                            total += 1
                return total

            def lists(xs: list[int]) -> int:
                ys = list(xs)
                return sum(ys) + len(list(ys))

            def rebound(lines: list[str]) -> int:
                rows = map(str.strip, lines)
                n = len(list(rows))
                rows = map(str.strip, lines)
                return n + len(list(rows))

            def starred(xs: list[int]) -> tuple[int, ...]:
                evens = filter(lambda x: x % 2 == 0, xs)
                first = (*evens,)
                return first + tuple(evens)  # E: USE003

            def file(path: Path) -> int:
                f = path.open()
                n = len(list(f))
                f.seek(0)
                return n + len(list(f))
            """,
            zone=Zone.SHELL,
        )


if __name__ == "__main__":
    unittest.main()
