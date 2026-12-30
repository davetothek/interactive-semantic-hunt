"""Test the commands that steer a chat, as every chat front end runs them."""

import json
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow, Reason
from ish.application.chat import Chat, NothingToRead, Reading
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import (
    AGAIN,
    CHAT_COMMANDS,
    CHAT_HINTS,
    DELETE_WHILE_REPLYING,
    EXAMPLE_QUESTIONS,
    LABELS,
    MAY_HAVE_CHANGED,
    MODELS,
    NO_PIN,
    NO_REASON,
    NOT_READ_AGAIN,
    READ_AGAIN,
    READING_AGAIN,
    REPLACE,
    RETRY_ASKS,
    SAME,
    TYPES,
    Conversation,
    FailedAnswer,
    KeptText,
    Suggestion,
    chat_commands,
    command_of,
    copy_text,
    export,
    export_form,
    exports,
    failed_answer,
    filters_line,
    first_mark,
    fork,
    forked_line,
    help_lines,
    kept_chunk,
    kept_credits,
    kept_opening,
    model_failed,
    picked,
    pin,
    place_of,
    read_kept,
    refresh_failed,
    reply_text,
    retried_question,
    standing,
    steer,
    steering_words,
    stopped_text,
    suggestions,
    taken,
    unpin,
    why,
    without_sources,
)
from ish.interfaces.copies import Opening
from ish.interfaces.plain import plain
from ish.interfaces.python.session import Reach, Reread
from ish.interfaces.stream import CHANGED
from ish.settings import Settings
from tests.unit.interfaces import copy_rule

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what each ask got."""

    place = "/tree"

    def __init__(self) -> None:
        self.settings = Settings()
        self.files = Files()
        self.asked: list[tuple[str, dict]] = []
        self.answers = ["The watchdog resets the board."]

    def prepare(self, brief: bool = False) -> None:
        pass

    def models(self) -> tuple[str, ...]:
        return ("sonnet", "haiku")

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        given = {k: v for k, v in kw.items() if k in ("lang", "type", "label", "under")}
        self.asked.append((question, {**given, "model": reading.model}))
        text = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return Answer(
            parts=(AnswerPart(text, (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG,),
            model=reading.model or "sonnet",
            seconds=1.5,
            cost_usd=0.01,
        )

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return Reach()

    def title(self, turn: object) -> str:
        return getattr(self, "titled", "")

    def query_for(self, question: str, history: str, stop=None) -> str:
        return question

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return None


def _chat() -> Chat:
    return Conversation(Session()).chat


class TestSteer:
    """One function runs /model, /type, /label, and /under for every front end."""

    def test_model_alone_names_the_model_in_use_and_the_choices(self) -> None:
        assert steer(_chat(), "/model") == "Model: sonnet. Choices: sonnet, haiku."

    def test_model_with_a_name_chooses_it(self) -> None:
        chat = _chat()
        assert (
            steer(chat, "/model", " haiku ") == "Model: haiku. Choices: sonnet, haiku."
        )
        assert chat.model == "haiku"

    def test_a_filter_command_names_the_filters_and_alone_clears(self) -> None:
        chat = _chat()
        assert steer(chat, "/type", "doc") == "Filters: type:doc"
        assert steer(chat, "/under", "src/") == "Filters: type:doc under:src/"
        assert steer(chat, "/type") == "Filters: under:src/"
        assert steer(chat, "/under", "") == "Filters: none"

    def test_another_word_is_refused(self) -> None:
        with pytest.raises(ValueError, match="/lang is no command that steers"):
            steer(_chat(), "/lang", "cpp")

    def test_the_line_of_the_filters(self) -> None:
        assert filters_line(Filters()) == "Filters: none"
        assert filters_line(Filters(label=("hwe",))) == "Filters: label:hwe"

    def test_a_command_line_splits_at_its_first_space(self) -> None:
        assert command_of(" /under  src/a b ") == ("/under", "src/a b")
        assert command_of("/retry") == ("/retry", "")


class TestTaken:
    """A type, a label, or a path of the command line starts as a chat filter."""

    def test_the_chat_filters_leave_the_rest(self) -> None:
        filters, rest = taken(
            {"lang": ["cpp"], "type": ("doc",), "label": "hwe", "under": "src/"}
        )
        assert filters == Filters(under="src/", type=("doc",), label=("hwe",))
        assert rest == {"lang": ["cpp"]}

    def test_no_narrowing_and_empty_values_are_no_filter(self) -> None:
        assert taken(None) == (Filters(), {})
        assert taken({"type": "", "label": 3, "under": None}) == (Filters(), {})


class TestAConversationSteered:
    """The window and the GUI run the commands through Conversation."""

    def test_the_filters_of_the_chat_win_over_the_narrowing(self) -> None:
        session = Session()
        conversation = Conversation(
            session,
            narrowing=lambda: {"lang": ("cpp",), "type": ("code",)},
            filters=Filters(type=("doc",)),
        )
        conversation.reply("why")
        conversation.steer("/under", "src/")
        conversation.reply("and?")
        assert session.asked[0][1] == {"lang": ("cpp",), "type": ("doc",), "model": ""}
        assert session.asked[1][1]["under"] == "src/"

    def test_a_reply_says_what_its_turn_took_in_one_line(self) -> None:
        reply = Conversation(Session()).reply("why")
        assert reply.usage == "1.5 s · sonnet · read 1 chunk · $0.010"

    def test_timing_shows_the_table_in_place_of_the_line(self) -> None:
        session = Session()
        session.settings = Settings(timing=True)
        reply = Conversation(session).reply("why")
        assert reply.usage.splitlines()[-1].split() == [
            "total",
            "1.5",
            "s",
            "about",
            "$0.0100",
        ]

    def test_retry_and_edit_take_the_place_of_the_last_turn(self) -> None:
        session = Session()
        session.answers = ["First.", "Again.", "Edited."]
        conversation = Conversation(session)
        conversation.reply("what does the watchdog doo")
        again = conversation.retry()
        assert "Again." in again.text
        assert conversation.last_question() == "what does the watchdog doo"
        edited = conversation.edit("what does the watchdog do")
        assert "Edited." in edited.text
        assert [t.question for t in conversation.chat.turns] == [
            "what does the watchdog do"
        ]

    def test_retry_before_an_answer_says_so(self) -> None:
        with pytest.raises(LookupError, match="There is no answer yet"):
            Conversation(Session()).retry()

    def test_a_kept_chat_goes_on_with_the_model_and_the_filters(self) -> None:
        session = Session()
        conversation = Conversation(session, model="haiku")
        conversation.steer("/type", "doc")
        kept = StoredChat(
            "abc", "/tree", 1.0, 2.0, (StoredTurn("why", "It resets.", "It resets."),)
        )
        conversation.resume(kept)
        assert conversation.chat.id == "abc"
        assert conversation.chat.model == "haiku"
        assert conversation.chat.filters == Filters(type=("doc",))
        conversation.reply("and?")
        assert session.asked[0][1] == {"type": ("doc",), "model": "haiku"}

    def test_a_kept_chat_retries_its_last_question_as_a_new_turn(self) -> None:
        """Every front end opens a kept chat through start_chat() alike."""
        session = Session()
        session.answers = ["Again."]
        conversation = Conversation(session)
        kept = StoredChat(
            "abc", "/tree", 1.0, 2.0, (StoredTurn("why", "It resets.", "It resets."),)
        )
        conversation.resume(kept)
        assert standing(conversation.chat) == AGAIN
        assert retried_question(conversation.chat) == "why"
        again = conversation.retry()
        assert "Again." in again.text
        assert [t.question for t in conversation.chat.turns] == ["why"]
        assert standing(conversation.chat) == REPLACE

    def test_retried_question_names_the_command_with_no_question(self) -> None:
        assert retried_question(Conversation(Session()).chat) == "/retry"

    def test_the_store_keeps_the_new_turn_in_place_of_the_last(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path / "chats")
        session = Session()
        session.answers = ["First.", "Second.", "Again."]
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        conversation.reply("and?")
        conversation.retry()
        (kept,) = store.chats()
        assert [(t.question, t.said) for t in kept.turns] == [
            ("why", "First."),
            ("and?", "Again."),
        ]


RESET = Chunk(Path("src/reset.c"), "", "function", "cpp", "reset", 10, 20)


def reasoned_chat(*reasons: Reason) -> Chat:
    """Return a chat whose one answer cites the watchdog and read *reasons*."""

    def ask(asked: str, reading: Reading, brief: bool) -> Answer:
        return Answer(
            parts=(AnswerPart("It resets.", (WATCHDOG,)),),
            covered=True,
            sources=tuple(reason.chunk for reason in reasons),
            reasons=reasons,
        )

    chat = Chat(ask)
    chat.ask("what does the watchdog do")
    return chat


class TestPin:
    """/pin N and /unpin, as every chat front end runs them."""

    def test_pin_needs_an_answer(self) -> None:
        with pytest.raises(LookupError, match="no answer yet"):
            pin(_chat(), [], "1")

    def test_pin_alone_names_the_pins(self) -> None:
        chat = _chat()
        assert pin(chat, [], "") == NO_PIN
        chat.pin(WATCHDOG)
        assert pin(chat, [], " ") == "Pinned: docs/boot.md:1-3"

    def test_pin_n_pins_source_n_of_the_last_reply(self) -> None:
        chat = reasoned_chat(Reason(WATCHDOG, 0.9, "doc"))
        assert pin(chat, [WATCHDOG, RESET], "2") == "Pinned: src/reset.c:10-20"
        assert chat.pins == (RESET,)

    @pytest.mark.parametrize("value", ["0", "3", "two"])
    def test_a_number_that_names_no_source_is_refused(self, value: str) -> None:
        chat = reasoned_chat(Reason(WATCHDOG, 0.9, "doc"))
        with pytest.raises(ValueError, match="/pin 1 to /pin 2"):
            pin(chat, [WATCHDOG, RESET], value)

    def test_a_reply_that_cites_nothing_has_nothing_to_pin(self) -> None:
        chat = reasoned_chat(Reason(WATCHDOG, 0.9, "doc"))
        with pytest.raises(ValueError, match="cites no source"):
            pin(chat, [], "1")

    def test_unpin_clears_the_pins(self) -> None:
        chat = _chat()
        chat.pin(WATCHDOG)
        assert unpin(chat) == NO_PIN
        assert chat.pins == ()

    def test_the_filters_and_the_pins_in_a_line_and_in_words(self) -> None:
        assert filters_line(Filters(), (WATCHDOG,)) == "Filters: none · 1 pinned"
        assert steering_words(Filters(type=("doc",)), (WATCHDOG,)) == (
            "type:doc 1 pinned"
        )
        assert steering_words(Filters(), (WATCHDOG, RESET)) == "2 pinned"
        assert steering_words(Filters(type=("doc",))) == "type:doc"


class TestWhy:
    """/why names the score, the slot, and the rerank of each source."""

    def test_why_needs_an_answer(self) -> None:
        with pytest.raises(LookupError, match="no answer yet"):
            why(_chat(), [])

    def test_each_source_with_its_number_its_score_and_its_slot(self) -> None:
        chat = reasoned_chat(
            Reason(WATCHDOG, 0.8123, "doc", "haiku"),
            Reason(RESET, None, "pinned"),
        )
        lines = why(chat, [WATCHDOG], kind_of=lambda chunk: chunk.language).split("\n")
        assert lines == [
            "Why the last answer read each source, best first:",
            "[1] docs/boot.md:1-3  markdown  Watchdog  score 0.812  slot doc"
            "  chosen by haiku",
            "- src/reset.c:10-20  cpp  reset  no score  slot pinned",
            NO_REASON,
        ]

    def test_no_rerank_says_nothing_of_one(self) -> None:
        text = why(reasoned_chat(Reason(WATCHDOG, 0.5, "overall")), [WATCHDOG])
        assert text.endswith("slot overall")

    def test_an_answer_with_no_reason_says_so(self) -> None:
        assert why(reasoned_chat(), []) == "The last answer read no source."


class TestForkAndExport:
    def test_fork_needs_a_number(self) -> None:
        with pytest.raises(ValueError, match="/fork N"):
            fork(Session(), reasoned_chat(), "two")

    def test_fork_keeps_the_turns_up_to_n(self) -> None:
        chat = reasoned_chat()
        chat.ask("and the timeout?")
        kept = fork(Session(), chat, "1")
        assert [t.question for t in kept.turns] == ["what does the watchdog do"]
        assert forked_line(kept) == (
            "A new chat goes on from turn 1: what does the watchdog do (fork)"
        )
        assert forked_line(fork(Session(), chat)).startswith(
            "A new chat goes on from turns 1 to 2:"
        )

    def test_export_writes_markdown_named_by_the_time(self, tmp_path: Path) -> None:
        said = export(
            Session(), reasoned_chat(), "", folder=tmp_path, clock=lambda: 0.0
        )
        [written] = tmp_path.iterdir()
        assert said == f"Wrote the chat to {written}"
        assert written.name.startswith("ish-chat-") and written.suffix == ".md"
        assert written.read_text().startswith("# what does the watchdog do\n")
        assert stat.S_IMODE(written.stat().st_mode) == 0o600

    def test_export_takes_a_form_and_a_path(self, tmp_path: Path) -> None:
        export(Session(), reasoned_chat(), "json chat.txt", here=tmp_path)
        assert json.loads((tmp_path / "chat.txt").read_text())["turns"]

    def test_a_json_suffix_writes_json(self, tmp_path: Path) -> None:
        export(Session(), reasoned_chat(), str(tmp_path / "c.json"))
        assert json.loads((tmp_path / "c.json").read_text())["chat"]

    def test_a_folder_gets_a_file_named_by_the_time(self, tmp_path: Path) -> None:
        export(Session(), reasoned_chat(), f"md {tmp_path}", folder=Path("/nowhere"))
        assert [p.suffix for p in tmp_path.iterdir()] == [".md"]

    def test_a_file_that_is_there_stays(self, tmp_path: Path) -> None:
        there = tmp_path / "chat.md"
        there.write_text("mine")
        with pytest.raises(ValueError, match="is there already, and stays"):
            export(Session(), reasoned_chat(), "chat.md", here=tmp_path)
        assert there.read_text() == "mine"

    def test_a_file_that_cannot_be_written_says_why(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Cannot write"):
            export(Session(), reasoned_chat(), "no/such/x.md", here=tmp_path)

    def test_a_folder_that_cannot_be_made_says_why(self, tmp_path: Path) -> None:
        (tmp_path / "file").write_text("")
        with pytest.raises(ValueError, match="Cannot write"):
            export(Session(), reasoned_chat(), "", folder=tmp_path / "file" / "x")

    def test_a_chat_with_no_turn_has_nothing_to_export(self, tmp_path: Path) -> None:
        with pytest.raises(LookupError, match="no turn yet"):
            export(Session(), _chat(), "", folder=tmp_path)


class TestAnExportWithNoPath:
    """/export with no path wrote into the working directory, the tree itself."""

    def test_it_goes_to_the_exports_of_the_data_folder(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        monkeypatch.chdir(tree)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        said = export(Session(), reasoned_chat(), "json")
        [written] = exports().iterdir()
        assert exports().is_relative_to(tmp_path / "data")
        assert said == f"Wrote the chat to {written}"
        assert written.suffix == ".json"
        assert list(tree.iterdir()) == []

    def test_a_window_started_in_the_root_still_exports(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.chdir("/")
        said = export(Session(), reasoned_chat(), "", folder=tmp_path / "exports")
        assert said.startswith(f"Wrote the chat to {tmp_path / 'exports'}")


class TestTheFormOfAnExport:
    """/export dropped a word of the path, and wrote xml as Markdown."""

    @pytest.mark.parametrize(
        ("value", "found"),
        [
            ("", ("md", "")),
            ("md", ("md", "")),
            ("json", ("json", "")),
            ("my file.md", ("md", "my file.md")),
            ("md my notes", ("md", "my notes")),
            ("json chat.txt", ("json", "chat.txt")),
            ("out.JSON", ("json", "out.JSON")),
            ("notes", ("md", "notes")),
        ],
    )
    def test_the_form_word_goes_and_the_rest_is_the_path(
        self, value: str, found: tuple[str, str]
    ) -> None:
        assert export_form(value) == found

    @pytest.mark.parametrize("value", ["xml out.xml", "notes.txt"])
    def test_another_form_is_refused(self, value: str) -> None:
        with pytest.raises(ValueError, match="/export writes md or json, not"):
            export_form(value)

    def test_a_path_with_a_space_is_written_whole(self, tmp_path: Path) -> None:
        export(Session(), reasoned_chat(), "my file.md", here=tmp_path)
        assert (tmp_path / "my file.md").read_text().startswith("# ")


class TestTheConversationKeepsTheSourcesOfItsLastReply:
    """A window runs /pin and /why on the sources of the reply it showed last."""

    def test_pin_why_and_unpin_name_the_last_reply(self) -> None:
        conversation = Conversation(Session())
        conversation.reply("what does the watchdog do")
        assert conversation.pin("1") == "Pinned: docs/boot.md:1-3"
        assert conversation.why() == "The last answer read no source."
        assert conversation.unpin() == NO_PIN

    def test_a_new_chat_and_a_kept_chat_forget_the_sources(self) -> None:
        conversation = Conversation(Session())
        conversation.reply("what does the watchdog do")
        conversation.chat.pin(WATCHDOG)
        conversation.new()
        with pytest.raises(LookupError):
            conversation.pin("1")
        conversation.reply("what does the watchdog do")
        kept = conversation.fork()
        conversation.resume(kept)
        assert conversation.chat.id == kept.id
        assert conversation.chat.pins == (WATCHDOG,)
        with pytest.raises(LookupError, match="/pin needs an answer"):
            conversation.pin("1")

    def test_the_title_and_the_export(self, tmp_path: Path, monkeypatch) -> None:
        conversation = Conversation(Session())
        assert conversation.title() == ""
        conversation.reply("what does the watchdog do")
        assert conversation.title() == "what does the watchdog do"
        monkeypatch.chdir(tmp_path)
        assert conversation.export("c.md") == f"Wrote the chat to {tmp_path / 'c.md'}"


class Rereading:
    """A session that reads a source again as the test set, and records each read."""

    def __init__(self, again: Reread) -> None:
        self.again = again
        self.read: list[Chunk] = []

    def reread(self, chunk: Chunk) -> Reread:
        self.read.append(chunk)
        return self.again


class TestASourceOfAKeptChat:
    """A kept chat keeps the path and lines of a source, and no text."""

    def test_the_chunk_names_the_path_and_the_lines_alone(self) -> None:
        source = StoredSource("/tree/docs/clock.adoc", 4, 9, "Spec > Clock")
        chunk = kept_chunk(source)
        assert (chunk.path, chunk.start_line, chunk.end_line) == (
            Path("/tree/docs/clock.adoc"),
            4,
            9,
        )
        assert (chunk.text, chunk.symbol) == ("", "Clock")
        assert kept_chunk(StoredSource("/tree/a.md", 1, 2)).symbol is None

    def test_the_lines_read_again_show_with_a_line_that_says_so(self) -> None:
        session = Rereading(Reread("def alpha():\n", changed=50.0, language="python"))
        chunk = kept_chunk(StoredSource("/tree/a.py", 1, 1, "alpha"))
        found = read_kept(session, chunk, since=100.0)
        colored = replace(chunk, language="python")
        assert found == KeptText("def alpha():\n", READ_AGAIN, True, colored)
        assert session.read == [chunk]

    def test_a_file_that_changed_after_the_chat_began_is_marked(self) -> None:
        session = Rereading(Reread("def alpha():\n", changed=150.0))
        chunk = kept_chunk(StoredSource("/tree/a.py", 1, 1))
        found = read_kept(session, chunk, since=100.0)
        assert found == KeptText("def alpha():\n", MAY_HAVE_CHANGED, True, chunk, True)

    def test_a_session_that_cannot_tell_when_a_file_changed_marks_nothing(
        self,
    ) -> None:
        session = Rereading(Reread("the clock"))
        found = read_kept(session, kept_chunk(StoredSource("a.md", 1, 1)), since=0.0)
        assert not found.changed

    def test_a_server_that_did_not_answer_is_down(self) -> None:
        session = Rereading(Reread(None, "The server did not answer: x", down=True))
        found = read_kept(session, kept_chunk(StoredSource("a.py", 1, 1)), since=0.0)
        assert found.down

    def test_lines_that_cannot_be_read_say_why(self) -> None:
        session = Rereading(Reread(None, "a.py is gone from the tree."))
        chunk = kept_chunk(StoredSource("a.py", 1, 1))
        found = read_kept(session, chunk, since=0.0)
        assert found == KeptText(
            "a.py is gone from the tree.", NOT_READ_AGAIN, False, chunk
        )


class Opens:
    """A session that records what it opens, as ``opening`` of a server does."""

    def __init__(self) -> None:
        self.opened: list[tuple[Chunk, str | None]] = []

    def opening(self, chunk: Chunk, sent: str | None = None) -> Opening:
        self.opened.append((chunk, sent))
        return Opening(Path("/run/copy.py"))


class TestAKeptSourceOpensTheLinesReadAgain:
    """Open of a source of a kept chat of a server said that it sent no text.

    A kept chat keeps no text, and the window gave ``opening`` the text
    the chat kept, which is none. ``kept_opening`` gives it the lines
    read again.
    """

    def test_the_session_opens_the_lines_read_again(self) -> None:
        session = Opens()
        chunk = kept_chunk(StoredSource("/tree/a.py", 1, 1, "alpha"))
        read = KeptText("def alpha():\n", READ_AGAIN, True, chunk)
        assert kept_opening(session, read) == Opening(Path("/run/copy.py"))
        assert session.opened == [(chunk, "def alpha():\n")]

    def test_the_path_that_read_is_the_path_that_opens(self) -> None:
        """Open took the path that the kept chat wrote, not the one read.

        A session takes each ``..`` out before it reads. The system
        follows a link first, so ``lnk/../a.py`` opened a file out of the
        tree when ``lnk`` pointed out of it.
        """
        kept = kept_chunk(StoredSource("/tree/lnk/../a.py", 1, 1))
        read = read_kept(
            Rereading(Reread("x = 1\n", path=Path("/tree/a.py"))), kept, since=0.0
        )
        session = Opens()
        kept_opening(session, read)
        ((opened, sent),) = session.opened
        assert (opened.path, sent) == (Path("/tree/a.py"), "x = 1\n")

    def test_a_source_opens_nothing_before_or_without_its_lines(self) -> None:
        session = Opens()
        chunk = kept_chunk(StoredSource("/etc/passwd", 1, 1))
        outside = KeptText(
            "/etc/passwd is outside the tree.", NOT_READ_AGAIN, False, chunk
        )
        assert kept_opening(session, None) == Opening(missing=READING_AGAIN)
        assert kept_opening(session, outside) == Opening(
            missing="/etc/passwd is outside the tree."
        )
        assert session.opened == []


class TestTheCommandsOfAChat:
    """One list of the commands, with what each takes and what it does."""

    def test_each_front_end_offers_commands_the_list_describes(self) -> None:
        from ish.interfaces.cli import chat as line_chat
        from ish.interfaces.tui import chat as tui_chat

        names = [c.name for c in CHAT_COMMANDS]
        assert len(names) == len(set(names))
        assert list(line_chat.COMMANDS) == names
        assert {c.name for c in tui_chat.OFFERED} == set(tui_chat.COMMANDS)

    def test_a_name_the_list_does_not_hold_is_refused(self) -> None:
        with pytest.raises(KeyError, match="/nope is no command of a chat"):
            chat_commands(["/retry", "/nope"])

    def test_the_commands_keep_the_order_of_the_list(self) -> None:
        assert [c.name for c in chat_commands(["/why", "/retry"])] == [
            "/retry",
            "/why",
        ]

    def test_a_usage_names_what_a_command_takes(self) -> None:
        found = {c.name: c for c in CHAT_COMMANDS}
        assert found["/model"].usage == "/model NAME"
        assert found["/retry"].usage == "/retry"
        assert found["/model"].values == MODELS
        assert found["/type"].values == TYPES
        assert found["/label"].values == LABELS


class TestSuggestions:
    COMMANDS = chat_commands(["/retry", "/model", "/type", "/under", "/new"])
    VALUES = {MODELS: ["sonnet", "haiku"], TYPES: ["code", "doc", "test"]}

    def test_a_slash_lists_every_command(self) -> None:
        found = suggestions("/", self.COMMANDS, self.VALUES)
        assert [s.label for s in found] == [
            "/retry",
            "/model NAME",
            "/type KIND",
            "/under PATH",
            "/new",
        ]
        assert found[0].detail == "ask the last question again, with a new search"

    def test_the_start_of_a_name_narrows_the_list(self) -> None:
        found = suggestions("/re", self.COMMANDS, self.VALUES)
        assert found == [
            Suggestion(
                "/retry",
                "/retry",
                "ask the last question again, with a new search",
                True,
            )
        ]
        (model,) = suggestions("/mo", self.COMMANDS, self.VALUES)
        assert (model.text, model.complete) == ("/model ", False)

    def test_a_command_and_a_space_list_its_values(self) -> None:
        found = suggestions("/type ", self.COMMANDS, self.VALUES)
        assert [(s.text, s.label, s.complete) for s in found] == [
            ("/type code", "code", True),
            ("/type doc", "doc", True),
            ("/type test", "test", True),
        ]
        assert [
            s.label for s in suggestions("/type d", self.COMMANDS, self.VALUES)
        ] == ["doc"]

    def test_a_whole_value_lists_nothing_so_enter_sends_it(self) -> None:
        assert suggestions("/model haiku", self.COMMANDS, self.VALUES) == []

    def test_a_question_a_list_of_no_values_and_a_second_word_list_nothing(
        self,
    ) -> None:
        for line in ("why?", "", "/under s", "/type code doc", "/nope ", "/x\ny"):
            assert suggestions(line, self.COMMANDS, self.VALUES) == [], line
        assert suggestions("/model ", self.COMMANDS, {}) == []
        assert suggestions("/nope", self.COMMANDS, self.VALUES) == []

    @pytest.mark.parametrize(
        ("line", "offered"),
        [
            ("/label ", ["board", "old"]),
            ("/label -", ["-board", "-old"]),
            ("/label -o", ["-old"]),
            ("/label board,-", ["board,-old"]),
            ("/label -old", []),
            ("/label -old -", []),
        ],
    )
    def test_a_sign_offers_each_label_to_leave_out(
        self, line: str, offered: list[str]
    ) -> None:
        found = suggestions(line, chat_commands(["/label"]), {LABELS: ["board", "old"]})
        assert [s.label for s in found] == offered
        assert [s.text for s in found] == [f"/label {value}" for value in offered]
        assert all(s.complete for s in found)

    def test_no_other_list_of_values_takes_the_sign(self) -> None:
        assert suggestions("/type -", self.COMMANDS, self.VALUES) == []

    def test_the_command_says_how_to_leave_a_label_out(self) -> None:
        (label,) = chat_commands(["/label"])
        assert "/label -NAME" in label.description


class TestAPick:
    COMMANDS = chat_commands(["/retry", "/model", "/type"])
    VALUES = {MODELS: ["sonnet", "haiku"]}

    def found(self, line: str) -> list[Suggestion]:
        return suggestions(line, self.COMMANDS, self.VALUES)

    def test_a_list_of_commands_marks_the_first_and_one_of_values_none(self) -> None:
        assert first_mark("/mo") == 0
        assert first_mark("/model ") == -1

    def test_enter_on_a_part_of_a_name_finishes_it_and_runs_nothing(self) -> None:
        """/ then Enter ran the first command, and a command can cost a model call."""
        assert picked("/re", self.found("/re"), 0, enter=True) == ("/retry", False)
        assert picked("/", self.found("/"), 0, enter=True) == ("/retry", False)

    def test_enter_runs_a_name_written_whole(self) -> None:
        assert picked("/retry", self.found("/retry"), 0, enter=True) == (
            "/retry",
            True,
        )

    def test_enter_runs_a_command_the_arrows_chose(self) -> None:
        found = self.found("/")
        assert picked("/", found, 0, enter=True, moved=True) == ("/retry", True)
        assert picked("/", found, 1, enter=True, moved=True) == ("/model ", False)
        values = self.found("/model ")
        assert picked("/model ", values, 1, enter=True, moved=True) == (
            "/model haiku",
            True,
        )

    def test_enter_takes_a_command_that_asks_for_more_and_waits(self) -> None:
        assert picked("/mo", self.found("/mo"), 0, enter=True) == ("/model ", False)

    def test_enter_sends_a_name_written_whole(self) -> None:
        """/model alone names the choices, so Enter sends it as written."""
        assert picked("/model", self.found("/model"), 0, enter=True) == (
            "/model",
            True,
        )

    def test_enter_with_no_mark_sends_the_line(self) -> None:
        assert picked("/model ", self.found("/model "), -1, enter=True) == (
            "/model ",
            True,
        )

    def test_tab_takes_the_mark_or_the_first_and_sends_nothing(self) -> None:
        values = self.found("/model ")
        assert picked("/model ", values, -1, enter=False) == ("/model sonnet", False)
        assert picked("/model ", values, 1, enter=False) == ("/model haiku", False)
        assert picked("/r", self.found("/r"), 0, enter=False) == ("/retry", False)

    def test_tab_with_nothing_found_changes_nothing(self) -> None:
        assert picked("why", [], -1, enter=False) == ("why", False)


class TestHelpLines:
    def test_a_short_usage_and_its_description_share_a_line(self) -> None:
        (retry,) = chat_commands(["/retry"])
        assert help_lines([retry]) == (
            "  /retry       ask the last question again, with a new search\n"
        )

    def test_a_long_usage_takes_a_line_and_a_long_description_wraps(self) -> None:
        pin, export = chat_commands(["/export", "/pin"])
        assert help_lines([pin, export]) == (
            "  /pin N       read source N of the last answer in each next answer. "
            "/pin alone\n"
            "               names the pins\n"
            "  /export [md|json] [PATH]\n"
            "               write the chat with the path and lines of its sources\n"
        )


class TestADeleteOfTheOpenChat:
    """Each window deletes a kept chat through the conversation, alike."""

    def test_the_open_chat_goes_and_a_new_chat_takes_its_place(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path / "chats")
        session = Session()
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        gone = conversation.chat.id
        assert conversation.delete_chat(gone) is True
        assert store.load(gone) is None
        assert conversation.chat.id != gone
        assert conversation.chat.turns == ()
        # The next question starts a chat of its own, and keeps no turn of
        # the chat that went.
        conversation.reply("and now?")
        (kept,) = store.chats()
        assert [t.question for t in kept.turns] == ["and now?"]

    def test_the_open_chat_that_replies_is_not_deleted(self, tmp_path) -> None:
        """A reply that ends after the delete kept the chat again."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path / "chats")
        session = Session()
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        open_id = conversation.chat.id
        refused: list[str] = []
        answer = session.ask

        def deleting(question: str, **kw):
            try:
                conversation.delete_chat(open_id)
            except ValueError as exc:
                refused.append(str(exc))
            return answer(question, **kw)

        session.ask = deleting
        conversation.reply("and then?")
        assert refused == [DELETE_WHILE_REPLYING]
        assert len(store.load(open_id).turns) == 2
        # The reply has ended, so the delete goes through now.
        assert conversation.delete_chat(open_id) is True

    def test_another_chat_goes_and_the_open_chat_stays(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path / "chats", clock=lambda: 2.0)
        store.save(StoredChat("other", "/tree", 1.0, 2.0, (StoredTurn("Q", "A", "A"),)))
        session = Session()
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        open_id = conversation.chat.id
        assert conversation.delete_chat("other") is False
        assert conversation.chat.id == open_id
        assert [c.id for c in store.chats()] == [open_id]


class TestAFreshConversation:
    """A window that leaves a chat while it replies goes on with another one."""

    def test_it_keeps_what_steers_and_shares_no_history(self) -> None:
        session = Session()
        before = Conversation(session)
        before.reply("why")
        before.steer("/type", "code")
        before.steer("/model", "haiku")
        before.pin("1")
        after = before.afresh()
        assert after.session is session
        assert after.chat.filters == before.chat.filters
        assert after.chat.filters.type == ("code",)
        assert after.chat.pins == before.chat.pins != ()
        assert after.chat.model == "haiku"
        assert after.chat.id != before.chat.id
        assert after.chat.turns == ()
        # A reply of the chat before stays there.
        before.reply("and then?")
        assert after.chat.turns == ()
        assert len(before.chat.turns) == 2


class TestAKeptAnswerWithoutItsSources:
    """A window whose panel lists the sources shows a kept answer this way."""

    def test_the_list_goes_and_a_later_section_stays(self) -> None:
        text = (
            "# why?\n\nIt resets. [^1]\n\n## Sources\n\n[^1]: boot.md:1-3\n"
            "    doc · Watchdog\n\n## Follow-up searches\n\n- the timer\n"
        )
        shown = without_sources(text)
        assert shown.startswith("# why?\n\nIt resets. [^1]")
        assert "boot.md" not in shown
        assert shown.endswith("## Follow-up searches\n\n- the timer")

    def test_the_closest_sources_go_too(self) -> None:
        text = "Not covered.\n\n## Closest sources\n\n1. boot.md:1-3\n"
        assert without_sources(text) == "Not covered."

    def test_the_sentence_that_leads_into_the_closest_sources_goes_too(self) -> None:
        """Issue #375: a kept reply not covered ended on "The closest sources:"."""
        from ish.interfaces.format import format_answer

        near = Chunk(Path("/t/b.md"), "x", "section", "markdown", "Near", 1, 3)
        answer = Answer(parts=(), covered=False, sources=(near,))
        kept = format_answer(answer, "why?", lambda c: "")
        assert "> The documents do not answer this. The closest sources:" in kept
        assert without_sources(kept) == (
            "# why?\n\n> The documents do not answer this."
        )


class TestReplyText:
    """Issue #375: Copy gives a reply, new or kept, by one rule."""

    @pytest.mark.parametrize("name", copy_rule.NAMES)
    def test_a_new_and_a_kept_reply_keep_the_rule(self, name: str) -> None:
        from ish.interfaces.format import format_answer, format_chat

        first = Chunk(Path("/t/a.md"), "x", "section", "markdown", "First", 1, 3)
        second = Chunk(Path("/t/b.md"), "x", "section", "markdown", "Second", 1, 3)
        answer, brief = copy_rule.replies(first, second)[name]
        new, _ = format_chat(answer, "why?", lambda c: "", brief=brief, sources=False)
        kept = format_answer(answer, "why?", lambda c: "")
        copy_rule.follows_the_rule(name, reply_text(new))
        copy_rule.follows_the_rule(name, reply_text(kept))

    @pytest.mark.parametrize("name", copy_rule.NAMES)
    def test_copy_gives_the_same_text_for_a_new_and_a_kept_reply(
        self, name: str
    ) -> None:
        """Issue #395: Copy gave the answer without the list of its sources."""
        from ish.interfaces.format import format_answer

        first = Chunk(Path("/t/a.md"), "x", "section", "markdown", "First", 1, 3)
        second = Chunk(Path("/t/b.md"), "x", "section", "markdown", "Second", 1, 3)
        answer, _brief = copy_rule.replies(first, second)[name]
        stored = format_answer(answer, "why?", lambda c: "")
        copy_rule.follows_the_copy_rule(name, copy_text(stored))

    def test_a_list_with_no_source_leaves_its_heading_out(self) -> None:
        text = "# why?\n\nIt resets.\n\n## Sources\n\n"
        assert copy_text(text) == "# why?\n\nIt resets."
        listed = "# why?\n\nIt resets. [^1]\n\n## Sources\n\n[^1]: a.md:1-3\n"
        assert copy_text(listed) == listed.rstrip()
        assert copy_text("# why?\n\nNo list.\n") == "# why?\n\nNo list."

    def test_a_server_source_copies_with_its_place_and_no_private_copy(self) -> None:
        """A source of a server lists as the CLI does, never as a private copy."""
        from ish.interfaces.format import format_answer

        remote = Chunk(
            Path("specs/clock.adoc"), "x", "section", "asciidoc", "Clock", 4, 9
        )
        answer = Answer(
            parts=(AnswerPart("It ticks.", (remote,)),), covered=True, sources=(remote,)
        )
        text = copy_text(format_answer(answer, "why?", lambda c: ""))
        assert "[^1]: clock.adoc:4-9" in text
        assert "specs/" in text
        assert "/run/" not in text and "/open/" not in text

    def test_the_footnote_of_a_kept_answer_keeps_one_space(self) -> None:
        kept = "# why?\n\nIt resets. [^1] [^2]\n\n## Sources\n\n[^1]: a.md:1-3\n"
        assert reply_text(kept) == "# why?\n\nIt resets. [1] [2]"

    def test_a_citation_in_code_stays(self) -> None:
        kept = "Read `x [^1]` and this. [^1]\n"
        assert reply_text(kept) == "Read `x [^1]` and this. [1]"


class TestControlCharacters:
    """A terminal shows these texts, and a model or a tree gives a part of each."""

    HOSTILE = Chunk(
        Path("docs/a\x1b[2J.md"), "", "section", "markdown", "W\x9b\nd", 1, 3
    )

    def test_a_reply_and_its_search_hold_none(self) -> None:
        session = Session()
        session.answers = ["It\x1b[2J resets."]
        session.query_for = lambda question, history, stop=None: "the\x1b]0;x\x07\ndog"
        conversation = Conversation(session)
        conversation.reply("why")
        reply = conversation.reply("and?")
        assert "It[2J resets." in reply.text
        assert plain(reply.text) == reply.text
        assert reply.searched == ("the]0;x dog",)

    def test_the_notes_and_the_usage_hold_none(self) -> None:
        session = Session()
        session.settings = Settings(answer_model="x")
        conversation = Conversation(session, model="son\x1b[2Jnet")
        assert "son[2Jnet" in conversation.reply("why").usage
        assert refresh_failed(ValueError("a\x1b\nb")).endswith("failed: a b")
        assert model_failed(ValueError("a\x1b\nb")).endswith("the model: a b")

    def test_a_filter_and_a_place_hold_none(self) -> None:
        filters = Filters(under="a\x1b[2J")
        assert "a[2J" in filters_line(filters) and filters_line(filters).isprintable()
        assert steering_words(filters, "").isprintable()
        assert place_of(self.HOSTILE) == "docs/a[2J.md:1-3"

    def test_the_reasons_of_an_answer_stay_one_line_each(self) -> None:
        text = why(reasoned_chat(Reason(self.HOSTILE, 0.5, "overall")), [])
        lead, line, *_ = text.split("\n")
        assert "docs/a[2J.md:1-3" in line and "W d" in line
        assert plain(text) == text

    def test_the_name_of_a_fork_holds_none(self) -> None:
        turn = StoredTurn("why", "It resets.", "It resets.")
        kept = StoredChat("abc", "/tree", 1.0, 2.0, (turn,), title="a\x1b[2J\nb")
        assert forked_line(kept).isprintable()

    def test_a_kept_reply_shows_and_copies_none(self) -> None:
        """A chat keeps the exact text, and a paste can end in a terminal."""
        kept = "# why?\n\nIt\x1b[2J resets. [^1]\n\n## Sources\n\n[^1]: a\x9b.md:1\n"
        assert reply_text(kept) == "# why?\n\nIt[2J resets. [1]"
        assert plain(copy_text(kept)) == copy_text(kept)
        assert "[^1]: a.md:1" in copy_text(kept)


class TestTheCreditsOfAKeptAnswer:
    """A kept chat holds the credits in its text, so no server is asked."""

    def test_the_lines_come_from_the_list_of_sources_alone(self) -> None:
        text = (
            "# why?\n\nCredit: not this one [^1].\n\n## Sources\n\n[^1]: a.md:1-2\n"
            "    doc · A\n\nCredit: Example\x1b Wiki\n\nCredit: The team\n\n"
            "## Follow-up searches\n\nCredit: nor this one"
        )
        assert kept_credits(text) == ["Credit: Example Wiki", "Credit: The team"]
        assert "Example" not in reply_text(text)
        assert "Credit: The team" in copy_text(text)


class TestAFailedAnswer:
    """The terminal and the window say the same of an answer that failed."""

    UNSET = Settings()
    SET = Settings(language_model="ollama", allowed_language_models=("ollama",))

    def test_with_no_model_set_it_names_the_settings(self) -> None:
        failed = failed_answer(LanguageModelError("No model."), self.UNSET)
        assert failed == FailedAnswer(
            "No model.\n\nName a language model: `language_model` and "
            "`allowed_language_models` in the config file of the user.",
            unset=True,
        )

    def test_with_a_model_set_it_names_no_setting(self) -> None:
        """A model that did not answer read as a setting that nobody made."""
        failed = failed_answer(LanguageModelError("The model is gone."), self.SET)
        assert failed == FailedAnswer("The model is gone.", again=True)

    def test_any_other_failure_can_be_asked_again(self) -> None:
        failed = failed_answer(RuntimeError("time\x1b[31mout"), self.UNSET)
        assert failed == FailedAnswer("The question failed: time[31mout", again=True)

    @pytest.mark.parametrize("kind", [LookupError, NothingToRead])
    def test_a_question_that_asked_no_model_offers_no_other_try(
        self, kind: type[Exception]
    ) -> None:
        failed = failed_answer(kind("There is no last answer."), self.UNSET)
        assert failed == FailedAnswer("There is no last answer.")

    def test_a_failed_full_answer_names_the_command_that_writes_it(self) -> None:
        """/retry gave a new brief answer in place of the full one that failed."""
        failed = failed_answer(RuntimeError("timeout"), self.UNSET, SAME)
        assert failed.way_on == "/more asks for the full answer again."

    def test_the_way_on_is_empty_when_no_command_helps(self) -> None:
        assert failed_answer(RuntimeError("x"), self.UNSET).way_on == RETRY_ASKS
        assert failed_answer(LookupError("x"), self.UNSET, SAME).way_on == ""
        assert failed_answer(LanguageModelError("x"), self.UNSET, SAME).way_on == ""

    def test_a_stop_and_a_failure_name_the_same_way_on(self) -> None:
        assert RETRY_ASKS == "/retry asks it again."


class TestAnAnswerThatTheDocumentsDoNotCover:
    """The reply said so alone, and nobody saw what the model read."""

    NEAR = Chunk(Path("/t/b.md"), "x", "section", "markdown", "Near", 1, 3)

    def reply(self, *blocks: AnswerBlock):
        near = self.NEAR

        class Uncovered(Session):
            def ask(self, question: str, *, brief=False, reading=None, **kw) -> Answer:
                for block in blocks:
                    kw["on_block"](block)
                return Answer(parts=(), covered=False, sources=(near,))

            def text_of(self, chunk: Chunk) -> str | None:
                return "text of a server"

        conversation = Conversation(Uncovered(), brief=not blocks)
        return conversation, conversation.reply("Who feeds the cat?")

    def test_it_gives_what_the_model_read_as_the_closest_sources(self) -> None:
        conversation, reply = self.reply()
        assert reply.text == "The documents do not answer this."
        assert (reply.cited, reply.closest) == ([], (self.NEAR,))
        # A window shows the text that the server sent of it.
        assert conversation.text_of(self.NEAR) == "text of a server"

    def test_a_block_that_came_first_changes_nothing_of_that(self) -> None:
        part = AnswerPart("Perhaps the keeper.", (self.NEAR,))
        _conversation, reply = self.reply(AnswerBlock("prose", parts=(part,)))
        assert (reply.cited, reply.closest) == ([], (self.NEAR,))
        assert reply.text.endswith("The documents do not answer this.")

    def test_a_covered_answer_has_no_closest_source(self) -> None:
        assert Conversation(Session()).reply("why?").closest == ()


class TestAnEmptyChat:
    def test_the_hints_name_a_command_and_the_key_bar(self) -> None:
        assert CHAT_HINTS == (
            "/ lists the commands.",
            "The bar below shows the first keys, and F1 shows all.",
        )

    def test_the_examples_fit_any_tree(self) -> None:
        assert EXAMPLE_QUESTIONS == (
            "What does this tree do?",
            "Where does the program start?",
            "How do I run the tests?",
        )


class TestTheTableOfAWholeTree:
    """A window shows the parts of a tree that ish counted, in each form."""

    TABLE = AnswerBlock(
        "table",
        columns=("Part", "Chunks"),
        rows=(AnswerRow(("`docs/`", "80")),),
        own=True,
    )
    SHOWN = "| Part    | Chunks |\n|---------|--------|\n| `docs/` | 80     |"

    class Whole(Session):
        """Open each answer with the table, as ``asking.ask()`` does."""

        def ask(self, question: str, *, on_block=None, reading=None, **kw) -> Answer:
            answer = super().ask(question, reading=reading, **kw)
            said = AnswerBlock("prose", parts=answer.parts)
            if on_block is not None:
                step = kw["on_step"]
                step("Searching")
                on_block(TestTheTableOfAWholeTree.TABLE)
                step("Reading 3 chunks")
                step("sonnet writing\x1b[2J the answer")
                on_block(said)
                step("sonnet checking the claims")
            blocks = (TestTheTableOfAWholeTree.TABLE, said)
            return replace(answer, blocks=blocks)

    def _conversation(self) -> Conversation:
        return Conversation(self.Whole(), brief=True)

    def test_a_short_reply_opens_with_it(self) -> None:
        shown: list[str] = []
        reply = self._conversation().reply(
            "What does this tree do?", write=shown.append
        )
        assert reply.text == f"{self.SHOWN}\n\nThe watchdog resets the board. [1]"
        assert reply.cited == [WATCHDOG]
        assert shown == []

    def test_the_full_reply_streams_it_and_goes_on(self) -> None:
        conversation = self._conversation()
        conversation.reply("What does this tree do?")
        shown: list[str] = []
        reply = conversation.more(write=shown.append)
        assert any(self.SHOWN in text for text in shown)
        assert shown[-1] in reply.text
        assert reply.text.count("| `docs/` | 80     |") == 1
        assert CHANGED not in reply.text
        assert reply.text.rstrip().endswith("The watchdog resets the board. [1]")

    def test_the_step_under_way_shows_below_it(self) -> None:
        """The table shows at once, and a model then writes for half a minute."""
        conversation = self._conversation()
        conversation.reply("What does this tree do?")
        shown: list[str] = []
        steps: list[str] = []
        reply = conversation.more(write=shown.append, step=steps.append)
        assert steps == ["Searching"]
        _head, table, reading, writing, said = shown
        assert reading == f"{table}\n\u280b Reading 3 chunks\n"
        # A step names the model of a server, so it holds no control character.
        assert writing == f"{table}\n\u280b sonnet writing[2J the answer\n"
        # The words of the model take the place of the step.
        assert said.startswith(table)
        assert "\u280b" not in said + reply.text

    def test_a_stop_takes_the_step_away_and_keeps_the_table(self) -> None:
        text = f"# q\n\n{self.SHOWN}\n"
        waiting = f"{text}\n\u280b sonnet writing the answer\n"
        assert stopped_text(waiting, "Stopped.") == f"{text}\n\nStopped."
        assert stopped_text(text, "Stopped.") == f"{text}\n\nStopped."

    def test_a_stop_keeps_a_line_of_the_model_with_the_same_mark(self) -> None:
        text = "# q\n\u280b is a pattern of dots.\n\nIt has three.\n"
        assert stopped_text(text, "") == text

    def test_a_kept_chat_holds_it_and_the_history_names_its_parts(self) -> None:
        conversation = self._conversation()
        reply = conversation.reply("What does this tree do?")
        assert self.SHOWN in reply.markdown
        conversation.reply("and the watchdog?")
        asked, _given = conversation.session.asked[-1]
        assert "The watchdog resets the board." in asked
        assert "A: The index holds `docs/` (chunks: 80). The watchdog" in asked
        assert "| `docs/` |" not in asked
