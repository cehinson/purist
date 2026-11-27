import textwrap
import unittest
from types import MappingProxyType
from typing import Final

from strictpy.check import Source, check_sources, resolve_models
from strictpy.semantic.facts import ClassFacts, TypeFacts
from tests.support import DEFAULT_CONFIG

MODELS: Final = """
from pydantic import BaseModel, ConfigDict
from app.elsewhere import THEIR_CONFIG

STRICT = ConfigDict(frozen=True, extra="forbid")
LOOSE = ConfigDict(extra="ignore")

class Frozen(BaseModel):
    model_config = STRICT

class Inline(BaseModel):
    model_config = ConfigDict(frozen=True)

class Mutable(BaseModel):
    model_config = LOOSE

class Default(BaseModel):
    x: int

class Unresolvable(BaseModel):
    model_config = THEIR_CONFIG
"""


def model(
    name: str, *ancestors: str, frozen: bool | None = None, ref: str | None = None
) -> ClassFacts:
    return ClassFacts(
        fullname=name,
        module="app.models",
        ancestors=(name, *ancestors, "pydantic.main.BaseModel", "builtins.object"),
        is_protocol=False,
        is_enum=False,
        is_final=False,
        is_abstract=False,
        is_exception=False,
        is_named_tuple=False,
        is_newtype=False,
        frozen_record=frozen,
        fields=(),
        class_attributes=(),
        is_model=True,
        config_ref=ref,
    )


class PydanticSyntaxTest(unittest.TestCase):
    def test_imm002_named_configs_resolved_through_the_index(self) -> None:
        source = Source(
            "app/shell.py",
            "app.shell",
            is_package=False,
            is_core_test=False,
            text=textwrap.dedent(MODELS),
        )
        found = check_sources((source,), DEFAULT_CONFIG)
        flagged = sorted(d.what for d in found if d.rule_id == "IMM002")
        self.assertEqual(flagged, ["`Default` is not frozen", "`Mutable` is not frozen"])


class ResolveModelsTest(unittest.TestCase):
    def test_resolve_models_named_inherited_and_unknown_configs(self) -> None:
        classes = {
            "app.models.Base": model("app.models.Base", ref="app.config.STRICT"),
            "app.models.Child": model("app.models.Child", "app.models.Base"),
            "app.models.Loose": model("app.models.Loose", ref="app.config.LOOSE"),
            "app.models.Plain": model("app.models.Plain"),
            "app.models.Theirs": model("app.models.Theirs", ref="lib.CONFIG"),
            "app.models.Literal": model("app.models.Literal", frozen=True),
        }
        facts = TypeFacts(MappingProxyType({}), MappingProxyType(classes), ())
        configs = {"app.config.STRICT": True, "app.config.LOOSE": False}
        resolved = resolve_models(facts, configs).classes
        self.assertIs(resolved["app.models.Base"].frozen_record, True)
        self.assertIs(resolved["app.models.Child"].frozen_record, True)
        self.assertIs(resolved["app.models.Loose"].frozen_record, False)
        self.assertIs(resolved["app.models.Plain"].frozen_record, False)
        self.assertIsNone(resolved["app.models.Theirs"].frozen_record)
        self.assertIs(resolved["app.models.Literal"].frozen_record, True)
        self.assertFalse(resolved["app.models.Base"].is_service)


if __name__ == "__main__":
    unittest.main()
