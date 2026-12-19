"""Run `ish --ask` end to end, with a fake embedder and a fake model."""

import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.language_model import (
    STATED,
    LanguageModelError,
    Passage,
    Quote,
    Reply,
    Verdicts,
)
from ish.interfaces.cli.main import main

FLAGS = ["--no-cache", "--no-git"]


class FakeEmbedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float("watchdog" in t), 1.0] for t in texts]

    def embed_query(self, text):
        return [1.0, 1.0]


class FakeModel:
    model_name = "fake-model"

    def __init__(self, covered: bool = True) -> None:
        self.covered = covered
        self.questions: list[str] = []
        self.queries: list[tuple[str, str]] = []
        self.checked: list[str] = []

    def query(self, question, history):
        from ish.application.ports.language_model import Query

        self.queries.append((question, history))
        return Query(f"watchdog {question}")

    def title(self, turn):
        from ish.application.ports.language_model import Title

        return Title("Watchdog")

    def answer(self, question, sources, on_block=None, conversation=""):
        self.questions.append(question)
        watchdog = next(s.id for s in sources if "watchdog" in s.text)
        return Reply(
            passages=(
                Passage(
                    "The watchdog resets the board",
                    (watchdog,),
                    (Quote(watchdog, WATCHDOG),),
                ),
                Passage("."),
            ),
            covered=self.covered,
        )

    def step(self, question, sources, *_given, on_block=None, conversation="", **_rest):
        # A model that asks for no further search answers at once.
        named = {"conversation": conversation}
        if on_block is not None:
            named["on_block"] = on_block
        return self.answer(question, sources, **named)

    def check(self, claims):
        """Find each claim stated, and note which claims a check read."""
        self.checked += [claim.text for claim in claims]
        return Verdicts(tuple(STATED for _ in claims))


# The sentence of docs/boot.md that the fake answers quote.
WATCHDOG = "The watchdog resets the board."


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "boot.md").write_text("# Watchdog\n\nThe watchdog resets the board.\n")
    (docs / "other.md").write_text("# Colors\n\nThe sky is blue.\n")
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _model(monkeypatch: pytest.MonkeyPatch, model: FakeModel) -> None:
    monkeypatch.setattr(bootstrap, "build_language_model", lambda settings, **_: model)


class TestAsk:
    def test_the_answer_cites_its_source_by_number(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        model = FakeModel()
        _model(monkeypatch, model)
        code = main(["--ask", "what does the watchdog do", str(project), *FLAGS])
        out = capsys.readouterr().out
        assert code == 0
        assert model.questions == ["what does the watchdog do"]
        heading, answer, sources_heading, source = [
            block.strip() for block in out.split("\n\n")
        ]
        assert heading == "# what does the watchdog do"
        assert answer == "The watchdog resets the board [^1]."
        assert sources_heading == "## Sources"
        link, about, where = source.split("\n")
        assert link.startswith("[^1]: [boot.md:1-3](file://")
        assert link.endswith("/docs/boot.md#L1-3)")
        assert about == "    doc · Watchdog"
        assert where == "    docs/"

    def test_stderr_ends_with_the_time_table_and_the_version(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli.args import installed_version

        _model(monkeypatch, FakeModel())
        main(["--ask", "what does the watchdog do", str(project), *FLAGS])
        captured = capsys.readouterr()
        lines = captured.err.rstrip().splitlines()
        assert lines[-1] == f"ish {installed_version()}"
        assert lines[-2] == ""
        assert any(
            line.startswith("answer ") and "fake-model" in line for line in lines
        )
        assert any(line.startswith("total ") for line in lines)
        assert "stage" not in captured.out

    def test_a_blank_line_sets_the_usage_apart(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        main(["--ask", "what does the watchdog do", str(project), *FLAGS])
        err = capsys.readouterr().err
        assert "\n\nstage " in "\n" + err

    def test_color_always_greys_the_usage_and_leaves_the_answer_plain(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli.terminal import GREY

        _model(monkeypatch, FakeModel())
        main(["--ask", "what does the watchdog do", str(project), *FLAGS])
        plain = capsys.readouterr()
        _model(monkeypatch, FakeModel())
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        main([*args, "--color", "always"])
        styled = capsys.readouterr()
        assert styled.out == plain.out
        assert GREY + "stage " in styled.err and GREY + "ish " in styled.err

    def test_render_shows_a_terminal_the_answer_without_its_markup(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        full = ["--source-list", "full"]
        assert main([*args, *full, "--render", "--color", "never"]) == 0
        out = capsys.readouterr().out
        assert "The watchdog resets the board [1]." in out
        assert " 1 boot.md:1-3" in out and "(file://" in out
        assert "#" not in out.replace("#L1-3", "") and "[^1]" not in out

    def test_a_terminal_gets_the_answer_rendered_by_default(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        assert main([*args, "--color", "never"]) == 0
        out = capsys.readouterr().out
        assert "The watchdog resets the board [1]." in out
        assert "[^1]" not in out

    def test_no_render_shows_a_terminal_the_markdown(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        assert main([*args, "--no-render"]) == 0
        assert "[^1]" in capsys.readouterr().out

    def test_render_false_in_the_config_shows_a_terminal_the_markdown(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        (project / "ish.toml").write_text("render = false\n")
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        assert main(args) == 0
        assert "[^1]" in capsys.readouterr().out
        _model(monkeypatch, FakeModel())
        assert main([*args, "--render", "--color", "never"]) == 0
        assert "[^1]" not in capsys.readouterr().out

    def test_render_theme_draws_the_answer_in_the_named_theme(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        shown = {}
        for name in ("quiet", "rich"):
            _model(monkeypatch, FakeModel())
            main([*args, "--render", "--color", "always", "--render-theme", name])
            shown[name] = capsys.readouterr().out
        assert shown["quiet"] != shown["rich"]

    def test_render_keeps_to_a_width_that_reads_well(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.format import WIDTH

        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setenv("COLUMNS", "300")
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        main([*args, "--render", "--color", "never"])
        lines = capsys.readouterr().out.split("\n")
        # The rule of the sources runs to the edge, so it shows the width in use.
        ruled = next(line for line in lines if line.startswith("Sources"))
        assert len(ruled) == WIDTH
        assert all(len(line) <= WIDTH for line in lines)

    def test_render_leaves_a_pipe_its_markdown(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        args = ["--ask", "what does the watchdog do", str(project), *FLAGS]
        main(args)
        plain = capsys.readouterr().out
        _model(monkeypatch, FakeModel())
        main([*args, "--render"])
        assert capsys.readouterr().out == plain

    def test_a_pipe_gets_plain_markdown(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel())
        main(["--ask", "what does the watchdog do", str(project), *FLAGS])
        captured = capsys.readouterr()
        assert "\033[" not in captured.out and "\033[" not in captured.err

    def test_not_covered_lists_the_closest_sources_and_exits_2(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel(covered=False))
        code = main(["--ask", "what is the MTBF", str(project), *FLAGS])
        out = capsys.readouterr().out
        assert code == 2
        assert out.startswith("# what is the MTBF\n\n> The documents do not answer")
        assert "## Closest sources" in out
        assert "[boot.md:1-3](file://" in out
        assert "[other.md:1-3](file://" in out

    def test_a_question_is_required(self, project: Path, caplog) -> None:
        assert main(["--ask", str(project), *FLAGS]) == 1
        assert "--ask needs a question" in caplog.text

    def test_no_language_model_set_is_an_error(
        self, project: Path, capsys, caplog
    ) -> None:
        code = main(["--ask", "anything", str(project), *FLAGS])
        assert code == 1
        assert capsys.readouterr().out == ""
        assert "No language model is set" in caplog.text

    def test_a_model_error_is_reported(
        self, project: Path, monkeypatch, caplog
    ) -> None:
        def broken(settings, **_):
            raise LanguageModelError("The Anthropic API did not answer within 5 s.")

        monkeypatch.setattr(bootstrap, "build_language_model", broken)
        assert main(["--ask", "anything", str(project), *FLAGS]) == 1
        assert "within 5 s" in caplog.text

    @pytest.mark.parametrize("line", [[*FLAGS, "--", "ask"], ["search", *FLAGS, "ask"]])
    def test_the_word_ask_can_still_be_a_query(
        self, line: list[str], project: Path, monkeypatch, capsys
    ) -> None:
        """The first word "ask" is a command. Two forms search for it."""

        def refuse(settings, **_):
            raise AssertionError("a search built a language model")

        monkeypatch.setattr(bootstrap, "build_language_model", refuse)
        assert main([*line, str(project)]) == 0
        assert "docs/" in capsys.readouterr().out


class TestProgressStaysOffStdout:
    def test_the_steps_go_to_the_ticker_and_stdout_holds_the_answer(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli import main as cli

        shown: list[str] = []
        stopped: list[bool] = []

        class Recorder:
            def show(self, text: str) -> None:
                shown.append(text)

            def stop(self) -> None:
                stopped.append(True)

        monkeypatch.setattr(cli, "Ticker", Recorder)
        _model(monkeypatch, FakeModel())
        argv = ["--ask", "what does the watchdog do", "--check-claims"]
        assert main([*argv, str(project), *FLAGS]) == 0
        assert shown[0] == "Searching"
        # One follow-up search is the default, so the step names its turn.
        assert shown[-2:] == [
            "fake-model writing the answer, turn 1 of 2",
            "fake-model checking the claims against their sources",
        ]
        assert stopped == [True]
        assert capsys.readouterr().out.startswith("# what does the watchdog do")

    def test_the_ticker_stops_when_the_model_fails(
        self, project: Path, monkeypatch
    ) -> None:
        from ish.interfaces.cli import main as cli

        stopped: list[bool] = []

        class Recorder:
            def show(self, text: str) -> None:
                pass

            def stop(self) -> None:
                stopped.append(True)

        class Broken:
            model_name = "broken"

            def answer(self, question, sources, conversation=""):
                raise LanguageModelError("down")

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        monkeypatch.setattr(cli, "Ticker", Recorder)
        _model(monkeypatch, Broken())
        assert main(["--ask", "anything", str(project), *FLAGS]) == 1
        assert stopped == [True]


class TestInterrupt:
    """Ctrl-C while a model works leaves a clean line and exit code 130."""

    def test_ctrl_c_exits_130_with_no_traceback(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        class Interrupted:
            model_name = "slow"

            def answer(self, question, sources, conversation=""):
                raise KeyboardInterrupt

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        _model(monkeypatch, Interrupted())
        code = main(["--ask", "anything", str(project), *FLAGS])
        out, err = capsys.readouterr()
        assert code == 130
        assert out == ""
        assert err.endswith("ish: interrupted\n")
        assert "Traceback" not in err

    def test_ctrl_c_stops_the_ticker(self, project: Path, monkeypatch) -> None:
        from ish.interfaces.cli import main as cli

        stops: list[bool] = []

        class Recorder:
            def show(self, text: str) -> None:
                pass

            def stop(self) -> None:
                stops.append(True)

        class Interrupted:
            model_name = "slow"

            def answer(self, question, sources, conversation=""):
                raise KeyboardInterrupt

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        monkeypatch.setattr(cli, "Ticker", Recorder)
        _model(monkeypatch, Interrupted())
        assert main(["--ask", "anything", str(project), *FLAGS]) == 130
        assert stops


class TestFollowUpSearchesStand:
    def test_each_follow_up_search_is_left_standing(
        self, project: Path, monkeypatch
    ) -> None:
        from ish.application.ports.language_model import Passage, Reply
        from ish.interfaces.cli import main as cli

        notes: list[str] = []

        class Recorder:
            def show(self, text: str) -> None:
                pass

            def note(self, text: str) -> None:
                notes.append(text)

            def stop(self) -> None:
                pass

        class Agent:
            model_name = "agent"

            def step(self, question, sources, searched, turns_left, conversation=""):
                if not searched and turns_left:
                    return Reply(
                        passages=(), covered=False, searches=("the reset command",)
                    )
                return Reply(passages=(Passage("Found.", ("1",)),), covered=True)

        monkeypatch.setattr(cli, "Ticker", Recorder)
        _model(monkeypatch, Agent())
        # The test is about the searches a model asks for. The check of the
        # claims and the challenge each add turns of their own.
        alone = ["--no-check-claims", "--no-challenge"]
        assert (
            main(["--ask", "q", str(project), *FLAGS, *alone, "--ask-turns", "2"]) == 0
        )
        assert notes == ["Searching again: the reset command"]


class TestBrief:
    def test_brief_prints_the_short_answer_alone(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        from ish.application.ports.language_model import Block, Passage, Reply

        kinds: list[bool] = []

        class Model:
            model_name = "m"

            def answer(self, question, sources, conversation=""):
                return Reply(
                    passages=(Passage("It resets the board.", ("1",)),),
                    covered=True,
                    blocks=(
                        Block(
                            "summary",
                            passages=(Passage("It resets the board.", ("1",)),),
                        ),
                    ),
                )

            def step(
                self,
                question,
                sources,
                *_given,
                on_block=None,
                conversation="",
                **_rest,
            ):
                # A model that asks for no further search answers at once.
                named = {"conversation": conversation}
                if on_block is not None:
                    named["on_block"] = on_block
                return self.answer(question, sources, **named)

        def build(settings, *, brief=False, **_):
            kinds.append(brief)
            return Model()

        monkeypatch.setattr(bootstrap, "build_language_model", build)
        code = main(["--brief", "what does the watchdog do", str(project), *FLAGS])
        assert code == 0
        assert capsys.readouterr().out == "It resets the board.\n"
        assert kinds == [True]

    def test_render_leaves_the_short_answer_as_plain_text(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        args = ["--brief", "what does the watchdog do", str(project), *FLAGS]
        _model(monkeypatch, FakeModel())
        main(args)
        plain = capsys.readouterr().out
        _model(monkeypatch, FakeModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        main([*args, "--render"])
        assert plain.strip() and capsys.readouterr().out == plain

    def test_brief_with_nothing_covered_exits_2(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel(covered=False))
        assert main(["--brief", "what is the MTBF", str(project), *FLAGS]) == 2
        assert capsys.readouterr().out == "The documents do not answer this.\n"


class StreamingModel(FakeModel):
    """A model that writes a summary and a section, and streams each."""

    def answer(self, question, sources, on_block=None, conversation=""):
        from ish.application.ports.language_model import Block

        self.streamed = on_block is not None
        watchdog = next(s.id for s in sources if "watchdog" in s.text)
        quoted = (Quote(watchdog, WATCHDOG),)
        blocks = (
            Block(
                "summary",
                passages=(Passage("It resets the board.", (watchdog,), quoted),),
            ),
            Block(
                "prose",
                heading="When",
                passages=(Passage("At boot.", (watchdog,), quoted),),
            ),
        )
        for block in blocks if on_block else ():
            on_block(block)
        return Reply(
            passages=tuple(p for b in blocks for p in b.passages),
            covered=True,
            blocks=blocks,
        )

    def step(self, question, sources, *_given, on_block=None, conversation="", **_rest):
        # A model that asks for no further search answers at once.
        named = {"conversation": conversation}
        if on_block is not None:
            named["on_block"] = on_block
        return self.answer(question, sources, **named)


class TestStreamedAnswer:
    """A terminal sees each block as it is written, and the text a pipe gets.

    A block streams only when no check of the claims runs, because a block
    on the screen before the check can hold a claim that fails it.
    """

    ARGS = ["--ask", "what does the watchdog do", "--no-check-claims"]

    def test_a_checked_answer_does_not_stream(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        model = StreamingModel()
        _model(monkeypatch, model)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        argv = ["--ask", "what does the watchdog do", "--check-claims", "--no-render"]
        assert main([*argv, str(project), *FLAGS]) == 0
        assert model.streamed is False
        assert model.checked == ["It resets the board.", "At boot."]
        assert "**Short answer:** It resets the board. [^1]" in capsys.readouterr().out

    def test_with_no_render_a_terminal_gets_what_a_pipe_gets(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        model = StreamingModel()
        _model(monkeypatch, model)
        assert main([*self.ARGS, str(project), *FLAGS]) == 0
        piped = capsys.readouterr().out
        assert model.streamed is False
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        assert main([*self.ARGS, str(project), *FLAGS, "--no-render"]) == 0
        assert model.streamed is True
        assert capsys.readouterr().out == piped
        assert "**Short answer:** It resets the board. [^1]" in piped

    def test_a_brief_answer_does_not_stream(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        model = StreamingModel()
        _model(monkeypatch, model)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        main([*self.ARGS, str(project), *FLAGS, "--brief"])
        assert model.streamed is False

    def test_a_rendered_stream_draws_each_block(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, StreamingModel())
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        assert (
            main([*self.ARGS, str(project), *FLAGS, "--render", "--color", "never"])
            == 0
        )
        out = capsys.readouterr().out
        assert "Short answer: It resets the board. [1]" in out
        assert "#" not in out.replace("#L1-3", "") and "[^1]" not in out


# A tree of three files whose answer cites six chunks: two sections of a
# document, one function, and three tests of one test file.
FUSION_FILES = {
    "docs/how-it-works.md": (
        "# How ish works\n\n"
        "## The gate\n\n"
        "The gate fuses the lexical ranking only for a query that names "
        "something.\n\n"
        "## Fusion\n\n"
        "Reciprocal Rank Fusion merges the candidates of both halves.\n"
    ),
    "src/ish/application/ranking.py": (
        "def rank(query):\n"
        '    """Return the vector order alone for a query of prose."""\n'
        "    return []\n"
    ),
    "tests/unit/application/test_ranking.py": (
        "def test_no_lexical_hit_keeps_the_vector_order():\n"
        "    assert True\n\n\n"
        "def test_prose_asks_the_vector_half_for_the_page_only():\n"
        "    assert True\n\n\n"
        "def test_an_identifier_fuses_both_halves():\n"
        "    assert True\n"
    ),
}

FUSION_QUESTION = (
    "how does ish decide when to fuse the lexical ranking with the vector one"
)


@pytest.fixture()
def fusion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, text in FUSION_FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    monkeypatch.chdir(tmp_path)
    return tmp_path


class FusionModel(FakeModel):
    """A model that answers in four blocks from six chunks, and streams each."""

    # A word of each chunk the answer cites, in the order it cites them.
    WORDS = (
        "The gate",
        "def rank",
        "no_lexical",
        "prose_asks",
        "identifier_fuses",
        "Reciprocal",
    )

    def answer(self, question, sources, on_block=None, conversation=""):
        from ish.application.ports.language_model import Block

        gate, rank, keeps, prose, fuses, merges = (
            next(s.id for s in sources if word in s.text) for word in self.WORDS
        )
        blocks = (
            Block(
                "summary",
                passages=(
                    Passage(
                        "ish fuses the lexical ranking with the vector one only "
                        "when the query names something, such as `rank`.",
                        (gate, rank),
                    ),
                ),
            ),
            Block(
                "prose",
                heading="The gate",
                passages=(
                    Passage(
                        "A query of prose runs the vector half only. The gate "
                        "stays because fusing every query cost ten points of "
                        "top-1 on descriptive queries.",
                        (gate,),
                    ),
                ),
            ),
            Block(
                "prose",
                heading="In the code",
                passages=(
                    Passage(
                        "`rank` keeps the vector order when the lexical half "
                        "finds nothing.",
                        (rank, keeps),
                    ),
                    Passage(
                        "Two tests check that prose asks one half and that an "
                        "identifier fuses both.",
                        (prose, fuses),
                    ),
                ),
            ),
            Block(
                "prose",
                heading="How fusion works",
                passages=(
                    Passage(
                        "Reciprocal Rank Fusion merges the candidates of both halves.",
                        (merges,),
                    ),
                ),
            ),
        )
        for block in blocks if on_block else ():
            on_block(block)
        return Reply(
            passages=tuple(p for b in blocks for p in b.passages),
            covered=True,
            blocks=blocks,
            cost_usd=0.0364,
        )


def _ask_fusion(
    monkeypatch: pytest.MonkeyPatch, project: Path, *flags: str, terminal: bool = True
) -> int:
    """Ask the question of the fusion tree, on a terminal of 200 columns."""
    _model(monkeypatch, FusionModel())
    if terminal:
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("COLUMNS", "200")
    args = [FUSION_QUESTION, str(project), *FLAGS, "--no-check-claims", *flags]
    return main(["ask", *args])


# The lines of stdout that the answer of the fusion tree takes on a
# terminal of 80 columns or more: in the compact form, and with each
# source listed in full. In a pseudo-terminal of 80 columns, the whole
# screen of this answer, stderr too, took 42 lines before the compact
# form and takes 22 with it.
COMPACT_LINES = 20
FULL_LINES = 35


class TestCompactAnswer:
    """A terminal shows an answer in 80 columns, with its sources by file."""

    def test_the_answer_fits_in_80_columns_on_a_wide_terminal(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        assert _ask_fusion(monkeypatch, fusion, "--color", "never") == 0
        lines = capsys.readouterr().out.rstrip("\n").split("\n")
        assert lines[0] == f"❯ {FUSION_QUESTION}"
        assert len(lines) == COMPACT_LINES
        assert max(len(line) for line in lines) == 80

    def test_each_heading_has_a_thin_rule_to_the_edge(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        _ask_fusion(monkeypatch, fusion, "--color", "never")
        lines = capsys.readouterr().out.split("\n")
        ruled = [line for line in lines if line.endswith("─")]
        assert [line.split(" ─")[0] for line in ruled] == [
            "The gate",
            "In the code",
            "How fusion works",
            "Sources · 6 cited from 3 files: 2 doc, 1 code, 3 test",
        ]
        assert all(len(line) == 80 for line in ruled)
        # The text sits right under its heading.
        below = lines[lines.index(ruled[0]) + 1]
        assert below.startswith("A query of prose")

    def test_the_sources_show_one_line_for_each_file(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        _ask_fusion(monkeypatch, fusion, "--color", "never")
        rows = capsys.readouterr().out.rstrip("\n").split("\n")[-3:]
        assert [row.split() for row in rows] == [
            ["[1,6]", "docs/how-it-works.md:3", "The", "gate", "·", "Fusion", "doc"],
            ["[2]", "src/ish/application/ranking.py:1", "rank", "code"],
            ["[3-5]", "tests/unit/application/test_ranking.py:1", "3", "tests", "test"],
        ]
        # The type of each file stands at the edge.
        assert all(len(row) == 80 for row in rows)

    def test_citations_link_to_their_sources_in_the_accent(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.delenv("NO_COLOR", raising=False)
        _ask_fusion(monkeypatch, fusion, "--color", "always")
        out = capsys.readouterr().out
        doc = (fusion / "docs/how-it-works.md").as_uri()
        # Each streamed block links its citations, before the sources show.
        summary = out[: out.index("The gate")]
        assert f"{doc}#L3-6\033\\" in summary
        gate = out[out.index("The gate") : out.index("In the code")]
        assert "\033]8;id=" in gate and f"{doc}#L3-6\033\\" in gate
        # The accent of the quiet theme is blue, and a link is underlined.
        assert "\033[4;34m[1]" in gate
        rows = out[out.index("Sources ·") :]
        assert f"{doc}#L3-6\033\\" in rows

    def test_the_footer_is_one_grey_line(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli.terminal import GREY

        _ask_fusion(monkeypatch, fusion, "--color", "always")
        err = capsys.readouterr().err
        assert "stage" not in err and "ish " not in err.replace("--ask", "")
        last = err.rstrip("\n").split("\n")[-1]
        assert last.startswith(GREY) and last.endswith("\033[0m")
        assert " s · fake-model · read " in last
        assert "$0.036  --timing for the table" in last

    def test_timing_shows_the_table_and_the_version(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        from ish.interfaces.cli.args import installed_version

        _ask_fusion(monkeypatch, fusion, "--color", "never", "--timing")
        err = capsys.readouterr().err
        lines = err.rstrip("\n").split("\n")
        assert lines[-1] == f"ish {installed_version()}"
        assert any(line.startswith("stage ") for line in lines)
        assert "--timing for the table" not in err

    def test_full_sources_show_each_source_as_before(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.delenv("NO_COLOR", raising=False)
        _ask_fusion(monkeypatch, fusion, "--color", "always", "--source-list", "full")
        shown = re.sub(
            r"\033\[[0-9;]*m|\033\]8;[^\033]*\033\\", "", capsys.readouterr().out
        )
        lines = shown.rstrip("\n").split("\n")
        assert len(lines) == FULL_LINES
        at = lines.index(next(line for line in lines if line.startswith("Sources")))
        assert lines[at].startswith("Sources ─")
        assert lines[at + 1 : at + 4] == [
            " 1 how-it-works.md:3-6",
            "   doc · How ish works › The gate",
            "   docs/",
        ]

    def test_a_pipe_gets_the_markdown_whatever_the_options(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        shown = []
        for flags in ((), ("--source-list", "full"), ("--timing",)):
            _ask_fusion(monkeypatch, fusion, *flags, terminal=False)
            shown.append(capsys.readouterr())
        outs = {captured.out for captured in shown}
        assert len(outs) == 1
        out = outs.pop()
        assert out.startswith(f"# {FUSION_QUESTION}\n")
        assert "\n## Sources\n\n[^1]: [how-it-works.md:3-6](file://" in out
        assert "❯" not in out and "─" not in out
        for captured in shown:
            assert "\nstage " in captured.err
            assert "--timing for the table" not in captured.err

    def test_the_footer_comes_before_the_follow_up_line(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
        _ask_fusion(monkeypatch, fusion, "--color", "never", "--keep-chats")
        lines = capsys.readouterr().err.rstrip("\n").split("\n")
        assert lines[-1] == "Follow up: ish chat --continue"
        assert lines[-2].endswith("$0.036  --timing for the table")

    def test_a_model_section_named_sources_keeps_its_text(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        """The list of sources comes from the answer, not from a heading."""

        class Headed(FusionModel):
            def answer(self, question, sources, on_block=None, conversation=""):
                reply = super().answer(question, sources, None, conversation)
                block = replace(reply.blocks[1], heading="Sources")
                blocks = (reply.blocks[0], block, *reply.blocks[2:])
                for each in blocks if on_block else ():
                    on_block(each)
                return replace(reply, blocks=blocks)

        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        _model(monkeypatch, Headed())
        args = [FUSION_QUESTION, str(fusion), *FLAGS, "--no-check-claims"]
        assert main(["ask", *args, "--color", "never"]) == 0
        lines = capsys.readouterr().out.split("\n")
        at = lines.index("Sources " + "─" * 72)
        assert lines[at + 1].startswith("A query of prose runs the vector half")
        assert any(line.startswith("Sources · 6 cited from 3 files") for line in lines)

    def test_no_render_shows_a_terminal_the_markdown_and_the_table(
        self, fusion: Path, monkeypatch, capsys
    ) -> None:
        _ask_fusion(monkeypatch, fusion, "--no-render")
        captured = capsys.readouterr()
        assert "[^1]:" in captured.out and "\nstage " in captured.err

    def test_closest_sources_are_counted_by_file(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        _model(monkeypatch, FakeModel(covered=False))
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        args = ["--ask", "what is the MTBF", str(project), *FLAGS]
        assert main([*args, "--color", "never"]) == 2
        out = capsys.readouterr().out
        assert "Closest sources · 2 from 2 files: 2 doc ─" in out
        assert "[1] docs/boot.md:1  Watchdog" in out


# The code of a model answer: a block of Python with an indented body,
# blank lines, and brackets that cite nothing, then a block of tildes.
FENCED_CODE = (
    "```python\n"
    "# Return the third item.\n"
    "def f(a):\n"
    "    # the third item [2]\n"
    "\n"
    "\n"
    "    items = [2]\n"
    "    return a[2]\n"
    "```\n"
    "\n"
    "A shell runs it:\n"
    "\n"
    "~~~sh\n"
    "make  run\n"
    "~~~"
)

# A model answer that holds the code, with prose before it.
FENCED = f"Call `f` on the list:\n\n{FENCED_CODE}"


class FencedModel(FakeModel):
    """A model whose answer holds fenced code, in a section or as plain passages."""

    def __init__(self, *, sections: bool = True) -> None:
        super().__init__()
        self.sections = sections
        self.streamed = False

    def answer(self, question, sources, on_block=None, conversation=""):
        from ish.application.ports.language_model import Block

        self.streamed = on_block is not None
        watchdog = next(s.id for s in sources if "watchdog" in s.text)
        quoted = (Quote(watchdog, WATCHDOG),)
        passage = Passage(FENCED, (watchdog,), quoted)
        if not self.sections:
            return Reply(passages=(passage,), covered=True)
        blocks = (
            Block(
                "summary",
                passages=(Passage("It resets the board.", (watchdog,), quoted),),
            ),
            Block("prose", heading="Example", passages=(passage,)),
        )
        for block in blocks if on_block else ():
            on_block(block)
        return Reply(passages=(passage,), covered=True, blocks=blocks)


class TestAFencedBlockStaysWhole:
    """A fenced block of an answer showed as one line of text.

    The answer filled each paragraph into one line, the lines of the
    code too. The code keeps its lines now, on every stream.
    """

    ARGS = ["ask", "what does the watchdog do", "--no-check-claims"]

    @pytest.mark.parametrize("sections", [True, False])
    def test_the_markdown_keeps_each_line_of_the_block(
        self, project: Path, monkeypatch, capsys, sections: bool
    ) -> None:
        _model(monkeypatch, FencedModel(sections=sections))
        assert main([*self.ARGS, str(project), *FLAGS]) == 0
        out = capsys.readouterr().out
        assert f"Call `f` on the list:\n\n{FENCED_CODE}\n[^1]\n" in out
        assert "[^2]" not in out and out.count("[2]") == 3

    @pytest.mark.parametrize("stream", [False, True])
    def test_render_shows_the_block_as_code(
        self, project: Path, monkeypatch, capsys, stream: bool
    ) -> None:
        model = FencedModel()
        _model(monkeypatch, model)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        check = [] if stream else ["--check-claims"]
        argv = [*self.ARGS, *check, str(project), *FLAGS, "--color", "never"]
        assert main([*argv, "--render"]) == 0
        assert model.streamed is stream
        shown = [line.strip() for line in capsys.readouterr().out.split("\n")]
        code = [
            "# Return the third item.",
            "def f(a):",
            "# the third item [2]",
            "items = [2]",
            "return a[2]",
        ]
        at = shown.index(code[0])
        assert [line for line in shown[at : at + 7] if line] == code
        assert "make  run" in shown and "[1]" in shown
        assert not any("```" in line or "~~~" in line for line in shown)

    def test_a_stream_keeps_the_block_whole(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        """A terminal shows each block as it arrives, with the text a pipe gets."""
        _model(monkeypatch, FencedModel())
        assert main([*self.ARGS, str(project), *FLAGS]) == 0
        piped = capsys.readouterr().out
        model = FencedModel()
        _model(monkeypatch, model)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        assert main([*self.ARGS, str(project), *FLAGS, "--no-render"]) == 0
        assert model.streamed is True
        assert capsys.readouterr().out == piped
        assert f"{FENCED_CODE}\n[^1]\n" in piped

    def test_a_reply_parsed_from_json_keeps_the_brackets_of_its_code(
        self, project: Path, monkeypatch, capsys
    ) -> None:
        """The parser of claude-cli and ollama read `return a[2]` as `return a`."""
        import json

        from ish.adapters.language_model._grounded import parse_step

        code = "```python\ndef f(a):\n    return a[2]\nx = [16]\n```"

        class Parsed(FakeModel):
            def answer(self, question, sources, on_block=None, conversation=""):
                watchdog = next(s.id for s in sources if "watchdog" in s.text)
                quotes = [{"source_id": watchdog, "text": WATCHDOG}]
                passages = [
                    f"Call `a[2]` and `x = [16]` [{watchdog}]:",
                    code,
                    "It resets the board [16].",
                ]
                section = {
                    "heading": "Code",
                    "style": "prose",
                    "columns": [],
                    "rows": [],
                    "passages": [
                        {"text": text, "source_ids": [watchdog], "quotes": quotes}
                        for text in passages
                    ],
                }
                data = {"covered": True, "sections": [section], "gaps": []}
                return parse_step(json.dumps(data), self.model_name)

        _model(monkeypatch, Parsed())
        assert main([*self.ARGS, str(project), *FLAGS]) == 0
        out = capsys.readouterr().out
        assert (
            f"Call `a[2]` and `x = [16]`: [^1]\n{code}\n[^1] It resets the board. [^1]"
            in out
        )
