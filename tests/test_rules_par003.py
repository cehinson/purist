"""PAR003: a lock, event or queue made in a function that keeps it to itself."""

import unittest

from purist.config.model import Zone
from purist.syntax.rules import par
from tests.support import RuleTestCase


class Par003Test(RuleTestCase):
    rules = tuple(rule for rule in par.RULES if rule.meta.id == "PAR003")

    def test_par003_shared_object_kept_in_one_call_reported(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import queue
            import threading

            COUNTS: dict[str, int] = {}

            def bump(key: str) -> None:
                with threading.Lock():  # E: PAR003
                    COUNTS[key] = COUNTS.get(key, 0) + 1

            async def handle() -> None:
                lock = asyncio.Lock()  # E: PAR003
                async with lock:
                    await asyncio.sleep(0)

            def signal() -> bool:
                done: threading.Event = threading.Event()  # E: PAR003
                done.set()
                return done.is_set()

            def named() -> None:
                with threading.RLock() as held:  # E: PAR003
                    held.acquire()

            def jobs() -> int:
                pending = queue.Queue[int]()  # E: PAR003
                pending.put(1)
                return pending.get()
            """,
            zone=Zone.SHELL,
        )

    def test_par003_shared_object_that_leaves_the_function_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import threading
            from collections.abc import Callable

            class Gate:
                def __init__(self) -> None:
                    self._lock = threading.Lock()

            LOCKS: dict[str, threading.Lock] = {}

            def make() -> threading.Lock:
                return threading.Lock()

            def stored(key: str) -> threading.Lock:
                lock = threading.Lock()
                LOCKS[key] = lock
                return lock

            def passed() -> None:
                lock = threading.Lock()
                worker = threading.Thread(target=print, args=(lock,))
                worker.start()

            def captured() -> Callable[[], None]:
                lock = threading.Lock()

                def work() -> None:
                    with lock:
                        pass

                return work

            def in_lambda() -> Callable[[], bool]:
                lock = threading.Lock()
                return lambda: lock.acquire()

            def checked() -> bool:
                event = asyncio.Event()
                return event is not None

            def unused() -> None:
                lock = threading.Lock()

            def module_global() -> None:
                global SHARED
                SHARED = threading.Lock()
                with SHARED:
                    pass

            class Hub:
                def __init__(self) -> None:
                    self._signal = asyncio.Event()

                def next_signal(self) -> asyncio.Event:
                    return self._signal

            async def waits(hub: Hub) -> None:
                signal = hub.next_signal()  # the hub's own event, not a new one
                await signal.wait()

            async def bound(run: Callable[[Callable[[], None]], None]) -> None:
                woken = asyncio.Event()
                run(woken.set)  # the bound method shares the event
                await woken.wait()

            def counter() -> int:
                count = 0
                count += 1
                return count

            SHARED = threading.Lock()
            """,
            zone=Zone.SHELL,
        )


if __name__ == "__main__":
    unittest.main()
