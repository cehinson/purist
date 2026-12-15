"""Check a set of source files. Core: sources and type facts in, diagnostics out."""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.catalog import KNOWN_IDS
from purist.config import PURE_ZONES, Config, ProjectKind, Zone, zone_of
from purist.model import Diagnostic, root_causes, sort_key, source_lines
from purist.semantic import (
    EFFECT_MODULES,
    EMPTY_ALLOWLIST,
    PATH_IO,
    Allowlist,
    ClassFacts,
    Construction,
    Domain,
    FieldValues,
    FunctionNode,
    IoPath,
    NoneT,
    Param,
    Picker,
    PurityTable,
    SemanticView,
    Signature,
    Threshold,
    TypeFacts,
    TypeJudge,
    UnionT,
    Value,
    build_purity_table,
)
from purist.suppress import Located, apply_suppressions, parse_suppressions
from purist.syntax import (
    ALL_RULES,
    FileContext,
    ProjectIndex,
    SyntaxRule,
    WriteReader,
    build_context,
    build_index,
    callees,
    class_entries,
    code_tests,
    collect_field_values,
    config_constants,
    function_nodes,
    module_constants,
    numeric_uses,
    outside_uses,
    overriding_names,
    package_entry,
    parse_source,
    registered_names,
    run_syntax_rules,
    string_tests,
    threshold_sites,
    unchecked_rule_ids,
    with_scopes,
    written_names,
)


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


def check_sources(  # noqa: PLR0913
    sources: tuple[Source, ...],
    config: Config,
    facts: TypeFacts | None = None,
    rules: tuple[SyntaxRule, ...] = ALL_RULES,
    allowlist: Allowlist = EMPTY_ALLOWLIST,
    *,
    whole_project: bool = True,
) -> tuple[Diagnostic, ...]:
    """All diagnostics for the given files, after suppressions.

    Without `facts`, only syntax rules run. `whole_project` is False when only some paths
    are checked, so rules that need every file don't run.
    """
    analysis = analyze_sources(sources, config, facts, allowlist, whole_project=whole_project)
    return check_analysis(analysis, config, rules)


def check_analysis(
    analysis: Analysis,
    config: Config,
    rules: tuple[SyntaxRule, ...] = ALL_RULES,
) -> tuple[Diagnostic, ...]:
    """The diagnostics for analyzed files, after suppressions."""
    found = tuple(
        diagnostic
        for source, ctx in analysis.files
        for diagnostic in apply_suppressions(
            run_syntax_rules(ctx, rules),
            parse_suppressions(source.text, source.path),
            KNOWN_IDS,
            unchecked_rule_ids(ctx, rules),
        )
        if diagnostic.rule_id not in config.disable
    )
    return tuple(sorted(root_causes((*analysis.failures, *found)), key=sort_key))


@final
@dataclass(frozen=True, slots=True)
class Analysis:
    """The files, parsed and with everything the rules ask about the project."""

    files: tuple[tuple[Source, FileContext], ...]
    failures: tuple[Diagnostic, ...]
    """Files that don't parse."""
    purity: PurityTable
    functions: tuple[tuple[str, FunctionNode], ...] = ()
    """Each function in the call graph, with the module that defines it."""

    def untyped_calls(self) -> UntypedCalls:
        """How many calls in typed files have no known target, and where most are."""
        calls = tuple((module, call) for module, node in self.functions for call in node.calls)
        by_module: dict[str, int] = {}
        for module, call in calls:
            if call.callee is None:
                by_module[module] = by_module.get(module, 0) + 1
        ranked = sorted(by_module.items(), key=lambda item: (-item[1], item[0]))
        return UntypedCalls(len(calls), sum(by_module.values()), tuple(ranked))


@final
@dataclass(frozen=True, slots=True)
class UntypedCalls:
    """Calls the type tier couldn't follow: rules that need types skip them."""

    total: int
    untyped: int
    by_module: tuple[tuple[str, int], ...]
    """Modules with untyped calls, most first."""

    @property
    def share(self) -> float:
        return self.untyped / self.total if self.total else 0.0


def analyze_sources(  # noqa: PLR0913
    sources: tuple[Source, ...],
    config: Config,
    facts: TypeFacts | None = None,
    allowlist: Allowlist = EMPTY_ALLOWLIST,
    *,
    whole_project: bool = True,
    others: tuple[Source, ...] = (),
) -> Analysis:
    """Parse the files and work out the project's facts: classes, types, the call graph,
    which `str` fields are compared with literals, and what each field is set to. `others`
    are the project's files that aren't checked, read only for the attributes they set."""
    parsed = tuple((source, parse_source(source.text, source.path)) for source in sources)
    failures = tuple(result for _, result in parsed if isinstance(result, Diagnostic))
    contexts = tuple(
        (source, dataclasses.replace(_context(source, tree, config), whole_project=whole_project))
        for source, tree in parsed
        if isinstance(tree, ast.Module)
    )
    index = build_index(
        (entry for _, ctx in contexts for entry in class_entries(ctx)),
        (constant for _, ctx in contexts for constant in config_constants(ctx)),
        (name for _, ctx in contexts for name in registered_names(ctx)),
        (entry for _, ctx in contexts if (entry := package_entry(ctx)) is not None),
        (use for _, ctx in contexts for use in outside_uses(ctx)),
        (*(n for _, ctx in contexts for n in written_names(ctx)), *_set_by(others, config)),
    )
    resolved = None if facts is None else resolve_models(facts, index.frozen_configs)
    judge = dataclasses.replace(
        type_judge(sources, config, resolved), open_classes=index.registered
    )
    typed = tuple(
        (source, _typed_context(ctx, index, semantic_view(ctx.module, resolved, judge)))
        for source, ctx in contexts
    )
    located = tuple((ctx, node) for _, ctx in typed for node in function_nodes(ctx))
    zoned = tuple((ctx.zone, node) for ctx, node in located)
    nodes = tuple(node for _, node in zoned)
    purity = build_purity_table(
        nodes,
        allowlist,
        judge.first_party,
        io_modules=EFFECT_MODULES | PATH_IO | config.io_modules,
        pure_zone_functions=frozenset(n.fullname for zone, n in zoned if zone in PURE_ZONES),
    )
    judge = dataclasses.replace(
        judge, does_io=_classes_doing_io(nodes, purity.io)
    ).with_service_interfaces()
    compared: dict[str, set[str]] = {}
    for _, ctx in typed:
        for field, literal in string_tests(ctx):
            compared.setdefault(field, set()).add(literal)
    typed_contexts = tuple(ctx for _, ctx in typed)
    constants = MappingProxyType(
        {name: value for ctx in typed_contexts for name, value in module_constants(ctx)}
    )
    project = _ProjectFacts(
        purity,
        judge,
        MappingProxyType({k: frozenset(v) for k, v in compared.items()}),
        tuple(picker for _, ctx in typed for picker in _pickers(ctx, judge)),
        _field_values(typed_contexts, judge, config, constants),
        constants=MappingProxyType(constants),
    )
    # Decisions read field values and constants, so these come once those are known.
    project = dataclasses.replace(
        project,
        thresholds=_thresholds(typed_contexts, project),
        int_codes=_int_codes(typed_contexts, project),
        constructions=_constructions(typed_contexts, judge),
    )
    return Analysis(
        files=tuple((source, project.add_to(ctx)) for source, ctx in typed),
        failures=failures,
        purity=purity,
        functions=tuple((ctx.module, node) for ctx, node in located),
    )


def _set_by(others: tuple[Source, ...], config: Config) -> frozenset[str]:
    """Attribute names files that aren't checked may set. Types show which class overrides
    which only in checked files, so here every subclass counts."""
    parsed = ((source, parse_source(source.text, source.path)) for source in others)
    contexts = (_context(s, tree, config) for s, tree in parsed if isinstance(tree, ast.Module))
    return frozenset(n for ctx in contexts for n in written_names(ctx) | overriding_names(ctx))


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
    lines = {source.path: source_lines(source.text) for source in sources}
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
    """Settle whether each pydantic model is frozen: its own config, else its nearest model
    base's, else mutable as in pydantic. A config purist can't resolve stays unknown."""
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


def _classes_doing_io(
    nodes: tuple[FunctionNode, ...], io: Mapping[str, IoPath]
) -> MappingProxyType[str, str]:
    """Each class with an API method that does I/O, and the clearest reason: `__init__`'s
    if it does I/O, else the method with the shortest chain."""
    best: dict[str, tuple[tuple[bool, int, str], IoPath]] = {}
    for node in nodes:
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


def _typed_context(
    ctx: FileContext, index: ProjectIndex, semantic: SemanticView | None
) -> FileContext:
    """The context with the project index and, when the type tier runs, the file's types
    and each function's scope, which typed rules ask about at every call."""
    with_index = dataclasses.replace(ctx, index=index, semantic=semantic)
    return with_index if semantic is None else with_scopes(with_index)


@final
@dataclass(frozen=True, slots=True)
class _ProjectFacts:
    """What is known only once every file has been seen."""

    purity: PurityTable
    judge: TypeJudge
    """Knows which classes do I/O."""
    string_tests: MappingProxyType[str, frozenset[str]]
    pickers: tuple[Picker, ...]
    field_values: MappingProxyType[str, FieldValues]
    thresholds: MappingProxyType[str, tuple[Threshold, ...]] = MappingProxyType({})
    int_codes: frozenset[str] = frozenset()
    constructions: MappingProxyType[str, tuple[Construction, ...]] = MappingProxyType({})
    constants: MappingProxyType[str, Value] = MappingProxyType({})

    def add_to(self, ctx: FileContext) -> FileContext:
        if ctx.semantic is None:
            return ctx
        semantic = dataclasses.replace(
            ctx.semantic,
            purity=self.purity,
            judge=self.judge,
            string_tests=self.string_tests,
            pickers=self.pickers,
            field_values=self.field_values,
            thresholds=self.thresholds,
            int_codes=self.int_codes,
            constructions=self.constructions,
            constants=self.constants,
        )
        return dataclasses.replace(ctx, semantic=semantic)


def _field_values(
    contexts: tuple[FileContext, ...],
    judge: TypeJudge,
    config: Config,
    constants: MappingProxyType[str, Value],
) -> MappingProxyType[str, FieldValues]:
    """What the project writes into each field, outside its tests: test code builds
    objects with values made up for the test. In a library, its users write the fields of
    its public classes too."""
    typed = tuple(
        (ctx, dataclasses.replace(ctx.semantic, judge=judge))
        for ctx in contexts
        if ctx.semantic is not None and not ctx.is_test
    )
    functions = {
        callee.name: callee for ctx, view in typed for callee in callees(ctx, view, constants)
    }
    writes = (
        write
        for ctx, view in typed
        for write in WriteReader(ctx, view, constants, MappingProxyType(functions)).writes()
    )
    found = collect_field_values(writes)
    if config.kind is not ProjectKind.LIBRARY:
        return found
    return MappingProxyType(
        {
            name: dataclasses.replace(values, domain=values.domain.join(OPENED_BY_USERS))
            if _is_public(name)
            else values
            for name, values in found.items()
        }
    )


def _production(
    contexts: tuple[FileContext, ...], project: _ProjectFacts
) -> tuple[tuple[FileContext, SemanticView], ...]:
    """The files with types that aren't tests, with the project's facts, and their types:
    tests set and compare values to check them, not to decide anything."""
    found: list[tuple[FileContext, SemanticView]] = []
    for ctx in contexts:
        added = project.add_to(ctx)
        if added.semantic is not None and not ctx.is_test:
            found.append((added, added.semantic))
    return tuple(found)


def _thresholds(
    contexts: tuple[FileContext, ...], project: _ProjectFacts
) -> MappingProxyType[str, tuple[Threshold, ...]]:
    """Every comparison of each `int` field with a constant (CAS006)."""
    found: dict[str, list[Threshold]] = {}
    for ctx, view in _production(contexts, project):
        for field, threshold in threshold_sites(ctx, view):
            found.setdefault(field, []).append(threshold)
    return MappingProxyType({field: tuple(sites) for field, sites in found.items()})


def _constructions(
    contexts: tuple[FileContext, ...], judge: TypeJudge
) -> MappingProxyType[str, tuple[Construction, ...]]:
    found: dict[str, list[Construction]] = {}
    for ctx in contexts:
        if ctx.semantic is None or ctx.is_test:
            continue
        view = dataclasses.replace(ctx.semantic, judge=judge)
        for owner, construction in WriteReader(ctx, view, MappingProxyType({})).constructions():
            found.setdefault(owner, []).append(construction)
    return MappingProxyType({owner: tuple(calls) for owner, calls in found.items()})


def _int_codes(contexts: tuple[FileContext, ...], project: _ProjectFacts) -> frozenset[str]:
    """`int` fields that decisions compare with two or more integers, that the project
    sets only to integers it lists, and that nothing uses as a number."""
    typed = _production(contexts, project)
    compared = {field for ctx, _ in typed for field, _ in code_tests(ctx)}
    used = {field for ctx, view in typed for field in numeric_uses(ctx, view)}
    return frozenset(
        field
        for field in compared - used - project.thresholds.keys()
        if (values := project.field_values.get(field)) is not None
        and values.domain.is_closed
        and values.set_by_code
    )


OPENED_BY_USERS: Final = Domain(opened_by=("the library's users",))


def _is_public(location: str) -> bool:
    """A field of a public class, or a parameter of a public function."""
    name = location.split("(", 1)[0]
    return not any(part.startswith("_") for part in name.split("."))


def _pickers(ctx: FileContext, judge: TypeJudge) -> tuple[Picker, ...]:
    """The module's top-level functions that take a closed union and return some of its
    variants or None: `as_named(t: TypeRef) -> NamedT | None`."""
    if ctx.semantic is None:
        return ()
    found: list[Picker] = []
    for stmt in ctx.tree.body:
        if not isinstance(stmt, ast.FunctionDef):
            continue
        match ctx.semantic.signature(stmt):
            case Signature(
                params=[Param(type=UnionT(members=takes) as union)], returns=UnionT(members=returns)
            ) if NoneT() in returns and judge.is_closed(union):
                picks = frozenset(returns) - {NoneT()}
                if picks and picks < frozenset(takes):
                    found.append(Picker(f"{ctx.module}.{stmt.name}", frozenset(takes), picks))
            case Signature() | None:
                pass
    return tuple(found)


def semantic_view(module: str, facts: TypeFacts | None, judge: TypeJudge) -> SemanticView | None:
    types = None if facts is None else facts.modules.get(module)
    if facts is None or types is None:
        return None
    return SemanticView(types, judge, library_returns=facts.returns)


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
