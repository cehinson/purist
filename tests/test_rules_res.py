import unittest

from strictpy.config.model import Zone
from strictpy.syntax.rules import res
from tests.support import RuleTestCase, run_typed


class Res001Test(RuleTestCase):
    rules = res.RULES

    def test_res001_resources_must_be_entered_or_handed_off(self) -> None:
        self.assert_typed_marks(
            """
            import contextlib
            import io
            import sqlite3
            import unittest
            from collections.abc import Callable
            from concurrent.futures import ThreadPoolExecutor
            from pathlib import Path
            from typing import IO

            LOG = open("app.log")

            def read(path: Path) -> str:
                return open(path).read()  # E: RES001

            def count(path: Path) -> int:
                total = 0
                for _ in open(path):  # E: RES001
                    total += 1
                return total

            def dropped(path: Path) -> None:
                open(path)  # E: RES001

            def leak(path: Path) -> str:
                f = open(path)  # E: RES001
                return f.read()

            def good(path: Path) -> str:
                with open(path) as f:
                    return f.read()

            def handed_back(path: Path) -> IO[str]:
                f = open(path)
                return f

            def stacked(path: Path, stack: contextlib.ExitStack) -> str:
                f = open(path)
                stack.enter_context(f)
                return f.read()

            def wrapped() -> None:
                db = sqlite3.connect(":memory:")
                with contextlib.closing(db):
                    db.execute("select 1")

            def closed_later() -> None:
                db = sqlite3.connect(":memory:")
                with contextlib.closing(db) as same:
                    same.execute("select 1")

            def commits_only() -> None:
                with sqlite3.connect(":memory:") as db:  # E: RES001
                    db.execute("select 1")

            def buffer() -> str:
                text = io.StringIO()
                text.write("x")
                return text.getvalue()

            def executor() -> None:
                pool = ThreadPoolExecutor()  # E: RES001
                pool.submit(print, 1)

            def throwaway() -> None:
                ThreadPoolExecutor().submit(print, 1)  # E: RES001

            def closed_at_once(path: Path) -> None:
                open(path).close()

            def guarded(path: Path, guard: contextlib.AbstractContextManager[None]) -> None:
                with guard:
                    open(path)  # E: RES001

            def fails(path: Path, case: unittest.TestCase) -> None:
                with case.assertRaises(OSError):
                    open(path)
                with contextlib.suppress(OSError), case.assertRaises(OSError):
                    open(path)
                with contextlib.suppress(OSError):
                    open(path)  # E: RES001

            def stacked_closing(stack: contextlib.ExitStack) -> None:
                db = sqlite3.connect(":memory:")
                stack.enter_context(contextlib.closing(db))
                db.execute("select 1")

            def given_away(path: Path, sink: list[object]) -> None:
                f = open(path)
                sink.append(f)

            def by_keyword(path: Path, consume: Callable[..., None]) -> None:
                f = open(path)
                consume(stream=f)

            def captured(path: Path) -> Callable[[], str]:
                f = open(path)

                def inner() -> str:
                    return f.read()

                return inner

            def manual(path: Path) -> str:
                f = open(path)
                try:
                    return f.read()
                finally:
                    f.close()  # E: RES002
            """,
            zone=Zone.SHELL,
        )

    def test_res001_context_manager_functions(self) -> None:
        self.assert_typed_marks(
            """
            import contextlib
            import sqlite3
            import threading
            from collections.abc import AsyncIterator, Iterator
            from contextlib import asynccontextmanager, contextmanager
            from pathlib import Path
            from typing import IO

            lock = threading.Lock()

            @contextmanager
            def opened(path: Path) -> Iterator[IO[str]]:
                with open(path) as f:
                    yield f

            @contextlib.contextmanager
            def connected(path: str) -> Iterator[sqlite3.Connection]:
                conn = sqlite3.connect(path)
                with contextlib.closing(conn):
                    yield conn

            @contextmanager
            def leaky(path: Path) -> Iterator[IO[str]]:
                f = open(path)  # E: RES001
                yield f
                f.close()

            @contextmanager
            def by_hand(path: Path) -> Iterator[IO[str]]:
                f = open(path)
                try:
                    yield f
                finally:
                    f.close()  # E: RES002

            @contextmanager
            def locked() -> Iterator[None]:
                with lock:
                    yield

            @asynccontextmanager
            async def async_opened(path: Path) -> AsyncIterator[IO[str]]:
                with open(path) as f:
                    yield f

            @asynccontextmanager
            async def async_leaky(path: Path) -> AsyncIterator[IO[str]]:
                f = open(path)  # E: RES001
                yield f

            def lines(path: Path) -> Iterator[IO[str]]:
                f = open(path)
                yield f

            def use(path: Path) -> str:
                with opened(path) as f:
                    return f.read()

            def unentered(path: Path) -> None:
                opened(path)
            """,
            zone=Zone.SHELL,
        )

    def test_res001_awaited_and_callable_resources(self) -> None:
        self.assert_typed_marks(
            """
            from typing import Self

            class Conn:
                def close(self) -> None:
                    pass

                def __call__(self) -> None:
                    pass

                def options(self) -> Self:
                    return self

                def name(self) -> str:
                    return "conn"

                def __enter__(self) -> Self:
                    return self

                def __exit__(self, *args: object) -> None:
                    self.close()

            async def connect() -> Conn:
                return Conn()

            async def use() -> None:
                conn = await connect()  # E: RES001
                conn()

            def maybe(flag: bool) -> Conn | None:
                return Conn() if flag else None

            def check(flag: bool) -> None:
                conn = maybe(flag)  # E: RES001
                if conn is not None and not conn:
                    conn()
                if conn:
                    conn()

            def fluent() -> None:
                with Conn().options() as conn:
                    conn()
                print(Conn().name())  # E: RES001

            def printed(flag: bool) -> None:
                conn = maybe(flag)
                print(conn)
            """,
            zone=Zone.SHELL,
        )

    def test_res001_lookups_and_delegation_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import pytest
            from pathlib import Path
            from typing import IO, Self

            class Conn:
                def close(self) -> None:
                    pass

                def ping(self) -> None:
                    pass

                def __enter__(self) -> Self:
                    return self

                def __exit__(self, *args: object) -> None:
                    self.close()

            def get_conn() -> Conn:
                return Conn()

            def _current_conn() -> Conn:
                return Conn()

            def open_conn() -> Conn:
                return Conn()

            class Pool:
                def __init__(self) -> None:
                    self._conn = Conn()

                def _conn_for(self, key: str) -> Conn:
                    return self._conn

                def query(self, key: str) -> None:
                    conn = self._conn_for(key)
                    conn.ping()

            class Wrapper:
                def __init__(self, path: Path) -> None:
                    self._file = open(path)

                def __enter__(self) -> Self:
                    self._file.__enter__()
                    return self

            def lookups() -> None:
                conn = get_conn()
                conn.ping()
                _current_conn().ping()
                opened = open_conn()  # E: RES001
                opened.ping()
                [open_conn][0]().ping()  # E: RES001

            def test_rejects(path: Path) -> None:
                with pytest.raises(OSError):
                    f = open(path)
            """,
            zone=Zone.SHELL,
        )

    def test_res001_root_owns_what_it_opens(self) -> None:
        self.assert_typed_marks(
            """
            import contextlib
            from pathlib import Path
            from typing import IO

            def serve(stream: IO[str]) -> None:
                print(stream)

            def main(path: Path) -> None:
                stream = open(path)  # E: RES001
                serve(stream)

            def main_with(path: Path) -> None:
                with open(path) as stream:
                    serve(stream)

            def main_stack(path: Path) -> None:
                with contextlib.ExitStack() as stack:
                    stream = open(path)
                    stack.enter_context(stream)
                    serve(stream)
            """,
            zone=Zone.ROOT,
        )


class Res002Test(RuleTestCase):
    rules = res.RULES

    def test_res002_manual_close_and_acquire(self) -> None:
        self.assert_marks(
            """
            import os
            import threading

            lock = threading.Lock()

            def bare() -> None:
                lock.acquire()  # E: RES002
                lock.release()

            def try_finally() -> None:
                lock.acquire()
                try:
                    pass
                finally:
                    lock.release()  # E: RES002

            async def stop(client):
                try:
                    pass
                finally:
                    await client.aclose()  # E: RES002

            def groups(conn):
                try:
                    pass
                except* ValueError:
                    pass
                finally:
                    conn.close()  # E: RES002

            def unrelated(log, self_obj, fd):
                try:
                    pass
                finally:
                    log.flush()
                    self_obj.conn.close()
                    os.close(fd)
                    print("done")
                ready = lock.acquire(timeout=1)

            class Guard:
                def __enter__(self):
                    lock.acquire()
                    return self

                def __exit__(self, *exc):
                    lock.release()
            """,
            zone=Zone.SHELL,
        )

    def test_res002_sqlite3_close_suggests_closing(self) -> None:
        found = run_typed(
            "import sqlite3\n"
            "def count(path: str) -> int:\n"
            "    conn = sqlite3.connect(path)\n"
            "    try:\n"
            "        return 1\n"
            "    finally:\n"
            "        conn.close()\n",
            tuple(rule for rule in res.RULES if rule.meta.id == "RES002"),
            zone=Zone.SHELL,
        )
        self.assertEqual([d.fix for d in found], ["use `with contextlib.closing(conn):` instead."])


class Res003Test(RuleTestCase):
    rules = res.RULES

    def test_res003_closeable_classes_are_context_managers(self) -> None:
        self.assert_typed_marks(
            """
            from contextlib import AbstractContextManager
            from typing import Protocol, Self

            class Client:  # E: RES003
                def close(self) -> None:
                    pass

            class AsyncClient:  # E: RES003
                async def aclose(self) -> None:
                    pass

            class Good:
                def close(self) -> None:
                    pass

                def __enter__(self) -> Self:
                    return self

                def __exit__(self, *args: object) -> None:
                    self.close()

            class Inherited(AbstractContextManager["Inherited"]):
                def close(self) -> None:
                    pass

                def __exit__(self, *args: object) -> None:
                    self.close()

            class Closer(Protocol):
                def close(self) -> None: ...

            class Plain:
                def run(self) -> None:
                    pass

            def factory() -> object:
                class Local:
                    def close(self) -> None:
                        pass

                return Local()
            """,
            zone=Zone.SHELL,
        )


class Res004Test(RuleTestCase):
    rules = res.RULES

    def test_res004_tasks_are_owned_by_a_task_group(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            from collections.abc import Coroutine
            from typing import Any

            Job = Coroutine[Any, Any, int]

            class Worker:
                def __init__(self) -> None:
                    self.tasks: set[asyncio.Task[int]] = set()

                def start(self, job: Job) -> None:
                    task = asyncio.create_task(job)
                    self.tasks.add(task)

            async def dropped(job: Job) -> None:
                asyncio.create_task(job)  # E: RES004

            async def ensured(job: Job) -> None:
                asyncio.ensure_future(job)  # E: RES004

            async def on_loop(job: Job) -> None:
                asyncio.get_running_loop().create_task(job)  # E: RES004

            async def awaited(job: Job, other: Job) -> int:
                task = asyncio.create_task(job)  # E: RES004
                first = await other
                return first + await task

            async def gathered(job: Job, other: Job) -> list[int]:
                one = asyncio.create_task(job)  # E: RES004
                two: asyncio.Task[int] = asyncio.create_task(other)  # E: RES004
                if one.done():
                    two.cancel()
                return await asyncio.gather(one, two)

            async def grouped(job: Job, other: Job) -> int:
                async with asyncio.TaskGroup() as tg:
                    one = tg.create_task(job)
                    tg.create_task(other)
                return one.result()

            def handed_back(job: Job) -> asyncio.Task[int]:
                return asyncio.create_task(job)

            def handed_off(job: Job, worker: Worker) -> None:
                task = asyncio.create_task(job)
                worker.tasks.add(task)

            async def directly(job: Job) -> int:
                return await asyncio.create_task(job)

            async def background(job: Job, other: Job) -> int:
                task = asyncio.create_task(job)
                try:
                    return await other
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            """,
            zone=Zone.SHELL,
        )

    def test_res004_tests_not_checked(self) -> None:
        found = run_typed(
            "import asyncio\n"
            "async def test_waits() -> None:\n"
            "    asyncio.create_task(asyncio.sleep(0))\n",
            res.RULES,
            zone=Zone.SHELL,
            is_test=True,
        )
        self.assertEqual(found, ())


if __name__ == "__main__":
    unittest.main()
