"""The language server. Composition root: wires pygls to the checks in `runner`.

- The type tier runs over the whole project when the server starts and on each save, in
  a worker thread. Saves during a run queue one more run, never more.
- While a file has unsaved changes, the syntax rules run on its text as typed (whole
  project, so cross-file facts hold), shortly after typing stops.
- Quick fixes come from the findings made on the editor's current text only.

Reading files and running mypy would stall the editor on the event loop, so it runs in
worker threads with `asyncio.to_thread` (AIO001). That work does I/O, but it shares
nothing mutable with the loop: it gets frozen values and returns new ones (PAR002).
"""

import asyncio
import dataclasses
import gc
import re
import sys
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, final

from lsprotocol import types as lsp
from pygls import uris
from pygls.lsp.server import LanguageServer

from purist.catalog import rule_meta
from purist.check import Source
from purist.config.model import ConfigError
from purist.fixes import fix_edits
from purist.io.baseline_file import BaselineError
from purist.io.files import discover, load_sources
from purist.lsp.positions import ENCODINGS, Encoding, Range, to_range
from purist.lsp.results import (
    FileFindings,
    Findings,
    by_path,
    changed,
    typed_only,
    while_editing,
)
from purist.model.diagnostics import Diagnostic, Edit
from purist.model.environment import PythonEnvironment, PythonNotFound
from purist.model.lines import source_lines
from purist.model.rules import MYPY_RULE_ID
from purist.runner import (
    Baseline,
    Project,
    check_project,
    load_project,
    python_environment,
    read_project_baseline,
    type_facts,
    version,
    with_inferred_io,
    without_baseline,
)
from purist.syntax.engine import PARSE_ERROR_ID

DEBOUNCE: Final = 0.3
"""Seconds without typing before the syntax rules run on the text as typed."""
RULES_DOC: Final = "https://github.com/cehinson/purist/blob/main/docs/RULES.md"
FIX_ALL: Final = lsp.CodeActionKind.SourceFixAll + ".purist"
STDLIB: Final = frozenset(sys.stdlib_module_names)
ERRORS: Final = frozenset({MYPY_RULE_ID, PARSE_ERROR_ID})
"""Shown as errors: the code doesn't type-check or parse. purist's rules are warnings."""


@final
@dataclass(frozen=True, slots=True)
class SavedCheck:
    """A check of the files on disk, with types if mypy could run."""

    project: Project
    """The project as checked: with the library modules found to do I/O."""
    findings: MappingProxyType[str, FileFindings]
    typed_extra: MappingProxyType[str, tuple[Diagnostic, ...]]
    """By file: what only the type tier found, kept while the file is edited."""
    baseline: Baseline
    """Read once per save; the checks while typing use it too."""
    notes: tuple[str, ...]


@final
class ProjectState:
    """What the server knows about one project. Changed only on the event loop."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.saved: SavedCheck | None = None
        self.edited: dict[str, FileFindings] = {}
        self.published: Findings = MappingProxyType({})
        self.wanted = False
        """A save arrived while a type-tier run was going: run once more."""
        self.running: asyncio.Task[None] | None = None
        self.typing: asyncio.Task[None] | None = None


class Session:
    """The projects the editor has open, and how to reach the editor."""

    def __init__(self, server: LanguageServer) -> None:
        self.server = server
        self.projects: dict[Path, ProjectState] = {}
        self.told: set[str] = set()
        self.mypy = asyncio.Lock()
        """mypy keeps global state: one type-tier run at a time, across projects."""

    # --- events -----------------------------------------------------------------------

    async def opened(self, uri: str) -> None:
        await self.state_for(uri)

    async def edited(self, uri: str) -> None:
        state = await self.state_for(uri)
        if state is not None:
            self.check_as_typed(state)

    async def saved(self, uri: str) -> None:
        state = await self.state_for(uri)
        if state is not None:
            self.check_saved(state)

    def closed(self, uri: str) -> None:
        for state in self.projects.values():
            relative = _relative(uri, state.project.root)
            if (
                relative is not None
                and state.saved is not None
                and state.edited.pop(relative, None) is not None
            ):
                self.publish(state, state.saved)

    async def files_changed(self, changes: tuple[lsp.FileEvent, ...]) -> None:
        """A `pyproject.toml` or a Python file changed outside the editor: a branch
        switch, a formatter. Saves from the editor are already handled."""
        open_documents = frozenset(self.server.workspace.text_documents)
        for change in changes:
            path = Path(uris.to_fs_path(change.uri) or "")
            for root, state in tuple(self.projects.items()):
                if path.name == "pyproject.toml" and path.parent == root:
                    await self._reload(state)
                elif change.uri not in open_documents and path.is_relative_to(root):
                    self.check_saved(state)

    async def _reload(self, state: ProjectState) -> None:
        """The project's config changed: read it again, and check with it."""
        match await asyncio.to_thread(load_project, state.project.root):
            case ConfigError(message=message):
                self.tell(message, lsp.MessageType.Error)
            case Project() as reloaded:
                state.project = reloaded
                self.check_saved(state)

    # --- checks -----------------------------------------------------------------------

    async def state_for(self, uri: str) -> ProjectState | None:
        """The project a document belongs to; the first time, it is checked."""
        path = uris.to_fs_path(uri) if uri.startswith("file:") else None
        if path is None or not path.endswith(".py"):
            return None
        match await asyncio.to_thread(load_project, Path(path).parent):
            case ConfigError(message=message):
                self.tell(message, lsp.MessageType.Error)
                return None
            case Project() as found:
                return self._state_of(found)

    def _state_of(self, project: Project) -> ProjectState:
        """The project's state, made and checked the first time."""
        state = self.projects.get(project.root)
        if state is None:
            state = self.projects[project.root] = ProjectState(project)
            self.check_saved(state)
        return state

    def check_saved(self, state: ProjectState) -> None:
        """Run the type tier, or once more after the run going now."""
        if state.running is not None and not state.running.done():
            state.wanted = True
            return
        state.running = asyncio.create_task(self._check_saved(state))

    async def _check_saved(self, state: ProjectState) -> None:
        state.wanted = True
        while state.wanted:
            state.wanted = False
            result = await self._run_saved_check(state.project)
            if isinstance(result, str):
                self.tell(result, lsp.MessageType.Error)
                continue
            for note in result.notes:
                self.tell(note, lsp.MessageType.Warning)
            state.saved = result
            state.edited = {
                path: found
                for path, found in state.edited.items()
                if path in result.findings and found.text != result.findings[path].text
            }
            self.publish(state, result)
            if self.unsaved_texts(state.project.root, result):
                self.check_as_typed(state)  # edits made while this run was going

    async def _run_saved_check(self, project: Project) -> SavedCheck | str:
        """`saved_check` in a worker thread, one at a time. A crash comes back as a message
        and in the editor's log; the next save tries again."""
        async with self.mypy:
            try:
                return await asyncio.to_thread(_saved_check_collected, project)
            # The server's crash handler: a bug must not stop the checks for good.
            except Exception as error:  # noqa: BLE001
                trace = "".join(traceback.format_exception(error))
                self.server.window_log_message(lsp.LogMessageParams(lsp.MessageType.Error, trace))
                return f"the check failed ({type(error).__name__}: {error}); see the log"

    def check_as_typed(self, state: ProjectState) -> None:
        """Run the syntax rules on the unsaved text once typing stops for a moment."""
        saved = state.saved
        if saved is None:
            return  # the first run is still going; it checks the edits when it ends
        if state.typing is not None:
            state.typing.cancel()
        state.typing = asyncio.create_task(self._check_as_typed(state, saved))

    async def _check_as_typed(self, state: ProjectState, saved: SavedCheck) -> None:
        await asyncio.sleep(DEBOUNCE)
        saved = state.saved or saved  # a save may have finished while waiting
        texts = self.unsaved_texts(state.project.root, saved)
        state.edited = await asyncio.to_thread(typed_check, saved, MappingProxyType(texts))
        self.publish(state, saved)

    def unsaved_texts(self, root: Path, saved: SavedCheck) -> dict[str, str]:
        """The open documents in the project whose text differs from the last check."""
        texts: dict[str, str] = {}
        for uri, document in self.server.workspace.text_documents.items():
            relative = _relative(uri, root)
            text = _normalized(document.source)
            found = saved.findings.get(relative) if relative is not None else None
            if relative is not None and (found is None or found.text != text):
                texts[relative] = text
        return texts

    # --- the editor -------------------------------------------------------------------

    def publish(self, state: ProjectState, saved: SavedCheck) -> None:
        """Send the findings that changed since the last time, and clear the files that
        have none now."""
        shown = dict(saved.findings)
        for path, edited in state.edited.items():
            before = saved.findings.get(path, FileFindings("", ()))
            shown[path] = while_editing(before, saved.typed_extra.get(path, ()), edited)
        new = MappingProxyType(shown)
        encoding = self.encoding()
        for path in changed(state.published, new):
            found = new.get(path, FileFindings("", ()))
            lines = source_lines(found.text)
            self.server.text_document_publish_diagnostics(
                lsp.PublishDiagnosticsParams(
                    uri=uris.from_fs_path(str(state.project.root / path)) or path,
                    diagnostics=[to_lsp(d, lines, encoding) for d in found.shown],
                )
            )
        state.published = new

    def code_actions(self, params: lsp.CodeActionParams) -> list[lsp.CodeAction]:
        """A quick fix for each fixable finding in the range, and one to fix them all."""
        uri = params.text_document.uri
        document = self.server.workspace.text_documents.get(uri)
        if document is None:
            return []  # not open: no text to fix
        text = _normalized(document.source)
        for state in self.projects.values():
            relative = _relative(uri, state.project.root)
            found = state.published.get(relative) if relative is not None else None
            if relative is not None and found is not None and found.text == text:
                return self._fixes(uri, relative, found, params)
        return []

    def _fixes(
        self, uri: str, path: str, found: FileFindings, params: lsp.CodeActionParams
    ) -> list[lsp.CodeAction]:
        encoding = self.encoding()
        lines = source_lines(found.text)
        fixable = tuple(d for d in found.diagnostics if d.autofix is not None)
        wanted = params.range
        actions = [
            _action(
                f"purist: fix {d.rule_id} ({d.what})",
                lsp.CodeActionKind.QuickFix,
                uri=uri,
                edits=fix_edits(path, found.text, (d,), STDLIB)[0],
                lines=lines,
                encoding=encoding,
                diagnostics=(lsp_d,),
            )
            for d in fixable
            if _overlaps((lsp_d := to_lsp(d, lines, encoding)).range, wanted)
        ]
        edits, fixed = fix_edits(path, found.text, fixable, STDLIB)
        if fixed:
            title = f"purist: fix all ({len(fixed)})"
            actions.append(
                _action(title, FIX_ALL, uri=uri, edits=edits, lines=lines, encoding=encoding)
            )
        only = params.context.only
        if only is not None:
            actions = [a for a in actions if any(str(a.kind).startswith(k) for k in only)]
        return actions

    def encoding(self) -> Encoding:
        agreed = str(self.server.workspace.position_encoding or "utf-16")
        return next((e for e in ENCODINGS if e == agreed), "utf-16")

    def tell(self, message: str, kind: lsp.MessageType) -> None:
        """Show a message once per session: the same note on every save is noise."""
        if message in self.told:
            return
        self.told.add(message)
        self.server.window_show_message(lsp.ShowMessageParams(kind, f"purist: {message}"))


def saved_check(project: Project) -> SavedCheck | str:
    """Check the project's files on disk with types, and without, to tell which findings
    need types. A string says why it couldn't."""
    root, config = project.root, project.config
    baseline = read_project_baseline(project)
    if isinstance(baseline, BaselineError):
        return baseline.message
    files = discover((root,), root, config)
    sources, read_errors = load_sources(files, root, config)
    python = python_environment(project, None)
    match python:
        case PythonNotFound(message=message):
            return message
        case PythonEnvironment():
            pass
    types = type_facts(files, project, python)
    checked = with_inferred_io(project, sources, types.python)
    typed = (*read_errors, *check_project(checked, sources, types.facts).diagnostics)
    syntax = typed if types.facts is None else check_project(checked, sources, None).diagnostics
    shown = without_baseline(typed, sources, baseline)
    plain = by_path(without_baseline(syntax, sources, baseline), {})
    findings = by_path(shown, {s.path: s.text for s in sources})
    extra = {
        path: typed_only(found.diagnostics, plain.get(path, FileFindings("", ())).diagnostics)
        for path, found in findings.items()
    }
    return SavedCheck(
        checked, MappingProxyType(findings), MappingProxyType(extra), baseline, types.notes
    )


def _saved_check_collected(project: Project) -> SavedCheck | str:
    """`saved_check`, then free what the run left behind. A mypy build leaves reference
    cycles that Python's collector is slow to reach: without this, the server grew by
    about 90 MB per save on purist's own code; with it, it levels off."""
    result = saved_check(project)
    gc.collect()
    return result


def typed_check(saved: SavedCheck, texts: Mapping[str, str]) -> dict[str, FileFindings]:
    """The syntax rules over the project, with `texts` (by path) in place of what is on
    disk; the findings for those files."""
    project = saved.project
    root, config = project.root, project.config
    files = discover((root,), root, config)
    on_disk, _ = load_sources(files, root, config)
    known = frozenset(s.path for s in on_disk)
    sources = tuple(_with_text(s, texts) for s in on_disk)
    found = check_project(project, sources, None).diagnostics
    findings = by_path(
        without_baseline(found, sources, saved.baseline),
        {path: text for path, text in texts.items() if path in known},
    )
    return {path: findings[path] for path in texts if path in known}


def to_lsp(diagnostic: Diagnostic, lines: tuple[str, ...], encoding: Encoding) -> lsp.Diagnostic:
    meta = rule_meta(diagnostic.rule_id)
    anchor = "mypy-type-errors" if diagnostic.rule_id == MYPY_RULE_ID else None
    if meta is not None:
        anchor = _anchor(f"{meta.id} — {meta.title}")
    severity = (
        lsp.DiagnosticSeverity.Error
        if diagnostic.rule_id in ERRORS
        else lsp.DiagnosticSeverity.Warning
    )
    message = diagnostic.what
    if diagnostic.rule_id != MYPY_RULE_ID:
        message = f"{diagnostic.what}\nwhy: {diagnostic.why}\nfix: {diagnostic.fix}"
    return lsp.Diagnostic(
        range=_lsp_range(to_range(diagnostic.span, lines, encoding)),
        message=message,
        severity=severity,
        code=diagnostic.rule_id,
        code_description=None if anchor is None else lsp.CodeDescription(f"{RULES_DOC}#{anchor}"),
        source="purist",
    )


def _anchor(heading: str) -> str:
    """The id GitHub gives a Markdown heading: lowercase, punctuation dropped, spaces to
    hyphens (`IMM006 — Class attributes are immutable and `Final``)."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def _action(  # noqa: PLR0913
    title: str,
    kind: str,
    *,
    uri: str,
    edits: tuple[Edit, ...],
    lines: tuple[str, ...],
    encoding: Encoding,
    diagnostics: tuple[lsp.Diagnostic, ...] = (),
) -> lsp.CodeAction:
    changes = [lsp.TextEdit(_lsp_range(to_range(e.span, lines, encoding)), e.text) for e in edits]
    return lsp.CodeAction(
        title=title,
        kind=kind,
        diagnostics=list(diagnostics) or None,
        edit=lsp.WorkspaceEdit(changes={uri: changes}),
    )


def _lsp_range(found: Range) -> lsp.Range:
    return lsp.Range(
        lsp.Position(found.start.line, found.start.character),
        lsp.Position(found.end.line, found.end.character),
    )


def _overlaps(a: lsp.Range, b: lsp.Range) -> bool:
    def key(p: lsp.Position) -> tuple[int, int]:
        return (p.line, p.character)

    return key(a.start) <= key(b.end) and key(b.start) <= key(a.end)


def _relative(uri: str, root: Path) -> str | None:
    """The project-relative path purist reports for a document; None outside it."""
    path = uris.to_fs_path(uri) if uri.startswith("file:") else None
    if path is None:
        return None
    resolved = Path(path).resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else None


def _normalized(text: str) -> str:
    """Line endings as purist reads files: `\\n`."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _with_text(source: Source, texts: Mapping[str, str]) -> Source:
    text = texts.get(source.path)
    return source if text is None else dataclasses.replace(source, text=text)


def build_server() -> LanguageServer:
    """The server, with a handler for each LSP message purist answers."""
    server = LanguageServer("purist", version())
    session = Session(server)

    @server.feature(lsp.INITIALIZED)
    async def initialized(_params: lsp.InitializedParams) -> None:
        watchers = [
            lsp.FileSystemWatcher(glob_pattern="**/pyproject.toml"),
            lsp.FileSystemWatcher(glob_pattern="**/*.py"),
        ]
        options = lsp.DidChangeWatchedFilesRegistrationOptions(watchers=watchers)
        registration = lsp.Registration(
            id="purist-files",
            method=lsp.WORKSPACE_DID_CHANGE_WATCHED_FILES,
            register_options=options,
        )
        capabilities = server.client_capabilities.workspace
        watching = capabilities is not None and capabilities.did_change_watched_files
        if watching and watching.dynamic_registration:
            await server.client_register_capability_async(
                lsp.RegistrationParams(registrations=[registration])
            )

    @server.feature(lsp.TEXT_DOCUMENT_DID_OPEN)
    async def did_open(params: lsp.DidOpenTextDocumentParams) -> None:
        await session.opened(params.text_document.uri)

    @server.feature(lsp.TEXT_DOCUMENT_DID_CHANGE)
    async def did_change(params: lsp.DidChangeTextDocumentParams) -> None:
        await session.edited(params.text_document.uri)

    @server.feature(lsp.TEXT_DOCUMENT_DID_SAVE)
    async def did_save(params: lsp.DidSaveTextDocumentParams) -> None:
        await session.saved(params.text_document.uri)

    @server.feature(lsp.TEXT_DOCUMENT_DID_CLOSE)
    def did_close(params: lsp.DidCloseTextDocumentParams) -> None:
        session.closed(params.text_document.uri)

    @server.feature(lsp.WORKSPACE_DID_CHANGE_WATCHED_FILES)
    async def files_changed(params: lsp.DidChangeWatchedFilesParams) -> None:
        await session.files_changed(tuple(params.changes))

    @server.feature(
        lsp.TEXT_DOCUMENT_CODE_ACTION,
        lsp.CodeActionOptions(code_action_kinds=[lsp.CodeActionKind.QuickFix, FIX_ALL]),
    )
    def code_action(params: lsp.CodeActionParams) -> list[lsp.CodeAction]:
        return session.code_actions(params)

    return server


def serve() -> None:
    """Speak LSP on stdin and stdout until the editor exits."""
    build_server().start_io()
