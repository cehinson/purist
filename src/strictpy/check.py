"""Check a set of source files. Core: sources and type facts in, diagnostics out."""

import ast
import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from strictpy.catalog import KNOWN_IDS
from strictpy.config.model import PURE_ZONES, Config, ProjectKind, Zone, zone_of
from strictpy.model.diagnostics import Diagnostic, sort_key
from strictpy.semantic.allowlist import EMPTY_ALLOWLIST, Allowlist
from strictpy.semantic.facts import ClassFacts, TypeFacts
from strictpy.semantic.modules import AMBIENT_MODULES, EFFECT_MODULES
from strictpy.semantic.properties import TypeJudge
from strictpy.semantic.purity import (
    CONSTRUCTORS,
    FunctionNode,
    IoPath,
    PurityTable,
    blocking_functions,
    infer_purity,
    io_functions,
    methods_changing_self,
    with_receiver_effects,
)
from strictpy.semantic.view import SemanticView
from strictpy.suppress.baseline import Located
from strictpy.suppress.comments import apply_suppressions, parse_suppressions
from strictpy.syntax.callgraph import function_nodes
from strictpy.syntax.classes import class_entries, config_constants
from strictpy.syntax.context import FileContext, build_context
from strictpy.syntax.engine import SyntaxRule, parse_source, run_syntax_rules
from strictpy.syntax.index import build_index
from strictpy.syntax.rules import ALL_RULES


@final
@dataclass(frozen=True, slots=True)
class Source:
    """One file to check."""

    path: str
    """Path relative to the project root, as shown in diagnostics."""
    module: str
    is_package: bool
    is_core_test: bool
    text: str
    is_test: bool = False


def check_sources(
    sources: tuple[Source, ...],
    config: Config,
    facts: TypeFacts | None = None,
    rules: tuple[SyntaxRule, ...] = ALL_RULES,
    allowlist: Allowlist = EMPTY_ALLOWLIST,
) -> tuple[Diagnostic, ...]:
    """All diagnostics for the given files, after suppressions.

    Without `facts`, only syntax-level rules run. With them, the call graph of all typed
    files is built first, so purity rules see every function being checked.
    """
    parsed = tuple((source, parse_source(source.text, source.path)) for source in sources)
    failures = tuple(result for _, result in parsed if isinstance(result, Diagnostic))
    contexts = tuple(
        (source, _context(source, tree, config))
        for source, tree in parsed
        if isinstance(tree, ast.Module)
    )
    index = build_index(
        (entry for _, ctx in contexts for entry in class_entries(ctx)),
        (constant for _, ctx in contexts for constant in config_constants(ctx)),
    )
    resolved = None if facts is None else resolve_models(facts, index.frozen_configs)
    judge = type_judge(sources, config, resolved)
    typed = tuple(
        (
            source,
            dataclasses.replace(
                ctx, index=index, semantic=semantic_view(ctx.module, resolved, judge)
            ),
        )
        for source, ctx in contexts
    )
    zoned = tuple((ctx.zone, node) for _, ctx in typed for node in function_nodes(ctx))
    changing = methods_changing_self(node for _, node in zoned)
    nodes = with_receiver_effects((node for _, node in zoned), changing)
    graph = tuple((zone, node) for (zone, _), node in zip(zoned, nodes, strict=True))
    purity = _purity(graph, allowlist, judge.first_party)
    ambient = dataclasses.replace(
        allowlist, prefixes=(*allowlist.prefixes, *(f"{m}." for m in sorted(AMBIENT_MODULES)))
    )
    purity = dataclasses.replace(purity, ambient=_purity(graph, ambient, judge.first_party))
    io_modules = EFFECT_MODULES | config.io_modules
    io = io_functions((node for _, node in graph), allowlist, judge.first_party, io_modules)
    blocking = blocking_functions((node for _, node in graph), allowlist, judge.first_party)
    acting = _acting(node for _, node in graph)
    purity = dataclasses.replace(purity, io=io, blocking=blocking, acting=acting, changing=changing)
    judge = dataclasses.replace(
        judge, does_io=_classes_doing_io(graph, io)
    ).with_service_interfaces()
    found = tuple(
        diagnostic
        for source, ctx in typed
        for diagnostic in apply_suppressions(
            run_syntax_rules(_with_purity(ctx, purity, judge), rules),
            parse_suppressions(source.text, source.path),
            KNOWN_IDS,
        )
        if diagnostic.rule_id not in config.disable
    )
    type_errors = () if facts is None or "MYPY" in config.disable else facts.type_errors
    return tuple(sorted((*failures, *type_errors, *found), key=sort_key))


def imported_tops(sources: tuple[Source, ...]) -> frozenset[str]:
    """The top-level packages the files import by absolute name."""
    found: set[str] = set()
    for source in sources:
        tree = parse_source(source.text, source.path)
        if isinstance(tree, Diagnostic):
            continue
        for node in ast.walk(tree):
            match node:
                case ast.Import(names=aliases):
                    found.update(alias.name.split(".", maxsplit=1)[0] for alias in aliases)
                case ast.ImportFrom(module=str(module), level=0):
                    found.add(module.split(".", maxsplit=1)[0])
                case _:
                    pass
    return frozenset(found)


def with_line_text(
    diagnostics: tuple[Diagnostic, ...], sources: tuple[Source, ...]
) -> tuple[Located, ...]:
    """Pair each diagnostic with its source line, for baseline fingerprints."""
    lines = {source.path: source.text.splitlines() for source in sources}
    return tuple(
        (diagnostic, _line(lines.get(diagnostic.span.path, ()), diagnostic.span.line))
        for diagnostic in diagnostics
    )


def _line(lines: Sequence[str], number: int) -> str:
    return lines[number - 1] if 0 < number <= len(lines) else ""


def type_judge(sources: tuple[Source, ...], config: Config, facts: TypeFacts | None) -> TypeJudge:
    first_party = config.first_party | frozenset(
        source.module.split(".", maxsplit=1)[0] for source in sources
    )
    classes = MappingProxyType({}) if facts is None else facts.classes
    return TypeJudge(
        classes,
        extra_immutable=config.immutable_types,
        first_party=first_party,
        framework_globals=config.framework_globals,
        not_resources=config.not_resources,
        resources=config.resources,
        closed_world=config.kind is ProjectKind.APPLICATION,
    )


def resolve_models(facts: TypeFacts, configs: Mapping[str, bool]) -> TypeFacts:
    """Settle whether each pydantic model is frozen, using the project's config constants.

    A model's own config wins, then its nearest model base's. With no config anywhere a
    model is mutable, as in pydantic. A config strictpy can't resolve stays unknown.
    """
    classes = facts.classes
    settled = {
        name: dataclasses.replace(info, frozen_record=_model_frozen(info, classes, configs))
        for name, info in classes.items()
        if info.is_model
    }
    return dataclasses.replace(facts, classes=MappingProxyType({**classes, **settled}))


def _model_frozen(
    info: ClassFacts, classes: Mapping[str, ClassFacts], configs: Mapping[str, bool]
) -> bool | None:
    for ancestor in info.ancestors:
        current = classes.get(ancestor)
        if current is None or not current.is_model:
            continue
        if current.frozen_record is not None:
            return current.frozen_record
        if current.config_ref is not None:
            return configs.get(current.config_ref)
    return False


def _purity(
    graph: tuple[tuple[Zone, FunctionNode], ...], allowlist: Allowlist, first_party: frozenset[str]
) -> PurityTable:
    return PurityTable(
        verdicts=infer_purity((node for _, node in graph), allowlist, first_party),
        allowlist=allowlist,
        first_party=first_party,
        pure_zone_functions=frozenset(node.fullname for zone, node in graph if zone in PURE_ZONES),
    )


def _acting(nodes: Iterable[FunctionNode]) -> frozenset[str]:
    """The functions that raise or change outside state (`FunctionNode.acts`), themselves
    or through a callee: a check that calls the helper that raises is a check too. What a
    constructor changes is the object it builds, so calling one doesn't spread."""
    functions = tuple(nodes)
    found = {
        node.fullname
        for node in functions
        if node.acts and not node.fullname.endswith(CONSTRUCTORS)
    }
    grown = True
    while grown:
        before = len(found)
        found |= {
            node.fullname for node in functions if any(call.callee in found for call in node.calls)
        }
        grown = len(found) != before
    return frozenset(found)


def _classes_doing_io(
    graph: tuple[tuple[Zone, FunctionNode], ...], io: Mapping[str, IoPath]
) -> MappingProxyType[str, str]:
    """Each class with an API method that does I/O, and the clearest reason: `__init__`'s
    if it does I/O, else the method with the shortest chain."""
    best: dict[str, tuple[tuple[bool, int, str], IoPath]] = {}
    for _, node in graph:
        path = io.get(node.fullname)
        if path is None or not node.is_instance_method or not _api(node):
            continue
        owner, _, name = node.fullname.rpartition(".")
        rank = (name != "__init__", len(path.names), name)
        if owner not in best or rank < best[owner][0]:
            best[owner] = (rank, path)
    return MappingProxyType({owner: path.shown() for owner, (_, path) in best.items()})


def _api(node: FunctionNode) -> bool:
    """A method callers use: public, or `__init__`/`__call__`. Other hooks (`__setstate__`,
    `_repr_mimebundle_`) and private helpers count only through the methods that call them."""
    name = node.fullname.rpartition(".")[2]
    return not name.startswith("_") or name in {"__init__", "__call__"}


def _with_purity(ctx: FileContext, purity: PurityTable, judge: TypeJudge) -> FileContext:
    """The context with the call graph's results: purity verdicts, and the judge that knows
    which classes do I/O."""
    if ctx.semantic is None:
        return ctx
    semantic = dataclasses.replace(ctx.semantic, purity=purity, judge=judge)
    return dataclasses.replace(ctx, semantic=semantic)


def semantic_view(module: str, facts: TypeFacts | None, judge: TypeJudge) -> SemanticView | None:
    types = None if facts is None else facts.modules.get(module)
    return None if types is None else SemanticView(types, judge)


def source_zone(source: Source, config: Config) -> Zone:
    """The file's zone. A test suite's `conftest.py` is its composition root: pytest wires
    fixtures and registers settings there."""
    if source.is_test and source.module.rsplit(".", 1)[-1] == "conftest":
        return Zone.ROOT
    return zone_of(source.module, config)


def _context(source: Source, tree: ast.Module, config: Config) -> FileContext:
    return dataclasses.replace(
        build_context(
            tree,
            path=source.path,
            module=source.module,
            is_package=source.is_package,
            config=config,
            zone=source_zone(source, config),
            is_core_test=source.is_core_test,
        ),
        is_test=source.is_test,
    )
