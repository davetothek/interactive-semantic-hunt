"""The fakes the tests of the TUI share: sessions, chunks, and waits.

A fake session answers the picker or the chat with no model and no
embedder, so a test drives a window through the pilot of Textual.
"""

import asyncio
import json
import subprocess
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from rich.style import Style
from textual.widgets import (
    Markdown,
    OptionList,
    Static,
)

from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.application.categories import by_language
from ish.application.files import Files
from ish.application.filters import Filters, build_result_filter, parse_query
from ish.application.ports.language_model import LanguageModelError
from ish.application.preview import Whole
from ish.application.progress import EMBED, Progress
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import completion
from ish.interfaces.nothing import Offered, beside_results
from ish.interfaces.palettes import READABLE, contrast
from ish.interfaces.python.api import Ish, Reach
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import Reread
from ish.interfaces.tui.app import IshApp, PickList
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import StatusLine
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.theme import NO_TEXT
from ish.settings import Settings

# What the registered languages hold, the way the real session reads it
# off the registry and hands it to the filter.
HOLDS = by_language({"markdown": "doc", "python": "code"})


def chunk(symbol: str, language: str = "python", line: int = 1) -> Chunk:
    return Chunk(
        path=Path("src/mod.py"),
        text=f"def {symbol}():\n    pass\n",
        kind="function",
        language=language,
        symbol=symbol,
        start_line=line,
        end_line=line + 1,
    )


class FakeSession:
    """Stand in for the Ish session.

    Resolve filters the way the session does, with the real parser and
    filter builder, so the interface is tested against the contract it
    relies on rather than a copy of it.
    """

    def __init__(
        self,
        chunks: Sequence[Chunk] | None = None,
        fail: str = "",
        filters: Filters | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or Settings()
        if chunks is None:
            chunks = [chunk("alpha"), chunk("beta", line=5)]
        self._chunks = list(chunks)
        self._fail = fail
        self._configured = filters or Filters()
        self.queries: list[str] = []
        self.parsed: dict[str, str] = {}
        self.files = Files()
        self.missing: str | None = None
        self.beside = False
        # What the session says of a folder that the index above leaves out.
        self.outside: str | None = None
        self.no_model = False
        self.broken: Exception | None = None
        self.prepared = 0
        self._pending = False

    refresh_waits = False

    def hang_up(self) -> None:
        """Hold no call of a daemon."""

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        return self.settings.encodings

    def prepare(self, brief: bool = False) -> None:
        self.prepared += 1
        if self.broken is not None:
            raise self.broken
        if self.no_model:
            raise LanguageModelError("No language model is set.")

    def refresh_pending(self):
        self._pending = True
        return nullcontext()

    def refresh(self, on_progress=None) -> int:
        self._pending = False
        if on_progress is not None:
            on_progress(Progress(EMBED, done=1, total=2))
        if self._fail:
            raise RuntimeError(self._fail)
        return len(self._chunks)

    def reach(self) -> Reach:
        return Reach(self.missing, self.missing is not None and self.beside)

    def left_out(self, found: Sequence[Chunk] = ()) -> str | None:
        return self.outside

    def filters_of(self, query: str = "") -> Filters:
        _text, typed = parse_query(query)
        return typed.or_else(self._configured)

    def also_searched(self, query: str) -> str | None:
        """Return nothing, because no wordbook is here."""
        return None

    def beside_results(self, query: str, *, offered: Offered) -> str | None:
        return beside_results(self.filters_of(query), offered)

    def search(self, query: str, limit: int = 5) -> list[Match]:
        text, _typed = parse_query(query)
        keep = build_result_filter(self.filters_of(query), HOLDS)
        self.queries.append(text)
        chosen = [
            c
            for c in self._chunks
            if text.lower() in (c.symbol or "").lower() and (keep is None or keep(c))
        ]
        return [Match(c, 0.91) for c in chosen[:limit]]

    def chunks(self, query: str = "") -> list[Chunk]:
        # Nothing was stored before this run. The tests that need a
        # stored index bring a session of their own.
        if self._pending:
            return []
        keep = build_result_filter(self.filters_of(query), HOLDS)
        return [c for c in self._chunks if keep is None or keep(c)]

    def complete(self, text: str) -> str:
        return completion.complete(text, Settings(), Path("."))

    def candidates(self, text: str) -> list[str]:
        return completion.candidates(text, Settings(), Path("."))

    def values(self, key: str) -> list[str]:
        return completion.values(key, Settings(), Path("."))

    def warm(self) -> None:
        return None

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return HOLDS(chunk)

    def text_of(self, chunk: Chunk) -> str | None:
        return self.parsed.get(chunk.symbol or "")

    def close(self) -> None:
        return None


async def _ready(app: IshApp, pilot, timeout: float = 5.0) -> None:
    """Wait for the background index worker to finish."""
    waited = 0.0
    while waited < timeout:
        await asyncio.sleep(0.02)
        waited += 0.02
        if app._index_ready:
            return
    raise AssertionError("index never became ready")


async def _until(condition: Callable[[], object], timeout: float = 5.0) -> None:
    """Wait until *condition* holds. Fail after *timeout* seconds."""
    waited = 0.0
    while not condition():
        if waited >= timeout:
            raise AssertionError("the condition never held")
        await asyncio.sleep(0.02)
        waited += 0.02


async def _idle(app: IshApp, timeout: float = 10.0) -> None:
    """Wait until every worker of *app* has finished. Fail after *timeout*.

    A key starts a search worker that waits out the debounce and then
    searches. When no worker runs, the last key has been answered.
    """
    try:
        await asyncio.wait_for(app.workers.wait_for_complete(), timeout)
    except TimeoutError:
        raise AssertionError("the workers never finished") from None


def row_text(app: IshApp, row: int, width: int = 76) -> str:
    """Read row *row* of the result list as plain text, at *width* cells."""
    return app.query_one(OptionList).get_option_at_index(row).prompt.plain(width)


def drawn_parts(found: OptionList, y: int) -> list[tuple[str, Style]]:
    """Return each part of line *y* of *found* that holds text, with its style."""
    return [
        (segment.text, segment.style)
        for segment in found.render_line(y)
        if segment.text.strip() and segment.style is not None
    ]


def unreadable(found: OptionList, y: int) -> list[str]:
    """Return each part of line *y* of *found* that fades into its background.

    A part reads when it reaches ``READABLE``, or reads at least as well
    as the foreground of the highlight, where the theme pairs the two
    below it. A part in a color of the terminal reads only in that
    foreground. The track of a score bar holds no text, so it is left out.
    """
    cursor = found.get_component_rich_style("option-list--option-highlighted")
    faded = []
    for text, style in drawn_parts(found, y):
        if style.meta.get(NO_TEXT):
            continue
        back, fore = style.bgcolor, style.color
        if style.dim:
            faded.append(f"{text!r} is dim")
        elif back is None or fore is None or None in (back.triplet, fore.triplet):
            if fore != cursor.color:
                faded.append(f"{text!r} is {fore}")
        else:
            behind = back.get_truecolor().hex
            ratio = contrast(fore.get_truecolor().hex, behind)
            assert cursor.color is not None
            own = contrast(cursor.color.get_truecolor().hex, behind)
            if ratio < min(READABLE, own):
                faded.append(f"{text!r} reads at {ratio:.2f}")
    return faded


def empty_text(app: IshApp) -> str:
    """Return why the box of the results is empty, or nothing."""
    return app.query_one(PickList).said.plain


def status_text(app: IshApp) -> str:
    """Read the status line at the top as plain text."""
    return app.query_one(StatusLine).render().plain


def two_files() -> list[Chunk]:
    """Return three chunks in two files, ranked so the files interleave."""
    return [
        chunk("alpha_one", line=1),
        replace(chunk("alpha_two", line=3), path=Path("src/other.py")),
        chunk("alpha_three", line=9),
    ]


WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what was asked."""

    def __init__(self, chunk: Chunk = WATCHDOG, *, remote: bool = False) -> None:
        self.chunk = chunk
        # A session of a server shows and opens the text it sent.
        self.remote = remote
        self.settings = Settings()
        self.files = Files()
        self.asked: list[tuple[str, bool]] = []
        self.failure: BaseException | None = None
        self.no_model = False
        self.texts: dict[Chunk, str] = {}
        self.stream = False
        self.narrowed: list[dict] = []
        # The model each question asked for, empty for the default.
        self.models_used: list[str] = []
        self.listing_fails = False
        # The lines of each file that a source of a kept chat reads again.
        self.rereads: dict[Path, Reread] = {}
        # The whole text of each file that a server gives, as read_file does.
        self.wholes: dict[Path, str] = {}

    def encodings_of(self, path: Path, chunk: Chunk | None = None) -> tuple[str, ...]:
        return self.settings.encodings

    def prepare(self, brief: bool = False) -> None:
        if self.no_model:
            raise LanguageModelError("No language model is set.")

    def models(self) -> tuple[str, ...]:
        if self.no_model:
            raise LanguageModelError("No language model is set.")
        return ("sonnet", "haiku")

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        self.asked.append((question, brief))
        self.models_used.append(reading.model if reading else "")
        self.narrowed.append(
            {k: v for k, v in kw.items() if k in ("type", "label", "lang", "under")}
        )
        if kw.get("on_step"):
            kw["on_step"](AnswerStep(SEARCHING))
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure
        part = AnswerPart("The watchdog resets the board.", (self.chunk,))
        blocks: tuple[AnswerBlock, ...] = ()
        if self.stream and not brief:
            blocks = (AnswerBlock("prose", parts=(part,)),)
            kw["on_block"](blocks[0])
        return Answer(parts=(part,), covered=True, sources=(self.chunk,), blocks=blocks)

    # No test keeps a chat unless it gives a store.
    place = "/tree"

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        return f"the watchdog: {question}"

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return self.texts.get(chunk)

    def reread(self, chunk: Chunk) -> Reread:
        gone = Reread(None, f"{chunk.path.name} is gone from the tree.")
        return self.rereads.get(chunk.path, gone)

    def entries(self, kind: str) -> list[dict]:
        return self.listing(kind)

    # Show and open a source as the real session of each place does.
    _sent = RemoteIsh._sent

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        return (RemoteIsh if self.remote else Ish).preview(self, chunk, sent)  # type: ignore[arg-type]

    def opening(self, chunk: Chunk, sent: str | None = None):
        return (RemoteIsh if self.remote else Ish).opening(self, chunk, sent)  # type: ignore[arg-type]

    def _whole(self, chunk: Chunk) -> Whole:
        if chunk.path in self.wholes:
            return Whole(self.wholes[chunk.path])
        return Whole(None, "The server runs ish 0.22.1, which has no read_file tool.")

    def listing(self, kind: str) -> list[dict]:
        if self.listing_fails:
            raise RuntimeError("no index")
        names = {"types": ["code", "doc"], "labels": ["hwe", "sys"]}[kind]
        return [{"name": name, "chunks": 1} for name in names]


class Server(Session):
    """A server lists its types and labels as the JSON of its list tool."""

    def __init__(self, chunk: Chunk = WATCHDOG) -> None:
        super().__init__(chunk, remote=True)

    def entries(self, kind: str) -> list[dict]:
        return json.loads(self.listing(kind))["entries"]

    def listing(self, kind: str) -> str:  # type: ignore[override]
        names = {"types": ["spec"], "labels": ["specs"]}[kind]
        entries = [{"name": name, "chunks": 3} for name in names]
        return json.dumps({"kind": kind, "entries": entries})


async def open_marked(app: ChatApp) -> None:
    """Open the marked source as ctrl+o does, and wait until it opened.

    The chat reads the source on a thread, then opens it from its loop.
    """
    app.action_open_source()
    await app.workers.wait_for_complete([w for w in app.workers if w.group == "open"])


async def ask(app: ChatApp, pilot, line: str, replies: int) -> None:
    """Type *line*, and wait until the chat shows *replies* replies."""
    field = app.query_one("#question", QuestionField)
    for _ in range(200):
        if not app.answering:
            break
        await asyncio.sleep(0.02)
    field.value = line
    await pilot.press("enter")
    for _ in range(200):
        shown = [m.source for m in app.query(Markdown)]
        if len(shown) >= replies and not shown[-1].startswith("*"):
            if not app.answering:
                return
        await asyncio.sleep(0.02)
    raise AssertionError(f"no reply to {line!r}: {shown}")


def replies(app: ChatApp) -> list[str]:
    return [m.source for m in app.query(Markdown)]


def lines(app: ChatApp, selector: str) -> list[str]:
    return [str(s.content) for s in app.query(selector).results(Static)]


def listed(app: ChatApp, width: int = 70) -> list[str]:
    """Return each row of the list of sources at *width*, its spaces folded."""
    sources = app.query_one("#sources", OptionList)
    rows = (sources.get_option_at_index(i).prompt for i in range(sources.option_count))
    return [" ".join(row.plain(width).split()) for row in rows]


class Editor:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[list[str]] = []

    def __call__(self, words, **_kw) -> subprocess.CompletedProcess:
        if self.error is not None:
            raise self.error
        self.calls.append(words)
        return subprocess.CompletedProcess(words, 0)
