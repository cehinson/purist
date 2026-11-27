"""Hypothesis strategies: random Python programs, built as syntax trees."""

import ast
from typing import Final

from hypothesis import strategies as st

NAMES: Final = st.sampled_from(
    ["x", "y", "items", "value", "data", "self", "out", "print", "list", "dict", "os", "acc"]
)
MODULES: Final = st.sampled_from(
    ["os", "json", "app.adapters.db", "app.main", "app.domain.money", "datetime", "logging"]
)
ATTRS: Final = st.sampled_from(["append", "get", "now", "environ", "copy", "x", "sort", "upper"])
CLASS_NAMES: Final = st.sampled_from(["Order", "Repo", "Exception", "Enum", "BaseModel", "list"])
DECORATORS: Final = st.sampled_from(
    ["dataclass", "dataclass(frozen=True)", "final", "staticmethod", "property", "abstractmethod"]
)


def _name(ctx: ast.expr_context) -> st.SearchStrategy[ast.Name]:
    return st.builds(ast.Name, id=NAMES, ctx=st.just(ctx))


def _constant() -> st.SearchStrategy[ast.Constant]:
    return st.builds(
        ast.Constant, value=st.one_of(st.integers(-3, 3), st.text("ab→", max_size=3), st.none())
    )


def expressions() -> st.SearchStrategy[ast.expr]:
    leaves: st.SearchStrategy[ast.expr] = st.one_of(_name(ast.Load()), _constant())

    def extend(inner: st.SearchStrategy[ast.expr]) -> st.SearchStrategy[ast.expr]:
        small = st.lists(inner, max_size=3)
        return st.one_of(
            st.builds(
                ast.Call,
                func=st.one_of(_name(ast.Load()), _attribute(inner)),
                args=small,
                keywords=st.just([]),
            ),
            _attribute(inner),
            st.builds(ast.Subscript, value=inner, slice=inner, ctx=st.just(ast.Load())),
            st.builds(
                ast.BinOp, left=inner, op=st.sampled_from([ast.Add(), ast.BitOr()]), right=inner
            ),
            st.builds(
                ast.BoolOp, op=st.just(ast.Or()), values=st.lists(inner, min_size=2, max_size=3)
            ),
            st.builds(
                ast.Compare,
                left=inner,
                ops=st.just([ast.Is()]),
                comparators=st.lists(inner, min_size=1, max_size=1),
            ),
            st.builds(ast.List, elts=small, ctx=st.just(ast.Load())),
            st.builds(ast.Tuple, elts=small, ctx=st.just(ast.Load())),
            st.builds(ast.Dict, keys=st.just([]), values=st.just([])),
            st.builds(ast.IfExp, test=inner, body=inner, orelse=inner),
            st.builds(ast.NamedExpr, target=_name(ast.Store()), value=inner),
            st.builds(
                ast.ListComp,
                elt=inner,
                generators=st.builds(
                    lambda target, iterable: [
                        ast.comprehension(target=target, iter=iterable, ifs=[], is_async=0)
                    ],
                    _name(ast.Store()),
                    inner,
                ),
            ),
            st.builds(
                ast.Lambda,
                args=st.just(
                    ast.arguments(
                        posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]
                    )
                ),
                body=inner,
            ),
            st.builds(ast.Starred, value=inner, ctx=st.just(ast.Load())).map(
                lambda s: ast.List(elts=[s], ctx=ast.Load())
            ),
        )

    return st.recursive(leaves, extend, max_leaves=6)


def _attribute(inner: st.SearchStrategy[ast.expr]) -> st.SearchStrategy[ast.expr]:
    return st.builds(ast.Attribute, value=inner, attr=ATTRS, ctx=st.just(ast.Load()))


def _targets() -> st.SearchStrategy[ast.expr]:
    load = expressions()
    return st.one_of(
        _name(ast.Store()),
        st.builds(ast.Attribute, value=_name(ast.Load()), attr=ATTRS, ctx=st.just(ast.Store())),
        st.builds(ast.Subscript, value=_name(ast.Load()), slice=load, ctx=st.just(ast.Store())),
        st.builds(
            ast.Tuple,
            elts=st.lists(_name(ast.Store()), min_size=2, max_size=2),
            ctx=st.just(ast.Store()),
        ),
    )


def _arguments() -> st.SearchStrategy[ast.arguments]:
    annotation = st.one_of(
        st.none(),
        st.sampled_from(["int", "list[int]", "Sequence[str]", "dict[str, int]", "NDArray"]).map(
            lambda text: ast.parse(text, mode="eval").body
        ),
    )
    params = st.lists(
        st.builds(ast.arg, arg=NAMES, annotation=annotation),
        max_size=3,
        unique_by=lambda a: a.arg,
    )
    return st.builds(
        lambda ps: ast.arguments(
            posonlyargs=[], args=ps, kwonlyargs=[], kw_defaults=[], defaults=[]
        ),
        params,
    )


def _patterns() -> st.SearchStrategy[ast.pattern]:
    leaves: st.SearchStrategy[ast.pattern] = st.one_of(
        st.just(ast.MatchAs(pattern=None, name=None)),
        st.builds(ast.MatchAs, pattern=st.none(), name=st.sampled_from(["a", "b"])),
        st.builds(ast.MatchValue, value=st.builds(ast.Constant, value=st.integers(0, 3))),
        st.just(ast.MatchSingleton(value=None)),
        st.builds(
            ast.MatchClass,
            cls=st.builds(ast.Name, id=CLASS_NAMES, ctx=st.just(ast.Load())),
            patterns=st.just([]),
            kwd_attrs=st.just([]),
            kwd_patterns=st.just([]),
        ),
    )
    return st.recursive(
        leaves,
        lambda inner: st.one_of(
            st.builds(ast.MatchOr, patterns=st.lists(inner, min_size=2, max_size=3)),
            st.builds(ast.MatchSequence, patterns=st.lists(inner, max_size=3)),
        ),
        max_leaves=4,
    )


def statements() -> st.SearchStrategy[list[ast.stmt]]:
    expr = expressions()
    simple: st.SearchStrategy[ast.stmt] = st.one_of(
        st.builds(ast.Assign, targets=st.lists(_targets(), min_size=1, max_size=1), value=expr),
        st.builds(ast.AugAssign, target=_name(ast.Store()), op=st.just(ast.Add()), value=expr),
        st.builds(
            ast.AnnAssign,
            target=_name(ast.Store()),
            annotation=st.just(ast.Name(id="Final", ctx=ast.Load())),
            value=expr,
            simple=st.just(1),
        ),
        st.builds(ast.Expr, value=expr),
        st.builds(ast.Expr, value=st.builds(ast.Yield, value=expr)),
        st.builds(ast.Return, value=st.one_of(st.none(), expr)),
        st.builds(
            ast.Raise,
            exc=st.one_of(
                st.none(),
                st.builds(
                    ast.Call,
                    func=st.builds(
                        ast.Name,
                        id=st.sampled_from(["ValueError", "Boom"]),
                        ctx=st.just(ast.Load()),
                    ),
                    args=st.just([]),
                    keywords=st.just([]),
                ),
            ),
        ),
        st.builds(ast.Global, names=st.lists(NAMES, min_size=1, max_size=2, unique=True)),
        st.builds(ast.Delete, targets=st.lists(_targets(), min_size=1, max_size=1)),
        st.builds(
            ast.Import, names=st.lists(st.builds(ast.alias, name=MODULES), min_size=1, max_size=2)
        ),
        st.builds(
            ast.ImportFrom,
            module=MODULES,
            names=st.lists(st.builds(ast.alias, name=NAMES), min_size=1, max_size=2),
            level=st.integers(0, 2),
        ),
        st.just(ast.Pass()),
    )

    def extend(inner: st.SearchStrategy[list[ast.stmt]]) -> st.SearchStrategy[list[ast.stmt]]:
        body = inner.filter(bool)
        compound: st.SearchStrategy[ast.stmt] = st.one_of(
            st.builds(ast.If, test=expr, body=body, orelse=inner),
            st.builds(ast.For, target=_name(ast.Store()), iter=expr, body=body, orelse=inner),
            st.builds(ast.While, test=expr, body=body, orelse=inner),
            st.builds(
                ast.Try,
                body=body,
                handlers=st.lists(
                    st.builds(
                        ast.ExceptHandler,
                        type=st.one_of(
                            st.none(),
                            st.builds(
                                ast.Name,
                                id=st.sampled_from(["Exception", "ImportError", "KeyError"]),
                                ctx=st.just(ast.Load()),
                            ),
                        ),
                        name=st.one_of(st.none(), st.just("error")),
                        body=body,
                    ),
                    min_size=1,
                    max_size=2,
                ),
                orelse=inner,
                finalbody=inner,
            ),
            st.builds(
                ast.With,
                items=st.lists(
                    st.builds(
                        ast.withitem,
                        context_expr=expr,
                        optional_vars=st.one_of(st.none(), _name(ast.Store())),
                    ),
                    min_size=1,
                    max_size=2,
                ),
                body=body,
            ),
            st.builds(
                ast.Match,
                subject=expr,
                cases=st.lists(
                    st.builds(ast.match_case, pattern=_patterns(), guard=st.none(), body=body),
                    min_size=1,
                    max_size=3,
                ),
            ),
            st.builds(
                ast.FunctionDef,
                name=st.sampled_from(["f", "g", "__init__", "_helper", "method"]),
                args=_arguments(),
                body=body,
                decorator_list=st.lists(
                    DECORATORS.map(lambda text: ast.parse(text, mode="eval").body), max_size=2
                ),
                returns=st.one_of(st.none(), st.just(ast.Name(id="int", ctx=ast.Load()))),
                type_params=st.just([]),
            ),
            st.builds(
                ast.AsyncFunctionDef,
                name=st.just("fetch"),
                args=_arguments(),
                body=body,
                decorator_list=st.just([]),
                returns=st.none(),
                type_params=st.just([]),
            ),
            st.builds(
                ast.ClassDef,
                name=st.sampled_from(["Order", "Repo", "Child", "Base"]),
                bases=st.lists(
                    st.builds(ast.Name, id=CLASS_NAMES, ctx=st.just(ast.Load())), max_size=2
                ),
                keywords=st.just([]),
                body=body,
                decorator_list=st.lists(
                    DECORATORS.map(lambda text: ast.parse(text, mode="eval").body), max_size=1
                ),
                type_params=st.just([]),
            ),
        )
        return st.lists(st.one_of(simple, compound), min_size=1, max_size=4)

    return st.recursive(st.lists(simple, min_size=1, max_size=3), extend, max_leaves=8)


SUPPRESSIONS: Final = st.sampled_from(
    [
        "",
        '  # strictpy: allow[EFF001] reason="r"',
        "  # strictpy: allow[MOD002]",
        '  # strictpy: allow[XYZ999] reason="x"',
        "  # type: ignore[misc]",
        "  # strictpy:",
    ]
)


@st.composite
def programs(draw: st.DrawFn) -> str:
    """A random module: top-level code, a function, and a class with a method.

    Most rules look inside functions and classes, so every program has both.
    """
    function = ast.FunctionDef(
        name="work",
        args=draw(_arguments()),
        body=draw(statements()),
        decorator_list=[],
        returns=draw(st.one_of(st.none(), st.just(ast.parse("list[int]", mode="eval").body))),
        type_params=[],
    )
    method = ast.FunctionDef(
        name=draw(st.sampled_from(["method", "__init__", "__post_init__", "rename"])),
        args=ast.arguments(
            posonlyargs=[],
            args=[ast.arg(arg="self"), *draw(_arguments()).args],
            kwonlyargs=[],
            kw_defaults=[],
            defaults=[],
        ),
        body=draw(statements()),
        decorator_list=[],
        returns=None,
        type_params=[],
    )
    cls = ast.ClassDef(
        name="Thing",
        bases=draw(
            st.lists(st.builds(ast.Name, id=CLASS_NAMES, ctx=st.just(ast.Load())), max_size=1)
        ),
        keywords=[],
        body=[*draw(statements()), method],
        decorator_list=draw(
            st.lists(DECORATORS.map(lambda text: ast.parse(text, mode="eval").body), max_size=1)
        ),
        type_params=[],
    )
    body = [*draw(statements()), function, cls]
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))
    lines = ast.unparse(module).splitlines()
    return "\n".join(line + draw(SUPPRESSIONS) for line in lines) + "\n"
