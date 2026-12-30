"""The search program of ish: search, answer, pick, and list.

Parse arguments, delegate wiring to the bootstrap module, format output.
``ish.interfaces.cli.run`` is the entry point, and hands a line here
unless it names a program of its own.
"""

import contextlib
import logging
import os
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ish import bootstrap
from ish.application.division import IndexLeft
from ish.application.ports.daemon import NoDaemon
from ish.application.ports.vector_store import (
    LockFailed,
    StoreBusy,
    StoreTooOld,
    StoreUnreadable,
)
from ish.application.refresh import NotRefreshed, told
from ish.domain.chunk import Chunk
from ish.interfaces.busy import ProgressLine, Ticker
from ish.interfaces.cli.args import CHAT, INDEX, LIST, LISTED, CliArgs
from ish.interfaces.format import (
    CreditOf,
    PageOf,
    SourceList,
    answer_footer,
    answer_text,
    answer_usage,
    credit_lines,
    format_brief,
    format_selection,
    format_usage,
    listing_lines,
    render,
    source_list,
)
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain, plain_line
from ish.interfaces.python.api import Ish
from ish.interfaces.python.session import Session
from ish.interfaces.threads import cap_blas_threads
from ish.settings import CONFIG_OPTION, Settings

if TYPE_CHECKING:
    # For the type checker alone. A search loads no code of an answer, of a
    # chat, or of the picker.
    from ish.application.answer import Answer, AnswerStep
    from ish.application.files import Files
    from ish.interfaces.places import Carried, Opened
    from ish.interfaces.stream import StreamedAnswer

log = logging.getLogger("ish.cli")


def _session(args: CliArgs, settings: Settings | None = None) -> Ish:
    """Open the tree of the line, with *settings* in place of those of the line."""
    return Ish(args.path, settings=settings or args.settings, flags=args.overrides)


# How long a program that ends waits for the daemon, once its results are out. A
# daemon that hangs is known after ``HANDSHAKE_SECONDS`` of its client, 2 s. Wait a
# little longer, so the program can name it.
DAEMON_SECONDS = 2.25


def _one_read(args: CliArgs) -> Ish:
    """Open the tree of the line for a command that reads once and ends.

    The command tells the daemon of the read itself, through ``_tell_the_daemon()``.
    """
    return Ish(args.path, settings=args.settings, flags=args.overrides, tells=False)


def _tell_the_daemon(args: CliArgs, ish: Ish) -> None:
    """Have the daemon refresh what *ish* read, and say how old that is.

    Call it once the results are written, because it can wait for the daemon.
    After ``--refresh`` do nothing. The daemon knows of the tree then, and the line
    said what failed.
    """
    sys.stdout.flush()
    if args.settings.refresh:
        return
    ish.use(DAEMON_SECONDS)
    reach = ish.reach()
    for text in (reach.left, reach.aged):
        if text is not None:
            log.warning("%s", text)


def _converting(args: CliArgs, old: StoreTooOld) -> str | None:
    """Return what to say of *old* tables, or None when no daemon answers.

    ``--refresh`` asked the daemon already.
    """
    if args.settings.refresh:
        return None
    with _one_read(args) as ish:
        return ish.convert(old, DAEMON_SECONDS)


def _run_query(args: CliArgs) -> int:
    """Search for the query and print the ranked results.

    Read the index as it is. Then have the daemon refresh it, and say how old
    it is when it is not current. Return 1 for a tree with no index, and build
    none. Return 3 when only the sources beside such a tree answer.
    """
    cap_blas_threads()
    with _one_read(args) as ish:
        state = _filled(ish)
        if state == 1:
            return 1
        shape = args.settings.format
        results = ish.search(args.query)
        found = [chunk for chunk, _ in results]
        excerpts = (
            ish.excerpts(found, args.query)
            if shape == "text"
            else [(None, False)] * len(found)
        )
        for (chunk, score), (text, matched) in zip(results, excerpts, strict=True):
            line = render(
                chunk,
                shape,
                score,
                files=ish.files,
                text=text,
                matched=matched,
                openable=False,
                terminal=on_terminal(shape),
            )
            sys.stdout.write(f"{line}\n")
        if shape == "text":
            _write_credits(ish.credit_of, found)
        _say_left_out(ish.left_out(found))
        if found:
            _say_left_out(ish.beside_results(args.query))
        _tell_the_daemon(args, ish)
    return state


def _say_left_out(text: str | None) -> None:
    """Warn with *text*, when a read has something to say beside its results."""
    if text is not None:
        log.warning("%s", text)


def _write_credits(credit_of: CreditOf, chunks: Sequence[Chunk]) -> None:
    """Print each credit that the texts of *chunks* ask for, once, on stdout.

    Only the text shape shows a text. A line of the other two shapes is a
    result, and a program reads it.
    """
    for line in credit_lines((c.path for c in chunks), credit_of):
        sys.stdout.write(f"{line}\n")


def on_terminal(shape: str) -> bool:
    """Return whether the results in *shape* must hold no control character.

    A person reads the line and text shapes, also through a pipe to a
    pager. An editor reads the grep shape through a pipe, and opens the
    path, so it gets the exact path.
    """
    return shape != "grep" or sys.stdout.isatty()


# The exit code of a run of a tree with no index of its own, that read
# the index of a source beside it. The answer leaves out the tree.
PARTIAL = 3


def _filled(ish: Ish) -> int:
    """Fill an index in memory behind a progress line, and return ``_reached()``.

    A stored index stays as it is.
    """
    if ish.settings.no_cache:
        line = ProgressLine()
        try:
            ish.refresh(on_progress=line.show)
        finally:
            line.clear()
    return _reached(ish)


def _reached(ish: Ish) -> int:
    """Say when the tree has no index, and return the exit code of the run.

    Return 0 to go on with a full answer, ``PARTIAL`` to go on with the
    sources beside the tree, and 1 to stop.
    """
    reach = ish.reach()
    if reach.missing is None:
        return 0
    log.warning("%s", reach.missing)
    return PARTIAL if reach.partial else 1


def _run_ask(args: CliArgs) -> int:
    """Answer the query as a question and print it as Markdown.

    Return 0 when the documents answer it, 2 when they do not, 1 for a
    tree with no index, and 3 for an answer from the sources beside a
    tree with no index, so a script can tell them apart. Show each step
    on stderr while the models work, and keep stdout for the answer, so
    it pipes into an editor. End with a blank line and a table on stderr
    that says where the seconds and tokens went, and the version. Color
    what goes to a terminal. Return 130 on Ctrl-C, with no traceback.
    """
    if not args.query:
        log.error("%s needs a question.", "ish ask" if args.command else "--ask")
        return 1
    # Only `--remote URL` on a line with no command asks a server. A URL
    # from the environment or the user config file is for `ish remote`.
    if _names_a_server(args):
        from ish.interfaces.cli import remote

        return remote.ask(
            args.settings,
            args.query,
            brief=args.brief,
            lang=args.overrides.get("lang") or (),
            under=args.overrides.get("under") or "",
            type=args.overrides.get("type") or (),
            follow_up=continue_line(
                server=True,
                url=args.overrides["remote"],
                config=args.overrides.get(CONFIG_OPTION),
            ),
            copy=args.copy,
        )
    from ish.interfaces.cli import actions

    cap_blas_threads()
    ticker = Ticker()
    with _one_read(args) as ish:
        try:
            state = _filled(ish)
            if state == 1:
                return 1
            answer, text, sources = answered(
                args.settings, ish, args.query, ticker, brief=args.brief
            )
        except KeyboardInterrupt:
            # Ctrl-C reaches a claude child as well, which stops with it.
            # Leave a clean line and the exit code a shell expects.
            ticker.stop()
            sys.stderr.write("ish: interrupted\n")
            return 130
        finally:
            ticker.stop()
        usage = format_usage(answer_usage(answer), versions=versions())
        footer = answer_footer(answer)
        show_answer(
            args.settings,
            text,
            usage,
            brief=args.brief,
            footer=footer,
            sources=sources,
        )
        if state == 0:
            # A tree with no index has said so before the search.
            _say_left_out(answer.note)
        _tell_the_daemon(args, ish)
        then = after_answer(
            args.settings,
            ish,
            args.query,
            answer,
            brief=args.brief,
            copy=args.copy,
            follow_up=continue_line(
                path=args.path, config=args.overrides.get(CONFIG_OPTION)
            ),
        )
    if then == actions.GO_ON:
        return _run_chat(replace(args, command=CHAT, query="", continue_chat=True))
    if then == actions.STOPPED:
        return 130
    return state if answer.covered else 2


def answered(
    settings: Settings,
    session: Session,
    question: str,
    ticker: Ticker,
    *,
    brief: bool,
    lang: Sequence[str] = (),
    under: str = "",
    type: Sequence[str] = (),
    label: Sequence[str] = (),
) -> "tuple[Answer, str, SourceList | None]":
    """Answer *question* on *session*: the answer, its Markdown, and its sources.

    ``ish ask`` and ``ish remote ask`` both answer here. Show each step
    on *ticker*. A terminal gets a full answer a block at a time, as the
    model writes it, and the text then holds what is left of it. When
    the terminal lists the sources one line for each file, the text
    leaves them out, and the sources come apart, from the chunks of the
    answer. Otherwise they are None.
    """
    stream = streamed(
        settings,
        question,
        session.link,
        ticker,
        brief=brief,
        files=session.files,
        credit_of=session.credit_of,
        page_of=session.page_of,
    )
    answer = session.ask(
        question,
        on_step=lambda step: report_step(ticker, step),
        brief=brief,
        lang=lang,
        under=under,
        type=type,
        label=label,
        **({"on_block": stream.block} if stream else {}),
    )
    if stream:
        text = stream.rest(answer, kind_of=session.kind_of)
        if not _lists_by_file(settings):
            return answer, text, None
        sources = source_list(
            answer.covered,
            stream.cited,
            session.link,
            session.kind_of,
            session.files,
            credit_of=session.credit_of,
        )
        return answer, text, sources
    text, _cited = answer_markdown(session, question, answer, brief=brief)
    return answer, text, None


def answer_markdown(
    session: Session, question: str, answer: "Answer", *, brief: bool
) -> tuple[str, list[Chunk]]:
    """Return the Markdown that a pipe gets of *answer*, and its sources by number.

    A terminal numbers the sources the same way. A brief answer names
    no source.
    """
    if brief:
        return plain(format_brief(answer)), []
    text, cited = answer_text(
        answer,
        question,
        session.link,
        kind_of=session.kind_of,
        files=session.files,
        credit_of=session.credit_of,
        page_of=session.page_of,
    )
    return plain(text), cited


def _lists_by_file(settings: Settings) -> bool:
    """Return True when a terminal lists the sources one line for each file."""
    from ish.interfaces.cli.terminal import COMPACT

    return settings.render and settings.source_list == COMPACT


def continue_line(
    *,
    server: bool = False,
    path: Path | None = None,
    url: str = "",
    config: str | None = None,
) -> str:
    """Return the line that goes on with the last chat kept, for a person to paste.

    The hint after an answer of ``ish ask`` and the hint at the end of a
    chat both show it. Name *path* when it is not the working directory,
    the server when the line named it with *url*, and the *config* file
    the line named, so the line reads the same tree under the same
    settings. A path on another drive of Windows has no relative form,
    so name it whole.
    """
    words = ["ish", "remote", "chat"] if server else ["ish", "chat"]
    words.append("--continue")
    if path is not None:
        try:
            where = os.path.relpath(path)
        except ValueError:
            where = str(path)
        if where != ".":
            words.append(where)
    if url:
        words += ["--url", url]
    if config:
        words += ["-c", config]
    return shlex.join(words)


def hint(settings: Settings, line: str) -> None:
    """Write *line* on stderr for a person, grey when stderr takes color.

    Write nothing when stderr is no terminal, so a pipe or a script sees
    no change.
    """
    if not sys.stderr.isatty():
        return
    line = plain_line(line)
    if resolve_color(settings.color, sys.stderr):
        from ish.interfaces.cli.terminal import grey

        line = grey(line)
    sys.stderr.write(f"{line}\n")


def after_answer(
    settings: Settings,
    session: Session,
    question: str,
    answer: "Answer",
    *,
    brief: bool,
    copy: bool,
    follow_up: str,
) -> str:
    """Keep *answer*, copy it with *copy*, and wait for a key with ``ask_actions``.

    ``ish ask`` and ``ish remote ask`` both end here, after the answer
    shows. Keep the answer as a chat of one turn, so *follow_up* goes on
    with it. Return ``actions.GO_ON`` when the person goes on in a chat,
    which the caller starts, ``actions.STOPPED`` for Ctrl-C, and
    ``actions.DONE`` otherwise. The line of the keys stands for the
    ``Follow up:`` line, because ``c`` goes on at once. The ``Follow up:``
    line comes last, after the line of a copy and after a wait that ends
    with no chat, so the command stays on the screen for later. It shows
    only when the store holds the answer.
    """
    from ish.interfaces import chat_log
    from ish.interfaces.cli import actions

    kept = chat_log.keep_answer(session, question, answer, brief=brief)
    waits = actions.offered(settings, brief=brief)
    ended = actions.DONE
    if copy or waits:
        markdown, cited = answer_markdown(session, question, answer, brief=brief)
        if copy:
            actions.copy_answer(settings, markdown)
        if waits:
            ended = actions.wait(settings, session, markdown, cited, kept=kept)
    if ended == actions.DONE and kept:
        from ish.interfaces.cli.terminal import fitted_line

        columns = shutil.get_terminal_size().columns
        hint(settings, fitted_line(plain_line(f"Follow up: {follow_up}"), columns))
    return ended


def _names_a_server(args: CliArgs) -> bool:
    """Return True when the line has no command and gives ``--remote URL``."""
    return not args.command and bool(args.overrides.get("remote"))


def versions(server: str = "", host: str = "") -> str:
    """Name the version of this ish, and the server at *host* that answered."""
    from ish.interfaces.cli.args import installed_version

    mine = f"ish {installed_version()}"
    return plain_line(f"{mine} · server {server} at {host}") if host else mine


def streamed(
    settings: Settings,
    question: str,
    link: Callable[[Chunk], str],
    ticker: Ticker,
    *,
    brief: bool,
    files: "Files | None" = None,
    credit_of: CreditOf | None = None,
    page_of: PageOf | None = None,
) -> "StreamedAnswer | None":
    """Return what shows a full answer on a terminal as it is written, or None.

    A pipe and a brief answer get the whole text at its end, as before.
    Write each block above the busy line, and draw it as ``show_answer``
    draws the rest of the answer. Name a file of a tree on a server
    through *files*, and end the sources with what *credit_of* gives. Mark
    the link of a source that has a page by *page_of*.
    """
    if brief or not sys.stdout.isatty():
        return None
    from ish.interfaces.stream import StreamedAnswer

    render = None
    if settings.render:

        def render(text: str) -> str:
            # A citation of a block opens the source the stream numbered.
            return drawn(settings, text, links=stream.links())

    stream = StreamedAnswer(
        question,
        link,
        write=ticker.above,
        render=render,
        files=files,
        sources=not _lists_by_file(settings),
        credit_of=credit_of,
        page_of=page_of,
    )
    return stream


def drawn(
    settings: Settings,
    text: str,
    links: dict[int, str] | None = None,
    sources: SourceList | None = None,
) -> str:
    """Return the Markdown *text* of an answer in the compact form of a terminal.

    Link each citation through *links*, *sources*, or the sources that
    *text* lists. End with *sources*, one line for each file.
    """
    from ish.interfaces.cli.terminal import compact

    return compact(
        text,
        width=shutil.get_terminal_size().columns,
        color=resolve_color(settings.color, sys.stdout),
        theme=settings.render_theme,
        links=links,
        sources=sources,
    )


def show_answer(
    settings: Settings,
    answer: str,
    usage: str,
    *,
    brief: bool,
    footer: str = "",
    sources: SourceList | None = None,
) -> None:
    """Print *answer* on stdout, and below it the *usage* table on stderr.

    Print the Markdown as it is, so a copy from the terminal is the text
    that a pipe gets. With ``render``, a terminal shows the full answer
    in its compact form, with *sources* one line for each file, and a
    pipe still gets the Markdown. Under the compact form, show the one
    line of *footer* in place of the table, unless ``timing`` asks for
    the table. Grey the table when its stream
    takes color. Leave a blank line above the table, so it reads apart
    from the answer.
    """
    from ish.interfaces.cli.terminal import fitted_footer, grey

    compact = settings.render and not brief and sys.stdout.isatty()
    if compact:
        answer = drawn(settings, answer, sources=sources)
    sys.stdout.write(f"{answer}\n")
    sys.stdout.flush()
    if compact and footer and not settings.timing:
        usage = fitted_footer(plain_line(footer), shutil.get_terminal_size().columns)
    usage = plain(usage)
    if resolve_color(settings.color, sys.stderr):
        usage = "\n".join(grey(line) for line in usage.split("\n"))
    sys.stderr.write(f"\n{usage}\n")


def report_step(ticker: Ticker, step: "AnswerStep") -> None:
    """Show *step* on the busy line, and leave a follow-up search standing."""
    from ish.application.answer import FOLLOWING

    if step.stage == FOLLOWING:
        ticker.note(str(step))
    ticker.show(str(step))


def _sync_terminal_size() -> None:
    """Tell Textual the real terminal size when stdout is not it.

    Textual measures the terminal through stdout, which
    `nvim $(ish -i src/)` redirects to a pipe for the selection. Reading
    COLUMNS and LINES comes first, before Textual ever queries stdout, so
    setting them from the terminal that stdin still faces keeps the
    picker sized to the real window instead of a frozen 80x24 fallback.
    """
    if sys.stdout.isatty():
        return
    for stream in (sys.stdin, sys.stderr):
        try:
            if not stream.isatty():
                continue
            size = os.get_terminal_size(stream.fileno())
        except OSError:
            continue
        os.environ.setdefault("COLUMNS", str(size.columns))
        os.environ.setdefault("LINES", str(size.lines))
        return


def _run_tui(args: CliArgs) -> int:
    """Run the interactive TUI and print the selection to stdout.

    Textual draws on stderr-safe terminal streams, so stdout stays
    reserved for the selection and supports `nvim $(ish -i src/)`.
    When stdout is a terminal, enter opens the result in that terminal
    and nothing is printed. A question then starts the chat, which goes
    back to the search.
    """
    from ish.interfaces.cli import opening
    from ish.interfaces.places import Opened, Refresh

    _sync_terminal_size()
    # A pipe gets the selection, and no chat.
    asks = sys.stdout.isatty()
    settings, narrowing = args.settings, {}
    if asks:
        settings, narrowing = opening.for_chat_of_a_tree(settings)
    session = _session(args, settings)
    first = Opened(session, narrowing, Refresh(session))
    turns = Turns(first, args.settings, args.overrides, chat=asks, path=args.path)
    with contextlib.closing(turns.places):
        return turns.from_search()


class Turns:
    """The picker and the chat of one program, which run in turn.

    ``ish -i``, ``ish chat``, and ``ish remote chat`` all run here. Both windows
    read the same ``Places``, so the session of a tree, its index, and its
    refresh stay open from one window to the next. *first* is the place that the
    line named, at *path* for a tree of this machine. *settings* are those of the
    line, and *follow_up* is the line that goes on with its chat later. With
    *chat*, each place opens with the settings of a chat. *full* is for the line
    chat of a pipe.
    """

    def __init__(
        self,
        first: "Opened",
        settings: Settings,
        overrides: Mapping[str, Any],
        *,
        chat: bool = True,
        path: Path | None = None,
        full: bool = False,
        follow_up: str = "",
    ) -> None:
        from ish.interfaces.cli import opening
        from ish.interfaces.cli.chat import Later
        from ish.interfaces.places import NOTHING

        self.places = opening.places(first, settings, overrides, chat=chat)
        self._first = first
        self._path = path
        self._settings = settings
        self._config = overrides.get(CONFIG_OPTION)
        self._full = full
        if path is not None:
            follow_up = continue_line(path=path, config=self._config)
        self._follow_up = follow_up
        self._later = Later()
        # The filters of the line, for the first search of the server that it named.
        self._line_query = opening.query_of(first)
        # What the next picker and the next chat get.
        self._search: Carried = NOTHING
        self._chat: Carried = NOTHING
        # The theme that the last window ended in, or nothing before the first.
        # A second question to the terminal can get another answer, or none.
        self._theme = ""

    def from_search(self) -> int:
        """Show the picker first. Return the exit code of the program."""
        from ish.interfaces.tui.app import AskThis

        while isinstance(ended := self._pick(), AskThis):
            code = self._ask(ended.query)
            if code is not None:
                return code
        self._later.tell(self._settings, self._config)
        return _print_selection(ended[0], self.places.shown) if ended else 0

    def from_chat(self, *, go_on: bool = False) -> int:
        """Show the chat first. Return the exit code of the program."""
        code = self._ask(go_on=go_on)
        return self.from_search() if code is None else code

    def _pick(self) -> Any:
        """Run the picker, on each place in turn. Return what the last one gave."""
        from ish.interfaces.places import in_turn
        from ish.interfaces.tui.app import AskThis

        if self._line_query and self.places.shown is self._first:
            self._search = replace(self._search, text=self._line_query)
            self._line_query = ""
        ended = in_turn(self.places, self._picker, self._search)
        if isinstance(ended, AskThis):
            self.places.shown.workers.extend(ended.workers)
            self._search = ended.carried
        return ended

    def _picker(self, carried: "Carried") -> Any:
        """Run one picker on the place that shows, and return its value."""
        from ish.interfaces import updates
        from ish.interfaces.cli.opening import turn_to_search
        from ish.interfaces.cli.terminal import tui_theme
        from ish.interfaces.places import Refresh
        from ish.interfaces.tui.app import IshApp

        now = self.places.shown
        turn_to_search(now)
        if now.refresh is None and now.place.host is None:
            now.refresh = Refresh(now.session)
        own = now.session.settings
        # A terminal opens the result here.
        terminal = sys.stdout.isatty()
        app = IshApp(
            now.session,
            _root_of(now, self._first, self._path),
            limit=own.tui_limit,
            debounce_ms=own.tui_debounce_ms,
            theme=self._theme or tui_theme(self._settings.tui_theme),
            find_update=lambda: updates.available(self._settings.check_updates),
            config=self._config,
            opens=terminal,
            asks=terminal,
            refresher=now.refresh,
            places=self.places,
            carried=carried,
        )
        ended = app.run()
        self._theme = app.theme
        if app.theme_failure:
            hint(self._settings, app.theme_failure)
        return ended

    def _ask(self, question: str = "", *, go_on: bool = False) -> int | None:
        """Run the chat on the place that shows, and ask *question* when it opens.

        A question of the picker is a new subject, so it starts a new chat, under
        the model and the filters of the last one. That one stays among the kept
        chats. With no question, go on with the last one. Return None when the
        person goes back to the search, and else the exit code: 1 for a tree with
        no index, and 3 when only the sources beside such a tree answer.
        """
        from ish.interfaces.cli import chat
        from ish.interfaces.cli.opening import turn_to_chat
        from ish.interfaces.places import Refresh, ToSearch

        now = self.places.shown
        here = now.place.host is None
        state = 0
        if here:
            cap_blas_threads()
            state = _reached(now.session)
            if state == 1:
                return 1
            if state == 0 and now.refresh is None:
                now.refresh = Refresh(now.session)
        turn_to_chat(now)
        if question:
            self.places.keep(replace(self.places.kept, chat=None))
        # The options that F2 changed in the picker hold in the chat too.
        options = self._search.options
        carried = replace(self._chat, theme=self._theme, options=options)
        ended = chat.run(
            now.session,
            self._settings,
            full=self._full,
            terminal=chat.on_a_terminal(),
            narrowing=now.narrowing,
            go_on=go_on,
            follow_up=(
                self._follow_up
                if now is self._first
                else chat.line_of(now.place, self._config)
            ),
            where="tree" if here else "server",
            tree=_root_of(now, self._first, self._path) if here else None,
            config=self._config,
            refresher=now.refresh,
            question=question,
            places=self.places,
            carried=carried,
            later=self._later,
        )
        if not isinstance(ended, ToSearch):
            return ended or state
        self.places.shown.workers.extend(ended.workers)
        self._chat = ended.carried
        self._theme = ended.carried.theme
        self._search = replace(
            self._search,
            found=self._search.found if self.places.shown is now else None,
            theme=self._theme,
            options=ended.carried.options,
        )
        return None


def _root_of(now: "Opened", first: "Opened", path: Path | None) -> Path:
    """Return the path that the picker names for *now*.

    The place *first*, which the line started on, keeps the *path* of the line. A
    server has no path here, so it gets the working directory.
    """
    if now is first and path is not None:
        return path
    return Path.cwd() if now.place.host is not None else now.place.path


def _print_selection(chunk: Chunk, now: "Opened") -> int:
    """Print where *chunk*, the result that the person picked in *now*, opens.

    A result whose original is a web page gives the address of the page. A
    path of a server names no file here, so print the copy that
    ``copies.opening()`` writes. Return 1 when the server gives no text
    for one.
    """
    page = now.session.page_of(chunk)
    if page:
        place = page
    elif now.place.host is None:
        place = format_selection(chunk, now.session.files)
    else:
        found = now.session.opening(chunk)
        if found.file is None:
            log.error("%s", found.missing)
            return 1
        if found.note:
            hint(now.session.settings, found.note)
        place = f"{found.file}:{found.line}"
    # A pipe gets the exact path, which a program opens.
    shown = plain_line(place) if sys.stdout.isatty() else place
    sys.stdout.write(f"{shown}\n")
    return 0


def _refresh_all(ish: Ish) -> int:
    """Refresh each index of the path behind the progress line. Return the chunks."""
    cap_blas_threads()
    line = ProgressLine()
    try:
        return ish.index(on_progress=line.show)
    finally:
        line.clear()


def _run_index(args: CliArgs) -> int:
    """Build or refresh the index of the path, and say how many chunks it holds.

    For a folder inside an indexed tree, say which tree holds its files, or
    that the index leaves them out. A folder with indexes below it alone gets
    none of its own, so say which ones this run refreshed.
    """
    with _session(args) as ish:
        held = _refresh_all(ish)
        owner, below, left_out = ish.owner, ish.read_below(), ish.left_out()
    _say_left_out(left_out)
    if owner != ish.path and left_out is None:
        shown = plain_line(f"The index of {owner} holds {ish.path}.")
        print(shown, file=sys.stderr)
    chunks = f"{held} chunk" if held == 1 else f"{held} chunks"
    said = f"The index of {owner} holds {chunks}."
    if below:
        indexes = "1 index" if len(below) == 1 else f"{len(below)} indexes"
        said = (
            f"{owner} has no index of its own. A search of it reads the {indexes} "
            f"below it, with {chunks}."
        )
    print(plain_line(said), file=sys.stderr)
    return 0


def _refresh_first(args: CliArgs) -> bool:
    """Do what ``--refresh`` asks before the rest of the line.

    Return False when the index stays as it is, and warn. The rest of the line
    still reads it. With no daemon and no ``--here``, stop the line.
    """
    with Ish(args.path, settings=args.settings, flags=args.overrides) as ish:
        try:
            _refresh_all(ish)
        except IndexLeft as exc:
            log.log(logging.INFO if told(exc) else logging.WARNING, "%s", exc)
        except NotRefreshed as exc:
            if isinstance(exc.__cause__, NoDaemon):
                raise
            log.log(logging.INFO if exc.said else logging.WARNING, "%s", exc)
        else:
            return True
    return False


def _run_chat(args: CliArgs) -> int:
    """Chat about the files of the path, until the person ends it.

    The person can go on in another tree or on the server, and in the search.

    Start at once on what the index holds, and refresh the index on a
    thread, as the picker does. After an upgrade that reads every file
    again, a refresh takes minutes, and the chat does not wait for it.
    Return 1 for a tree with no index, and build none. Return 3 when
    only the sources beside such a tree answer.
    """
    from ish.interfaces.cli import opening
    from ish.interfaces.places import Opened

    settings, narrowing = opening.for_chat_of_a_tree(args.settings)
    first = Opened(_session(args, settings), narrowing)
    turns = Turns(first, args.settings, args.overrides, path=args.path, full=args.full)
    with contextlib.closing(turns.places):
        return turns.from_chat(go_on=args.continue_chat)


def _run_scan(args: CliArgs) -> int:
    """Scan the path and list every chunk in the plain output format."""
    ish = Ish(args.path, settings=args.settings)
    shape = args.settings.format
    chunks = ish.scan()
    files = ish.scan_files
    for chunk in chunks:
        shown = render(
            chunk,
            shape,
            files=files,
            openable=False,
            terminal=on_terminal(shape),
        )
        sys.stdout.write(f"{shown}\n")
    if shape == "text":
        _write_credits(files.credit_of, chunks)
    return 0


def _run_listing(args: CliArgs) -> int:
    """List each source, label, or type, with the chunks it holds, one a line.

    Return 1 for a tree with no index, and 3 when only the sources beside
    such a tree are listed, as a search does.
    """
    cap_blas_threads()
    with _one_read(args) as ish:
        state = _filled(ish)
        if state == 1:
            return 1
        for line in listing_lines(ish.listing(args.listed)):
            sys.stdout.write(f"{line}\n")
        _tell_the_daemon(args, ish)
    return state


def _run_forget(args: CliArgs) -> int:
    """Remove the stored index of every tree at or under the path, and say what went.

    Run before the path is looked for on disk. The tree is usually gone,
    which is the reason to forget its index.
    """
    try:
        removed = Ish(args.path, settings=args.settings).forget()
    except (LookupError, LockFailed, StoreBusy) as exc:
        log.error("%s", exc)
        return 1
    for tree, files in removed.items():
        line = plain_line(f"Removed the index of {tree}: {len(files)} file(s).")
        print(line, file=sys.stderr)
    return 0


def _run_sweep(args: CliArgs) -> int:
    """Delete the vectors no index of the repository references, and say how many."""
    cap_blas_threads()
    try:
        swept = Ish(args.path, settings=args.settings).sweep()
    except (LookupError, LockFailed, StoreUnreadable) as exc:
        log.error("%s", exc)
        return 1
    print(f"Swept {swept} vector(s) no index references.", file=sys.stderr)
    return 0


def _warn_of_replaced_flag(args: CliArgs) -> None:
    """Name the command that replaces ``--ask``, ``--brief``, or ``--remote``.

    Write one line for a line with no command, and nothing for a line
    that starts with one. Never write the URL: the address of a server
    is not for a log.
    """
    if args.command:
        return
    brief = " --brief" if args.brief else ""
    if _names_a_server(args):
        if args.ask:
            log.warning(
                "--remote goes away in a later release. "
                "Use: ish remote ask QUESTION%s --url URL",
                brief,
            )
            return
        # Only a question follows the flag to its server.
        log.warning(
            "--remote goes away in a later release. "
            "This line reads the tree on this machine. "
            "To search the server, use: ish remote search QUERY --url URL"
        )
        return
    if not args.ask:
        return
    flag = "--brief" if args.brief else "--ask"
    # A URL from the environment or a config file asked the server
    # before `ish remote` took that work. Say where the answer comes from.
    server = (
        f". This answer comes from this machine. To ask the server, use: "
        f"ish remote ask QUESTION{brief}"
        if args.settings.remote
        else ""
    )
    log.warning(
        "%s goes away in a later release. Use: ish ask QUESTION%s%s",
        flag,
        brief,
        server,
    )


def main(argv: list[str] | None = None) -> int:
    """Run the search program from the command line. Return an exit code.

    Accept *argv* for testability. Default to ``sys.argv[1:]``.
    """
    setup_logging(color=False)
    try:
        args = CliArgs.from_args(argv)
    except Exception as exc:
        # The settings did not say how to log, so report and stop.
        print(plain(f"ish: {exc}"), file=sys.stderr)
        return 1

    setup_logging(
        verbosity=args.settings.verbosity, color=resolve_color(args.settings.color)
    )
    _warn_of_replaced_flag(args)

    if args.settings.forget:
        return _run_forget(args)
    if args.settings.sweep:
        return _run_sweep(args)

    try:
        # Read the sources option here, where an invalid entry is reported.
        located = bootstrap.locate(args.settings, args.path)
        if located is None:
            log.error("Path does not exist: %s", args.path)
            return 1
        args = replace(args, path=located)
        if args.command == INDEX:
            return _run_index(args)
        refreshed = not args.settings.refresh or _refresh_first(args)
        if args.command == CHAT:
            return _run_chat(args)
        if args.command == LIST and args.listed != LISTED[0]:
            return _run_listing(args)
        if args.ask:
            return _run_ask(args)
        if args.query:
            return _run_query(args)
        if args.interactive:
            return _run_tui(args)
        # A line that only lists files can be there for its refresh alone.
        return _run_scan(args) or int(not refreshed)
    except (IndexLeft, StoreUnreadable) as exc:
        # The refresh of this line can have said it.
        said = _converting(args, exc) if isinstance(exc, StoreTooOld) else None
        log.log(logging.INFO if told(exc) else logging.ERROR, "%s", said or exc)
    except NotRefreshed as exc:
        log.log(logging.INFO if exc.said else logging.ERROR, "%s", exc)
    except Exception as exc:
        log.error("%s", exc)
        log.debug("Traceback:", exc_info=True)
        if not args.settings.language_model and _no_model(exc):
            from ish.interfaces.cli import setup

            setup.offer("answers")
    return 1


def _no_model(exc: Exception) -> bool:
    """Say whether *exc* says that no language model can answer."""
    from ish.application.ports.language_model import LanguageModelError

    return isinstance(exc, LanguageModelError)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
