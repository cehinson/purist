"""Who owns a value: the layer algebra, and the owners of names in small functions."""

import ast
import unittest
from typing import Final

from purist.model.diagnostics import Span
from purist.semantic.allowlist import EMPTY_ALLOWLIST
from purist.semantic.ownership import (
    IMMUTABLE,
    LIMIT,
    OWN,
    SHARED,
    Binds,
    Held,
    Layers,
    Operands,
    Owner,
    Parameter,
    Result,
    Returns,
    apply,
    apply_any,
    is_call_result,
    join,
    resolve,
    resolve_returns,
    returned,
)
from purist.semantic.purity import (
    PURE,
    CallSite,
    FunctionNode,
    Impure,
    Receiver,
    ResultChange,
    build_purity_table,
    changes_parameter,
    receiver_for,
)
from purist.syntax.ownership import Ownership
from tests.support import make_context

SELF: Final = Owner(Parameter("self", 0, is_self=True))
XS: Final = Owner(Parameter("xs", 0))
YS: Final = Owner(Parameter("ys", 1))


class LayersTest(unittest.TestCase):
    def test_inside_wrapped_copied(self) -> None:
        self.assertEqual(Layers().inside().at(0), 0)
        self.assertEqual(Layers().wrapped().at(0), 1)
        self.assertEqual(Layers().wrapped().wrapped().inside().at(0), 1)
        self.assertEqual(Layers().copied().at(0), 1)
        self.assertEqual(Layers().copied().inside().at(0), 0)
        self.assertEqual(Layers().copied().at(3), 3)

    def test_then_composes(self) -> None:
        steps = Layers().wrapped().inside()
        more = Layers().copied().inside()
        for inner in range(4):
            self.assertEqual(steps.then(more).at(inner), more.at(steps.at(inner)))

    def test_join_is_the_fresher(self) -> None:
        self.assertEqual(Layers().join(Layers().copied()).at(0), 1)


class OwnerTest(unittest.TestCase):
    def test_changed_only_with_no_new_layer(self) -> None:
        self.assertEqual(SELF.changed(), SELF.base)
        self.assertIsNone(SELF.wrapped().changed())
        self.assertEqual(SELF.wrapped().inside().changed(), SELF.base)
        self.assertIsNone(OWN.changed())
        self.assertIsNone(IMMUTABLE.changed())
        self.assertEqual(SHARED.inside().changed(), Held.SHARED)

    def test_own_and_immutable_have_no_layers(self) -> None:
        self.assertEqual(OWN.wrapped(), OWN)
        self.assertEqual(IMMUTABLE.inside(), IMMUTABLE)

    def test_too_many_layers_count_as_own(self) -> None:
        owner = SELF
        for _ in range(LIMIT + 1):
            owner = owner.wrapped()
        self.assertEqual(owner, OWN)

    def test_join(self) -> None:
        self.assertEqual(join(()), IMMUTABLE)
        self.assertEqual(join((IMMUTABLE, SELF)), SELF)
        self.assertEqual(join((SELF, SELF.copied())), SELF.copied())
        self.assertEqual(join((SELF, XS)), OWN)
        self.assertEqual(join((OWN, IMMUTABLE)), OWN)

    def test_receivers(self) -> None:
        self.assertIs(receiver_for(SELF.inside()), Receiver.SELF)
        self.assertIs(receiver_for(XS), Receiver.PARAMETER)
        self.assertIs(receiver_for(SHARED), Receiver.SHARED)
        self.assertIsNone(receiver_for(OWN))
        self.assertTrue(changes_parameter(XS))
        self.assertFalse(changes_parameter(SELF))
        self.assertFalse(changes_parameter(Owner(Parameter("item", None, outer=False))))


FIRST: Final = Returns((XS.inside(),))
"""`def first(xs): return xs[0]`."""


class ReturnsTest(unittest.TestCase):
    def test_returned(self) -> None:
        self.assertIsNone(returned((XS, OWN), Binds.FUNCTION))
        self.assertIsNone(returned((IMMUTABLE,), Binds.FUNCTION))
        self.assertIsNone(returned((Owner(Parameter("i", None, outer=False)),), Binds.FUNCTION))
        self.assertEqual(returned((XS, IMMUTABLE, XS), Binds.FUNCTION), Returns((XS,)))

    def test_apply_by_position_and_keyword(self) -> None:
        self.assertEqual(apply(FIRST, Operands(args=(SELF,))), SELF.inside())
        self.assertEqual(apply(FIRST, Operands(keywords=(("xs", SELF),))), SELF.inside())
        by_name = Returns((Owner(Parameter("xs", None)),))
        self.assertEqual(apply(by_name, Operands(keywords=(("xs", SELF),))), SELF)
        self.assertEqual(apply(FIRST, Operands(args=None)), OWN)  # `f(*args)`
        self.assertEqual(apply(None, Operands(args=(SELF,))), OWN)
        self.assertEqual(apply(Returns((SHARED,)), Operands()), SHARED)

    def test_apply_binds_receivers(self) -> None:
        method = Returns((SELF.inside(),), Binds.INSTANCE)
        on_object = Operands(receiver=XS)
        self.assertEqual(apply(method, on_object), XS.inside())
        through_class = Operands(receiver=SHARED, through_class=True, args=(XS,))
        self.assertEqual(apply(method, through_class), XS.inside())
        second = Returns((YS,), Binds.INSTANCE)
        self.assertEqual(apply(second, Operands(receiver=SELF, args=(XS,))), XS)
        classmethod_ = Returns((YS,), Binds.CLASS)
        self.assertEqual(apply(classmethod_, Operands(receiver=SHARED, args=(SELF,))), SELF)
        self.assertEqual(apply(Returns((XS,), Binds.CLASS), Operands(args=())), SHARED)

    def test_pending_source_is_new(self) -> None:
        pending = Returns((Owner(Result("app.f", Operands())),))
        self.assertEqual(apply(pending, Operands()), OWN)

    def test_overloads_picked_by_argument_count(self) -> None:
        pair = Returns(
            (XS.copied(), YS.copied(), Owner(Parameter("rest", 2, variadic=True)).copied()),
            positional=(2, None),
        )
        iterable = Returns((XS.inside(),), positional=(1, 1))
        alternatives = (pair, iterable)
        self.assertEqual(apply_any(alternatives, Operands(args=(SELF,))), SELF.inside())
        two = Operands(args=(SELF.inside(), SELF.inside()))
        self.assertEqual(apply_any(alternatives, two), SELF.inside().copied())
        three = Operands(args=(SELF, SELF, XS))
        self.assertEqual(apply_any(alternatives, three), OWN)  # self's and xs's
        self.assertEqual(apply_any(alternatives, Operands(args=())), OWN)
        self.assertTrue(pair.takes(Operands(args=None)))
        method = Returns((SELF.inside(),), Binds.INSTANCE, positional=(1, 1))
        self.assertTrue(method.takes(Operands(receiver=XS)))
        self.assertFalse(method.takes(Operands(receiver=XS, args=(XS,))))

    def test_missing_argument_is_the_default(self) -> None:
        both = Returns((XS, YS))
        self.assertEqual(apply(both, Operands(args=(SELF,))), SELF)
        self.assertEqual(apply(Returns((YS,)), Operands(args=(SELF,))), OWN)

    def test_resolve_a_project_call(self) -> None:
        call = Owner(Result("app.first", Operands(args=(SELF.inside(),)))).inside()
        self.assertEqual(resolve(call, {"app.first": FIRST}), SELF.inside().inside().inside())
        self.assertEqual(resolve(call, {}), OWN)
        self.assertEqual(resolve(SELF, {}), SELF)
        nested = Owner(Result("app.first", Operands(receiver=call, args=None, keywords=())))
        self.assertEqual(resolve(nested, {"app.first": FIRST}), OWN)
        keyword = Owner(Result("app.first", Operands(keywords=(("xs", SELF),))))
        self.assertEqual(resolve(keyword, {"app.first": FIRST}), SELF.inside())

    def test_resolve_returns_through_helpers(self) -> None:
        helper = Owner(Result("app.first", Operands(args=(XS,))))
        summaries: dict[str, Returns | None] = {
            "app.first": FIRST,
            "app.outer": Returns((helper,)),
            "app.loop": Returns((Owner(Result("app.loop", Operands(args=(XS,)))),)),
            "app.new": None,
        }
        found = resolve_returns(summaries)
        self.assertEqual(found["app.outer"], Returns((XS.inside(),)))
        self.assertIsNone(found["app.loop"])  # recursion: counts as new
        self.assertIsNone(found["app.new"])

    def test_resolve_returns_of_unknown_callee_is_new(self) -> None:
        unknown = Owner(Result("lib.make", Operands(args=(XS,))))
        self.assertIsNone(resolve_returns({"app.f": Returns((unknown,))})["app.f"])


SPAN: Final = Span("m.py", 1, 0, 1, 1)


def _change(callee: str, *args: Owner) -> ResultChange:
    return ResultChange(Owner(Result(callee, Operands(args=args))), "changes `x`", SPAN)


def _calls(*callees: str) -> tuple[CallSite, ...]:
    return tuple(CallSite(callee, callee, SPAN) for callee in callees)


class ResultChangesTest(unittest.TestCase):
    def test_judged_once_the_callees_returns_are_known(self) -> None:
        nested = Owner(Parameter("i", None, outer=False))
        relabel = CallSite(
            "m.C.relabel",
            "relabel",
            SPAN,
            result_receiver=Owner(Result("m.mine", Operands(args=(XS,)))),
        )
        nodes = (
            FunctionNode("m.shared", SPAN, (), (), returns=Returns((SHARED,))),
            FunctionNode("m.mine", SPAN, (), (), returns=Returns((XS,))),
            FunctionNode("m.C.relabel", SPAN, (), (), is_instance_method=True, changes_self=True),
            FunctionNode(
                "m.touch", SPAN, (), _calls("m.shared"), result_changes=(_change("m.shared"),)
            ),
            FunctionNode(
                "m.given",
                SPAN,
                (),
                _calls("m.mine"),
                result_changes=(_change("m.mine", Owner(Parameter("p", 0))),),
            ),
            FunctionNode(
                "m.C.m",
                SPAN,
                (),
                _calls("m.mine"),
                is_instance_method=True,
                result_changes=(_change("m.mine", SELF),),
            ),
            FunctionNode(
                "m.inner", SPAN, (), _calls("m.mine"), result_changes=(_change("m.mine", nested),)
            ),
            FunctionNode("m.relabels", SPAN, (), (relabel,)),
        )
        table = build_purity_table(
            nodes,
            EMPTY_ALLOWLIST,
            frozenset({"m"}),
            io_modules=frozenset(),
            pure_zone_functions=frozenset(),
        )
        self.assertEqual(
            table.verdicts["m.touch"], Impure("changes `x`, which outlives the call", SPAN)
        )
        self.assertEqual(
            table.verdicts["m.given"], Impure("changes `x`, mutating a parameter", SPAN)
        )
        self.assertIn("m.C.m", table.changing)
        self.assertEqual(table.verdicts["m.inner"], PURE)
        self.assertIsInstance(table.verdicts["m.relabels"], Impure)
        self.assertEqual(table.resolve(Owner(Result("m.mine", Operands(args=(SELF,))))), SELF)


def _ownership(source: str, name: str = "f") -> Ownership:
    """The ownership of function or method `name` in `source`, without types."""
    ctx = make_context(source)
    for node in ast.walk(ctx.tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return ctx.scope(node).ownership
    raise AssertionError(name)


def _of(ownership: Ownership, text: str) -> Owner:
    expr = ast.parse(text, mode="eval").body
    return ownership.of(expr)


def _whose(source: str, text: str, name: str = "f") -> Receiver | None:
    return receiver_for(_of(_ownership(source, name), text))


METHOD: Final = """
class Tree:
    def f(self, other, flag, *args, **options):
        {}
"""


def _method(body: str) -> str:
    return METHOD.format(body.replace("\n", "\n        "))


class NamesTest(unittest.TestCase):
    def test_alias_of_self(self) -> None:
        source = _method("node = self.head\nnode.value = 0")
        self.assertIs(_whose(source, "node"), Receiver.SELF)

    def test_walk_down_a_linked_list(self) -> None:
        source = _method("node = self.head\nwhile node:\n    node.v = 0\n    node = node.next")
        self.assertIs(_whose(source, "node"), Receiver.SELF)

    def test_rebound_to_a_new_value_is_own(self) -> None:
        source = _method("node = self.head\nnode = Node()")
        self.assertIsNone(_whose(source, "node"))

    def test_mixed_bases_are_own(self) -> None:
        source = _method("x = self.a if flag else other.b")
        self.assertIsNone(_whose(source, "x"))
        self.assertIsNone(_whose(source, "self.a or other"))

    def test_none_joins_to_anything(self) -> None:
        source = _method("x = None\nx = self.a")
        self.assertIs(_whose(source, "x"), Receiver.SELF)
        self.assertIs(_whose(source, "self.a if flag else None"), Receiver.SELF)

    def test_parameters(self) -> None:
        source = _method("pass")
        self.assertIs(_whose(source, "other.x"), Receiver.PARAMETER)
        self.assertIs(_whose(source, "args[0]"), Receiver.PARAMETER)
        self.assertIsNone(_whose(source, "options"))  # a new dict on every call
        self.assertIs(_whose(source, "GLOBAL"), Receiver.SHARED)

    def test_classmethod_class_is_shared(self) -> None:
        source = "class C:\n    @classmethod\n    def f(cls, x):\n        pass\n"
        self.assertIs(_whose(source, "cls.items"), Receiver.SHARED)
        self.assertIs(_whose(source, "x"), Receiver.PARAMETER)

    def test_global_is_shared(self) -> None:
        source = "def f():\n    global CACHE\n    CACHE = {}\n"
        self.assertIs(_whose(source, "CACHE"), Receiver.SHARED)

    def test_loops(self) -> None:
        source = _method(
            "for o in other:\n    pass\n"
            "for k, v in self.by_id.items():\n    pass\n"
            "for w in self.by_id.values():\n    pass\n"
            "for i, e in enumerate(other):\n    pass\n"
            "for a, b in zip(self.xs, other):\n    pass\n"
            "for p, q in self.pairs:\n    pass\n"
            "for line in other.lines:\n    line = line.strip()"
        )
        ownership = _ownership(source)
        expected = {
            "o": Receiver.PARAMETER,
            "v": Receiver.SELF,
            "w": Receiver.SELF,
            "i": None,
            "e": Receiver.PARAMETER,
            "a": Receiver.SELF,
            "b": Receiver.PARAMETER,
            "p": Receiver.SELF,
            "line": None,  # rebound to what `strip()` makes
        }
        for name, whose in expected.items():
            self.assertIs(receiver_for(_of(ownership, name)), whose, name)
        self.assertIs(_of(ownership, "i").base, Held.IMMUTABLE)

    def test_unpacking(self) -> None:
        source = _method(
            "a, b = self.l, other\n"
            "c, *rest = self.items\n"
            "[d, e] = self.pair\n"
            "g, h = self.l, other, flag"
        )
        ownership = _ownership(source)
        self.assertIs(receiver_for(_of(ownership, "a")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "b")), Receiver.PARAMETER)
        self.assertIs(receiver_for(_of(ownership, "c")), Receiver.SELF)
        self.assertIsNone(receiver_for(_of(ownership, "rest")))
        self.assertIs(receiver_for(_of(ownership, "rest[0]")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "d")), Receiver.SELF)
        self.assertIsNone(receiver_for(_of(ownership, "g")))  # 3 values for 2 names

    def test_copies(self) -> None:
        source = "import copy\n" + _method(
            "c = copy.copy(self.x)\nd = copy.deepcopy(self.x)\ne = list(other)\n"
            "f = self.items[1:]\ng = dict(self.d, k=other)"
        )
        ownership = _ownership(source)
        self.assertIsNone(receiver_for(_of(ownership, "c")))
        self.assertIs(receiver_for(_of(ownership, "c.y")), Receiver.SELF)
        self.assertIsNone(receiver_for(_of(ownership, "d.y")))
        self.assertIsNone(receiver_for(_of(ownership, "e")))
        self.assertIs(receiver_for(_of(ownership, "e[0]")), Receiver.PARAMETER)
        self.assertIs(receiver_for(_of(ownership, "f[0]")), Receiver.SELF)
        self.assertIsNone(receiver_for(_of(ownership, "g")))  # self's and other's

    def test_containers(self) -> None:
        source = _method(
            "nodes = [self.head]\ngrid = [[n] for n in self.ns]\n"
            "by_key = {'k': self.a}\nboth = (self.a, *self.rest)\nnew = []\n"
            "gen = (x for x in self.xs)\nlookup = {k: v for k, v in self.d.items()}\n"
            "spread = {**self.d}\nkinds = {self.a}\nconstant = (1, 'a')"
        )
        ownership = _ownership(source)
        self.assertIsNone(receiver_for(_of(ownership, "nodes")))
        self.assertIs(receiver_for(_of(ownership, "nodes[0]")), Receiver.SELF)
        self.assertIsNone(receiver_for(_of(ownership, "grid[0]")))
        self.assertIs(receiver_for(_of(ownership, "grid[0][0]")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "by_key['k']")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "both[1]")), Receiver.SELF)
        self.assertEqual(_of(ownership, "new"), OWN)
        self.assertIs(receiver_for(_of(ownership, "next(gen)")), None)  # no types: unknown
        self.assertIs(receiver_for(_of(ownership, "lookup['k']")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "spread['k']")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "kinds")), None)
        self.assertEqual(_of(ownership, "constant"), IMMUTABLE)

    def test_other_bindings_are_own(self) -> None:
        source = "import os\n" + _method(
            "with self.lock as held:\n    pass\n"
            "try:\n    pass\nexcept ValueError as error:\n    pass\n"
            "if (found := self.a):\n    pass\n"
            "count = self.n\ncount += 1\n"
            "x: list = self.items\n"
            "def helper(item):\n    item.v = 1\n"
            "class Local:\n    pass\n"
            "import json\n"
            "key = lambda row: row.k\n"
            "self.cache[0] = 1\n"
            "label = f'{self.a}'\n"
            "for self.cursor in other:\n    pass"
        )
        ownership = _ownership(source)
        for name in ("held", "error", "count", "helper", "Local", "key", "label"):
            self.assertIsNone(receiver_for(_of(ownership, name)), name)
        self.assertIs(receiver_for(_of(ownership, "found")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "x")), Receiver.SELF)
        self.assertIs(receiver_for(_of(ownership, "json")), Receiver.SHARED)
        self.assertIs(receiver_for(_of(ownership, "os.environ")), Receiver.SHARED)
        nested = _of(ownership, "item")
        self.assertIs(receiver_for(nested), Receiver.PARAMETER)
        self.assertFalse(changes_parameter(nested))
        self.assertIs(receiver_for(_of(ownership, "row")), Receiver.PARAMETER)

    def test_bound_only_from_itself_is_never_changed(self) -> None:
        source = "def f():\n    while True:\n        x = x.next\n"
        self.assertIsNone(_whose(source, "x"))

    def test_match_captures(self) -> None:
        source = (
            "def f(value):\n"
            "    match value:\n"
            "        case Tree() as tree:\n            pass\n"
            "        case [first, *rest]:\n            pass\n"
            "        case [one, *_]:\n            pass\n"
            "        case {'only': only}:\n            pass\n"
            "        case {'k': item, **others}:\n            pass\n"
            "        case Point(x=px) | Pair(px, _):\n            pass\n"
            "        case 1:\n            pass\n"
        )
        ownership = _ownership(source)
        self.assertIs(receiver_for(_of(ownership, "tree")), Receiver.PARAMETER)
        self.assertIs(receiver_for(_of(ownership, "first")), Receiver.PARAMETER)
        self.assertIsNone(receiver_for(_of(ownership, "rest")))
        self.assertIs(receiver_for(_of(ownership, "rest[0]")), Receiver.PARAMETER)
        self.assertIs(receiver_for(_of(ownership, "item")), Receiver.PARAMETER)
        self.assertIsNone(receiver_for(_of(ownership, "others")))
        self.assertIs(receiver_for(_of(ownership, "px")), Receiver.PARAMETER)


class FunctionReturnsTest(unittest.TestCase):
    def test_part_of_self(self) -> None:
        source = _method("return self.items[0]")
        self.assertEqual(
            _ownership(source).returns, Returns((SELF.inside().inside(),), Binds.INSTANCE)
        )

    def test_new_values_and_generators_have_none(self) -> None:
        for body in ("return [1]", "yield self.a", "return", "pass", "return self.a or []"):
            self.assertIsNone(_ownership(_method(body)).returns, body)
        self.assertIsNone(_ownership("async def f(x):\n    return x\n").returns)

    def test_nested_returns_are_not_the_function_s(self) -> None:
        source = "def f(x):\n    def g():\n        return x\n    return g\n"
        self.assertIsNone(_ownership(source).returns)

    def test_plain_function_binds_by_position(self) -> None:
        source = "def f(a, b):\n    return b\n"
        self.assertEqual(_ownership(source).returns, Returns((Owner(Parameter("b", 1)),)))


class CallResultTest(unittest.TestCase):
    def test_is_call_result_only_for_a_project_call_result(self) -> None:
        result = Owner(Result("app.make", Operands()))
        self.assertTrue(is_call_result(result))
        self.assertFalse(is_call_result(Owner(Parameter("x", 0))))
        self.assertFalse(is_call_result(OWN))
        self.assertFalse(is_call_result(None))


if __name__ == "__main__":
    unittest.main()
