import unittest
from typing import Final

from strictpy.config.model import Zone
from strictpy.syntax.rules import eff, par
from tests.support import RuleTestCase

EFF004_RULES: Final = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF004")


class Eff004Test(RuleTestCase):
    rules = EFF004_RULES

    def test_eff004_parameter_mutation_reported(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Totals:
                count: int

                def bumped(self) -> int:
                    return self.count + 1

            def normalize(xs: list[int], table: dict[str, int], seen: set[int]) -> int:
                xs.sort()  # E: EFF004
                table["k"] = 1  # E: EFF004
                del table["j"]  # E: EFF004
                seen.add(1)  # E: EFF004
                return len(xs)

            def copies(xs: list[int]) -> tuple[int, ...]:
                xs = list(xs)
                xs.append(1)
                return tuple(xs)

            def builds(n: int) -> tuple[int, ...]:
                local: list[int] = []
                local.append(n)
                return tuple(local)

            def options(base: dict[str, int], **overrides: int) -> int:
                overrides.setdefault("retries", 3)
                overrides.pop("debug", None)
                base.update(overrides)  # E: EFF004
                return len(overrides)
            """,
        )


class Par002Test(RuleTestCase):
    rules = par.RULES

    def test_par002_mutable_worker_arguments_reported(self) -> None:
        self.assert_typed_marks(
            """
            import threading
            from concurrent.futures import ThreadPoolExecutor

            def score(rows: list[int]) -> int:
                return len(rows)

            def score_one(row: int) -> int:
                return row

            def run(rows: list[int], frozen: tuple[int, ...], batches: list[list[int]]) -> None:
                with ThreadPoolExecutor() as pool:
                    pool.submit(score, rows)  # E: PAR002
                    pool.submit(score, frozen)
                    pool.map(score_one, rows)
                    pool.map(score, batches)  # E: PAR002
                worker = threading.Thread(target=score, args=(rows,))  # E: PAR002
                worker.start()
            """,
            zone=Zone.SHELL,
        )

    def test_par002_locks_and_queues_are_made_to_be_shared(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import queue
            import threading
            from concurrent.futures import ThreadPoolExecutor

            def work(lock: object, *rest: object) -> None:
                pass

            def run(
                lock: threading.Lock | None,
                done: threading.Event,
                jobs: queue.PriorityQueue[int],
                ready: asyncio.Event,
                rows: list[int],
                nothing: None,
            ) -> None:
                with ThreadPoolExecutor() as pool:
                    pool.submit(work, lock, done, jobs, ready, threading.RLock())
                    pool.submit(work, threading.Semaphore(), threading.BoundedSemaphore(2))
                    pool.submit(work, rows)  # E: PAR002
                    pool.submit(work, nothing)
            """,
            zone=Zone.SHELL,
        )


if __name__ == "__main__":
    unittest.main()
