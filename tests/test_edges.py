"""Edge cases of the core modules and typed rules."""

import ast
import tempfile
import textwrap
from pathlib import Path
from types import MappingProxyType
from typing import Final

from strictpy.backends.mypy_backend import MypyBackend
from strictpy.check import Source, check_sources
from strictpy.config.model import Config, Zone
from strictpy.io.allowlist_file import load_allowlist
from strictpy.model.diagnostics import Span
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.allowlist import build_allowlist
from strictpy.semantic.facts import (
    CallableT,
    ModuleTypes,
    NamedT,
    TypeObjT,
    TypeVarT,
    UnknownT,
)
from strictpy.semantic.properties import TypeJudge
from strictpy.semantic.purity import CallSite, PurityTable
from strictpy.semantic.view import SemanticView
from strictpy.syntax.engine import on_graph, on_typed
from strictpy.syntax.rules import eff, lay, par, sumtypes
from tests.support import RuleTestCase, make_context

META: Final = RuleMeta("TST900", "test", frozenset(Zone), Level.TYPED, "why", "fix")
EMPTY_TYPES: Final = ModuleTypes(
    "app.domain.mod", MappingProxyType({}), MappingProxyType({}), MappingProxyType({})
)
JUDGE: Final = TypeJudge(MappingProxyType({}), frozenset(), frozenset())


def test_adapters_skip_files_without_types() -> None:
    def never(*_args: object) -> tuple[()]:
        raise AssertionError("must not run")

    ctx = make_context("x = 1\n")
    node = ctx.tree.body[0]
    assert on_typed(META, ast.Assign, never).check(node, ctx) == ()
    assert on_graph(META, ast.Assign, never).check(node, ctx) == ()


def test_class_fullname_classes_inside_functions_have_none() -> None:
    ctx = make_context("class Outer:\n    class Inner: ...\n\ndef f():\n    class Local: ...\n")
    classes = {n.name: n for n in ast.walk(ctx.tree) if isinstance(n, ast.ClassDef)}
    assert ctx.class_fullname(classes["Inner"]) == "app.domain.mod.Outer.Inner"
    assert ctx.class_fullname(classes["Local"]) is None


def test_semantic_view_nodes_without_positions_have_no_type() -> None:
    view = SemanticView(EMPTY_TYPES, JUDGE)
    synthetic = ast.Name(id="x", ctx=ast.Load())
    assert view.type_of(synthetic) is None
    assert view.definition_of(synthetic) is None


def test_type_judge_describe_and_collaborators_for_every_shape() -> None:
    assert JUDGE.describe(CallableT()) == "Callable"
    assert JUDGE.describe(TypeObjT("app.Thing")) == "type[Thing]"
    assert JUDGE.describe(TypeVarT("T")) == "T"
    assert JUDGE.describe(UnknownT("Never")) == "Never"
    for t in (CallableT(), TypeObjT("x"), TypeVarT("T"), UnknownT("u")):
        assert not JUDGE.holds_collaborator(t)
    assert not JUDGE.holds_collaborator(NamedT("not.Indexed"))


def test_type_judge_open_shapes_are_not_closed() -> None:
    for t in (CallableT(), TypeObjT("x"), TypeVarT("T"), UnknownT("u")):
        assert not JUDGE.is_closed(t)


def test_pydantic_config_of_another_shape_is_not_frozen() -> None:
    source = Source(
        "app/shell.py",
        "app.shell",
        is_package=False,
        is_core_test=False,
        text="from pydantic import BaseModel\n\nclass M(BaseModel):\n    model_config = 5\n",
    )
    found = check_sources((source,), Config())
    assert [d.rule_id for d in found if d.rule_id == "IMM002"] == ["IMM002"]


def test_purity_table_explains_a_pure_call() -> None:
    table = PurityTable(MappingProxyType({}), build_allowlist(("math.*",)), frozenset())
    site = CallSite("math.sqrt", "sqrt", Span("f.py", 1, 0, 1, 1))
    assert table.explain(site) == "pure"


def test_relative_import_beyond_the_top_package_is_ignored() -> None:
    ctx = make_context("from ....far import thing\n", module="app.domain.mod")
    assert ctx.resolve_import("far", 4) is None
    node = ctx.tree.body[0]
    assert isinstance(node, ast.ImportFrom)
    assert lay.import_targets(node, ctx) == ()


def _typed(sources: dict[str, str], config: Config) -> tuple[tuple[int, str, str], ...]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        files = []
        for module, text in sources.items():
            file = root.joinpath(*module.split(".")).with_suffix(".py")
            file.parent.mkdir(parents=True, exist_ok=True)
            for parent in file.parents:
                if parent == root:
                    break
                (parent / "__init__.py").touch()
            file.write_text(textwrap.dedent(text), encoding="utf-8")
            files.append(file)
        facts = MypyBackend().analyze(tuple(files), root)
    found = check_sources(
        tuple(
            Source(f"{m}.py", m, is_package=False, is_core_test=False, text=textwrap.dedent(t))
            for m, t in sources.items()
        ),
        config,
        facts,
        allowlist=load_allowlist(()),
    )
    return tuple((d.span.line, d.rule_id, d.span.path) for d in found if d.rule_id != "MYPY")


def test_di003_protocol_from_the_shell_is_a_service() -> None:
    found = _typed(
        {
            "app.adapters.ports": "from typing import Protocol\n\nclass Clock(Protocol):\n"
            "    def now(self) -> float: ...\n",
            "app.domain.rules": "from app.adapters.ports import Clock\n\n"
            "def stamp(clock: Clock) -> int:\n    return 1\n",
        },
        Config(core=("app.domain",)),
    )
    assert (3, "DI003", "app.domain.rules.py") in found


class TypedEdgesTest(RuleTestCase):
    rules = (*eff.RULES, *par.RULES, *sumtypes.RULES)

    def test_eff004_eff005_eff006_corner_cases(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            @dataclass
            class Box:
                n: int

                def update(self) -> None:
                    pass

            def bump(box: Box, items: list[int]) -> None:
                box.n += 1  # E: EFF004
                box.update()

            def untyped(xs):
                xs.append(1)

            def make() -> Box:
                return Box(1)

            def store() -> None:
                make().items = []  # E: EFF005

            def unicode_line(xs: list[int]) -> None:
                xs.append(1)  # →: types work on lines with non-ASCII characters  # E: EFF004
            """,
        )

    def test_eff006_returning_a_dict_of_a_parameter(self) -> None:
        self.assert_typed_marks(
            """
            def wrap(a: list[int]) -> dict[str, list[int]]:
                return {"a": a}  # E: EFF006
            """,
            zone=Zone.KERNEL,
        )

    def test_eff006_aliasing_through_or_and_walrus(self) -> None:
        self.assert_typed_marks(
            """
            def pick(a: list[int], b: list[int]) -> list[int]:
                if a:
                    return a or b  # E: EFF006
                return (c := b)  # E: EFF006
            """,
            zone=Zone.KERNEL,
        )

    def test_par_every_call_form(self) -> None:
        self.assert_typed_marks(
            """
            import asyncio
            import threading
            from concurrent.futures import ThreadPoolExecutor

            def save(row: int) -> None:
                print(row)

            def score(row: object) -> int:
                return 1

            class Thing:
                def submit(self, fn: object, arg: object) -> None:
                    pass

            def odd(pool: ThreadPoolExecutor | int) -> None:
                pool.submit(save, 1)

            async def run(rows: list[int], pair: tuple[list[int], int], text: str) -> None:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, save, 1)  # E: PAR001
                await loop.run_in_executor(None, score, rows)  # E: PAR002
                await asyncio.to_thread(save, 1)  # E: PAR001
                await asyncio.to_thread(score, rows)  # E: PAR002
                Thing().submit(save, rows)
                threading.Thread(target=score, kwargs={"row": rows})  # E: PAR002
                with ThreadPoolExecutor() as pool:
                    pool.map(score, pair)  # E: PAR002
                    pool.map(score, text)
            """,
            zone=Zone.SHELL,
        )

    def test_sum001_sum003_nested_and_union_patterns(self) -> None:
        self.assert_typed_marks(
            """
            from enum import Enum
            from typing import Protocol

            class Color(Enum):
                RED = 1
                BLUE = 2

            class Shape(Protocol):
                def area(self) -> float: ...

            class Square:
                def area(self) -> float:
                    return 1.0

            def name(color: Color) -> str:
                match color:
                    case Color.RED:
                        return "r"
                    case (Color.BLUE | _) as other:  # E: SUM001
                        return str(other)

            def label(color: Color) -> str:
                match color:
                    case (_ as anything):  # E: SUM001
                        return str(anything)

            def size(shape: Shape | None, n: int) -> float:
                match shape:  # E: SUM003
                    case Square():
                        return 1.0
                    case _:
                        pass
                match n:
                    case int():
                        return 0.0
            """,
        )


def test_di002_service_with_unannotated_init_is_skipped() -> None:
    found = _typed(
        {
            "app.adapters.svc": """
            class Repo:
                pass

            class Service:
                def __init__(self, repo):
                    self.repo = repo
            """,
        },
        Config(core=("app.domain",)),
    )
    assert [rule for _, rule, _ in found if rule == "DI002"] == []


def test_callgraph_calls_through_callable_values_are_not_edges() -> None:
    found = _typed(
        {
            "app.domain.calls": """
            from collections.abc import Callable
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Holder:
                fn: Callable[[int], int]

            def use(holder: Holder) -> int:
                return holder.fn(1)
            """,
        },
        Config(core=("app.domain",)),
    )
    assert [rule for _, rule, _ in found if rule == "EFF002"] == []


def test_backend_pydantic_models_and_typeddicts() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "pyproject.toml").write_text(
            '[tool.mypy]\nplugins = ["pydantic.mypy"]\n', encoding="utf-8"
        )
        (root / "models.py").write_text(
            textwrap.dedent(
                """
                from typing import TypedDict
                from pydantic import BaseModel, ConfigDict

                SHARED = ConfigDict(frozen=True)

                class Literal(BaseModel):
                    model_config = ConfigDict(frozen=True)
                    x: int

                class Named(BaseModel):
                    model_config = SHARED
                    tags: list[str]

                class Movie(TypedDict):
                    title: str

                def show(movie: Movie) -> str:
                    return movie["title"]
                """
            ),
            encoding="utf-8",
        )
        facts = MypyBackend().analyze((root / "models.py",), root)
    literal, named = facts.classes["models.Literal"], facts.classes["models.Named"]
    assert literal.is_model and literal.frozen_record is True
    assert named.is_model and named.config_ref == "models.SHARED"
    assert [f.name for f in named.fields] == ["tags"]
    signature = next(iter(facts.modules["models"].functions.values()))
    assert signature.params[0].type == NamedT("models.Movie")  # a TypedDict keeps its name
    assert facts.classes["models.Movie"].is_typed_dict
