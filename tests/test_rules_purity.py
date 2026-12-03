import unittest
from typing import Final

from purist.config.model import Config, Zone
from purist.syntax.rules import eff, mod, par
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed

EFF002_RULES: Final = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF002")
MOD003_RULES: Final = tuple(rule for rule in mod.RULES if rule.meta.id == "MOD003")
PAR001_RULES: Final = tuple(rule for rule in par.RULES if rule.meta.id == "PAR001")


class Eff002Test(RuleTestCase):
    rules = EFF002_RULES

    def test_eff002_only_calls_leaving_core_reported(self) -> None:
        self.assertEqual(
            self._found(
                """
                import json
                import shelve
                from dataclasses import dataclass
                from typing import Callable

                @dataclass(frozen=True)
                class Order:
                    total: int

                def log(order: Order) -> None:
                    print(order)  # EFF001's job, at the effect itself

                def discount(order: Order) -> int:
                    log(order)  # core callee: its effect is reported inside it
                    return order.total

                def encode(order: Order) -> str:
                    return json.dumps({"total": order.total, "n": len(tuple(zip((1,), (2,))))})

                def apply(fn: Callable[[int], int], order: Order) -> int:
                    return fn(order.total)

                def stored(key: str) -> object:
                    return shelve.open(key)
                """
            ),
            (
                (
                    "EFF002",
                    "`shelve.open(...)` is impure: "
                    "calls `shelve.open`, which is not known to be pure",
                ),
            ),
        )

    def test_eff002_shared_objects_are_effects_though_not_io(self) -> None:
        found = self._found(
            """
            import asyncio

            def gate() -> asyncio.Event:
                return asyncio.Event()
            """
        )
        self.assertEqual(
            found,
            (
                (
                    "EFF002",
                    "`asyncio.Event(...)` is impure: "
                    "calls `asyncio.locks.Event.__init__`, which is not known to be pure",
                ),
            ),
        )

    def test_eff002_repeated_calls_reported_once_per_function(self) -> None:
        many = "\n".join(f"    shelve.open(key + '{n}')" for n in range(7))
        found = self._found(
            "import shelve\n\n"
            "def one(key: str) -> int:\n"
            "    shelve.open(key)\n    shelve.open(key)\n    return 1\n\n"
            f"def many(key: str) -> int:\n{many}\n    return 1\n\n"
            "def same_line(key: str) -> object:\n    return (shelve.open(key), shelve.open(key))\n"
        )
        impure = "`shelve.open(...)` is impure: calls `shelve.open`, which is not known to be pure"
        self.assertEqual(
            found,
            (
                ("EFF002", f"{impure} (also on line 5)"),
                ("EFF002", f"{impure} (also on lines 10, 11, 12, 13, 14 and 1 more)"),
                ("EFF002", impure),
            ),
        )

    def test_eff002_library_calls_not_on_allowlist_reported(self) -> None:
        found = self._found(
            """
            import shelve

            def read(key: str) -> int:
                return len(key) + len(shelve.__name__) + shelve.open(key).__len__()
            """
        )
        self.assertIn("EFF002", [rule for rule, _ in found])

    def test_eff002_project_allowlist_accepts_listed_functions(self) -> None:
        config = Config(
            core=("app.domain",),
            composition_root=("app.main",),
            pure_functions=("shelve.open",),
        )
        found = self._found(
            "import shelve\n\ndef read(key: str) -> object:\n    return shelve.open(key)\n",
            config=config,
        )
        self.assertEqual(found, ())

    def test_eff002_impure_decorators_reported(self) -> None:
        self.assertEqual(
            self._found(
                """
                import atexit
                import functools
                from collections.abc import Callable

                import typing_extensions

                def traced(fn: Callable[[int], int]) -> Callable[[int], int]:
                    def wrapper(x: int) -> int:
                        print(x)  # EFF001's job, inside the wrapper
                        return fn(x)

                    return wrapper

                def same[F](fn: F) -> F:
                    return fn

                @atexit.register
                def flush() -> int:
                    return 1

                @same
                def kept(x: int) -> int:
                    return x

                @typing_extensions.deprecated("use kept")  # a class on the pure list
                def old(x: int) -> int:
                    return x

                @traced
                def double(x: int) -> int:
                    return x * 2

                @functools.lru_cache(maxsize=8)
                def half(x: int) -> int:
                    return x // 2

                def total(x: int) -> int:
                    return double(x) + half(x)
                """
            ),
            (
                (
                    "EFF002",
                    "`@atexit.register` is impure: "
                    "calls `atexit.register`, which is not known to be pure",
                ),
            ),
        )

    def test_eff002_methods_on_what_an_effectful_call_returns_left_to_eff001(self) -> None:
        # EFF001 reports `open()`; moving it to the shell takes the method calls with it.
        self.assertEqual(
            self._found(
                """
                import shelve

                def read(path: str) -> str:
                    text = open(path).read()
                    first = open(path).readlines()[0].strip()
                    return text + first

                def stored(key: str) -> list[str]:
                    return list(shelve.open(key).keys())
                """
            ),
            (
                (
                    "EFF002",
                    "`shelve.open(...)` is impure: "
                    "calls `shelve.open`, which is not known to be pure",
                ),
            ),
        )

    def _found(self, source: str, config: Config | None = None) -> tuple[tuple[str, str], ...]:
        diagnostics = run_typed(source, self.rules, config=config or DEFAULT_CONFIG)
        return tuple((d.rule_id, d.what) for d in diagnostics)


class Mod003GraphTest(RuleTestCase):
    rules = MOD003_RULES

    def test_mod003_impure_initializers_reported(self) -> None:
        self.assertEqual(
            self._lines(
                """
                import logging
                import re
                from typing import Final

                def load() -> dict[str, str]:
                    with open("settings.ini") as handle:
                        return {"raw": handle.read()}

                SETTINGS: Final = load()
                PATTERN: Final = re.compile("x+")
                logger: Final = logging.getLogger(__name__)
                """
            ),
            (10,),
        )

    def test_mod003_tests_may_skip_on_a_missing_dependency(self) -> None:
        source = """
            import sys
            from typing import Final

            import pytest

            pytest.importorskip("tomllib")  # {mark}
            tomllib: Final = pytest.importorskip("tomllib")  # {mark}
            NAMES: Final = sys.intern("a")
            """
        self.assert_typed_marks(source.format(mark="E: MOD003"), zone=Zone.SHELL)
        self.assert_typed_marks(source.format(mark="ok"), zone=Zone.SHELL, is_test=True)

    def test_mod003_alembic_env_script_runs_at_module_level(self) -> None:
        source = """
            import os
            from typing import Final

            {imports}

            def load() -> str:
                with open("alembic.ini") as handle:
                    return handle.read()

            def main() -> None:
                print(load())

            URL: Final = os.environ["DATABASE_URL"]
            CONFIG: Final = load()
            main()
            """
        rules = tuple(r for r in mod.RULES if r.meta.id in {"MOD003", "MOD004"})
        plain = source.format(imports="")
        found = tuple((d.span.line, d.rule_id) for d in run_typed(plain, rules, zone=Zone.SHELL))
        self.assertEqual(found, ((14, "MOD004"), (15, "MOD003"), (16, "MOD003")))
        env = source.format(imports="from alembic import context")
        self.assertEqual(run_typed(env, rules, zone=Zone.SHELL), ())

    def _lines(self, source: str) -> tuple[int, ...]:
        return tuple(d.span.line for d in run_typed(source, self.rules, zone=Zone.SHELL))


class Par001Test(RuleTestCase):
    rules = PAR001_RULES

    def test_par001_impure_worker_functions_reported(self) -> None:
        self.assert_typed_marks(
            """
            import threading
            from concurrent.futures import ThreadPoolExecutor

            def score(row: int) -> int:
                return row * 2

            def save(row: int) -> None:
                print(row)

            def run(rows: tuple[int, ...]) -> None:
                with ThreadPoolExecutor() as pool:
                    pool.map(score, rows)
                    pool.submit(save, 1)  # E: PAR001
                threading.Thread(target=save, args=(1,)).start()  # E: PAR001
            """,
            zone=Zone.SHELL,
        )

    def test_par001_io_moved_off_the_event_loop_allowed(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import threading
            from concurrent.futures import ThreadPoolExecutor
            from pathlib import Path

            def load(path: Path) -> str:
                return path.read_text()

            async def handler(path: Path) -> None:
                loop = asyncio.get_running_loop()
                await asyncio.to_thread(load, path)
                await loop.run_in_executor(None, load, path)
                with ThreadPoolExecutor() as pool:
                    await loop.run_in_executor(pool, load, path)
                    pool.submit(load, path)  # E: PAR001
                threading.Thread(target=load, args=(path,)).start()  # E: PAR001
            """,
            zone=Zone.SHELL,
        )

    def test_par001_work_off_the_loop_changing_shared_state_reported(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import logging
            from pathlib import Path

            SEEN: list[str] = []
            COUNT = 0
            logger = logging.getLogger(__name__)

            def record(name: str) -> None:
                SEEN.append(name)

            def bump() -> None:
                global COUNT
                COUNT += 1

            def load(path: Path) -> str:
                logger.info("loading %s", path)
                return path.read_text()

            def load_and_record(path: Path) -> str:
                record(path.name)
                return load(path)

            async def handler(path: Path) -> None:
                loop = asyncio.get_running_loop()
                await asyncio.to_thread(load, path)
                await asyncio.to_thread(record, "x")  # E: PAR001
                await asyncio.to_thread(bump)  # E: PAR001
                await loop.run_in_executor(None, load_and_record, path)  # E: PAR001
            """,
            zone=Zone.SHELL,
        )

    def test_par001_off_the_loop_message_shows_the_chain(self) -> None:
        source = """
            import asyncio

            SEEN: list[str] = []

            def record(name: str) -> None:
                SEEN.append(name)

            def load_and_record(name: str) -> None:
                record(name)

            async def handler() -> None:
                await asyncio.to_thread(load_and_record, "x")
            """
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what,
            "`load_and_record` runs in a thread while the event loop goes on, and changes "
            "shared state: `load_and_record` → `record`: changes `SEEN`, which outlives the call",
        )

    def test_par001_bound_method_changing_its_object_reported(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import threading
            from concurrent.futures import ThreadPoolExecutor

            class Counter:
                def __init__(self) -> None:
                    self.total = 0

                def add(self) -> None:
                    self.total += 1

                def read(self) -> int:
                    return self.total

            async def run(counter: Counter) -> None:
                await asyncio.to_thread(counter.add)  # E: PAR001
                await asyncio.to_thread(counter.read)
                threading.Thread(target=counter.add).start()  # E: PAR001
                with ThreadPoolExecutor() as pool:
                    pool.submit(counter.add)  # E: PAR001
                    pool.submit(counter.read)
                    pool.submit(Counter.add, counter)
            """,
            zone=Zone.SHELL,
        )

    def test_par001_workers_may_log(self) -> None:
        source = """
            import logging
            from concurrent.futures import ThreadPoolExecutor

            logger = logging.getLogger(__name__)

            def score(row: int) -> int:
                logger.debug("scoring %s", row)
                return row * 2

            def save(row: int) -> None:
                logger.info("saving")
                print(row)

            def run(rows: tuple[int, ...]) -> None:
                with ThreadPoolExecutor() as pool:
                    pool.map(score, rows)
                    pool.submit(save, 1)
            """
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(found.what, "`save` runs on a worker and is impure: save: calls `print()`")


if __name__ == "__main__":
    unittest.main()
