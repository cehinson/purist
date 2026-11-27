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
    }
)

JUDGE: Final = TypeJudge(
    CLASSES,
    extra_immutable=frozenset({"lib.Money"}),
    first_party=frozenset({"app"}),
)


class DeepImmutabilityTest(unittest.TestCase):
    def test_is_deeply_immutable_scalars_and_literals_true(self) -> None:
        for t in (INT, STR, NoneT(), LiteralT("builtins.int"), TypeVarT("T")):
            self.assertTrue(JUDGE.is_deeply_immutable(t), t)

    def test_is_deeply_immutable_mutable_containers_false(self) -> None:
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("builtins.list", (INT,))))
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("builtins.dict", (STR, INT))))

    def test_is_deeply_immutable_checks_nested_arguments(self) -> None:
        self.assertTrue(JUDGE.is_deeply_immutable(TupleT((INT,), variadic=True)))
        self.assertFalse(
            JUDGE.is_deeply_immutable(TupleT((NamedT("builtins.list", (INT,)),), variadic=True))
        )
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("builtins.frozenset", (AnyT(),))))

    def test_is_deeply_immutable_frozen_classes_follow_fields(self) -> None:
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("app.Item")))
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("app.Bag")))
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("app.Node")))

    def test_is_deeply_immutable_other_classes(self) -> None:
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("app.Color")))
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("app.UserId")))
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("lib.Money")))
        self.assertTrue(JUDGE.is_deeply_immutable(NamedT("lib.Cents")))
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("app.Draft")))
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("app.Service")))
        self.assertFalse(JUDGE.is_deeply_immutable(NamedT("unknown.Class")))
        self.assertFalse(JUDGE.is_deeply_immutable(AnyT()))

    def test_read_only_views_allowed_only_when_asked(self) -> None:
        view = NamedT("typing.Sequence", (INT,))
        self.assertFalse(JUDGE.is_deeply_immutable(view))
        self.assertTrue(JUDGE.is_read_only(view))
        self.assertFalse(JUDGE.is_read_only(NamedT("typing.Sequence", (NamedT("app.Bag"),))))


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
