"""`strictpy server` end to end: a real LSP client talks to the server over stdio."""

import asyncio
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Final

import pytest
import pytest_lsp
from lsprotocol import types
from pygls import uris
from pytest_lsp import ClientServerConfig, LanguageClient

pytestmark = pytest.mark.asyncio(loop_scope="function")

WAIT: Final = 60.0
"""Seconds to wait for findings: the type tier runs mypy."""
CAPABILITIES: Final = types.ClientCapabilities(
    general=types.GeneralClientCapabilities(position_encodings=[types.PositionEncodingKind.Utf16]),
    workspace=types.WorkspaceClientCapabilities(
        did_change_watched_files=types.DidChangeWatchedFilesClientCapabilities(
            dynamic_registration=True
        )
    ),
)
PYPROJECT: Final = '[tool.strictpy]\ncore = ["app.core"]\n'
SHELL: Final = 'LIMIT = 3\n\n\ndef load() -> str:\n    return open("cfg.toml").read()\n'
CORE: Final = (
    "from app.helpers import double\n\n\ndef quadruple(x: int) -> int:\n"
    "    return double(double(x))\n"
)
PURE_HELPER: Final = "def double(x: int) -> int:\n    return x * 2\n"
IMPURE_HELPER: Final = "def double(x: int) -> int:\n    print(x)\n    return x * 2\n"

type Diagnostics = Sequence[types.Diagnostic]


SERVER: Final = [sys.executable, "-m", "strictpy", "server"]
UNTESTED_MYPY: Final = [
    sys.executable,
    "-c",
    "import strictpy.runner as r; r.is_supported = lambda _v: False; "
    "from strictpy.lsp.server import serve; serve()",
]
"""The server, told that the installed mypy is outside the tested range."""
CRASHING: Final = [
    sys.executable,
    "-c",
    "import strictpy.lsp.server as s\n"
    "def boom(_project): raise RuntimeError('boom')\n"
    "s.saved_check = boom\n"
    "s.serve()",
]
"""The server, with a check that crashes."""


async def start(lsp_client: LanguageClient, capabilities: types.ClientCapabilities) -> None:
    @lsp_client.feature(types.CLIENT_REGISTER_CAPABILITY)
    def register(_params: types.RegistrationParams) -> None:
        return None

    await lsp_client.initialize_session(types.InitializeParams(capabilities=capabilities))


@pytest_lsp.fixture(config=ClientServerConfig(server_command=SERVER))  # type: ignore[untyped-decorator]
async def client(lsp_client: LanguageClient) -> AsyncIterator[None]:
    await start(lsp_client, CAPABILITIES)
    yield
    await lsp_client.shutdown_session()


@pytest_lsp.fixture(config=ClientServerConfig(server_command=SERVER))  # type: ignore[untyped-decorator]
async def plain_client(lsp_client: LanguageClient) -> AsyncIterator[None]:
    """A client that offers nothing: UTF-16 positions, no file watching."""
    await start(lsp_client, types.ClientCapabilities())
    yield
    await lsp_client.shutdown_session()


@pytest_lsp.fixture(config=ClientServerConfig(server_command=CRASHING))  # type: ignore[untyped-decorator]
async def crashing_client(lsp_client: LanguageClient) -> AsyncIterator[None]:
    await start(lsp_client, CAPABILITIES)
    yield
    await lsp_client.shutdown_session()


@pytest_lsp.fixture(config=ClientServerConfig(server_command=UNTESTED_MYPY))  # type: ignore[untyped-decorator]
async def untested_client(lsp_client: LanguageClient) -> AsyncIterator[None]:
    await start(lsp_client, CAPABILITIES)
    yield
    await lsp_client.shutdown_session()


def make_project(root: Path) -> dict[str, Path]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    package = root / "src" / "app"
    package.mkdir(parents=True)
    files = {
        "__init__": package / "__init__.py",
        "shell": package / "shell.py",
        "core": package / "core.py",
        "helpers": package / "helpers.py",
    }
    texts = {"__init__": "", "shell": SHELL, "core": CORE, "helpers": PURE_HELPER}
    for name, file in files.items():
        file.write_text(texts[name], encoding="utf-8")
    return files


def uri_of(path: Path) -> str:
    found = uris.from_fs_path(str(path))
    assert found is not None
    return str(found)


def codes(diagnostics: Diagnostics) -> list[str]:
    return sorted(str(d.code) for d in diagnostics)


async def until(
    client: LanguageClient, uri: str, holds: Callable[[Diagnostics], bool]
) -> Diagnostics:
    """Wait until the findings published for `uri` satisfy `holds`."""
    async with asyncio.timeout(WAIT):
        while not (uri in client.diagnostics and holds(client.diagnostics[uri])):
            await client.wait_for_notification(types.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS)
    return client.diagnostics[uri]


def open_file(client: LanguageClient, path: Path, version: int = 1) -> None:
    client.text_document_did_open(
        types.DidOpenTextDocumentParams(
            types.TextDocumentItem(
                uri_of(path), "python", version, path.read_text(encoding="utf-8")
            )
        )
    )


def edit(client: LanguageClient, path: Path, text: str, version: int) -> None:
    client.text_document_did_change(
        types.DidChangeTextDocumentParams(
            types.VersionedTextDocumentIdentifier(version=version, uri=uri_of(path)),
            [types.TextDocumentContentChangeWholeDocument(text=text)],
        )
    )


def save(client: LanguageClient, path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    client.text_document_did_save(
        types.DidSaveTextDocumentParams(types.TextDocumentIdentifier(uri_of(path)))
    )


def changed_on_disk(client: LanguageClient, *paths: Path) -> None:
    client.workspace_did_change_watched_files(
        types.DidChangeWatchedFilesParams(
            [types.FileEvent(uri_of(path), types.FileChangeType.Changed) for path in paths]
        )
    )


async def messages(client: LanguageClient, count: int) -> list[types.ShowMessageParams]:
    async with asyncio.timeout(WAIT):
        while len(client.messages) < count:
            await client.wait_for_notification(types.WINDOW_SHOW_MESSAGE)
    return list(client.messages)


async def test_opening_a_file_shows_syntax_and_typed_findings(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(client, files["shell"])
    found = await until(client, uri_of(files["shell"]), lambda d: "RES001" in codes(d))
    assert codes(found) == ["MOD002", "RES001"]
    limit = next(d for d in found if d.code == "MOD002")
    assert (limit.range.start.line, limit.severity) == (0, types.DiagnosticSeverity.Warning)
    assert limit.source == "strictpy"
    assert limit.code_description is not None
    assert limit.code_description.href.endswith("RULES.md#mod002--module-level-constants-are-final")
    assert "why: " in limit.message


async def test_typing_updates_syntax_findings_and_keeps_typed_ones(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    await until(client, uri, lambda d: "RES001" in codes(d))
    # A new constant, and a suppression of a rule that needs types: with only the syntax
    # rules running, SUP003 must not call it unused.
    typed = (
        'OTHER = 4\nLIMIT = 3\n\n\ndef load() -> str:\n    return open("cfg.toml").read()'
        '  # strictpy: allow[RES001] reason="kept"\n'
    )
    edit(client, shell, "OTHER = 4\n" + SHELL, 2)  # replaced before the check runs
    edit(client, shell, typed, 3)
    found = await until(client, uri, lambda d: codes(d).count("MOD002") == 2)
    assert codes(found) == ["MOD002", "MOD002", "RES001"]
    assert "SUP003" not in codes(found)


async def test_saving_a_file_rechecks_the_files_that_depend_on_it(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(client, files["core"])
    open_file(client, files["helpers"])
    core = uri_of(files["core"])
    # helpers is shell, so core importing it is LAY001 throughout
    assert codes(await until(client, core, lambda _d: True)) == ["LAY001"]
    save(client, files["helpers"], IMPURE_HELPER)
    save(client, files["helpers"], IMPURE_HELPER)  # during the run: one more run, after
    found = await until(client, core, lambda d: "EFF002" in codes(d))
    assert codes(found) == ["EFF002", "LAY001"]
    save(client, files["helpers"], PURE_HELPER)
    assert codes(await until(client, core, lambda d: "EFF002" not in codes(d))) == ["LAY001"]


async def test_quick_fix_and_fix_all(client: LanguageClient, tmp_path: Path) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    found = await until(client, uri, lambda d: "RES001" in codes(d))
    limit = next(d for d in found if d.code == "MOD002")
    actions = await client.text_document_code_action_async(
        types.CodeActionParams(
            types.TextDocumentIdentifier(uri), limit.range, types.CodeActionContext([limit])
        )
    )
    assert actions is not None
    titles = [a.title for a in actions if isinstance(a, types.CodeAction)]
    assert titles == [
        "strictpy: fix MOD002 (module-level `LIMIT` is not `Final`)",
        "strictpy: fix all (2)",
    ]
    quick = actions[0]
    assert isinstance(quick, types.CodeAction)
    assert quick.edit is not None
    assert quick.edit.changes is not None
    new_texts = sorted(edit.new_text for edit in quick.edit.changes[uri])
    assert new_texts == [": Final", "from typing import Final\n"]
    only_fix_all = await client.text_document_code_action_async(
        types.CodeActionParams(
            types.TextDocumentIdentifier(uri),
            limit.range,
            types.CodeActionContext([], only=[types.CodeActionKind.SourceFixAll]),
        )
    )
    assert only_fix_all is not None
    assert [a.title for a in only_fix_all if isinstance(a, types.CodeAction)] == [
        "strictpy: fix all (2)"
    ]


async def test_no_fixes_for_findings_made_on_other_text(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    found = await until(client, uri, lambda d: "RES001" in codes(d))
    edit(client, shell, "# a comment\n" + SHELL, 2)  # not yet checked as typed
    actions = await client.text_document_code_action_async(
        types.CodeActionParams(
            types.TextDocumentIdentifier(uri), found[0].range, types.CodeActionContext(found)
        )
    )
    assert not actions


async def test_changing_the_config_rechecks(client: LanguageClient, tmp_path: Path) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    await until(client, uri, lambda d: "MOD002" in codes(d))
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(PYPROJECT + 'disable = ["MOD002"]\n', encoding="utf-8")
    changed_on_disk(client, pyproject)
    assert codes(await until(client, uri, lambda d: "MOD002" not in codes(d))) == ["RES001"]
    pyproject.write_text("[tool.strictpy]\ncore = 3\n", encoding="utf-8")
    changed_on_disk(client, pyproject)
    (broken,) = await messages(client, 1)
    assert broken.type == types.MessageType.Error


async def test_a_file_changed_outside_the_editor_is_checked_again(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(client, files["core"])
    core = uri_of(files["core"])
    await until(client, core, bool)
    files["helpers"].write_text(IMPURE_HELPER, encoding="utf-8")
    # the open file's own event is the editor's save, already handled: no extra run
    changed_on_disk(client, files["helpers"], files["core"])
    found = await until(client, core, lambda d: "EFF002" in codes(d))
    assert codes(found) == ["EFF002", "LAY001"]


async def test_closing_an_edited_file_shows_the_saved_findings(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    await until(client, uri, lambda d: "RES001" in codes(d))
    edit(client, shell, "OTHER = 4\n" + SHELL, 2)
    await until(client, uri, lambda d: codes(d).count("MOD002") == 2)
    client.text_document_did_close(
        types.DidCloseTextDocumentParams(types.TextDocumentIdentifier(uri))
    )
    assert codes(await until(client, uri, lambda d: codes(d).count("MOD002") == 1)) == [
        "MOD002",
        "RES001",
    ]


async def test_a_broken_config_is_reported(client: LanguageClient, tmp_path: Path) -> None:
    files = make_project(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.strictpy]\ncore = 3\n", encoding="utf-8")
    open_file(client, files["shell"])
    open_file(client, files["core"])
    (shown,) = await messages(client, 1)
    assert shown.type == types.MessageType.Error
    assert shown.message.startswith("strictpy: ")
    await asyncio.sleep(1)  # the second file's identical message is not shown again
    assert len(client.messages) == 1


async def test_a_broken_baseline_is_reported(client: LanguageClient, tmp_path: Path) -> None:
    files = make_project(tmp_path)
    (tmp_path / "pyproject.toml").write_text(PYPROJECT + 'baseline = "base.json"\n', "utf-8")
    (tmp_path / "base.json").write_text("not json", encoding="utf-8")
    open_file(client, files["shell"])
    (shown,) = await messages(client, 1)
    assert (shown.type, "base.json" in shown.message) == (types.MessageType.Error, True)


async def test_edits_before_the_first_check_are_checked_after_it(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    shell, uri = files["shell"], uri_of(files["shell"])
    open_file(client, shell)
    open_file(client, files["core"])  # open, unchanged: only the edited file is rechecked
    edit(client, shell, "OTHER = 4\n" + SHELL, 2)
    found = await until(client, uri, lambda d: codes(d).count("MOD002") == 2)
    assert codes(found) == ["MOD002", "MOD002", "RES001"]


async def test_documents_that_are_not_python_files_are_ignored(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(client, files["shell"])
    await until(client, uri_of(files["shell"]), lambda d: "RES001" in codes(d))
    untitled = "untitled:Untitled-1"
    client.text_document_did_open(
        types.DidOpenTextDocumentParams(types.TextDocumentItem(untitled, "python", 1, "X = 1\n"))
    )
    edit_params = types.VersionedTextDocumentIdentifier(version=2, uri=untitled)
    client.text_document_did_change(
        types.DidChangeTextDocumentParams(
            edit_params, [types.TextDocumentContentChangeWholeDocument(text="X = 2\n")]
        )
    )
    client.text_document_did_save(
        types.DidSaveTextDocumentParams(types.TextDocumentIdentifier(untitled))
    )
    client.text_document_did_close(
        types.DidCloseTextDocumentParams(types.TextDocumentIdentifier(untitled))
    )
    edit(client, files["shell"], "OTHER = 4\n" + SHELL, 2)  # the server still works
    await until(client, uri_of(files["shell"]), lambda d: codes(d).count("MOD002") == 2)
    assert untitled not in client.diagnostics
    actions = await client.text_document_code_action_async(
        types.CodeActionParams(
            types.TextDocumentIdentifier(untitled),
            types.Range(types.Position(0, 0), types.Position(0, 1)),
            types.CodeActionContext([]),
        )
    )
    assert not actions


async def test_syntax_and_type_errors_are_errors(
    plain_client: LanguageClient, tmp_path: Path
) -> None:
    # A syntax error stops mypy for the whole project, so each gets a project of its own.
    broken = make_project(tmp_path / "broken")["core"]
    typed = make_project(tmp_path / "typed")["helpers"]
    broken.write_text("def f(:\n", encoding="utf-8")
    typed.write_text('X: int = "a"\n', encoding="utf-8")
    open_file(plain_client, broken)
    open_file(plain_client, typed)
    found = await until(plain_client, uri_of(broken), lambda d: "E999" in codes(d))
    syntax = next(d for d in found if d.code == "E999")
    assert syntax.severity == types.DiagnosticSeverity.Error
    assert syntax.code_description is None
    found = await until(plain_client, uri_of(typed), lambda d: "MYPY" in codes(d))
    mypy = next(d for d in found if d.code == "MYPY")
    assert mypy.severity == types.DiagnosticSeverity.Error
    assert "why:" not in mypy.message
    assert mypy.code_description is not None
    assert mypy.code_description.href.endswith("#mypy-type-errors")


async def test_no_fixes_offered_where_nothing_is_fixable(
    client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(client, files["core"])
    (layering,) = await until(client, uri_of(files["core"]), bool)
    actions = await client.text_document_code_action_async(
        types.CodeActionParams(
            types.TextDocumentIdentifier(uri_of(files["core"])),
            layering.range,
            types.CodeActionContext([layering]),
        )
    )
    assert not actions


async def test_an_untested_mypy_is_said_once(
    untested_client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(untested_client, files["shell"])
    await until(untested_client, uri_of(files["shell"]), lambda d: "RES001" in codes(d))
    (note,) = await messages(untested_client, 1)
    assert note.type == types.MessageType.Warning
    assert "untested" in note.message


async def test_a_crash_in_a_check_is_reported_and_logged(
    crashing_client: LanguageClient, tmp_path: Path
) -> None:
    files = make_project(tmp_path)
    open_file(crashing_client, files["shell"])
    (shown,) = await messages(crashing_client, 1)
    assert shown.type == types.MessageType.Error
    assert "the check failed (RuntimeError: boom)" in shown.message
    assert any("Traceback" in log.message for log in crashing_client.log_messages)
