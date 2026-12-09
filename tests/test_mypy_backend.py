import ast
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Final, override

from purist.backends.mypy_backend import MypyBackend, _stop_reason
from purist.config.model import Config
from purist.io.environment import running_environment
from purist.runner import Project, type_facts
from purist.semantic.backend import TypesStopped
from purist.semantic.facts import (
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    Param,
    Signature,
    TupleT,
    TypeFacts,
    TypeObjT,
    UnionT,
    UnknownT,
)
from purist.semantic.ownership import Binds, Layers, Owner, Parameter, Returns

SOURCE: Final = textwrap.dedent(
    """
    from dataclasses import dataclass
    from enum import Enum
    from typing import Final, NamedTuple, Protocol, final

    class Color(Enum):
        RED = 1
        BLUE = 2

    @final
    @dataclass(frozen=True)
    class Item:
        name: str
        tags: list[str]

    class Point(NamedTuple):
        x: int
        y: int

    class Repo(Protocol):
        def get(self) -> int: ...

    class Service:
        registry: dict[str, int] = {}

        def __init__(self, repo: Repo) -> None:
            self.repo = repo

    LIMIT: Final = 3
    NAMES = ["a"]

    def build(repo: Repo, color: Color | None) -> tuple[int, ...]:
        service = Service(repo)
        return (service.repo.get(),)

    def broken() -> int:
        return "x"
    """
)


class MypyBackendTest(unittest.TestCase):
    facts: TypeFacts

    @classmethod
    @override
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sample.py").write_text(SOURCE, encoding="utf-8")
            (root / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
            cls.facts = MypyBackend().analyze((root / "sample.py",), root)

    def test_analyze_signatures_keyed_by_def_line(self) -> None:
        line = next(
            node.lineno
            for node in ast.walk(ast.parse(SOURCE))
            if isinstance(node, ast.FunctionDef) and node.name == "build"
        )
        signature = self.facts.modules["sample"].functions[(line, "build")]
        self.assertEqual(
            signature,
            Signature(
                params=(
                    Param("repo", NamedT("sample.Repo")),
                    Param("color", UnionT((NamedT("sample.Color"), NoneT()))),
                ),
                returns=TupleT((NamedT("builtins.int"),), variadic=True),
            ),
        )

    def test_analyze_expression_types_match_ast_spans(self) -> None:
        tree = ast.parse(SOURCE)
        call = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "Service"
        )
        expressions = self.facts.modules["sample"].expressions
        callee = call.func
        assert callee.end_lineno is not None and callee.end_col_offset is not None
        key = (callee.lineno, callee.col_offset, callee.end_lineno, callee.end_col_offset)
        self.assertEqual(expressions[key], TypeObjT("sample.Service"))

    def test_analyze_class_facts(self) -> None:
        classes = self.facts.classes
        self.assertTrue(classes["sample.Color"].is_enum)
        self.assertTrue(classes["sample.Item"].frozen_record)
        self.assertEqual(
            [(f.name, f.type) for f in classes["sample.Item"].fields],
            [
                ("name", NamedT("builtins.str")),
                ("tags", NamedT("builtins.list", (NamedT("builtins.str"),))),
            ],
        )
        self.assertTrue(classes["sample.Point"].is_named_tuple)
        self.assertEqual([f.name for f in classes["sample.Point"].fields], ["x", "y"])
        self.assertTrue(classes["sample.Repo"].is_protocol)
        self.assertTrue(classes["sample.Service"].is_plain)
        self.assertEqual([a.name for a in classes["sample.Service"].class_attributes], ["registry"])

    def test_analyze_module_variables(self) -> None:
        variables = self.facts.modules["sample"].variables
        self.assertTrue(variables["LIMIT"].is_final)
        self.assertIsInstance(variables["LIMIT"].type, NamedT | LiteralT)
        self.assertEqual(
            variables["NAMES"].type, NamedT("builtins.list", (NamedT("builtins.str"),))
        )
        self.assertNotIn("Final", variables)

    def test_analyze_reports_mypy_errors(self) -> None:
        errors = self.facts.type_errors
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].rule_id, "MYPY")
        self.assertEqual(errors[0].span.path, "sample.py")
        self.assertIn("return-value", errors[0].what)

    def test_analyze_type_errors_only_with_mypy_configured(self) -> None:
        source = 'X: int = "a"\n'
        configs = {
            "pyproject.toml": ("[tool.purist]\n", "[tool.mypy]\n"),
            "setup.cfg": ("[flake8]\n", "[mypy]\n"),
            "mypy.ini": (None, "[mypy]\n"),
            ".mypy.ini": (None, "[mypy]\n"),
        }
        for name, (without, with_mypy) in configs.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "m.py").write_text(source, encoding="utf-8")
                if without is not None:
                    (root / name).write_text(without, encoding="utf-8")
                    self.assertEqual(MypyBackend().analyze((root / "m.py",), root).type_errors, ())
                (root / name).write_text(with_mypy, encoding="utf-8")
                (error,) = MypyBackend().analyze((root / "m.py",), root).type_errors
                self.assertIn("[assignment]", error.what)

    def test_analyze_reports_type_errors_only_in_mypys_files_and_not_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for folder in ("app", "app/generated", "other", "typing_tests"):
                (root / folder).mkdir(parents=True)
            for path in ("app/m.py", "app/generated/g.py", "other/m.py", "typing_tests/t.py"):
                (root / path).write_text('X: int = "a"\n', encoding="utf-8")
            (root / "pyproject.toml").write_text(
                '[tool.mypy]\nfiles = ["app", "typing_*"]\nexclude = ["generated/"]\n',
                encoding="utf-8",
            )
            files = tuple(sorted(root.rglob("*.py")))
            facts = MypyBackend().analyze(files, root)
        self.assertEqual(
            sorted(e.span.path for e in facts.type_errors), ["app/m.py", "typing_tests/t.py"]
        )
        self.assertIn("m", facts.modules)  # mypy still gives types for the rest

    def test_analyze_two_files_with_one_module_name_keeps_types_for_the_rest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for folder in ("app", "examples/one", "examples/two"):
                (root / folder).mkdir(parents=True)
            (root / "app" / "core.py").write_text("x: int = 1\n", encoding="utf-8")
            (root / "examples/one/handlers.py").write_text("y = 1\n", encoding="utf-8")
            (root / "examples/two/handlers.py").write_text("z = 1\n", encoding="utf-8")
            files = tuple(sorted(root.rglob("*.py")))
            facts = MypyBackend().analyze(files, root)
        self.assertIn("core", facts.modules)
        self.assertIn("handlers", facts.modules)
        (note,) = facts.notes
        self.assertIn("`handlers`", note)

    def test_analyze_file_mypy_stops_on_is_left_out_with_a_note(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bad.py").write_text("def f(:\n", encoding="utf-8")
            (root / "good.py").write_text("x: int = 1\n", encoding="utf-8")
            facts = MypyBackend().analyze((root / "bad.py", root / "good.py"), root)
        self.assertIn("good", facts.modules)
        self.assertNotIn("bad", facts.modules)
        (note,) = facts.notes
        self.assertIn("bad.py", note)

    def test_analyze_blocking_error_in_an_imported_file_stops_with_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "broken.py").write_text("def f(:\n", encoding="utf-8")
            (root / "good.py").write_text("import broken\n", encoding="utf-8")
            with self.assertRaises(TypesStopped) as stopped:
                MypyBackend().analyze((root / "good.py",), root)
        self.assertTrue(str(stopped.exception).startswith("broken.py: "), str(stopped.exception))

    def test_type_facts_says_when_the_type_tier_stops(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "broken.py").write_text("def f(:\n", encoding="utf-8")
            (root / "good.py").write_text("import broken\n", encoding="utf-8")
            python = running_environment()
            types = type_facts((root / "good.py",), Project(root, Config()), python)
        self.assertIsNone(types.facts)
        (note,) = types.notes
        self.assertTrue(note.startswith("the type tier stopped: broken.py: "), note)

    def test_stop_reason_without_a_file_is_mypys_message(self) -> None:
        root = Path("/project")
        self.assertEqual(_stop_reason(["mypy: error: bad"], root), "mypy: error: bad")
        self.assertEqual(_stop_reason([], root), "mypy reported a blocking error")

    def test_analyze_reads_mypy_ini_before_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "m.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
            (root / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
            (root / "mypy.ini").write_text("[mypy]\ndisallow_untyped_defs = True\n")
            (error,) = MypyBackend().analyze((root / "m.py",), root).type_errors
        self.assertIn("[no-untyped-def]", error.what)

    def test_analyze_records_function_definitions_by_span(self) -> None:
        definitions = self.facts.modules["sample"].definitions
        names = frozenset(definitions.values())
        self.assertIn("sample.Repo.get", names)
        self.assertNotIn("sample.Service", names)

    def test_analyze_one_file_reads_the_projects_modules_from_search_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "src" / "app"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "core.py").write_text(
                'def total() -> int:\n    return 1\n\nBROKEN: int = "x"\n', encoding="utf-8"
            )
            (root / "tests").mkdir()
            test_file = root / "tests" / "test_core.py"
            test_file.write_text("from app.core import total\n\nname: str = total()\n")
            (root / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
            alone = MypyBackend().analyze((test_file,), root)
            found = MypyBackend().analyze((test_file,), root, search_paths=(root / "src",))
        # A missing import is left to the coverage note, not reported as a type error.
        self.assertEqual((alone.unresolved, alone.type_errors), (frozenset({"app"}), ()))
        # `app.core` was read as source: its type is known, and its own error is not ours.
        (error,) = found.type_errors
        self.assertEqual(error.span.path, "tests/test_core.py")
        self.assertIn("[assignment]", error.what)

    def test_analyze_inexhaustive_matches_recorded_and_not_project_errors(self) -> None:
        source = "def f(text: str) -> None:\n    match text:\n        case 'a':\n            pass\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "m.py").write_text(source, encoding="utf-8")
            (root / "pyproject.toml").write_text("[tool.mypy]\n", encoding="utf-8")
            ours = MypyBackend().analyze((root / "m.py",), root)
            (root / "pyproject.toml").write_text(
                '[tool.mypy]\nenable_error_code = ["exhaustive-match"]\n', encoding="utf-8"
            )
            theirs = MypyBackend().analyze((root / "m.py",), root)
        self.assertEqual(ours.modules["m"].inexhaustive_matches, frozenset({2}))
        self.assertEqual(ours.type_errors, ())
        self.assertEqual(theirs.modules["m"].inexhaustive_matches, frozenset({2}))
        self.assertIn("[exhaustive-match]", theirs.type_errors[0].what)

    def test_analyze_unresolved_imports_by_top_level_package(self) -> None:
        source = (
            "import json\nimport json.no_such_sub_q\nimport no_such_pkg_q.sub\n"
            "from no_such_pkg_r import x\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "m.py").write_text(source, encoding="utf-8")
            facts = MypyBackend().analyze((root / "m.py",), root)
        self.assertEqual(facts.unresolved, frozenset({"no_such_pkg_q", "no_such_pkg_r"}))

    def test_analyze_not_implemented_classes_are_abstract(self) -> None:
        source = textwrap.dedent(
            '''
            class Provider:
                def get(self) -> str:
                    """The value."""
                    raise NotImplementedError

                @property
                def site(self) -> str:
                    raise NotImplementedError("named by each provider")

                def _helper(self) -> int:
                    return 1

            class Mixed:
                def get(self) -> str:
                    raise NotImplementedError

                def name(self) -> str:
                    return "mixed"

            class Other:
                def get(self) -> str:
                    raise ValueError("no")

            class Bare:
                count = 0
            '''
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "shapes.py").write_text(source, encoding="utf-8")
            classes = MypyBackend().analyze((root / "shapes.py",), root).classes
        self.assertTrue(classes["shapes.Provider"].is_abstract)
        for name in ("Mixed", "Other", "Bare"):
            self.assertFalse(classes[f"shapes.{name}"].is_abstract, name)

    def test_analyze_resolves_names_to_where_they_are_defined(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "net.py").write_text("import socket\nimport shapes\n", encoding="utf-8")
            (root / "shapes").mkdir()
            (root / "shapes" / "__init__.py").write_text("from shapes._impl import Circle\n")
            (root / "shapes" / "_impl.py").write_text("class Circle:\n    pass\n")
            names = (
                "shapes.Circle.*",
                "socket.htons",
                "socket.socket.close",
                "socket.socket.*",
                "_socket.*",
                "socket.missing",
                "socket.socket.missing",
                "missing",
                "elsewhere.thing",
            )
            facts = MypyBackend().analyze((root / "net.py",), root, names=names)
        self.assertEqual(
            dict(facts.canonical_names),
            {
                "shapes.Circle.*": "shapes._impl.Circle.*",
                "socket.htons": "_socket.htons",
                "socket.socket.close": "_socket.socket.close",
            },
        )

    def test_analyze_non_ascii_lines_get_types_on_ast_spans(self) -> None:
        source = (
            "def total(xs: list[int]) -> int:\n"
            "    return sum(xs)\n"
            "def label(xs: list[int]) -> str:\n"
            '    a = f"Total → {total(xs)} €"\n'
            '    b = "café" + str(total(xs))  # naïve\n'
            '    c = total(xs) + len("日本語") + total(xs)\n'
            '    d = "😀" + str(total([1, 2])) + "→"\n'
            "    return a + b + str(c) + d\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uni.py").write_text(source, encoding="utf-8")
            facts = MypyBackend().analyze((root / "uni.py",), root)
        module = facts.modules["uni"]
        calls = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and node.lineno > 3
        ]
        self.assertEqual(len(calls), 9)
        for call in calls:
            assert call.end_lineno is not None and call.end_col_offset is not None
            key = (call.lineno, call.col_offset, call.end_lineno, call.end_col_offset)
            name = ast.unparse(call.func)
            expected = "builtins.str" if name == "str" else "builtins.int"
            self.assertEqual(module.expressions.get(key), NamedT(expected), ast.unparse(call))
            func = call.func
            assert func.end_lineno is not None and func.end_col_offset is not None
            if name == "total":
                callee = (func.lineno, func.col_offset, func.end_lineno, func.end_col_offset)
                self.assertEqual(module.definitions.get(callee), "uni.total")

    def test_analyze_library_returns_from_signatures(self) -> None:
        helper = (
            "from typing import Callable, TypeVar\n"
            "T = TypeVar('T')\n"
            "def untyped(x):\n    return x\n"
            "def build(cls: type[T]) -> T:\n    return cls()\n"
            "def made(factory: Callable[[], T], fallback: T) -> T:\n    return fallback\n"
            "def keyed(xs: list[T], key: Callable[[T], int]) -> T:\n    return xs[0]\n"
            "def deep(d: dict[str, tuple[int, T]]) -> T:\n    return d['k'][1]\n"
            "def named(**kw: T) -> T:\n    return kw['k']\n"
            "def first_made(fs: list[Callable[[], T]], x: T) -> T:\n    return x\n"
            "type Nested[V] = list[Nested[V]] | V\n"
            "def flat(x: Nested[T]) -> T:\n    raise ValueError\n"
        )
        source = (
            "import copy, heapq\n"
            "import helper\n"
            "def mine(xs: list[int]) -> int:\n    return xs[0]\n"
            "def f(h: list[int], d: dict[str, list[int]]) -> None:\n"
            "    heapq.heappop(h)\n    d.get('k')\n    copy.copy(h)\n    copy.deepcopy(h)\n"
            "    mine(h)\n    sorted(h, key=lambda x: -x)\n    len(h)\n"
            "    helper.untyped(h)\n    helper.build(int)\n    helper.made(lambda: 1, 2)\n"
            "    helper.keyed(h, key=abs)\n    helper.deep({'k': (1, h)})\n"
            "    helper.named(k=h)\n    helper.first_made([lambda: 1], 2)\n"
            "    helper.flat([1])\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "lib.py").write_text(source, encoding="utf-8")
            (root / "helper.py").write_text(helper, encoding="utf-8")
            facts = MypyBackend().analyze((root / "lib.py",), root, search_paths=(root,))
        returns = facts.returns
        self.assertEqual(
            returns["helper.keyed"],
            (Returns((Owner(Parameter("xs", 0), Layers(-1, 0)),), positional=(2, 2)),),
        )
        self.assertEqual(
            returns["helper.deep"],
            (Returns((Owner(Parameter("d", 0), Layers(-2, 0)),), positional=(1, 1)),),
        )
        self.assertEqual(  # a recursive alias: as deep as it goes, the nearest `T` counts
            returns["helper.flat"],
            (Returns((Owner(Parameter("x", 0), Layers(0, 1)),), positional=(1, 1)),),
        )
        made = (
            "helper.untyped",
            "helper.build",
            "helper.made",
            "helper.named",
            "helper.first_made",
        )
        for name in made:
            self.assertNotIn(name, returns)
        self.assertEqual(
            returns["_heapq.heappop"],
            (Returns((Owner(Parameter("", 0), Layers(-1, 0)),), positional=(1, 1)),),
        )
        self.assertEqual(
            returns["copy.copy"],
            (Returns((Owner(Parameter("x", 0), Layers(0, 1)),), positional=(1, 1)),),
        )
        get = returns["builtins.dict.get"]
        self.assertEqual({r.binds for r in get}, {Binds.INSTANCE})
        self.assertEqual(len(get), 3)
        for name in ("copy.deepcopy", "lib.mine", "builtins.sorted", "builtins.len"):
            self.assertNotIn(name, returns)

    def test_analyze_recursive_alias_terminates(self) -> None:
        source = (
            "type Json = dict[str, Json] | list[Json] | str | int | None\n"
            "def size(value: Json) -> int:\n"
            "    return len(str(value))\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "rec.py").write_text(source, encoding="utf-8")
            facts = MypyBackend().analyze((root / "rec.py",), root)
        signature = facts.modules["rec"].functions[(2, "size")]
        param = signature.params[0].type
        assert isinstance(param, UnionT)
        self.assertEqual(
            param.members[0],
            NamedT("builtins.dict", (NamedT("builtins.str"), UnknownT("Json"))),
        )
        self.assertEqual(param.alias, "Json")  # messages say `Json`, not its expansion

    def test_analyze_anonymous_typed_dict_lowers_to_dict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text(
                '[tool.mypy]\nenable_incomplete_feature = ["InlineTypedDict"]\n', encoding="utf-8"
            )
            (root / "inline.py").write_text(
                "def f(x: {'a': int}) -> None:\n    pass\n", encoding="utf-8"
            )
            facts = MypyBackend().analyze((root / "inline.py",), root)
        signature = facts.modules["inline"].functions[(1, "f")]
        self.assertEqual(signature.params[0].type, NamedT("builtins.dict"))

    def test_analyze_callables_lower_to_callable(self) -> None:
        expressions = self.facts.modules["sample"].expressions
        self.assertIn(CallableT(), expressions.values())


if __name__ == "__main__":
    unittest.main()
