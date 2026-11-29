import dataclasses
import unittest
from typing import Final

from strictpy.config.model import Config, ProjectKind, RaisePolicy, Zone
from strictpy.syntax.rules import err
from tests.support import DEFAULT_CONFIG, RuleTestCase


class Err001And004Test(RuleTestCase):
    rules = err.RULES

    SOURCE: Final = """
        def f():
            try:
                pass
            except Exception:  # E: {code}
                pass
            try:
                pass
            except:  # E: {code}
                pass
            try:
                pass
            except (KeyError, BaseException):  # E: {code}
                pass
            try:
                pass
            except KeyError:
                pass
        """

    def test_core(self) -> None:
        self.assert_marks(self.SOURCE.format(code="ERR001"), zone=Zone.CORE)

    def test_shell(self) -> None:
        self.assert_marks(self.SOURCE.format(code="ERR004"), zone=Zone.SHELL)

    def test_root_may_catch_all(self) -> None:
        self.assert_marks(self.SOURCE.replace("# E: {code}", ""), zone=Zone.ROOT)

    def test_err004_catch_all_that_reports_is_a_boundary(self) -> None:
        self.assert_marks(
            """
            import logging

            logger = logging.getLogger(__name__)

            def close_quietly(close):
                try:
                    close()
                except Exception:
                    logger.exception("could not close")

            def each(items, apply):
                for item in items:
                    try:
                        apply(item)
                    except Exception as error:
                        logger.warning("skipped %s", item, exc_info=error)

            def translate(load):
                try:
                    return load()
                except Exception as error:
                    raise RuntimeError("load failed") from error

            def hides(load):
                try:
                    return load()
                except Exception:  # E: ERR004
                    logger.error("load failed")
                    return None
            """,
            zone=Zone.SHELL,
        )

    def test_err001_core_catch_all_is_not_excused_by_logging(self) -> None:
        self.assert_marks(
            """
            def f(log):
                try:
                    pass
                except Exception:  # E: ERR001
                    log.exception("x")
            """,
        )


class Err002Test(RuleTestCase):
    rules = err.RULES

    def test_raises_in_core(self) -> None:
        self.assert_marks(
            """
            class Order:
                def __post_init__(self):
                    if self.total < 0:
                        raise ValueError("negative")

            def withdraw(acct, amount):
                if amount > acct.balance:
                    raise InsufficientFunds()  # E: ERR002
                if amount < 0:
                    raise ValueError("negative")  # E: ERR002
                assert amount >= 0
                raise AssertionError("unreachable")

            def handle():
                try:
                    pass
                except KeyError:
                    raise
            """,
        )

    def test_err002_precondition_policy_allows_builtin_argument_errors(self) -> None:
        body = """
            def factorial(n):
                if n < 0:
                    raise ValueError("negative")  # {argument}
                if not isinstance(n, int):
                    raise TypeError("not an int")  # {argument}
                if n > 1000:
                    raise OverflowError()  # E: ERR002
                raise InsufficientFunds()  # E: ERR002
            """
        self.assert_marks(body.format(argument="E: ERR002"))
        lenient = Config(core=("app.domain",), raise_policy=RaisePolicy.PRECONDITIONS)
        self.assert_marks(body.format(argument="allowed"), config=lenient)

    def test_err002_allowed_raises_names_extra_exceptions(self) -> None:
        self.assert_marks(
            """
            import errors

            def find(key):
                raise LookupError(key)

            def parse(text):
                raise errors.InvalidArgument(text)

            def other(text):
                raise errors.Other(text)  # E: ERR002
            """,
            config=Config(
                core=("app.domain",),
                allowed_raises=frozenset({"builtins.LookupError", "errors.InvalidArgument"}),
            ),
        )

    def test_err002_pydantic_validators_may_raise_value_error(self) -> None:
        self.assert_marks(
            """
            import pydantic
            from pydantic import BaseModel, field_validator, model_validator

            class Range(BaseModel):
                low: int
                high: int

                @field_validator("low")
                @classmethod
                def _low_positive(cls, value):
                    if value < 0:
                        raise ValueError("negative")
                    return value

                @model_validator(mode="after")
                def _ordered(self):
                    if self.low > self.high:
                        raise ValueError("low above high")
                    return self

                @pydantic.model_validator(mode="after")
                def _domain(self):
                    raise RangeError()  # E: ERR002

                @staticmethod
                def helper(value):
                    raise ValueError(value)  # E: ERR002
            """,
        )


class Err003Test(RuleTestCase):
    rules = err.RULES

    def test_err003_library_may_mark_an_optional_extra_missing(self) -> None:
        source = """
            try:  # {missing}
                import brotli
            except ImportError:
                brotli = None

            try:  # {missing}
                import zstandard
            except ImportError:
                pass

            try:  # {missing}
                import uvloop
            except ImportError:
                HAS_UVLOOP: bool = False

            try:  # E: ERR003
                import ujson as json
            except ImportError:
                import json

            try:  # E: ERR003
                import socks
            except ImportError:
                socks = object()

            try:  # E: ERR003
                import cchardet
            except ImportError:
                ENCODING = "latin-1"
            """
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_marks(source.format(missing="E: ERR003"), zone=Zone.SHELL)
        self.assert_marks(source.format(missing="optional"), zone=Zone.SHELL, config=library)

    def test_import_fallback(self) -> None:
        self.assert_marks(
            """
            try:  # E: ERR003
                import orjson as json
            except ImportError:
                import json

            try:  # E: ERR003
                from tomllib import loads
            except (ModuleNotFoundError, ValueError):
                loads = None

            try:
                value = compute()
            except ImportError:
                value = None

            try:
                import yaml
            except ImportError as error:
                raise ImportError("install the `yaml` extra") from error
            """,
            zone=Zone.SHELL,
        )


if __name__ == "__main__":
    unittest.main()
