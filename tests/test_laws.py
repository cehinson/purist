"""Property tests: laws the core logic must obey for any input."""

from collections import deque
from random import Random
from types import MappingProxyType
from typing import Final

from hypothesis import given, settings
from hypothesis import strategies as st

from strictpy.model.diagnostics import Diagnostic, Span
from strictpy.semantic.allowlist import build_allowlist
from strictpy.semantic.facts import (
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
from strictpy.semantic.properties import TypeJudge
from strictpy.semantic.purity import (
    CallSite,
    Effect,
    FunctionNode,
    Impure,
    Pure,
    Unknown,
    infer_purity,
    reason_chain,
)
from strictpy.suppress.baseline import fingerprints
from strictpy.suppress.comments import parse_suppressions
from strictpy.suppress.diff import parse_unified_diff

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
