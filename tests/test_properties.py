import unittest
from types import MappingProxyType
from typing import Final

from strictpy.semantic.facts import (
    AnyT,
    ClassFacts,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeRef,
    TypeVarT,
    UnionT,
    Variable,
)
from strictpy.semantic.properties import TypeJudge

INT: Final = NamedT("builtins.int")
STR: Final = NamedT("builtins.str")


def class_facts(fullname: str, **overrides: object) -> ClassFacts:
    values: dict[str, object] = {
        "fullname": fullname,
        "module": fullname.rsplit(".", 1)[0],
        "ancestors": (fullname, "builtins.object"),
        "is_protocol": False,
        "is_enum": False,
        "is_final": False,
        "is_abstract": False,
        "is_exception": False,
        "is_named_tuple": False,
        "is_newtype": False,
        "frozen_record": None,
        "fields": (),
        "class_attributes": (),
    }
    values.update(overrides)
    return ClassFacts(**values)  # type: ignore[arg-type]


CLASSES: Final = MappingProxyType(
    {
        "app.Item": class_facts(
            "app.Item",
            frozen_record=True,
            fields=(Variable("name", STR, is_final=False), Variable("count", INT, is_final=False)),
        ),
        "app.Bag": class_facts(
            "app.Bag",
            frozen_record=True,
            fields=(Variable("items", NamedT("builtins.list", (INT,)), is_final=False),),
        ),
        "app.Node": class_facts(
            "app.Node",
            frozen_record=True,
            fields=(Variable("next", UnionT((NamedT("app.Node"), NoneT())), is_final=False),),
        ),
        "app.Draft": class_facts("app.Draft", frozen_record=False),
        "app.Color": class_facts("app.Color", is_enum=True),
        "app.Service": class_facts("app.Service"),
        "lib.Thing": class_facts("lib.Thing"),
        "lib.Cents": class_facts(
            "lib.Cents", ancestors=("lib.Cents", "lib.Money", "builtins.object")
        ),
        "app.UserId": class_facts(
            "app.UserId", is_newtype=True, ancestors=("app.UserId", "builtins.int")
        ),
        "app.Holder": class_facts(
            "app.Holder",
            frozen_record=True,
            fields=(Variable("bag", NamedT("app.Bag"), is_final=False),),
        ),
        "app.Model": class_facts("app.Model", is_model=True),  # config not resolved
        "lib.Iter": class_facts("lib.Iter", is_protocol=True),
        "web.SubRouter": class_facts(
            "web.SubRouter", ancestors=("web.SubRouter", "web.Router", "builtins.object")
        ),
    }
)

JUDGE: Final = TypeJudge(
    CLASSES,
    extra_immutable=frozenset({"lib.Money"}),
    first_party=frozenset({"app"}),
    framework_globals=frozenset({"web.Router"}),
)


def reason(t: TypeRef, **lenience: bool) -> str | None:
    return JUDGE.mutable_reason(t, **lenience)


class MutableReasonTest(unittest.TestCase):
    def test_mutable_reason_scalars_and_literals_none(self) -> None:
        for t in (INT, STR, NoneT(), LiteralT("builtins.int"), TypeVarT("T")):
            self.assertIsNone(reason(t), t)

    def test_mutable_reason_container_itself_needs_no_reason(self) -> None:
        self.assertEqual(reason(NamedT("builtins.list", (INT,))), "")
        self.assertEqual(reason(NamedT("builtins.dict", (STR, INT))), "")

    def test_mutable_reason_nested_container_named(self) -> None:
        self.assertIsNone(reason(TupleT((INT,), variadic=True)))
        nested = TupleT((NamedT("builtins.list", (INT,)),), variadic=True)
        self.assertEqual(reason(nested), "`list[int]` can be changed in place")

    def test_mutable_reason_any_is_unknown_not_mutable(self) -> None:
        self.assertIsNone(reason(AnyT()))
        self.assertIsNone(reason(NamedT("builtins.frozenset", (AnyT(),))))
        self.assertEqual(reason(NamedT("builtins.list", (AnyT(),))), "")

    def test_mutable_reason_frozen_class_names_the_field(self) -> None:
        self.assertIsNone(reason(NamedT("app.Item")))
        self.assertIsNone(reason(NamedT("app.Node")))
        self.assertEqual(
            reason(NamedT("app.Bag")),
            "`Bag.items` has type `list[int]`, which can be changed in place",
        )
        holder = NamedT("app.Holder")
        self.assertEqual(reason(holder), reason(NamedT("app.Bag")))  # the deepest field

    def test_mutable_reason_other_classes(self) -> None:
        for name in ("app.Color", "app.UserId", "lib.Money", "lib.Cents", "app.Model"):
            self.assertIsNone(reason(NamedT(name)), name)
        self.assertEqual(reason(NamedT("app.Draft")), "`Draft` is not frozen")
        self.assertEqual(reason(NamedT("app.Service")), "`Service` is not a frozen value class")
        self.assertEqual(reason(NamedT("lib.Iter")), "`Iter` holds state")
        self.assertEqual(
            reason(NamedT("unknown.Class")),
            "`Class` is not known to be immutable; if it is, list it in `immutable_types`",
        )

    def test_mutable_reason_read_only_views_pass_only_when_asked(self) -> None:
        view = NamedT("typing.Sequence", (INT,))
        self.assertEqual(reason(view), "`Sequence[int]` is read-only, but not immutable")
        self.assertIsNone(reason(view, read_only_ok=True))
        bags = NamedT("typing.Sequence", (NamedT("app.Bag"),))
        self.assertIsNotNone(reason(bags, read_only_ok=True))
        self.assertIsNone(reason(NamedT("builtins.object"), read_only_ok=True))

    def test_mutable_reason_framework_globals_pass_only_when_asked(self) -> None:
        routers = TupleT((NamedT("web.Router"), NamedT("web.SubRouter")), variadic=False)
        self.assertIsNotNone(reason(routers))
        self.assertIsNone(reason(routers, framework_ok=True))
        self.assertIsNone(reason(NamedT("logging.Logger"), framework_ok=True))
        self.assertFalse(JUDGE.is_framework_global(TupleT((INT,), variadic=False)))


LIFETIME: Final = frozenset({"__enter__", "__exit__", "close"})
RESOURCE_JUDGE: Final = TypeJudge(
    MappingProxyType(
        {
            "db.Cursor": class_facts("db.Cursor", methods=LIFETIME),
            "db.ServerCursor": class_facts(
                "db.ServerCursor",
                ancestors=("db.ServerCursor", "db.ServerMixin", "db.Cursor", "builtins.object"),
                methods=LIFETIME,
            ),
            "db.File": class_facts("db.File", methods=LIFETIME),
            "db.Lock": class_facts("db.Lock", methods=frozenset({"__exit__", "release"})),
            "sqlite3.Connection": class_facts("sqlite3.Connection", methods=LIFETIME),
        }
    ),
    extra_immutable=frozenset(),
    first_party=frozenset(),
    not_resources=frozenset({"db.Cursor"}),
    resources=frozenset({"db.ServerMixin"}),
)


class ResourceTest(unittest.TestCase):
    def test_is_resource_needs_exit_and_close(self) -> None:
        self.assertTrue(RESOURCE_JUDGE.is_resource(NamedT("db.File")))
        self.assertFalse(RESOURCE_JUDGE.is_resource(NamedT("db.Lock")))
        self.assertFalse(RESOURCE_JUDGE.is_resource(NamedT("unknown.Thing")))
        self.assertFalse(RESOURCE_JUDGE.is_resource(INT))

    def test_is_resource_nearest_listed_class_decides(self) -> None:
        self.assertFalse(RESOURCE_JUDGE.is_resource(NamedT("db.Cursor")))
        self.assertTrue(RESOURCE_JUDGE.is_resource(NamedT("db.ServerCursor")))

    def test_is_resource_unions_and_other_shapes(self) -> None:
        file = NamedT("db.File")
        self.assertTrue(RESOURCE_JUDGE.is_resource(UnionT((file, NoneT()))))
        self.assertFalse(RESOURCE_JUDGE.is_resource(UnionT((file, INT))))
        self.assertFalse(RESOURCE_JUDGE.is_resource(UnionT((NoneT(),))))
        self.assertFalse(RESOURCE_JUDGE.is_resource(TupleT((file,), variadic=False)))

    def test_with_leaves_open_only_for_sqlite_connections(self) -> None:
        self.assertTrue(RESOURCE_JUDGE.with_leaves_open(NamedT("sqlite3.Connection")))
        self.assertFalse(RESOURCE_JUDGE.with_leaves_open(NamedT("db.File")))
        self.assertFalse(RESOURCE_JUDGE.with_leaves_open(NoneT()))


class ClosedTypeTest(unittest.TestCase):
    def test_is_closed_enums_literals_and_unions(self) -> None:
        self.assertTrue(JUDGE.is_closed(NamedT("app.Color")))
        self.assertTrue(JUDGE.is_closed(NamedT("builtins.bool")))
        self.assertTrue(JUDGE.is_closed(UnionT((LiteralT("builtins.str"), NoneT()))))
        self.assertTrue(JUDGE.is_closed(UnionT((NamedT("app.Item"), NamedT("app.Bag")))))

    def test_is_closed_open_types_false(self) -> None:
        self.assertFalse(JUDGE.is_closed(INT))
        self.assertFalse(JUDGE.is_closed(NamedT("lib.Thing")))
        self.assertFalse(JUDGE.is_closed(UnionT((NamedT("app.Item"), INT))))


if __name__ == "__main__":
    unittest.main()
