import dataclasses
import unittest

from strictpy.config.model import Zone
from strictpy.io.allowlist_file import load_allowlist
from strictpy.semantic.purity import is_blocking_call
from strictpy.syntax.rules import aio, eff
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed


class Aio001Test(RuleTestCase):
    rules = aio.RULES

    def test_aio001_blocking_calls_in_async_reported_through_helpers(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import json
            import subprocess
            import time
            from pathlib import Path

            def load_config(path: str) -> dict[str, object]:
                with open(path) as f:
                    return json.load(f)

            def settings() -> dict[str, object]:
                return load_config("app.json")

            def stamp() -> float:
                return time.time()

            async def later() -> None:
                await asyncio.sleep(0)

            async def fetch() -> dict[str, object]:
                return load_config("remote.json")  # E: AIO001

            async def handler(path: Path) -> None:
                settings()  # E: AIO001
                time.sleep(1)  # E: AIO001
                subprocess.run(["ls"])  # E: AIO001
                path.read_text()  # E: AIO001
                open("x")  # E: AIO001
                stamp()
                await later()
                await asyncio.to_thread(settings)
                asyncio.create_task(fetch())
                asyncio.get_running_loop().run_in_executor(None, lambda: settings())

            def plain() -> None:
                settings()
            """,
            zone=Zone.SHELL,
        )

    def test_aio001_message_shows_the_chain(self) -> None:
        source = """
            import time

            def pause() -> None:
                time.sleep(1)

            def step() -> None:
                pause()

            async def handler() -> None:
                step()
            """
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what,
            "`step(...)` blocks the event loop: `step` → `pause`: calls `time.sleep`",
        )

    def test_aio001_awaitable_results_and_async_apis_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import sqlite3
            from collections.abc import Coroutine
            from typing import Any

            class Session:
                async def __aenter__(self) -> "Session":
                    return self

                async def __aexit__(self, *args: object) -> None:
                    pass

            def connect() -> Session:
                return Session()

            def task() -> Coroutine[Any, Any, None]:
                return asyncio.sleep(0)

            async def handler(db: sqlite3.Connection, hooks: Any) -> None:
                async with connect():
                    pass
                await task()
                hooks.run()
                db.execute("select 1")  # E: AIO001
            """,
            zone=Zone.SHELL,
        )

    def test_aio001_async_parts_of_blocking_libraries_not_blocking(self) -> None:
        pure = load_allowlist(("urllib.request.Request.*",))
        self.assertTrue(is_blocking_call("redis.client.Redis.get", pure))
        self.assertFalse(is_blocking_call("redis.asyncio.client.Redis.get", pure))
        self.assertFalse(is_blocking_call("aiohttp.ClientSession.get", pure))
        self.assertTrue(is_blocking_call("urllib.request.urlopen", pure))
        self.assertFalse(is_blocking_call("urllib.request.Request.__init__", pure))
        self.assertFalse(is_blocking_call("shutil.which", pure))


class Eff007Test(RuleTestCase):
    rules = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF007")

    def test_eff007_cached_io_with_arguments_reported(self) -> None:
        self.assert_typed_marks(
            """
            import functools
            import json
            from functools import cache, lru_cache

            def read(path: str) -> object:
                with open(path) as f:
                    return json.load(f)

            @lru_cache(maxsize=32)
            def user(path: str) -> object:  # E: EFF007
                return read(path)

            @cache
            async def remote(key: str) -> object:  # E: EFF007
                return read(key)

            @functools.cache
            def settings() -> object:
                return read("settings.json")

            @cache
            def square(n: int) -> int:
                return n * n

            def uncached(path: str) -> object:
                return read(path)

            class Repo:
                @functools.lru_cache
                def find(self, key: str) -> object:  # E: EFF007
                    return read(key)

                @functools.lru_cache
                def everything(self) -> object:
                    return read("all")

                @staticmethod
                @functools.lru_cache
                def lookup(key: str) -> object:  # E: EFF007
                    return read(key)
            """,
            zone=Zone.SHELL,
            config=dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"EFF007"})),
        )

    def test_eff007_off_by_default(self) -> None:
        source = (
            "from functools import cache\n\n@cache\ndef read(path: str) -> str:\n"
            "    with open(path) as f:\n        return f.read()\n"
        )
        self.assert_typed_marks(source, zone=Zone.SHELL)


class Eff008Test(RuleTestCase):
    rules = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF008")

    def test_eff008_core_functions_returning_none_reported(self) -> None:
        self.assert_typed_marks(
            """
            from abc import abstractmethod
            from collections.abc import Callable
            from dataclasses import dataclass

            def forgotten(total: int) -> None:  # E: EFF008
                total + 1

            def check(total: int) -> None:
                if total < 0:
                    raise ValueError(total)

            def sure(total: int) -> None:
                assert total >= 0

            def unannotated(total: int):
                total + 1

            def put(table: dict[str, int]) -> None:
                table["k"] = 1

            def reset() -> None:
                global TOTAL
                TOTAL = 0

            def placeholder() -> None:
                '''Filled in later.'''
                ...

            def collect(xs: tuple[int, ...]) -> tuple[int, ...]:
                found: list[int] = []

                def visit(x: int) -> None:
                    found.append(x)

                count = 0

                def tally() -> None:
                    nonlocal count
                    count += 1

                def unused(x: int) -> None:
                    x + 1

                for x in xs:
                    visit(x)
                    tally()
                return tuple(found)

            def check_all(total: int) -> None:
                check(total)

            def shout(total: int) -> None:
                print(total)

            class Tree:
                def __init__(self) -> None:
                    self.name = ""

            def describe(tree: Tree) -> str:
                return tree.name

            def show(tree: Tree) -> None:
                describe(tree)

            def apply(step: Callable[[int], int]) -> None:
                step(1)

            def passthrough(nothing: None) -> None:
                return nothing

            @dataclass(frozen=True)
            class Totals:
                count: int

                def __post_init__(self) -> None:
                    self.count + 1

                @staticmethod
                def noop(n: int) -> None:  # E: EFF008
                    n + 1

                def idle(self) -> None:  # E: EFF008
                    self.count + 1

                @abstractmethod
                def hook(self) -> None:
                    return None

            class Counter:
                def __init__(self) -> None:
                    self.count = 0
                    self.seen: list[int] = []

                def bump(self) -> None:
                    self.count += 1

                def note(self, n: int) -> None:
                    self.seen.append(n)
            """,
        )

    def test_eff008_shell_and_tests_not_checked(self) -> None:
        source = "def run(n: int) -> None:\n    n + 1\n"
        self.assert_typed_marks(source.replace("-> None:", "-> None:  # E: EFF008"))
        self.assert_typed_marks(source, zone=Zone.SHELL)
        self.assert_typed_marks(source, is_test=True)
        self.assert_typed_marks(source, zone=Zone.KERNEL)


if __name__ == "__main__":
    unittest.main()
