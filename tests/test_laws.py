"""Property tests: laws the core logic must obey for any input."""

import ast
import tempfile
from collections import deque
from pathlib import Path
from random import Random
from types import MappingProxyType
from typing import Final

from hypothesis import given, settings
from hypothesis import strategies as st

from purist.check import Source, with_line_text
from purist.config.load import KNOWN_KEYS, parse_config
from purist.config.model import Config, ConfigError
from purist.fixes import apply_edits
from purist.io.baseline_file import Listed, read_recorded, write_baseline
from purist.model.diagnostics import Diagnostic, Edit, Span
from purist.model.lines import source_lines, split_lines
from purist.model.rules import is_selected
from purist.semantic.allowlist import build_allowlist
from purist.semantic.facts import (
    AnyT,
    CallableT,
    ClassFacts,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    Variable,
)
from purist.semantic.properties import TypeJudge
from purist.semantic.purity import (
    CallSite,
    Effect,
    FunctionNode,
    Impure,
    Pure,
    Unknown,
    infer_purity,
    reason_chain,
)
from purist.suppress.baseline import Entry, fingerprints, render, update
from purist.suppress.comments import parse_suppressions
from purist.suppress.diff import parse_unified_diff

SPAN: Final = Span("f.py", 1, 0, 1, 1)

# --- Purity: inference must agree with plain reachability -------------------------------

ALLOW: Final = build_allowlist(("lib.pure",))
FIRST_PARTY: Final = frozenset({"app"})
EXTERNAL: Final = MappingProxyType(
    {"lib.pure": "pure", "lib.effect": "impure", "app.missing": "unknown"}
)


@st.composite
def graphs(draw: st.DrawFn) -> tuple[FunctionNode, ...]:
    size = draw(st.integers(1, 7))
    names = [f"app.f{i}" for i in range(size)]
    targets = st.sampled_from([*names, *EXTERNAL, None])
    return tuple(
        FunctionNode(
            fullname=name,
            span=SPAN,
            effects=(Effect("effect", SPAN),)
            if draw(st.booleans()) and draw(st.booleans())
            else (),
            calls=tuple(
                CallSite(callee, str(callee), SPAN)
                for callee in draw(st.lists(targets, max_size=3))
            ),
        )
        for name in names
    )


def _oracle(name: str, nodes: dict[str, FunctionNode]) -> str:
    """Impure if anything reachable has an effect or impure call; else unknown; else pure."""
    seen: set[str] = set()
    queue = deque([name])
    unknown = False
    while queue:
        current = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        node = nodes[current]
        if node.effects:
            return "impure"
        for call in node.calls:
            if call.callee is None:
                unknown = True
            elif call.callee in nodes:
                queue.append(call.callee)
            elif EXTERNAL[call.callee] == "impure":
                return "impure"
            elif EXTERNAL[call.callee] == "unknown":
                unknown = True
    return "unknown" if unknown else "pure"


@settings(max_examples=300)
@given(graphs(), st.randoms())
def test_infer_purity_matches_reachability_in_any_order(
    nodes: tuple[FunctionNode, ...], random: Random
) -> None:
    shuffled = list(nodes)
    random.shuffle(shuffled)
    verdicts = infer_purity(shuffled, ALLOW, FIRST_PARTY)
    by_name = {node.fullname: node for node in nodes}
    kinds = {Pure: "pure", Impure: "impure", Unknown: "unknown"}
    for name in by_name:
        assert kinds[type(verdicts[name])] == _oracle(name, by_name), name
        assert reason_chain(name, verdicts).startswith(name.rsplit(".", 1)[-1])


# --- Type judgments --------------------------------------------------------------------

CLASSES: Final = MappingProxyType(
    {
        "app.Frozen": ClassFacts(
            "app.Frozen",
            "app",
            ("app.Frozen",),
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
            (Variable("n", NamedT("builtins.int"), False),),
            (),
        ),
        "app.Bag": ClassFacts(
            "app.Bag",
            "app",
            ("app.Bag",),
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
            (Variable("xs", NamedT("builtins.list", (NamedT("builtins.int"),)), False),),
            (),
        ),
    }
)
JUDGE: Final = TypeJudge(
    CLASSES, frozenset(), frozenset({"app"}), framework_globals=frozenset({"web.Router"})
)
LEAVES: Final = st.sampled_from(
    [
        AnyT(),
        NamedT("web.Router"),
        NamedT("builtins.int"),
        NamedT("builtins.str"),
        NamedT("builtins.list", (NamedT("builtins.int"),)),
        NamedT("builtins.dict"),
        NamedT("typing.Sequence", (NamedT("builtins.int"),)),
        NamedT("app.Frozen"),
        NamedT("app.Bag"),
        NamedT("unknown.Thing"),
        LiteralT("builtins.int"),
        NoneT(),
    ]
)
TYPES: Final = st.recursive(
    LEAVES,
    lambda inner: st.one_of(
        st.lists(inner, min_size=1, max_size=3).map(lambda xs: TupleT(tuple(xs), variadic=False)),
        inner.map(lambda x: TupleT((x,), variadic=True)),
        st.lists(inner, min_size=2, max_size=3).map(lambda xs: UnionT(tuple(xs))),
        inner.map(lambda x: NamedT("builtins.frozenset", (x,))),
    ),
    max_leaves=6,
)


def _immutable(t: TypeRef, *, read_only_ok: bool = False, framework_ok: bool = False) -> bool:
    return JUDGE.mutable_reason(t, read_only_ok=read_only_ok, framework_ok=framework_ok) is None


@given(TYPES)
def test_type_judge_laws(t: TypeRef) -> None:
    # Leniency only ever lets more types pass.
    if _immutable(t):
        assert _immutable(t, read_only_ok=True)
        assert _immutable(t, framework_ok=True)
    assert JUDGE.describe(t)
    # A reason names its culprit, except for a plain mutable container.
    reason = JUDGE.mutable_reason(t)
    assert reason is None or reason == "" or reason.startswith("`")
    match t:
        case TupleT(items=items) | UnionT(members=items):
            assert _immutable(t) == all(_immutable(i) for i in items)
        case (
            NamedT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            pass


# --- Diff parsing ----------------------------------------------------------------------


@given(st.dictionaries(st.sampled_from(["a.py", "src/b.py"]), st.sets(st.integers(1, 60))))
def test_parse_unified_diff_round_trips_changed_lines(changes: dict[str, set[int]]) -> None:
    text = ""
    for path, lines in changes.items():
        text += f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        for line in sorted(lines):
            text += f"@@ -{line} +{line} @@\n-old\n+new\n"
    parsed = parse_unified_diff(text, frozenset())
    for path, lines in changes.items():
        assert parsed.lines.get(path, frozenset()) == frozenset(lines)


# --- Baseline fingerprints -------------------------------------------------------------


@given(st.lists(st.text(max_size=20), min_size=1, max_size=6), st.integers(1, 100))
def test_fingerprints_ignore_line_numbers_and_stay_distinct(texts: list[str], shift: int) -> None:
    def located(offset: int) -> tuple[tuple[Diagnostic, str], ...]:
        return tuple(
            (Diagnostic("EFF001", Span("a.py", i + offset, 0, i + offset, 1), "w", "y", "f"), text)
            for i, text in enumerate(texts, start=1)
        )

    before, after = fingerprints(located(0)), fingerprints(located(shift))
    assert before == after
    assert len(set(before)) == len(before)


# --- Allowlist and suppressions --------------------------------------------------------

DOTTED: Final = st.lists(st.sampled_from(["a", "b", "c", "__init__"]), min_size=1, max_size=4).map(
    ".".join
)


@given(DOTTED, st.lists(DOTTED, max_size=4), st.lists(DOTTED, max_size=4))
def test_allowlist_matches_exact_names_and_prefixes(
    name: str, exact: list[str], prefixes: list[str]
) -> None:
    allowlist = build_allowlist((*exact, *(f"{p}.*" for p in prefixes)))
    candidates = (name, name.removesuffix(".__init__"))
    expected = any(c in exact or any(c.startswith(f"{p}.") for p in prefixes) for c in candidates)
    assert allowlist.allows(name) == expected


@given(st.text(max_size=80))
def test_parse_suppressions_any_comment_text_no_crash(comment: str) -> None:
    source = "x = 1  # " + comment.replace("\n", " ").replace("\r", " ") + "\n"
    parsed = parse_suppressions(source, "f.py")
    for suppression in parsed.suppressions:
        assert suppression.reason.strip()


# --- Lines: numbered as Python numbers them ----------------------------------------------

# Characters `str.splitlines` breaks at and Python doesn't: allowed in comments as they are.
NOT_BREAKS: Final = "\x0c\x1c\x1d\x1e\x85\u2028\u2029"
COMMENT_TEXT: Final = st.text(
    st.characters(codec="utf-8", exclude_characters="\r\n\x00") | st.sampled_from(NOT_BREAKS),
    max_size=8,
)
LINE_END: Final = st.sampled_from(["\n", "\r\n", "\r"])


ALLOW_EFF001: Final = '  # purist: allow[EFF001] reason="r"'


@st.composite
def commented_programs(draw: st.DrawFn, *, allowed: bool = False) -> str:
    """Assignments to names, each after a comment that may hold any character, joined
    with any line ending; with `allowed`, each assignment suppresses EFF001."""
    names = draw(st.lists(st.sampled_from(["a", "bé", "c_d", "ß"]), min_size=1, max_size=5))
    end = draw(LINE_END)
    allow = ALLOW_EFF001 if allowed else ""
    return "".join(f"#{draw(COMMENT_TEXT)}{end}{name} = 1{allow}{end}" for name in names)


@given(st.text(st.characters(codec="utf-8") | st.sampled_from("\r\n" + NOT_BREAKS)))
def test_split_lines_rejoins_and_breaks_only_at_line_ends(text: str) -> None:
    lines = split_lines(text)
    assert "".join(lines) == text
    for line in lines:
        body = line.removesuffix("\n").removesuffix("\r")
        assert "\n" not in body and "\r" not in body
    assert len(source_lines(text)) == len(lines) + (not lines or lines[-1][-1] in "\r\n")


def _names(text: str) -> list[ast.Name]:
    return [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Name)]


@given(commented_programs())
def test_source_lines_agree_with_ast_spans(text: str) -> None:
    lines = source_lines(text)
    for node in _names(text):
        assert node.end_col_offset is not None
        found = lines[node.lineno - 1].encode()[node.col_offset : node.end_col_offset]
        assert found.decode() == node.id


@given(commented_programs())
def test_apply_edits_at_ast_spans_changes_those_names(text: str) -> None:
    names = _names(text)
    edits = tuple(
        Edit(Span("f.py", n.lineno, n.col_offset, n.lineno, n.end_col_offset or 0), f"v{i}")
        for i, n in enumerate(names)
    )
    renamed = apply_edits(text, edits)
    assert [n.id for n in _names(renamed)] == [f"v{i}" for i in range(len(names))]
    assert renamed.count("#") == text.count("#")


@given(commented_programs(allowed=True))
def test_suppressions_are_found_on_their_own_line(text: str) -> None:
    found = [s.span.line for s in parse_suppressions(text, "f.py").suppressions]
    assert found == [n.lineno for n in _names(text)]


@given(commented_programs())
def test_fingerprints_read_the_line_ast_reports(text: str) -> None:
    source = Source("f.py", "f", is_package=False, is_core_test=False, text=text)
    names = _names(text)
    found = tuple(
        Diagnostic("EFF001", Span("f.py", n.lineno, 0, n.lineno, 1), "w", "y", "f") for n in names
    )
    lines = [line for _, line in with_line_text(found, (source,))]
    assert lines == [f"{n.id} = 1" for n in names]


# --- Baseline: nothing recorded is lost without being found fixed -----------------------

ENTRIES: Final = st.lists(
    st.builds(
        Entry,
        st.sampled_from(["EFF001", "MOD002", "MYPY"]),
        st.sampled_from(["a.py", "src/b.py"]),
        st.text(max_size=12),
        st.text("0123456789abcdef", min_size=4, max_size=4),
    ),
    max_size=8,
    unique_by=lambda e: e.fingerprint,
)


@given(current=ENTRIES, recorded=ENTRIES, data=st.data(), add=st.booleans())
def test_baseline_update_accounts_for_every_recorded_problem(
    *, current: list[Entry], recorded: list[Entry], data: st.DataObject, add: bool
) -> None:
    unchecked = tuple(
        data.draw(st.lists(st.sampled_from(recorded), unique=True)) if recorded else ()
    )
    existing = frozenset(e.fingerprint for e in recorded)
    result = update(tuple(current), existing, add=add, unchecked=unchecked)
    written = frozenset(e.fingerprint for e in result.entries)
    found = frozenset(e.fingerprint for e in current)
    assert len(written) == len(result.entries)  # no problem twice
    assert len(existing & written) + result.removed == len(existing)
    assert existing - written <= existing - found  # only a problem not found is dropped
    assert frozenset(e.fingerprint for e in unchecked) <= written
    assert written <= existing | (found if add else frozenset())
    assert (found <= written) is (add or found <= existing)
    assert frozenset(e.fingerprint for e in result.new) == found - existing
    again = update(tuple(current), written, add=False, unchecked=unchecked)
    assert frozenset(e.fingerprint for e in again.entries) == written
    assert again.removed == 0
    assert again.new == (() if add else result.new)  # still new until accepted


@given(ENTRIES)
def test_baseline_file_round_trips(entries: list[Entry]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "baseline.json"
        assert write_baseline(path, tuple(entries)) is None
        read = read_recorded(path)
        text = path.read_text(encoding="utf-8")
    assert isinstance(read, Listed)
    assert sorted(read.entries, key=repr) == sorted(entries, key=repr)
    assert render(read.entries) == text  # a rewrite with nothing new changes nothing


# --- Config and rule selection ----------------------------------------------------------

JSONISH: Final = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=6),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner, max_size=3)
    ),
    max_leaves=6,
)


@given(
    st.dictionaries(st.sampled_from(sorted(KNOWN_KEYS)) | st.text(max_size=6), JSONISH, max_size=4)
)
def test_parse_config_any_table_is_a_config_or_an_error(raw: dict[str, object]) -> None:
    assert isinstance(parse_config(raw), Config | ConfigError)


RULE_IDS: Final = st.sampled_from(["EFF001", "EFF004", "MOD002", "SUM008"])
PATTERNS: Final = st.lists(
    st.sampled_from(["E", "EFF", "EFF0", "EFF004", "MOD", "SUM008"]), max_size=3
)


@given(RULE_IDS, PATTERNS, PATTERNS)
def test_is_selected_most_specific_match_wins(
    rule: str, select: list[str], ignore: list[str]
) -> None:
    others = tuple(p for p in ignore if p != rule)
    assert is_selected(rule, (), ())
    assert is_selected(rule, (rule,), others)  # naming the rule keeps it
    assert not is_selected(rule, (*select, *others), (rule,))  # ignoring it by name drops it
    assert not is_selected(rule, tuple(p for p in select if not rule.startswith(p)) or ("X",), ())
    assert is_selected(rule, (), tuple(ignore)) is not any(rule.startswith(p) for p in ignore)
