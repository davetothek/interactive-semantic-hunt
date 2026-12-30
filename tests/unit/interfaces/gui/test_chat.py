"""Test the Chat view of ``ish gui`` through NiceGUI's simulated user.

Each citation of a reply is a chip that the view made, and a click acts
on a chip of the view alone. The panel lists the cited sources first,
then the ones read, and marks each new one. The kept chats list at the
left. Below each answer, a button opens the cited files and a button
copies the answer. A part of an answer is quoted into the question.
"""

import asyncio
import html
import random
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nicegui import ui
from nicegui.testing.user import User
from nicegui.testing.user_interaction import UserInteraction

from ish.adapters.chat_store import ChatFolder
from ish.application.about import About, doc_from
from ish.application.answer import Answer, AnswerBlock, AnswerPart
from ish.application.overview import Contents, Part, table
from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.domain.chunk import Chunk
from ish.interfaces import clipboard, updates
from ish.interfaces.conversation import (
    COUNTING,
    DELETE_WHILE_REPLYING,
    MAY_HAVE_CHANGED,
    NOT_READ_AGAIN,
    READ_AGAIN,
    Conversation,
)
from ish.interfaces.format import CLOSEST_LEAD, format_chat
from ish.interfaces.gui import app, chat, home, theme
from ish.interfaces.python.api import Ish
from ish.interfaces.python.session import Reread
from ish.interfaces.vocabulary import LARGE_HELP
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.interfaces import copy_rule
from tests.unit.interfaces.gui.test_app import (
    FakeRemote,
    FakeSession,
    Opened,
    answered,
    answered_once,
    chunk,
    every_chunk,
    help_key,
    opened_all,
    replies,
    sent,
    simulate,
    with_server,
)
from tests.unit.interfaces.gui.test_palette import run_title
from tests.unit.interfaces.owner_words import OWNER_WORDS


def press(user: User, key: str, **modifiers: bool) -> None:
    """Press *key* outside a text field, as the keyboard element of Chat reports it."""
    for action in ("keydown", "keyup"):
        user.find(marker="chat-keys").trigger(
            "key",
            {
                "action": action,
                "repeat": False,
                "altKey": False,
                "ctrlKey": modifiers.get("ctrl", False),
                "metaKey": False,
                "shiftKey": False,
                "key": key,
                "code": "",
                "location": 0,
            },
        )


def citing(*cited: Chunk, read: tuple[Chunk, ...] = ()):
    """Return an ask whose answer cites each of *cited*, and reads *read* too."""

    def ask(question: str, **_kwargs: Any) -> Answer:
        parts = tuple(AnswerPart(f"Claim {c.symbol}.", (c,)) for c in cited)
        return Answer(parts=parts, covered=True, sources=(*cited, *read))

    return ask


def token_of(view: chat.ChatView, number: int) -> str:
    """Return the token of the chip of citation *number* of the last turn."""
    shown = view.turns[-1]
    return next(t for t in shown.tokens if t.endswith(f"-{number}"))


# The pieces of a reply that the fuzz below joins: Markdown, raw HTML,
# links, images, chips a reply writes itself, code, and citations.
FUZZ_ATOMS = (
    *("<", ">", '"', "'", "[1]", "[^2]", "[", "]", "(", ")", "![", "]("),
    *("javascript:alert(1)", "http://e.x", '<a href="x">', "</a>"),
    *("<img src=x onerror=1>", '<button class="ish-cite" data-ish-cite="z">'),
    *("`", "```\n", "\n", "> ", ' title="', " onmouseover=", "&lt;", "&#60;"),
    *("*", "_", "|", "---\n", "<!--", "-->", "<http://e.x>", "\\", "<pre>"),
    *("</pre>", "<code>", "</code>", '[r]: http://e.x "t"\n', "<svg/onload=1>"),
    *(" ", "x", "[x][r]", "    ", "<me@e.x>"),
)

# The tags a reply may hold, as the browser reads them.
REPLY_TAGS = frozenset(
    "p em strong del code pre ul ol li blockquote h1 h2 h3 h4 h5 h6 hr br "
    "table thead tbody tr th td div span sup sub button".split()
)


class Tags(HTMLParser):
    """Collect each start tag of an HTML text, with its attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.tags.append((tag, dict(attrs)))


class TestReplyHtml:
    def test_a_citation_becomes_the_chip_the_view_made(self) -> None:
        html = chat.reply_html("It resets [1].", {1: chat.Chip("tok-1", "a.py:1-2")})
        assert (
            '<button type="button" class="ish-cite" data-ish-cite="tok-1" '
            'data-ish-n="1" data-ish-tip="a.py:1-2" '
            'aria-label="Source 1: a.py:1-2">1</button>'
        ) in html

    def test_html_the_model_writes_shows_as_text(self) -> None:
        """A reply could hold a chip of its own that fired a view action."""
        text = 'See <button class="ish-cite" data-ish-cite="x">1</button> <script>'
        html = chat.reply_html(text, {})
        assert "<button" not in html
        assert "<script" not in html
        assert "&lt;button" in html

    def test_a_link_in_a_link_shows_as_text(self) -> None:
        """A link nested in a link of the model stayed a link of the window."""
        html = chat.reply_html("[see <http://evil.example/x> here](http://ok)")
        assert "<a" not in html
        assert html.count('<span class="ish-link">') == 2

    def test_a_bare_less_than_shows_as_text(self) -> None:
        """markdown2 leaves a raw < of some input, before a real tag."""
        html = chat.reply_html('a <\\x <a href="evil">b</a> <\\http://e\n><http://e>')
        assert "<a" not in html
        assert "&lt;\\x" in html

    def test_a_tag_no_rule_keeps_shows_as_text(self, monkeypatch) -> None:
        monkeypatch.setattr(
            chat.markdown2, "markdown", lambda *_a, **_k: '<svg onload="x">[1]'
        )
        html = chat.reply_html("anything", {})
        assert html == '&lt;svg onload="x"&gt;[1]'

    def test_a_kept_tag_keeps_its_class_alone(self) -> None:
        html = chat.reply_html("| a |\n|:--|\n| 1 |\n")
        assert "<td>1</td>" in html
        assert "style" not in html

    def test_no_input_makes_a_link_an_image_or_a_chip_of_its_own(self) -> None:
        """A fuzz of Markdown and HTML found links that stayed live."""
        chips = {1: chat.Chip("NONCE-1-1", "tip"), 2: chat.Chip("NONCE-1-2", "t2")}
        tokens = {chip.token for chip in chips.values()}
        draw = random.Random(7)
        for _ in range(3000):
            text = "".join(draw.choice(FUZZ_ATOMS) for _ in range(draw.randint(1, 25)))
            html = chat.reply_html(text, chips)
            assert "<a" not in html and "<img" not in html, text
            parsed = Tags()
            parsed.feed(html)
            for tag, attrs in parsed.tags:
                assert tag in REPLY_TAGS, text
                assert not any(k.startswith("on") or k == "href" for k in attrs)
                if tag == "button" or "data-ish-cite" in attrs:
                    assert tag == "button" and attrs["data-ish-cite"] in tokens

    @pytest.mark.parametrize("written", OWNER_WORDS)
    def test_the_words_of_an_owner_mark_up_nothing(self, written: str) -> None:
        """Three backticks in the sentence of a source hid the whole reply in code."""
        chips = {1: chat.Chip("tok", "tip"), 2: chat.Chip("tok-2", "tip")}
        page = Chunk(Path("a.md"), "t", "section", "markdown", "a", 1, 2)
        said = (AnswerPart("It is a wiki.", (page,)),)
        for lead in range(0, 81, 5):
            words = f"{'x' * lead} {written} and so on"
            block = table(Contents(words, (Part("docs", 1, words),)))
            assert block is not None
            answer = Answer(
                said, True, (page,), blocks=(block, AnswerBlock("prose", said))
            )
            text = format_chat(answer, "q", lambda c: "", brief=True, sources=False)[0]
            html = chat.reply_html(text, chips)
            assert (html.count("<table>"), html.count("<tr>")) == (1, 2)
            assert html.count('class="ish-cite"') == 1
            assert "<pre" not in html
            assert "ish-link" not in html

    def test_a_link_shows_as_text_and_an_image_loads_nothing(self) -> None:
        html = chat.reply_html(
            "[the spec](http://x.invalid) ![a](http://x.invalid/a.png)"
        )
        assert "<a " not in html
        assert '<span class="ish-link">the spec</span>' in html
        assert "<img" not in html

    def test_a_citation_in_code_stays_code(self) -> None:
        chips = {1: chat.Chip("tok", "tip")}
        html = chat.reply_html("`x[1]` and\n\n```\ny = z[1]\n```\n", chips)
        assert "ish-cite" not in html

    def test_a_number_no_chip_holds_stays_text(self) -> None:
        assert "[7]" in chat.reply_html("A claim [7].", {})

    def test_a_streaming_reply_shows_chips_that_do_nothing(self) -> None:
        html = chat.reply_html("A claim [2] and a kept one [^3].")
        assert '<span class="ish-cite">2</span>' in html
        assert '<span class="ish-cite">3</span>' in html
        assert "data-ish-cite" not in html

    def test_code_takes_the_code_colors_of_the_scheme(self) -> None:
        html = chat.reply_html("```python\ndef f():\n    pass\n```\n")
        assert '<div class="ish-code">' in html
        assert '<span class="k">def</span>' in html


class TestAFencedBlockOfAnAnswer:
    """The Chat view got the code of an answer as one line of a paragraph.

    So no answer reached the code colors of the scheme. It now shows the
    block as code, in those colors, with no chip in it.
    """

    CODE = "```python\ndef f(a):\n    x = [2]\n\n    return a[2]\n```"

    def test_an_answer_shows_its_block_in_the_code_colors(self, tmp_path: Path) -> None:
        session = FakeSession()
        alpha = chunk("alpha")
        part = AnswerPart(f"Call it so:\n\n{self.CODE}", (alpha,))
        session.answer = answered([alpha], [AnswerBlock("prose", parts=(part,))])

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "how?")
            (shown,) = replies(user)
            assert f'<div class="{chat.CODE_CLASS}">' in shown
            code = shown.split("<pre>", 1)[1].split("</pre>", 1)[0]
            assert '<span class="k">def</span>' in code
            assert "\n\n" in code and "ish-cite" not in code
            assert shown.count('class="ish-cite"') == 1

        simulate(session, test, tmp_path)

    def test_a_cited_step_and_gap_that_end_in_code_close_it(self) -> None:
        from ish.interfaces.format import format_chat

        alpha = chunk("alpha")
        code = "```python\nx = [2]\n```"
        answer = Answer(
            parts=(),
            covered=True,
            sources=(alpha,),
            blocks=(
                AnswerBlock("steps", parts=(AnswerPart(f"Set:\n{code}", (alpha,)),)),
                AnswerBlock("gaps", parts=(AnswerPart(f"Unset:\n{code}", (alpha,)),)),
            ),
        )
        text, _ = format_chat(answer, "q", lambda c: "", brief=False, sources=False)
        shown = chat.reply_html(text, {1: chat.Chip("tok-1", "alpha")})
        codes = [piece.split("</pre>", 1)[0] for piece in shown.split("<pre>")[1:]]
        assert len(codes) == 2
        assert all("ish-cite" not in code and "2" in code for code in codes)
        assert shown.count('data-ish-cite="tok-1"') == 2

    @pytest.mark.parametrize(
        ("text", "code"),
        [
            # markdown2 read the code again, and took a bar, a mark, and "&lt;" away.
            (
                "```text\n| a |\n|---|\n\n1. *b* <c> &lt;\n```",
                "| a |\n|---|\n\n1. *b* <c> &lt;",
            ),
            ("- a\n\n  ```text\n  b/\n  - c\n  ```\n- d", "b/\n- c"),
            ("- a\n\n  ```diff\n\t- b\n  \tc\n  ```", "  - b\n    c"),
            ("- a\n\n  ```nolanguage\n  - <b>\n  ```", "- <b>"),
            ("> ```sh\n> make [1]\n> ```", "make [1]"),
        ],
    )
    def test_a_block_shows_its_code_as_it_is(self, text: str, code: str) -> None:
        page = chat.reply_html(f"Do:\n\n{text}\n\nEnd.", {})

        (block,) = re.findall(r"<pre>(.*?)</pre>", page, re.DOTALL)
        assert html.unescape(re.sub(r"<[^<>]*>", "", block)) == f"{code}\n"
        assert page.endswith("<p>End.</p>\n")

    def test_a_text_with_the_name_of_no_block_shows_no_block(self) -> None:
        page = chat.reply_html("a \ue0007\ue001 b\n\n```\nc\n```", {})

        assert page == "<p>a  b</p>\n\n<pre><code>c\n</code></pre>\n"

    def test_a_step_and_a_gap_that_open_with_code_stay_in_their_list(self) -> None:
        """A mark alone on its line merged the step into the one above it."""
        from ish.interfaces.format import format_chat

        alpha, beta = chunk("alpha"), chunk("beta", 5)
        code = "```sh\nmake [2]\n```"
        answer = Answer(
            parts=(),
            covered=True,
            sources=(alpha, beta),
            blocks=(
                AnswerBlock(
                    "steps",
                    parts=(AnswerPart("First.", (alpha,)), AnswerPart(code, (beta,))),
                ),
                AnswerBlock(
                    "gaps",
                    parts=(AnswerPart("One gap.", (alpha,)), AnswerPart(code, (beta,))),
                ),
            ),
        )
        text, _ = format_chat(answer, "q", lambda c: "", brief=False, sources=False)
        shown = chat.reply_html(text)
        tags = re.findall(r"<(/?(?:ol|ul|li|pre))\b", shown)
        item = ["li", "/li", "li", "pre", "/pre", "/li"]
        assert tags == ["ol", *item, "/ol", "ul", *item, "/ul"]

    @pytest.mark.parametrize(
        "fence", ["```python {.x}", "```python title", "~~~py`thon title"]
    )
    def test_an_info_string_of_several_words_shows_as_code(self, fence: str) -> None:
        """markdown2 read a fence with more than one word after it as text."""
        shown = chat.reply_html(f"{fence}\nx = [2]\n{fence[:3]}\n")
        code = shown.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert '<span class="n">x</span>' in code and "ish-cite" not in code

    def test_a_block_of_tildes_shows_as_code(self) -> None:
        text = "Text [1]\n~~~python\n```\na = b [2]\n````\n~~~\nafter [3]"
        shown = chat.reply_html(text)
        code = shown.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert "```" in code and "````" in code and "ish-cite" not in code
        assert shown.count('class="ish-cite"') == 2

    def test_a_block_of_tildes_in_a_quote_shows_as_code(self) -> None:
        shown = chat.reply_html("Text [1]\n\n> ~~~py\n> a = b [2]\n> ~~~\n\nafter [3]")
        code = shown.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert "ish-cite" not in code
        assert shown.count('class="ish-cite"') == 2

    def test_a_block_no_line_closes_shows_as_code(self) -> None:
        shown = chat.reply_html("Text [1]\n```py\ndef f():\n    return x [2]")
        code = shown.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert "return" in code and "ish-cite" not in code


class TestKeptChatLines:
    def test_a_chat_of_today_names_its_time_and_an_earlier_one_its_day(self) -> None:
        now = time.mktime((2026, 12, 19, 15, 0, 0, 0, 0, -1))
        turn = StoredTurn("q", "a", "a", ())
        today = StoredChat("1", "/tree", now - 60, now - 60, (turn,))
        before = StoredChat("2", "/tree", 0.0, now - 3 * 86400, (turn, turn))
        assert chat.day_of(today.updated, now) == "Today"
        assert chat.chat_meta(today, now) == "1 question · 14:59"
        assert chat.day_of(before.updated, now) == "Earlier"
        assert chat.chat_meta(before, now) == "2 questions · 2026-12-16"

    def test_a_quote_is_one_line_in_quotes_and_cut(self) -> None:
        assert chat.quoted("The  watchdog\nresets.") == 'About "The watchdog resets.": '
        long = chat.quoted("word " * 200)
        assert len(long) < chat.QUOTE_CHARS + 20
        assert long.endswith('…": ')


class TestChips:
    def test_a_click_on_a_chip_selects_its_source_and_shows_its_text(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        alpha, beta = chunk("alpha"), chunk("beta", 5)
        session.answer = citing(alpha, beta)
        scripts: list[str] = []

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            view.messages.client.run_javascript = (  # type: ignore[method-assign]
                lambda code, **_kw: scripts.append(code)
            )
            user.find(marker="messages").trigger("click", token_of(view, 2))
            assert (view.panel_turn, view.selected) == (view.turns[-1].number, 1)
            assert ">beta</span>" in view.source_preview.content
            assert any('data-ish-n="2"' in code for code in scripts)
            # A second click on the same chip changes nothing.
            preview = view.source_preview
            user.find(marker="messages").trigger("click", token_of(view, 2))
            assert view.source_preview is preview

        simulate(session, test, tmp_path)

    def test_a_second_click_on_a_source_of_the_list_closes_it(
        self, tmp_path: Path
    ) -> None:
        """An open source stayed open, so its text hid the rest of the list."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        scripts: list[str] = []

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            view.messages.client.run_javascript = (  # type: ignore[method-assign]
                lambda code, **_kw: scripts.append(code)
            )

            def card() -> Any:
                return user.find(marker="source").elements.pop()

            assert card()._props["aria-expanded"] == "false"
            user.find(marker="source").click()
            await user.should_see(marker="source-preview")
            assert card()._props["aria-expanded"] == "true"
            user.find(marker="source").click()
            await user.should_not_see(marker="source-preview")
            assert card()._props["aria-expanded"] == "false"
            # The chip in the answer loses its mark too, and `o` opens nothing.
            assert 'data-ish-n="0"' in scripts[-1]
            assert view._open_selected is None
            user.find(marker="source").click()
            await user.should_see(marker="source-preview")

        simulate(session, test, tmp_path)

    def test_a_click_inside_an_open_source_does_not_reach_its_card(
        self, tmp_path: Path
    ) -> None:
        """A click on Read file, or on the text to select it, closed the source."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            user.find(marker="source").click()
            await user.should_see(marker="source-preview")
            for marker in ("source-preview", "read-source", "open-source"):
                inside = user.find(marker=marker).elements.pop()
                stops: set[str] = set()
                while "source" not in inside._markers:
                    stops |= {
                        listener.type
                        for listener in inside._event_listeners.values()
                        if listener.js_handler == chat.INSIDE_SCRIPT
                    }
                    inside = inside.parent_slot.parent
                assert stops == {"click", "keyup"}

        simulate(session, test, tmp_path)

    def test_a_token_the_view_did_not_make_does_nothing(self, tmp_path: Path) -> None:
        """A chip that a reply wrote itself must not fire an action of the view."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            nonce = token_of(view, 1).rsplit("-", 2)[0]
            for forged in (f"{nonce}-1-9", "x-1-1", {"token": 1}, ""):
                user.find(marker="messages").trigger("click", forged)
            assert view.selected is None
            with user:
                view.select_source(99, 0)
                view.select_source(view.turns[-1].number, 5)
            assert view.selected is None

        simulate(session, test, tmp_path)

    def test_a_chip_of_an_earlier_answer_shows_the_sources_of_that_answer(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        alpha, beta = chunk("alpha"), chunk("beta", 5)
        answers = [citing(alpha), citing(beta)]
        session.answer = lambda question, **kw: answers.pop(0)(question, **kw)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            first = token_of(view, 1)
            await sent(window, "second?")
            await user.should_see("second?", marker="sources-of")
            user.find(marker="messages").trigger("click", first)
            await user.should_see("first?", marker="sources-of")
            await user.should_see("src/alpha.py:1-2", marker="source")

        simulate(session, test, tmp_path)

    def test_a_replaced_turn_loses_its_chips(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            old = token_of(view, 1)
            await sent(window, "/retry")
            assert old not in view._chips
            assert token_of(view, 1) in view._chips

        simulate(session, test, tmp_path)


class TestPanel:
    def test_the_cited_come_first_then_the_read_each_new_marked(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        alpha, beta, gamma = chunk("alpha"), chunk("beta", 5), chunk("gamma", 9)
        answers = [citing(alpha, read=(beta,)), citing(beta, read=(alpha, gamma))]
        session.answer = lambda question, **kw: answers.pop(0)(question, **kw)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            await user.should_see("Read, not cited", marker="read-heading")
            assert [s.name for s in view.turns[0].sources] == ["alpha", "beta"]
            # The first answer marks no source new: every one is.
            assert [s.new for s in view.turns[0].sources] == [False, False]
            await sent(window, "second?")
            sources = view.turns[1].sources
            assert [(s.name, s.cited, s.new) for s in sources] == [
                ("beta", True, False),
                ("alpha", False, False),
                ("gamma", False, True),
            ]
            await user.should_see("Cited 1", marker="cited-count")
            await user.should_see("Read 3", marker="read-count")
            assert len(user.find(marker="new").elements) == 1

        simulate(session, test, tmp_path)

    def test_an_answer_that_cites_nothing_says_so(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await user.should_see("This answer cites no source.")

        simulate(session, test, tmp_path)


class TestASourceOfAKeptChatIsReadAgain:
    """A click on a source of a kept chat marked the card and showed no text.

    A kept chat keeps the path and the lines of a source, and no text.
    The card said so in one muted line, with no text and no Open button.
    The card now shows the lines that the session reads again.
    """

    TURN = StoredTurn(
        "what resets?",
        "# what resets?\n\nIt resets [^1].\n\n## Sources\n\n"
        "[^1]: alpha.py:1-2\n    code · alpha\n\n"
        "## Follow-up searches\n\n- reset cause",
        "It resets.",
        (StoredSource("/tree/src/alpha.py", 1, 2, "alpha"),),
    )

    def _opened(
        self,
        session: FakeSession,
        test: Any,
        tmp_path: Path,
        *,
        remote: bool = False,
        **window: Any,
    ) -> None:
        """Open the kept chat that began at 100.0, click its chip, and run *test*.

        With *remote*, the window reads the server first.
        """

        async def opened(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                if remote:
                    window.set_remote(True)
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (self.TURN,)))
            await user.should_see("what resets?", marker="chat-title")
            user.find(marker="messages").trigger("click", token_of(view, 1))
            await test(user, window)

        simulate(session, opened, tmp_path, **window)

    def test_the_card_shows_the_lines_read_again(self, tmp_path: Path) -> None:
        session = FakeSession(settings=Settings(editor="code -g {file}:{line}"))
        session.rereads[Path("/tree/src/alpha.py")] = Reread(
            "def alpha():\n    pass\n", changed=50.0, language="python"
        )
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            assert not view.read_count.visible
            # The panel lists the sources, so the reply leaves its list out.
            (reply,) = replies(user)
            assert "<h2>Sources</h2>" not in reply and "code · alpha" not in reply
            assert "Follow-up searches" in reply
            await user.should_see(READ_AGAIN, marker="kept-note")
            note = user.find(marker="kept-note").elements.pop()
            assert "ish-changed" not in note.classes
            assert ">alpha</span>" in view.source_preview.content
            # The code fills the card, as it fills the preview of Search.
            assert theme.CODE_PANE in view.source_preview.classes
            (button,) = user.find(marker="open-source").elements
            assert button.text == "Open in editor"
            user.find(marker="open-source").click()
            # A source of a tree here opens its file, at its first line.
            await opened_all()
            ((words, file),) = opened.commands
            assert file == Path("/tree/src/alpha.py")
            assert words == ["code", "-g", "/tree/src/alpha.py:1"]

        self._opened(session, test, tmp_path, start=opened)

    def test_open_of_a_source_of_a_server_opens_the_lines_read_again(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Open said that the server sent no text, because a kept chat keeps none."""
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        opened = Opened()
        server = FakeRemote()
        server.reread = lambda chunk: Reread("def alpha():\n    pass\n")  # type: ignore[attr-defined]
        settings = Settings(
            editor="code -g {file}:{line}", remote=server.settings.remote
        )

        async def test(user: User, window: app.Window) -> None:
            await user.should_see(READ_AGAIN, marker="kept-note")
            user.find(marker="open-source").click()
            await opened_all()
            ((words, file),) = opened.commands
            assert Path(file).read_text() == "def alpha():\n    pass\n"
            assert words == ["code", "-g", f"{file}:1"]

        self._opened(
            FakeSession(settings=settings),
            test,
            tmp_path,
            remote=True,
            start=opened,
            connect=lambda: server,
        )

    def test_a_file_that_changed_after_the_chat_began_is_marked(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.rereads[Path("/tree/src/alpha.py")] = Reread(
            "def alpha():\n    return 2\n", changed=150.0
        )

        async def test(user: User, window: app.Window) -> None:
            await user.should_see(MAY_HAVE_CHANGED, marker="kept-note")
            note = user.find(marker="kept-note").elements.pop()
            assert "ish-changed" in note.classes
            assert "return" in window.chat_view.source_preview.content

        self._opened(session, test, tmp_path)

    def test_a_file_that_is_gone_says_so(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await user.should_see(NOT_READ_AGAIN, marker="kept-note")
            await user.should_see("alpha.py is gone from the tree.", marker="kept-gone")
            assert window.chat_view.source_preview is None
            await user.should_not_see(marker="open-source")

        self._opened(FakeSession(), test, tmp_path)


class TestOpenOfAKeptSourceOpensThePathItRead:
    """Open of a kept source opened a file that the card did not read.

    The session reads ``lnk/../secret.py`` as ``secret.py`` of the tree,
    with each ``..`` taken out. Open took the path as the kept chat
    wrote it, and the system follows the link first, out of the tree.
    """

    TURN = StoredTurn(
        "what is inside?",
        "# what is inside?\n\nIt is inside [^1].\n",
        "It is inside.",
        (StoredSource("/tree/lnk/../secret.py", 1, 2, "inside"),),
    )

    def test_open_opens_the_path_that_read(self, tmp_path: Path) -> None:
        session = FakeSession(settings=Settings(editor="code -g {file}:{line}"))
        session.rereads[Path("/tree/lnk/../secret.py")] = Reread(
            "def inside():\n    pass\n", path=Path("/tree/secret.py")
        )
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (self.TURN,)))
            user.find(marker="messages").trigger("click", token_of(view, 1))
            await user.should_see(READ_AGAIN, marker="kept-note")
            user.find(marker="open-source").click()
            await opened_all()
            assert opened.commands == [
                (["code", "-g", "/tree/secret.py:1"], Path("/tree/secret.py"))
            ]

        simulate(session, test, tmp_path, start=opened)


class TestAKeptSourceIsReadOffTheLoopOnce:
    """The card read a kept source on the loop of the window at each redraw.

    For a server, that was one request a redraw, and the window waited.
    """

    TURN = TestASourceOfAKeptChatIsReadAgain.TURN

    @staticmethod
    def _counted(session: FakeSession, again: Reread | Exception) -> list[str]:
        """Make *session* reread as *again*, and return the thread of each read."""
        threads: list[str] = []

        def reread(chunk: Chunk) -> Reread:
            threads.append(threading.current_thread().name)
            if isinstance(again, Exception):
                raise again
            return again

        session.reread = reread  # type: ignore[method-assign]
        return threads

    def _opened(self, session: FakeSession, test: Any, tmp_path: Path) -> None:
        async def opened(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (self.TURN,)))
            user.find(marker="messages").trigger("click", token_of(view, 1))
            await test(user, window)

        simulate(session, opened, tmp_path)

    def test_the_read_runs_on_a_thread_of_its_own_and_once(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        threads = self._counted(session, Reread("def alpha():\n", changed=50.0))

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await user.should_see(READ_AGAIN, marker="kept-note")
            assert threads == ["ish-gui-kept"]
            with user:
                view._show_sources()
            await user.should_see(READ_AGAIN, marker="kept-note")
            assert threads == ["ish-gui-kept"]
            # A new chat reads each source again.
            with user:
                view.new_chat()
            assert view._kept_texts == {}

        self._opened(session, test, tmp_path)

    def test_a_path_outside_the_tree_shows_why_and_no_open(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        self._counted(session, Reread(None, "/etc/passwd is outside the tree."))

        async def test(user: User, window: app.Window) -> None:
            await user.should_see(
                "/etc/passwd is outside the tree.", marker="kept-gone"
            )
            await user.should_not_see(marker="open-source")

        self._opened(session, test, tmp_path)

    def test_a_read_that_fails_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()
        self._counted(session, RuntimeError("the store is gone"))

        async def test(user: User, window: app.Window) -> None:
            await user.should_see(
                "Cannot read the source: the store is gone", marker="kept-gone"
            )

        self._opened(session, test, tmp_path)


class TestAReadInProgressIsNotStartedAgain:
    """A click during a read started another: 1,2,1,2,1 gave 4 reads for 2.

    For a server, each read is one request of its sources tool.
    """

    TURN = TestASourceOfAKeptChatIsReadAgain.TURN

    @staticmethod
    def _held(session: FakeSession) -> tuple[threading.Event, list[Chunk]]:
        """Make each reread of *session* wait for the event, and count them."""
        go = threading.Event()
        read: list[Chunk] = []

        def reread(chunk: Chunk) -> Reread:
            read.append(chunk)
            go.wait(5)
            return Reread("def alpha():\n", changed=50.0)

        session.reread = reread  # type: ignore[method-assign]
        return go, read

    def test_two_clicks_during_a_read_make_one_read(self, tmp_path: Path) -> None:
        session = FakeSession()
        go, read = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (self.TURN,)))
            user.find(marker="messages").trigger("click", token_of(view, 1))
            for _ in range(100):
                if read:
                    break
                await asyncio.sleep(0.02)
            # Another click and a redraw while the read waits.
            with user:
                view._show_sources()
                view.select_source(view.turns[-1].number, 0)
            go.set()
            await user.should_see(READ_AGAIN, marker="kept-note")
            assert len(read) == 1

        simulate(session, test, tmp_path)

    def test_a_read_for_a_chat_that_is_gone_keeps_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()
        go, read = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(StoredChat("c1", "/tree", 100.0, 200.0, (self.TURN,)))
            user.find(marker="messages").trigger("click", token_of(view, 1))
            for _ in range(100):
                if read:
                    break
                await asyncio.sleep(0.02)
            with user:
                view.new_chat()
            go.set()
            # The thread runs one job at a time, so a job after the read
            # ends after it, and the read hands its result to the loop.
            await view._reader.submit(asyncio.get_running_loop(), lambda: None)
            await asyncio.sleep(0)
            assert view._kept_texts == {} and view._kept_reading == set()

        simulate(session, test, tmp_path)


class TestTheSourcesOfAKeptChatReadInTheBackground:
    """A click on a source of a kept chat waited for its read.

    A kept chat opens, and its sources read again at once, the newest turn
    first and one at a time, because a server embeds a query for each read.
    """

    @staticmethod
    def _turn(question: str, *names: str) -> StoredTurn:
        return StoredTurn(
            question,
            f"# {question}\n\nIt is [^1].\n",
            "It is.",
            tuple(StoredSource(f"/tree/{n}.py", 1, 2, n) for n in names),
        )

    def _chat(self) -> StoredChat:
        return StoredChat(
            "c1",
            "/tree",
            100.0,
            200.0,
            (
                self._turn("old?", "old1", "old2", "shared"),
                self._turn("new?", "new1", "shared", "new2"),
            ),
        )

    @staticmethod
    def _recorded(
        session: FakeSession,
        *,
        hold: threading.Event | None = None,
        again: Reread | None = None,
    ) -> list[str]:
        """Record the name of each source the session reads, in order."""
        order: list[str] = []
        inside = [0]
        widest = [0]

        def reread(chunk: Chunk) -> Reread:
            inside[0] += 1
            widest[0] = max(widest[0], inside[0])
            order.append(chunk.path.stem)
            if hold is not None and len(order) == 1:
                hold.wait(5)
            inside[0] -= 1
            return again or Reread("def x():\n", changed=50.0)

        session.reread = reread  # type: ignore[method-assign]
        session.widest = widest  # type: ignore[attr-defined]
        return order

    @staticmethod
    async def _until(done: Any) -> None:
        for _ in range(250):
            if done():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("the reads did not finish")

    def test_each_source_reads_once_the_newest_turn_first_one_at_a_time(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order = self._recorded(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: len(view._kept_texts) == 5)
            assert order == ["new1", "shared", "new2", "old1", "old2"]
            assert session.widest == [1]  # type: ignore[attr-defined]

        simulate(session, test, tmp_path)

    def test_the_reads_never_hold_the_thread_of_the_lists(self, tmp_path: Path) -> None:
        session = FakeSession()
        hold = threading.Event()
        self._recorded(session, hold=hold)

        async def test(user: User, window: app.Window) -> None:
            with user:
                window.chat_view.resume(self._chat())
            # A read waits on its thread, and an Open still gets through.
            done = await window.lister.submit(asyncio.get_running_loop(), lambda: 7)
            assert done == 7
            hold.set()

        simulate(session, test, tmp_path)

    def test_a_click_on_a_source_not_read_yet_goes_ahead(self, tmp_path: Path) -> None:
        session = FakeSession()
        hold = threading.Event()
        order = self._recorded(session, hold=hold)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: order == ["new1"])
            # The oldest source of the chat, while the first read runs.
            with user:
                view.select_source(view.turns[0].number, 1)
            hold.set()
            await self._until(lambda: len(view._kept_texts) == 5)
            assert order[:3] == ["new1", "old2", "shared"]

        simulate(session, test, tmp_path)

    def test_a_new_chat_stops_the_reads_that_wait(self, tmp_path: Path) -> None:
        session = FakeSession()
        hold = threading.Event()
        order = self._recorded(session, hold=hold)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: order == ["new1"])
            with user:
                view.new_chat()
            hold.set()
            await view._reader.submit(asyncio.get_running_loop(), lambda: None)
            await asyncio.sleep(0.05)
            assert order == ["new1"]
            assert view._kept_texts == {} and view._kept_reading == set()

        simulate(session, test, tmp_path)

    def test_a_chat_opened_before_the_first_read_starts_reads_for_itself_alone(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order = self._recorded(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
                view.resume(
                    StoredChat(
                        "c2", "/tree", 100.0, 200.0, (self._turn("other?", "only"),)
                    )
                )
            await self._until(lambda: len(view._kept_texts) == 1)
            await asyncio.sleep(0.1)
            # The read ahead of the first chat starts after the second chat
            # opened, and reads nothing for the first.
            assert order == ["only"]

        simulate(session, test, tmp_path)

    def test_a_server_that_does_not_answer_stops_the_reads_and_a_click_tries_again(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order = self._recorded(
            session, again=Reread(None, "The server did not answer: x", down=True)
        )

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: len(view._kept_texts) == 1)
            await asyncio.sleep(0.1)
            assert order == ["new1"]
            with user:
                view.select_source(view.turns[1].number, 2)
            await self._until(lambda: len(order) == 2)
            assert order == ["new1", "new2"]

        simulate(session, test, tmp_path)

    def test_a_click_on_the_source_whose_read_failed_reads_it_again(
        self, tmp_path: Path
    ) -> None:
        """A failed read stayed stored, so no click read the source again."""
        session = FakeSession()
        down = Reread(None, "The server did not answer: x", down=True)
        answers = [down, Reread("def x():\n", changed=50.0)]
        order: list[str] = []

        def reread(chunk: Chunk) -> Reread:
            order.append(chunk.path.stem)
            return answers[min(len(order), 2) - 1]

        session.reread = reread  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: len(view._kept_texts) == 1)
            # A redraw of the panel alone starts no read.
            with user:
                view._show_sources()
            await asyncio.sleep(0.1)
            assert order == ["new1"]
            # A click on the same source reads it again, and it shows.
            with user:
                view.select_source(view.turns[1].number, 0)
            await user.should_see(READ_AGAIN, marker="kept-note")
            assert order == ["new1", "new1"]
            # Another click on a source that read keeps what it read.
            with user:
                view.select_source(view.turns[1].number, 0)
            await asyncio.sleep(0.1)
            assert order == ["new1", "new1"]

        simulate(session, test, tmp_path)

    def test_a_source_that_fails_again_shows_the_failure_again(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order = self._recorded(
            session, again=Reread(None, "The server did not answer: y", down=True)
        )

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: len(view._kept_texts) == 1)
            with user:
                view.select_source(view.turns[1].number, 0)
            await self._until(lambda: len(order) == 2)
            await user.should_see("The server did not answer: y", marker="kept-gone")
            # The card is the selected one, and a click on it tries again.
            with user:
                view.select_source(view.turns[1].number, 0)
            await self._until(lambda: len(order) == 3)
            await user.should_see("The server did not answer: y", marker="kept-gone")

        simulate(session, test, tmp_path)

    def test_a_click_on_an_open_source_that_failed_reads_it_again(
        self, tmp_path: Path
    ) -> None:
        """It keeps the card open, and the next click after a read closes it."""
        session = FakeSession()
        down = Reread(None, "The server did not answer: x", down=True)
        order = self._recorded(session, again=down)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                view.resume(self._chat())
            await self._until(lambda: len(view._kept_texts) == 1)
            turn = view.turns[1]
            with user:
                view.select_source(turn.number, 0)
            await self._until(lambda: len(order) == 2 and len(view._kept_texts) == 1)
            with user:
                view._click_source(turn.number, 0)
            await self._until(lambda: len(order) == 3 and len(view._kept_texts) == 1)
            assert view.selected == 0
            key = turn.sources[0].key
            view._kept_texts[key] = replace(view._kept_texts[key], retry=False)
            with user:
                view._click_source(turn.number, 0)
            assert view.selected is None

        simulate(session, test, tmp_path)

    def test_the_panel_draws_again_only_for_the_selected_card(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        order = self._recorded(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            drawn: list[int] = []
            draw = view._show_sources
            view._show_sources = lambda: (drawn.append(1), draw())[1]  # type: ignore[method-assign]
            with user:
                view.resume(self._chat())
            first = len(drawn)
            await self._until(lambda: len(view._kept_texts) == 5)
            assert len(order) == 5
            assert len(drawn) == first

        simulate(session, test, tmp_path)


class TestAClickOnTheOpenChat:
    """A click on the chat that showed made each of its turns a kept turn.

    A kept turn holds no chunk, so a click on a source then marked the
    card and showed no text.
    """

    def test_keeps_the_text_of_its_sources(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            await user.should_see("first?", marker="kept-chat")
            shown = view.turns[-1]
            user.find(marker="kept-chat").click()
            assert view.turns == [shown]
            assert not shown.kept
            user.find(marker="messages").trigger("click", token_of(view, 1))
            assert "alpha" in view.source_preview.content

        simulate(session, test, tmp_path)


class TestTheQuestionTakesTheFocus:
    """What a person typed after a click on Chat, or on a kept chat, went nowhere."""

    def test_each_time_the_view_shows(self, tmp_path: Path) -> None:
        """Quasar gives the focus to such a field as its panel shows, every time.

        The rail, the palette, and alt+enter of Search all show the panel, and the
        query of Search takes the focus the same way.
        """

        async def test(user: User, window: app.Window) -> None:
            assert window.chat_view.question.props["autofocus"] is True
            assert window.search_view.query.props["autofocus"] is True

        simulate(FakeSession(), test, tmp_path)

    def test_after_a_click_on_chat_while_chat_shows(self, tmp_path: Path) -> None:
        """No panel shows anew then, so the focus stayed on the tab."""

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            focused: list[str] = []
            window.chat_view.question.run_method = lambda name, *_a: focused.append(
                name
            )
            user.find(marker="view-chat").click()
            assert window.tabs.value == "chat"
            assert focused == ["focus"]

        simulate(FakeSession(), test, tmp_path)

    @pytest.mark.parametrize("way", ["button", "ctrl+n", "ctrl+n in the question"])
    def test_after_each_way_to_a_new_chat(self, tmp_path: Path, way: str) -> None:
        """The button kept the focus, and ctrl+n outside a field gave it to nothing."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            window.tabs.set_value("chat")
            await sent(window, "what resets?")
            assert view.turns
            focused: list[str] = []
            view.question.run_method = lambda name, *_a: focused.append(name)
            if way == "button":
                user.find(marker="new-chat").click()
            elif way == "ctrl+n":
                press(user, "n", ctrl=True)
            else:
                user.find(marker="question").trigger("keydown.ctrl.n.prevent")
            assert view.turns == []
            assert focused == ["focus"]

        simulate(session, test, tmp_path)

    def test_after_a_click_on_a_kept_chat(self, tmp_path: Path) -> None:
        session, store = kept_chats(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            await user.should_see("first?", marker="kept-chat")
            with user:
                view.new_chat()
            focused: list[str] = []
            view.question.run_method = lambda name, *_a: focused.append(name)
            user.find(marker="kept-chat").click()
            assert [t.question for t in view.turns] == ["first?"]
            assert focused == ["focus"]

        simulate(session, test, tmp_path)

    def test_a_late_answer_leaves_the_focus(self, tmp_path: Path) -> None:
        """It shows the chat again on its own, while the person can be elsewhere."""
        session, store = kept_chats(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            [kept] = store.chats()
            focused: list[str] = []
            view.question.run_method = lambda name, *_a: focused.append(name)
            with user:
                view.resume(kept)
            assert focused == []

        simulate(session, test, tmp_path)


class TestTheTipOfAChip:
    """A hover over a chip showed a tip that widened the chat sideways.

    The tip was a pseudo-element on one line, placed from the chip to the
    right, so a long path ran past the column and the chat scrolled.
    """

    def test_the_page_holds_one_tip_fixed_to_the_window(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = FakeSession()
        added: list[str] = []
        real = ui.add_body_html

        def kept(code: str, *args: Any, **kwargs: Any) -> None:
            added.append(code)
            real(code, *args, **kwargs)

        async def test(user: User, window: app.Window) -> None:
            (script,) = [code for code in added if "ish-cite-tip" in code]
            assert f"Math.min({chat.TIP_WIDTH}, box.width - 16)" in script
            assert "TIP_WIDTH" not in script
            # The tip moves left at the right edge of the column.
            assert "box.right - 8 - size.width" in script

        monkeypatch.setattr(ui, "add_body_html", kept)
        simulate(session, test, tmp_path)

    def test_the_tip_wraps_and_no_pseudo_element_draws_one(self) -> None:
        css = theme.css()
        rule = css[css.index(".ish-cite-tip {") :]
        rule = rule[: rule.index("}")]
        assert "position: fixed" in rule
        assert "overflow-wrap: anywhere" in rule
        assert "nowrap" not in rule
        assert "attr(data-ish-tip)" not in css


class TestAccess:
    def test_each_reply_is_sanitized_and_the_chat_is_a_log(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            for reply in user.find(marker="reply").elements:
                assert reply.props["sanitize"] is True
            messages = window.chat_view.messages
            assert (messages.props["role"], messages.props["aria-label"]) == (
                "log",
                "Chat",
            )
            card = user.find(marker="source").elements.pop()
            assert card.props["aria-label"] == "alpha · src/alpha.py:1-2"

        simulate(session, test, tmp_path)


class TestActions:
    def test_open_the_cited_opens_each_file_once(self, tmp_path: Path) -> None:
        session = FakeSession()
        alpha = chunk("alpha")
        again = replace(chunk("alpha", 7), symbol="alpha_two")
        session.answer = citing(alpha, again, chunk("beta"))
        opened = Opened()

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            user.find(marker="open-cited").click()
            await opened_all()
            assert [file for _words, file in opened.commands] == [
                Path("/tree/src/alpha.py"),
                Path("/tree/src/beta.py"),
            ]
            await user.should_see("Open the 3 cited in the editor")

        simulate(session, test, tmp_path, start=opened)

    def test_copy_copies_the_answer(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        copied: list[str] = []

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            ui.clipboard.write = copied.append  # type: ignore[method-assign]
            user.find(marker="copy").click()
            await user.should_see("Copied the answer.")
            # The answer, then the list of its sources: issue #395.
            assert "Claim alpha. [^1]" in copied[0]
            assert "[^1]: alpha.py" in copied[0]

        simulate(session, test, tmp_path)

    def test_copy_in_a_window_never_uses_the_page(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The Clipboard API of the page ends the process of a Qt window.
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        system: list[str] = []
        page: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)
        monkeypatch.setattr(ui.clipboard, "write", page.append)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            user.find(marker="copy").click()
            await user.should_see("Copied the answer.")
            assert "Claim alpha. [^1]" in system[0]
            assert "[^1]: alpha.py" in system[0]
            assert page == []

        simulate(session, test, tmp_path, native=True)

    def test_a_failed_copy_says_why(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        def fail(_text: str) -> None:
            raise clipboard.ClipboardError("xclip exited with status 1.")

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            user.find(marker="copy").click()
            await user.should_see("Could not copy: xclip exited with status 1.")

        simulate(session, test, tmp_path, native=True, copy_text=fail)

    def test_the_timing_table_shows_in_code_font(self, tmp_path: Path) -> None:
        session = FakeSession(settings=Settings(timing=True))
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            usage = user.find(marker="usage").elements.pop()
            assert "font-mono" in usage.classes
            assert "stage" in usage.text

        simulate(session, test, tmp_path)


class TestQuote:
    def test_ask_about_this_quotes_the_selection_into_the_question(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            user.find(marker="quote").trigger("click", "the  watchdog")
            assert view.question.value == 'About "the watchdog": '
            view.question.set_value("Where is it set?")
            user.find(marker="quote").trigger("click", "the reset")
            assert view.question.value == 'Where is it set?\nAbout "the reset": '
            user.find(marker="quote").trigger("click", "  ")
            user.find(marker="quote").trigger("click", {"text": 1})
            assert view.question.value == 'Where is it set?\nAbout "the reset": '

        simulate(FakeSession(), test, tmp_path)


class TestKeys:
    def test_enter_in_the_field_asks(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.chat_view.question.set_value("what resets?")
            # The browser decides that Enter sends, as no list shows.
            user.find(marker="question").trigger("keydown", {"send": True})
            for _ in range(100):
                if window.chat_view.turns:
                    break
                await asyncio.sleep(0.02)
            assert session.asked == ["what resets?"]

        simulate(session, test, tmp_path)

    def test_alt_enter_in_search_asks_the_query_in_chat(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            view = window.search_view
            view.words = ["lang:python"]
            view.query.set_value("what resets?")
            user.find(marker="query").trigger("keydown.alt.enter")
            for _ in range(100):
                if window.chat_view.turns:
                    break
                await asyncio.sleep(0.02)
            assert window.tabs.value == "chat"
            assert session.asked == ["lang:python what resets?"]
            assert view.home.queries[0] == "lang:python what resets?"

        simulate(session, test, tmp_path)

    def test_alt_enter_with_no_query_asks_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            user.find(marker="query").trigger("keydown.alt.enter")
            await asyncio.sleep(0.05)
            assert window.tabs.value == "search"
            assert session.asked == []

        simulate(session, test, tmp_path)

    def test_a_query_that_starts_with_a_slash_is_asked_as_a_question(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.search_view.query.set_value("/etc/config parse")
            user.find(marker="query").trigger("keydown.alt.enter")
            for _ in range(100):
                if window.chat_view.turns:
                    break
                await asyncio.sleep(0.02)
            assert session.asked == ["/etc/config parse"]

        simulate(session, test, tmp_path)

    def test_alt_enter_with_filters_alone_asks_nothing(self, tmp_path: Path) -> None:
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            window.search_view.words = ["lang:python"]
            window.search_view.query.set_value("type:code")
            user.find(marker="query").trigger("keydown.alt.enter")
            await asyncio.sleep(0.05)
            assert window.tabs.value == "search"
            assert session.asked == []

        simulate(session, test, tmp_path)

    def test_enter_with_alt_does_not_open_the_result(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.search_view
            opened: list[bool] = []
            view.open_selected = lambda: opened.append(True)  # type: ignore[method-assign]
            user.find(marker="query").trigger("keydown.enter", {"altKey": True})
            assert opened == []
            user.find(marker="query").trigger("keydown.enter", {"altKey": False})
            assert opened == [True]

        simulate(FakeSession(), test, tmp_path)

    def test_ctrl_n_starts_a_new_chat_in_chat_alone(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            press(user, "n", ctrl=True)
            assert view.turns
            window.tabs.set_value("chat")
            press(user, "x", ctrl=True)
            press(user, "n")
            assert view.turns
            with user:
                dialog = ui.dialog()
                dialog.open()
            press(user, "n", ctrl=True)
            assert view.turns
            dialog.close()
            press(user, "n", ctrl=True)
            assert view.turns == []
            await sent(window, "again?")
            user.find(marker="question").trigger("keydown.ctrl.n.prevent")
            assert view.turns == []

        simulate(session, test, tmp_path)


class TestSide:
    def test_the_head_names_the_side_and_the_model(self, tmp_path: Path) -> None:
        server = FakeRemote()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await user.should_see("New chat", marker="chat-title")
            await user.should_see("This machine", marker="chat-side")
            with user:
                await sent(window, "/model haiku")
            await user.should_see("haiku", marker="chat-model")
            with user:
                window.set_remote(True)
            await user.should_see("docs.example.invalid", marker="chat-side")
            # Only the words of this machine take a capital letter.
            assert view.side_pill.text == "docs.example.invalid"
            assert "ish-side-server" in view.side_pill.classes
            await sent(window, "remote?")
            assert view.turns[-1].sources[0].name == "remote"
            assert window.source_texts

        simulate(with_server(), test, tmp_path, connect=lambda: server)

    def test_a_listing_that_fails_lists_no_chat(self, tmp_path: Path) -> None:
        session = FakeSession()
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store

        def broken():
            raise OSError("no disk")

        store.chats = broken  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            with user:
                await window.chat_view.show_chats()
            await user.should_see("No chat of this tree is kept.")

        simulate(session, test, tmp_path)

    def test_a_question_and_its_answer_show_as_text(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = answered([chunk("alpha")])

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what resets?")
            await user.should_see("what resets?", marker="asked")
            assert "The watchdog resets the chip." in replies(user)[0]

        simulate(session, test, tmp_path)


class TestReopenedChat:
    """/retry and /edit right after a kept chat opens again, before it answers."""

    @staticmethod
    def _reopened(
        tmp_path: Path,
    ) -> tuple[FakeSession, ChatFolder]:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store
        return session, store

    @staticmethod
    async def _reopen(user: User, window: app.Window) -> None:
        """Ask once, start a new chat, and open the kept chat again from the list."""
        await sent(window, "first?")
        await TestReopenedChat._reopen_from_the_list(user, window)

    @staticmethod
    async def _reopen_from_the_list(user: User, window: app.Window) -> None:
        """Start a new chat, and open the kept chat of "first?" from the list."""
        with user:
            window.chat_view.new_chat()
        user.find(marker="kept-chat").click()
        await user.should_see("first?", marker="asked")

    def test_retry_asks_the_kept_question_as_a_new_turn(self, tmp_path: Path) -> None:
        """A retry of a chat opened again must replace no kept turn."""
        session, store = self._reopened(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await self._reopen(user, window)
            await sent(window, "/retry")
            # The new turn reads the kept turn as its history.
            assert session.asked[0] == "first?"
            assert session.asked[1].endswith("Question: first?")
            assert "Q: first?" in session.asked[1]
            assert [(t.question, t.kept) for t in view.turns] == [
                ("first?", True),
                ("first?", False),
            ]
            assert len(user.find(marker="asked").elements) == 2
            assert len(replies(user)) == 2
            (kept,) = store.chats()
            assert [t.question for t in kept.turns] == ["first?", "first?"]
            assert len(user.find(marker="kept-chat").elements) == 1

        simulate(session, test, tmp_path)

    def test_edit_asks_the_changed_question_as_a_new_turn(self, tmp_path: Path) -> None:
        session, store = self._reopened(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await self._reopen(user, window)
            with user:
                await sent(window, "/edit")
            assert view.question.value == "first?"
            await sent(window, "changed?")
            assert [(t.question, t.kept) for t in view.turns] == [
                ("first?", True),
                ("changed?", False),
            ]
            assert len(replies(user)) == 2
            (kept,) = store.chats()
            assert [t.question for t in kept.turns] == ["first?", "changed?"]

        simulate(session, test, tmp_path)


class TestCopyOfAKeptReply:
    """Issue #395: Copy gave the answer alone, and the sources stayed in the panel.

    Copy gives a reply, new or kept, by one rule: ``copy_text()``. It is
    the answer and the list of its sources, as ``ish ask --copy`` gives
    them. A new reply and a kept one copy the same text.
    """

    @pytest.mark.parametrize("name", copy_rule.NAMES)
    def test_a_new_and_a_kept_reply_copy_by_one_rule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        answer, brief = copy_rule.replies(chunk("alpha"), chunk("beta"))[name]
        session = FakeSession()
        session.answer = lambda _question, **_kwargs: answer
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store
        copied: list[str] = []
        shown: list[str] = []
        monkeypatch.setattr(ui.clipboard, "write", copied.append)
        if brief:
            # The window asks no brief question. The chat of a terminal
            # keeps one.
            Conversation(session, brief=True).reply("first?")

        async def test(user: User, window: app.Window) -> None:
            if not brief:
                await sent(window, "first?")
                user.find(marker="copy").click()
            with user:
                await window.chat_view.show_chats()
            await TestReopenedChat._reopen_from_the_list(user, window)
            shown.extend(replies(user))
            user.find(marker="copy").click()

        simulate(session, test, tmp_path)
        assert len(copied) == (1 if brief else 2)
        for text in copied:
            copy_rule.follows_the_copy_rule(name, text)
        if not brief:
            assert copied[0] == copied[1]
        # The window shows no list of sources, and no sentence that leads
        # into nothing.
        assert CLOSEST_LEAD not in shown[0]
        assert "## Sources" not in shown[0]


def describing(session: Any, gate: threading.Event | None = None) -> list[Any]:
    """Let *session* say what its tree holds, and return what each call asks.

    With *gate*, wait until it is open.
    """
    asked: list[Any] = []

    def described(line: str = "", **narrowing: Any) -> About:
        if gate is not None:
            gate.wait(10)
        asked.append((line, narrowing))
        if line == "dcos":
            raise ValueError("There is no part `dcos` here.")
        words = "# Docs\n\nThe specifications [1] of `a[1]`."
        return About(Contents(other=3), doc_from(words))

    session.described = described
    return asked


class TestTheCommandsThatKeepAChat:
    """/pin, /unpin, /why, /fork, /export, and the title, in the Chat view."""

    def test_pin_why_unpin_and_export(self, tmp_path: Path, monkeypatch) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        monkeypatch.chdir(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            with user:
                await sent(window, "/pin 1")
                assert view._conversation().chat.pins == ()
                await sent(window, "first?")
                await sent(window, "/pin 1")
            await user.should_see("Filters: none · 1 pinned", marker="chat-filters")
            assert view._conversation().chat.pins == (chunk("alpha"),)
            with user:
                await sent(window, "/why")
            await user.should_see("The last answer read no source.", marker="why")
            with user:
                await sent(window, "/unpin")
            await user.should_see("Filters: none", marker="chat-filters")
            with user:
                await sent(window, "/export chat.md")
            assert (tmp_path / "chat.md").read_text().startswith("# first?\n")

        simulate(session, test, tmp_path)

    def test_about_says_what_the_tree_holds_and_is_no_turn(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        asked = describing(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            with user:
                await sent(window, "/label hwe")
                await sent(window, "/about docs")
            [told] = user.find(marker="about").elements
            assert "<h1>Docs</h1>" in told.content
            assert "The specifications (1) of <code>a[1]</code>." in told.content
            assert "<td>other files</td>" in told.content
            assert "ish-cite" not in told.content and "<a" not in told.content
            assert asked == [("docs", {"label": ("hwe",)})]
            # Each command about the last answer still means that answer.
            assert [t.question for t in view.conversation.chat.turns] == ["first?"]
            with user:
                await sent(window, "/pin 1")
            assert view.conversation.chat.pins == (chunk("alpha"),)
            await sent(window, "/retry")
            assert session.asked == ["first?", "first?"]
            assert len(user.find(marker="about").elements) == 1

        simulate(session, test, tmp_path)

    def test_about_shows_what_its_counts_leave_out(self, tmp_path: Path) -> None:
        session = FakeSession(stored=False)
        describing(session)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "/about docs")
            [told] = user.find(marker="about").elements
            [note] = re.findall("<blockquote>(.*?)</blockquote>", told.content, re.S)
            assert "has no index yet" in note

        simulate(session, test, tmp_path)

    def test_the_end_of_an_index_run_leaves_about_on_the_view(
        self, tmp_path: Path
    ) -> None:
        """The hello of an empty chat took the place of what /about said."""
        session = FakeSession(stored=False)
        describing(session)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await user.should_see("has no index yet")
            assert window.missing
            await sent(window, "/about docs")
            await window.index_tree()
            assert not window.missing
            assert (view.messages.visible, view.hello.visible) == (True, False)
            # A new chat starts with the hello again.
            with user:
                view.new_chat()
            assert (view.messages.visible, view.hello.visible) == (False, True)

        simulate(session, test, tmp_path)

    def test_a_slow_about_holds_neither_the_lists_nor_the_next_question(
        self, tmp_path: Path
    ) -> None:
        """A silent server kept the chat busy and a new tree unlisted for a minute."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        gate = threading.Event()
        asked = describing(session, gate)

        async def test(user: User, window: app.Window) -> None:
            counting = asyncio.create_task(sent(window, "/about docs"))
            await user.should_see(COUNTING, marker="about")
            await window.load_filters()
            await sent(window, "first?")
            await sent(window, "second?")
            turns = window.chat_view.conversation.chat.turns
            assert [turn.question for turn in turns] == ["first?", "second?"]
            assert not asked
            gate.set()
            await counting
            assert asked

        simulate(session, test, tmp_path)

    def test_about_an_unknown_part_says_so_in_its_place(self, tmp_path: Path) -> None:
        session = FakeSession()
        describing(session)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "/about dcos")
            [told] = user.find(marker="about").elements
            assert "There is no part <code>dcos</code> here." in told.content
            assert "ish-level-fail" in told.classes

        simulate(session, test, tmp_path)

    def test_about_with_a_page_that_fails_says_so_in_its_place(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The view said that it counts, for good."""
        session = FakeSession()
        describing(session)
        real = chat.reply_html

        def fails(text: str, *args: Any, **options: Any) -> str:
            if "| other files" in text:
                raise RecursionError("too deep")
            return real(text, *args, **options)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "/about docs")
            [told] = user.find(marker="about").elements
            assert told.content == "<p>too deep</p>\n"
            assert "ish-level-fail" in told.classes

        monkeypatch.setattr(chat, "reply_html", fails)
        simulate(session, test, tmp_path)

    def test_about_of_a_chat_that_the_person_left_shows_nothing(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        gate = threading.Event()
        describing(session, gate)

        async def test(user: User, window: app.Window) -> None:
            counting = asyncio.create_task(sent(window, "/about docs"))
            await user.should_see(COUNTING, marker="about")
            with user:
                window.chat_view.new_chat()
            gate.set()
            await counting
            await user.should_not_see(marker="about")

        simulate(session, test, tmp_path)

    def test_fork_goes_on_with_the_new_chat(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            await sent(window, "second?")
            with user:
                await sent(window, "/fork 1")
            await user.should_see("first? (fork)", marker="chat-title")
            assert [(t.question, t.kept) for t in view.turns] == [("first?", True)]
            assert len(store.chats()) == 2
            assert len(user.find(marker="kept-chat").elements) == 2

        simulate(session, test, tmp_path)

    def test_the_head_and_the_list_take_the_title_when_it_lands(
        self, tmp_path: Path
    ) -> None:
        """The title showed one answer late, at the next reply."""
        import threading

        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store
        go = threading.Event()

        def title(_turn: object) -> str:
            go.wait(10)
            return "Watchdog reset"

        session.title = title  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "what resets?")
            assert view._title == "what resets?"
            go.set()
            await user.should_see("Watchdog reset", marker="chat-title")
            await user.should_see("Watchdog reset", marker="kept-chat")
            with user:
                view.show_title("another chat", "Elsewhere")
            assert view._title == "Watchdog reset"

        simulate(session, test, tmp_path)

    def test_a_title_after_the_loop_closed_raises_nothing(self, tmp_path: Path) -> None:
        """A title that came after the window closed raised on its thread."""
        session = FakeSession()

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            # No turn ran, so no loop was given: nothing shows a title.
            view._title_landed("abc", "Late")
            closed = asyncio.new_event_loop()
            closed.close()
            view._loop = closed
            view._title_landed("abc", "Late")
            assert view._title == ""

        simulate(session, test, tmp_path)


def page_clipboard(client: Any) -> list[str]:
    """Return each element of *client* that copies through the page."""
    found = []
    for element in client.elements.values():
        if isinstance(element, ui.code):
            found.append(f"{element.id}: a code element, whose button copies")
        for listener in element._event_listeners.values():
            if "clipboard" in (listener.js_handler or ""):
                found.append(f"{element.id}: {listener.type} {listener.js_handler}")
        for name, value in element.props.items():
            if isinstance(value, str) and "navigator.clipboard" in value:
                found.append(f"{element.id}: {name} {value}")
    return found


class TestNoPageClipboardInTheWindow:
    """No element of a desktop window copies through ``navigator.clipboard``.

    The Clipboard API of the page ends a Qt window of pywebview. The copy
    button of ``ui.code`` in the update dialog did it too.
    """

    FOUND = updates.Update("0.17.0", "0.18.0", ("pipx", "upgrade", "x"))

    def test_no_view_of_the_window_renders_a_page_copy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))
        system: list[str] = []
        monkeypatch.setattr(clipboard, "copy", system.append)

        async def test(user: User, window: app.Window) -> None:
            await every_chunk(window)
            await sent(window, "what resets?")
            window.update = self.FOUND
            with user:
                window.offer_update()
            await user.should_see("pipx upgrade x")
            assert page_clipboard(window.update_button.client) == []
            user.find(marker="update-copy").click()
            await user.should_see("Copied the command.")
            assert system == ["pipx upgrade x"]

        simulate(session, test, tmp_path, native=True)

    def test_the_check_finds_a_code_element(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            with user:
                ui.code("pipx upgrade x")
            assert page_clipboard(window.update_button.client) != []

        simulate(FakeSession(), test, tmp_path)


def panel_key(user: User, window: app.Window, name: str) -> None:
    """Send the event that the key of the side panel *name* sends from the page."""
    layout = window.chat_view.keys.client.layout
    UserInteraction(user, {layout}, None).trigger(chat.PANEL_EVENTS[name])


class TestTheSidePanels:
    """The kept chats and the sources hide and show, and the window keeps the choice."""

    def test_a_button_hides_the_chats_and_the_config_file_keeps_it(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            button = user.find(marker="toggle-chats").elements.pop()
            box = window.chat_view._boxes[chat.CHATS]
            assert box.visible
            assert button.props["aria-expanded"] == "true"
            assert button.props["aria-controls"] == box.html_id
            assert button.props["aria-label"] == "Chats"
            user.find(marker="toggle-chats").click()
            assert not box.visible
            assert button.props["aria-expanded"] == "false"
            assert not view.panel_shown(chat.CHATS)
            assert "gui_chat_list = false" in (tmp_path / "config.toml").read_text()
            # Settings shows what the file holds.
            assert window.settings_view._widgets["gui_chat_list"].value is False
            user.find(marker="toggle-chats").click()
            assert box.visible
            assert "gui_chat_list = true" in (tmp_path / "config.toml").read_text()

        simulate(FakeSession(), test, tmp_path)

    def test_the_window_opens_with_the_panels_the_config_file_hides(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(gui_chat_list=False, gui_chat_sources=False)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            assert not window.chat_view._boxes[chat.CHATS].visible
            assert not window.chat_view._boxes[chat.SOURCES].visible
            sources = user.find(marker="toggle-sources").elements.pop()
            assert sources.props["aria-expanded"] == "false"

        simulate(FakeSession(settings=settings), test, tmp_path)

    def test_a_key_hides_and_shows_a_panel_while_chat_shows(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            panel_key(user, window, chat.SOURCES)
            assert not view.panel_shown(chat.SOURCES)
            assert "gui_chat_sources = false" in (tmp_path / "config.toml").read_text()
            panel_key(user, window, chat.SOURCES)
            assert view.panel_shown(chat.SOURCES)
            # A key of Chat does nothing while another view shows.
            window.tabs.set_value("search")
            panel_key(user, window, chat.CHATS)
            assert view.panel_shown(chat.CHATS)

        simulate(FakeSession(), test, tmp_path)

    def test_a_key_does_nothing_while_a_dialog_is_open(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                view.show_keys()
            panel_key(user, window, chat.CHATS)
            assert view.panel_shown(chat.CHATS)

        simulate(FakeSession(), test, tmp_path)

    def test_a_chip_shows_the_sources_the_person_hid(self, tmp_path: Path) -> None:
        session = FakeSession(settings=Settings(gui_chat_sources=False))
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            assert not view.panel_shown(chat.SOURCES)
            user.find(marker="messages").trigger("click", token_of(view, 1))
            assert view.panel_shown(chat.SOURCES)
            assert window.chat_view._boxes[chat.SOURCES].visible
            # A look at one source writes no choice.
            assert not (tmp_path / "config.toml").exists()

        simulate(session, test, tmp_path)

    def test_settings_shows_or_hides_a_panel_at_once(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            field = window.settings_view._widgets["gui_chat_sources"]
            field.set_value(False)
            assert not window.chat_view.panel_shown(chat.SOURCES)
            assert "gui_chat_sources = false" in (tmp_path / "config.toml").read_text()

        simulate(FakeSession(), test, tmp_path)

    def test_a_config_file_that_cannot_be_written_says_why(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "config.toml").write_text("this is = = not toml\n")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            user.find(marker="toggle-chats").click()
            await user.should_see("config.toml")
            # The panel hides all the same, for this window.
            assert not window.chat_view.panel_shown(chat.CHATS)

        simulate(FakeSession(), test, tmp_path)

    def test_the_palette_hides_and_shows_each_panel(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            actions = {a.title: a for a in window.palette_actions()}
            hide = actions["Hide the chats"]
            assert hide.detail == f"Also {chat.CHATS_KEY} in Chat"
            assert "Hide the sources" in actions
            window.tabs.set_value("search")
            hide.run()
            assert window.tabs.value == "chat"
            assert not window.chat_view.panel_shown(chat.CHATS)
            actions = {a.title: a for a in window.palette_actions()}
            assert "Show the chats" in actions

        simulate(FakeSession(), test, tmp_path)

    def test_question_mark_shows_the_keys_of_chat(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            help_key(user, window)
            await user.should_see(marker="key-overlay")
            await user.should_see(chat.CHATS_KEY, marker="key-overlay")
            await user.should_see(chat.SOURCES_KEY, marker="key-overlay")
            # A second ? opens no second dialog.
            help_key(user, window)
            assert len(user.find(marker="key-overlay").elements) == 1

        simulate(FakeSession(), test, tmp_path)

    def test_f1_shows_the_keys_of_chat(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            help_key(user, window)
            await user.should_see(marker="key-overlay")
            for dialog in list(user.find(ui.dialog).elements):
                dialog.close()
            window.chat_view.question.run_method("focus")
            help_key(user, window)
            await user.should_see(marker="key-overlay")

        simulate(FakeSession(), test, tmp_path)

    def test_macos_takes_cmd_and_other_systems_ctrl(self) -> None:
        assert chat.panel_keys("darwin") == ("cmd+b", "cmd+alt+b")
        assert chat.panel_keys("linux") == ("ctrl+b", "ctrl+alt+b")

    def test_the_key_of_the_sources_reads_the_place_of_the_letter(self) -> None:
        """macOS writes another letter with alt, so the place of the key counts."""
        script = home.key_script("ctrl+alt+b", "x", scope=".ish-chat-view")
        assert "if (!event.ctrlKey || !event.altKey || event.metaKey" in script
        assert 'event.code !== "KeyB"' in script
        assert 'document.querySelector(".ish-chat-view")' in script
        # AltGr types a letter, and Windows reports it as ctrl and alt.
        assert 'event.getModifierState("AltGraph")) return;' in script
        plain = home.key_script("ctrl+b", "x")
        assert 'event.key.toLowerCase() !== "b"' in plain
        assert "querySelector" not in plain


class TestThePanelsResize:
    """The list of chats and the panel of sources had a fixed width.

    Each panel has a separator on its inner edge. The page moves it, so no
    call to Python runs for each pixel, and one event keeps the width.
    """

    @staticmethod
    def _resized(view: chat.ChatView, **args: Any) -> None:
        view._resized(SimpleNamespace(args=args))  # type: ignore[arg-type]

    @staticmethod
    def _panel(user: User, name: str) -> Any:
        (element,) = user.find(marker=f"{name}-resizer").elements
        return element

    def test_each_separator_is_a_focusable_labeled_separator(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            for name, label, now, least, most in (
                (chat.CHATS, "Resize the list of chats", 240, 180, 520),
                (chat.SOURCES, "Resize the sources", 340, 240, 720),
            ):
                props = self._panel(user, name)._props
                assert props["role"] == "separator"
                assert props["aria-orientation"] == "vertical"
                assert str(props["tabindex"]) == "0"
                assert props["aria-label"] == label
                assert (
                    int(props["aria-valuenow"]),
                    int(props["aria-valuemin"]),
                    int(props["aria-valuemax"]),
                ) == (now, least, most)
                box = window.chat_view._boxes[name]
                assert props["aria-controls"] == box.html_id

        simulate(FakeSession(), test, tmp_path)

    def test_the_panels_take_the_widths_of_the_config_cut_to_range(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(gui_chat_list_width=300, gui_chat_sources_width=99999)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            props = self._panel(user, chat.SOURCES)._props
            assert int(props["aria-valuenow"]) == 720
            assert int(self._panel(user, chat.CHATS)._props["aria-valuenow"]) == 300
            (row,) = (
                e
                for e in user.find(kind=ui.row).elements
                if "ish-chat-view" in e.classes
            )
            assert row._style["--ish-chats-w"] == "300px"
            assert row._style["--ish-sources-w"] == "720px"

        simulate(FakeSession(settings=settings), test, tmp_path)

    @pytest.mark.parametrize("value", [True, "wide", 12.5, None, -5, 0, 10**12])
    def test_a_value_of_the_config_that_cannot_be_trusted_is_cut(
        self, value: object
    ) -> None:
        width = chat.panel_width(chat.CHATS, value)
        assert 180 <= width <= 520
        if not isinstance(value, int) or isinstance(value, bool):
            assert width == 240

    def test_the_end_of_a_drag_keeps_the_width_once(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                self._resized(view, name=chat.CHATS, width=312)
                self._resized(view, name=chat.SOURCES, width=450.0)
            text = (tmp_path / "config.toml").read_text()
            assert "gui_chat_list_width = 312" in text
            assert "gui_chat_sources_width = 450" in text
            assert window.settings_view._widgets["gui_chat_list_width"].value == 312

        simulate(FakeSession(), test, tmp_path)

    def test_a_width_from_the_page_is_cut_and_a_bad_event_is_dropped(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                self._resized(view, name=chat.CHATS, width=99999)
                self._resized(view, name="gui_theme", width=300)
                self._resized(view, name=chat.SOURCES, width="wide")
                view._resized(SimpleNamespace(args="no"))  # type: ignore[arg-type]
            text = (tmp_path / "config.toml").read_text()
            assert "gui_chat_list_width = 520" in text
            assert "gui_theme" not in text
            assert "gui_chat_sources_width = 340" in text

        simulate(FakeSession(), test, tmp_path)

    def test_hiding_and_showing_a_panel_keeps_its_width(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                self._resized(view, name=chat.CHATS, width=300)
                view.show_panel(chat.CHATS, False)
            separator = view._resizers[chat.CHATS]
            assert not separator.visible
            with user:
                view.show_panel(chat.CHATS, True)
            assert separator.visible
            assert view._widths[chat.CHATS] == 300

        simulate(FakeSession(), test, tmp_path)

    def test_the_script_keeps_the_least_of_each_panel_and_of_the_chat(self) -> None:
        script = chat.RESIZE_SCRIPT
        assert f"- {chat.CENTRE_MIN}" in script
        for key in ("ArrowLeft", "ArrowRight", "Home", "End", "dblclick"):
            assert key in script
        assert f'emitEvent("{chat.RESIZE_EVENT}"' in script
        # Each pixel of a drag stays in the page.
        assert "emitEvent" not in script.split("pointermove")[1].split("const stop")[0]


def composer_key(user: User, **key: Any) -> None:
    """Send a key of the question, as the browser decides on it."""
    user.find(marker="question").trigger("keydown", key)


def slash_labels(window: app.Window) -> list[str]:
    return [s.label for s in window.chat_view._slash]


class TestTheNewCommand:
    """/new in the field does what its line in the list says, as ctrl+n does."""

    def test_the_list_offers_new_and_enter_runs_it(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            view.question.set_value("/ne")
            assert slash_labels(window) == ["/new"]
            # Enter completes a part of a name, and runs the whole name.
            composer_key(user, pick=True, enter=True, text="/ne")
            assert view.question.value == "/new"
            assert view.turns
            composer_key(user, pick=True, enter=True, text="/new")
            for _ in range(100):
                if not view.turns:
                    break
                await asyncio.sleep(0.02)
            assert view.turns == []
            assert view.question.value == ""
            assert view.conversation is not None
            assert view.conversation.chat.last is None
            assert session.asked == ["what resets?"]

        simulate(session, test, tmp_path)

    def test_new_keeps_the_model_and_the_filters(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                await sent(window, "/model haiku")
                await sent(window, "/type code")
            await sent(window, "what resets?")
            with user:
                await sent(window, "/new")
            assert view.turns == []
            assert view.conversation is not None
            assert view.conversation.chat.model == "haiku"
            assert view.conversation.chat.filters.type == ("code",)
            assert window.types == ["code"]

        simulate(session, test, tmp_path)

    def test_a_new_chat_ends_an_edit(self, tmp_path: Path) -> None:
        """The next question went to edit(), which has no turn to change."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            with user:
                await sent(window, "/edit")
                view.new_chat()
            assert not view.editing
            await sent(window, "what counts?")
            assert [t.question for t in view.turns] == ["what counts?"]

        simulate(session, test, tmp_path)


class TestAReplyThatEndsAfterItsChatLeft:
    """An answer of the chat before landed in the new chat: head, sources, history."""

    @staticmethod
    def _held(session: FakeSession) -> tuple[threading.Event, threading.Event]:
        """Hold the answer of each question that starts with "slow"."""
        started, go = threading.Event(), threading.Event()
        cite = citing(chunk("alpha"))

        def answer(question: str, **kwargs: Any) -> Answer:
            if "slow" in question.rsplit("Question: ", 1)[-1]:
                started.set()
                go.wait(10)
                part = AnswerPart("Claim alpha.", (chunk("alpha"),))
                kwargs["on_block"](AnswerBlock("prose", parts=(part,)))
                if "fails" in question:
                    raise RuntimeError("the model went away")
            return cite(question)

        session.answer = answer
        return started, go

    @pytest.mark.parametrize("way", ["/new", "ctrl+n", "side"])
    def test_it_stays_out_of_the_new_chat(self, tmp_path: Path, way: str) -> None:
        session, store = kept_chats(tmp_path)
        started, go = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            late = asyncio.create_task(sent(window, "slow question"))
            await until(started.is_set, "the model was not asked")
            followed: list[bool] = []
            with user:
                if way == "/new":
                    await sent(window, "/new")
                elif way == "ctrl+n":
                    press(user, "n", ctrl=True)
                else:
                    view.forget(tree=False)
            view.follow = lambda always=False: followed.append(always)  # type: ignore[method-assign]
            view.show_reply = lambda asked: followed.append(False)  # type: ignore[method-assign]
            go.set()
            await late
            assert view.turns == []
            assert view._title == ""
            assert followed == []
            await user.should_not_see(marker="reply")
            await user.should_not_see(marker="source")
            # The store keeps the answer under the chat that asked for it.
            [kept] = store.chats()
            assert [t.question for t in kept.turns] == ["slow question"]
            await user.should_see("slow question", marker="kept-chat")
            # The new chat has no history of it, and an id of its own.
            with user:
                view.begin_edit()
            assert not view.editing
            await sent(window, "what counts?")
            assert [t.question for t in view.turns] == ["what counts?"]
            assert "slow" not in session.asked[-1]
            assert len(store.chats()) == 2

        simulate(session, test, tmp_path)

    def test_one_that_fails_shows_nothing_and_logs_why(
        self, tmp_path: Path, caplog
    ) -> None:
        session = FakeSession()
        started, go = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            late = asyncio.create_task(sent(window, "slow and fails"))
            await until(started.is_set, "the model was not asked")
            with user:
                view.new_chat()
            go.set()
            await late
            await user.should_not_see(marker="reply")
            assert view._failed_shown == []
            assert "the model went away" in caplog.text

        simulate(session, test, tmp_path)

    def test_it_shows_in_its_own_chat_when_the_person_went_back(
        self, tmp_path: Path
    ) -> None:
        session, store = kept_chats(tmp_path)
        started, go = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "first?")
            late = asyncio.create_task(sent(window, "slow question"))
            await until(started.is_set, "the model was not asked")
            with user:
                view.new_chat()
                [kept] = store.chats()
                view.open_kept(kept)
            assert [t.question for t in view.turns] == ["first?"]
            go.set()
            await late
            assert [t.question for t in view.turns] == ["first?", "slow question"]

        simulate(session, test, tmp_path)

    def test_it_shows_in_its_own_chat_after_a_question_in_another_chat(
        self, tmp_path: Path
    ) -> None:
        session, store = kept_chats(tmp_path)
        started, go = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "first?")
            late = asyncio.create_task(sent(window, "slow question"))
            await until(started.is_set, "the model was not asked")
            with user:
                view.new_chat()
            other = asyncio.create_task(sent(window, "in the other chat"))
            await user.should_see("in the other chat", marker="asked")
            with user:
                [kept] = store.chats()
                view.open_kept(kept)
            assert [t.question for t in view.turns] == ["first?"]
            go.set()
            await asyncio.gather(late, other)
            assert [t.question for t in view.turns] == ["first?", "slow question"]
            # The other chat keeps its own answer.
            assert sorted([t.question for t in c.turns] for c in store.chats()) == [
                ["first?", "slow question"],
                ["in the other chat"],
            ]

        simulate(session, test, tmp_path)

    def test_it_replaces_no_question_that_waits_in_its_own_chat(
        self, tmp_path: Path
    ) -> None:
        session, store = kept_chats(tmp_path)
        started, go = self._held(session)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "first?")
            late = asyncio.create_task(sent(window, "slow question"))
            await until(started.is_set, "the model was not asked")
            with user:
                view.new_chat()
                [kept] = store.chats()
                view.open_kept(kept)
            next_ = asyncio.create_task(sent(window, "and then?"))
            await asyncio.sleep(0)
            go.set()
            await asyncio.gather(late, next_)
            assert [t.question for t in view.turns] == ["first?", "and then?"]
            # The store lost no turn of the three.
            [kept] = store.chats()
            assert [t.question for t in kept.turns] == [
                "first?",
                "slow question",
                "and then?",
            ]

        simulate(session, test, tmp_path)


def rules(selector: str) -> list[str]:
    """Return the body of each rule of the style sheet for *selector* alone."""
    found = re.findall(rf"^{re.escape(selector)} \{{([^}}]*)\}}", theme.css(), re.M)
    return [" ".join(body.split()) for body in found]


def rule(selector: str) -> str:
    """Return the body of the one rule of the style sheet for *selector*."""
    [body] = rules(selector)
    return body


def large_key(user: User, window: app.Window) -> None:
    """Send the event that ctrl+g sends from the page."""
    layout = window.chat_view.keys.client.layout
    UserInteraction(user, {layout}, None).trigger(chat.LARGE_EVENT)


def is_large(window: app.Window) -> bool:
    """Return True while the question shows large: the box, field, and button."""
    view = window.chat_view
    large = "ish-large" in view.composer_box.classes
    # The field grows with its text only while it is small.
    assert ("autogrow" in view.question.props) is not large
    assert view.large_button.props["aria-pressed"] == str(large).lower()
    return large


class TestTheLargeQuestion:
    """ctrl+g and a button give the question field a second, large size."""

    def test_the_button_and_the_key_switch_and_keep_the_text(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("a draft\nof two lines")
            assert not is_large(window)
            button = view.large_button
            assert button.props["aria-label"] == "Large question field"
            await user.should_see(chat.LARGE_KEY, marker="toggle-large-tip")
            user.find(marker="toggle-large").click()
            assert is_large(window)
            large_key(user, window)
            assert not is_large(window)
            large_key(user, window)
            assert is_large(window)
            assert view.question.value == "a draft\nof two lines"

        simulate(FakeSession(), test, tmp_path)

    def test_the_size_stays_over_a_question_a_new_chat_and_a_new_side(
        self, tmp_path: Path
    ) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            large_key(user, window)
            await sent(window, "what resets?")
            assert is_large(window)
            with user:
                view.new_chat()
                view.forget(tree=True)
            assert is_large(window)
            # It is no setting, so no file holds it.
            assert not (tmp_path / "config.toml").exists()

        simulate(session, test, tmp_path)

    def test_the_key_does_nothing_outside_chat_or_over_a_dialog(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("search")
            large_key(user, window)
            assert not is_large(window)
            window.tabs.set_value("chat")
            with user:
                window.chat_view.show_keys()
            large_key(user, window)
            assert not is_large(window)

        simulate(FakeSession(), test, tmp_path)

    def test_the_page_takes_the_key_before_the_browser(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            # key_script stops the search of the browser on the key.
            script = home.key_script(
                chat.LARGE_KEY, chat.LARGE_EVENT, scope=".ish-chat-view"
            )
            assert script in window.chat_view.keys.client.body_html

        simulate(FakeSession(), test, tmp_path)

    def test_a_new_size_keeps_the_end_of_the_chat_in_view(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            followed: list[bool] = []
            view.follow = lambda always=False: followed.append(always)  # type: ignore[method-assign]
            with user:
                view.toggle_large()
            # It follows only a person who reads at the end.
            assert followed == [False]

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_on_the_button_leaves_the_focus_in_the_field(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            button = window.chat_view.large_button
            scripts = {
                each.type: each.js_handler for each in button._event_listeners.values()
            }
            assert "preventDefault()" in scripts["mousedown"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_long_text_scrolls_in_the_field_in_both_sizes(self) -> None:
        small = rule(".ish-composer-box .ish-question textarea")
        large = rule(".ish-composer-box.ish-large .ish-question textarea")
        assert "max-height: var(--ish-question-small)" in small
        assert "overflow-y: auto" in small
        assert "height: var(--ish-question-large) !important" in large
        assert "max-height: none" in large

    def test_each_size_has_a_height_of_its_own(self) -> None:
        """One cap for both left ctrl+g with no effect on a long text."""
        # One rule sets the padding of the box, and the next one its sizes.
        box = " ".join(rules(".ish-composer-box"))
        assert (
            "--ish-question-large: "
            "max(52px, min(40vh, 100vh - var(--ish-chat-room)))" in box
        )
        assert "--ish-chat-room: 420px" in box
        # Eight lines of 22.5px and 23px of padding, never above the large size.
        assert "--ish-question-small: min(203px, var(--ish-question-large))" in box
        # The keymap vim shows two more lines, which take room too.
        assert "--ish-chat-room: 450px" in rule(".ish-composer-box.ish-vim")

    def test_the_large_field_gives_the_list_of_the_commands_its_room(self) -> None:
        """The list pushed the end of the box under the status line."""
        field = rule(
            ".ish-composer-box.ish-large:not(.ish-vim[data-ish-mode=normal]):has(\n"
            "  .ish-slash:not(.hidden)) .ish-question textarea"
        )
        assert "height: max(52px, var(--ish-question-large) - 192px)" in field
        assert "max-height: 160px" in rule(".ish-composer-box.ish-large .ish-slash")
        # In a low window the list shrinks before the box leaves the view.
        listing = ".ish-chat-main:has(.ish-slash:not(.hidden))"
        assert rule(f"{listing} .ish-chat") == "flex: 1 1 0; min-height: 88px;"
        assert rule(f"{listing} .ish-composer-box") == "min-height: 0;"
        assert rule(f"{listing} .ish-composer-box > *") == "flex: none;"
        assert rule(f"{listing} .ish-composer-box > .ish-slash") == "flex: 0 1 auto;"

    def test_the_keys_of_chat_name_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            help_key(user, window)
            await user.should_see(chat.LARGE_KEY, marker="key-overlay")
            await user.should_see(LARGE_HELP, marker="key-overlay")

        simulate(FakeSession(), test, tmp_path)

    def test_the_palette_switches_it_and_focuses_the_question(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            actions = {a.title: a for a in window.palette_actions()}
            larger = actions["Make the question field large"]
            assert larger.detail == f"Also {chat.LARGE_KEY} in Chat"
            focused: list[str] = []
            window.chat_view.question.run_method = lambda name, *_a: focused.append(
                name
            )
            larger.run()
            assert window.tabs.value == "chat"
            assert is_large(window)
            assert focused == ["focus"]
            actions = {a.title: a for a in window.palette_actions()}
            assert "Make the question field small" in actions

        simulate(FakeSession(), test, tmp_path)


class TestTheListOfTheCommands:
    """A / at the start of the question lists the commands of the chat."""

    def test_a_slash_lists_the_commands_and_marks_the_first(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            user.find(marker="question").type("/")
            assert slash_labels(window)[:3] == ["/retry", "/edit", "/model NAME"]
            listing = window.chat_view.slash_list
            assert listing.visible
            assert listing.props["role"] == "listbox"
            question = view.question
            assert question.props["role"] == "combobox"
            assert question.props["aria-expanded"] == "true"
            assert question.props["aria-controls"] == listing.html_id
            first = view._slash_rows[0]
            assert question.props["aria-activedescendant"] == first.html_id
            assert first.props["aria-selected"] == "true"
            await user.should_see("ask the last question again", marker="slash")

        simulate(FakeSession(), test, tmp_path)

    def test_typing_narrows_and_a_question_hides_the_list(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/un")
            assert slash_labels(window) == ["/under PATH", "/unpin"]
            view.question.set_value("why?")
            assert slash_labels(window) == []
            assert not window.chat_view.slash_list.visible
            assert view.question.props["aria-expanded"] == "false"
            assert "aria-activedescendant" not in view.question.props

        simulate(FakeSession(), test, tmp_path)

    def test_the_arrows_move_and_stop_at_the_ends(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/un")
            composer_key(user, move=1)
            assert view._slash_mark == 1
            composer_key(user, move=1)
            assert view._slash_mark == 1
            composer_key(user, move=-1)
            composer_key(user, move=-1)
            assert view._slash_mark == 0
            assert view._slash_rows[0].props["aria-selected"] == "true"
            assert view._slash_rows[1].props["aria-selected"] == "false"

        simulate(FakeSession(), test, tmp_path)

    def test_enter_on_a_part_of_a_name_finishes_it_and_runs_nothing(
        self, tmp_path: Path
    ) -> None:
        """/ then Enter ran /retry, and a command can cost a model call."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            view.question.set_value("/")
            composer_key(user, pick=True, enter=True, text="/")
            assert view.question.value == "/retry"
            view.question.set_value("/ret")
            composer_key(user, pick=True, enter=True, text="/ret")
            assert view.question.value == "/retry"
            # The handler acts at once, and returned no question to send.
            assert session.asked == ["what resets?"]
            # The whole name is written now, so Enter runs it.
            composer_key(user, pick=True, enter=True, text="/retry")
            for _ in range(100):
                if len(session.asked) == 2:
                    break
                await asyncio.sleep(0.02)
            assert session.asked == ["what resets?", "what resets?"]
            assert view.question.value == ""

        simulate(session, test, tmp_path)

    def test_enter_runs_a_command_the_arrows_chose(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            view.question.set_value("/re")
            composer_key(user, move=1)
            composer_key(user, move=-1)
            composer_key(user, pick=True, enter=True, text="/re")
            for _ in range(100):
                if len(session.asked) == 2:
                    break
                await asyncio.sleep(0.02)
            assert session.asked == ["what resets?", "what resets?"]

        simulate(session, test, tmp_path)

    def test_tab_takes_a_command_and_its_values_follow(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/mo")
            composer_key(user, pick=True, enter=False, text="/mo")
            assert view.question.value == "/model "
            for _ in range(100):
                if slash_labels(window):
                    break
                await asyncio.sleep(0.02)
            # The models of the session, with none marked, so Enter sends
            # /model as it is.
            assert slash_labels(window) == ["sonnet", "haiku"]
            assert view._slash_mark == -1
            composer_key(user, move=1)
            composer_key(user, move=1)
            composer_key(user, pick=True, enter=True, text="/model ")
            await user.should_see("haiku", marker="chat-model")

        simulate(FakeSession(), test, tmp_path)

    def test_the_types_follow_type(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/type ")
            for _ in range(100):
                if slash_labels(window):
                    break
                await asyncio.sleep(0.02)
            assert slash_labels(window) == ["code", "doc"]
            view.question.set_value("/type d")
            assert slash_labels(window) == ["doc"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_sign_after_label_offers_each_label_to_leave_out(
        self, tmp_path: Path
    ) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/label -")
            for _ in range(100):
                if slash_labels(window):
                    break
                await asyncio.sleep(0.02)
            assert slash_labels(window) == ["-hwe", "-sys"]

        simulate(FakeSession(), test, tmp_path)

    def test_a_label_left_out_shows_in_the_filters_of_the_window(
        self, tmp_path: Path
    ) -> None:
        """The person can take it away there, as each other label."""
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            with user:
                await sent(window, "/label -sys")
            assert window.labels == ["-sys"]
            assert view.filter_status.text == "Filters: label:-sys"
            fields = [f for name, f in window._filter_fields if name == "labels"]
            for _ in range(100):
                if all(f.value == ["-sys"] for f in fields):
                    break
                await asyncio.sleep(0.02)
            assert [f.value for f in fields] == [["-sys"]] * len(fields)
            assert all("-sys" in f.options for f in fields)
            with user:
                fields[0].set_value([])
            assert window.labels == []
            assert window.filter_words() == ""

    def test_the_labels_that_came_later_follow_label(self, tmp_path: Path) -> None:
        """The window stays open while another process refreshes a source."""
        session = FakeSession()
        labels = ["hwe"]
        asked: list[str] = []

        def entries(kind: str) -> list[dict]:
            asked.append(kind)
            return [{"name": name, "chunks": 1} for name in labels]

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await asyncio.sleep(0.1)
            session.entries = entries  # type: ignore[method-assign]
            view = window.chat_view

            async def offered(line: str, expected: list[str]) -> None:
                view.question.set_value(line)
                for _ in range(100):
                    if slash_labels(window) == expected:
                        break
                    await asyncio.sleep(0.02)
                assert slash_labels(window) == expected

            await offered("/label ", ["hwe"])
            labels.append("clutch")
            await offered("/label h", ["hwe"])
            assert asked == ["labels"]
            view.question.set_value("")
            await offered("/label ", ["hwe", "clutch"])
            assert asked == ["labels", "labels"]

        simulate(session, test, tmp_path)

    def test_a_list_of_values_that_fails_offers_none(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.no_model = True

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/model ")
            await asyncio.sleep(0.1)
            assert slash_labels(window) == []

        simulate(session, test, tmp_path)

    def test_esc_closes_the_list_until_the_text_changes(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/re")
            composer_key(user, escape=True)
            assert slash_labels(window) == []
            assert view.question.value == "/re"
            view.question.set_value("/r")
            assert slash_labels(window)

        simulate(FakeSession(), test, tmp_path)

    def test_esc_with_no_list_cancels_an_edit(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "what resets?")
            with user:
                await sent(window, "/edit")
            assert view.editing
            composer_key(user, escape=True)
            assert not view.editing

        simulate(session, test, tmp_path)

    def test_a_pick_reads_the_text_the_field_held_at_the_key(
        self, tmp_path: Path
    ) -> None:
        """A fast typist wrote a letter more than the list was drawn for."""

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/un")
            composer_key(user, pick=True, enter=False, text="/unp")
            assert view.question.value == "/unpin"

        simulate(FakeSession(), test, tmp_path)

    def test_a_click_on_a_line_takes_it(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/un")
            user.find(marker="slash-row", content="/unpin").click()
            assert view.question.value == "/unpin"

        simulate(FakeSession(), test, tmp_path)

    def test_enter_with_no_list_sends_the_question(self, tmp_path: Path) -> None:
        session = FakeSession()
        session.answer = citing(chunk("alpha"))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            window.chat_view.question.set_value("what resets?")
            composer_key(user, send=True)
            await answered_once(window)
            assert session.asked == ["what resets?"]

        simulate(session, test, tmp_path)

    def test_a_new_side_asks_for_the_values_again(self, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            view.question.set_value("/type ")
            for _ in range(100):
                if slash_labels(window):
                    break
                await asyncio.sleep(0.02)
            with user:
                view.forget(tree=False)
            assert view._values == {} and view._asked == set()

        simulate(FakeSession(), test, tmp_path)

    def test_the_keys_of_the_question_are_decided_in_the_browser(self) -> None:
        script = chat.COMPOSER_KEYS_SCRIPT
        assert 'document.getElementById("LIST")' in script
        assert 'emit({pick: true, enter: event.key === "Enter"' in script
        assert "emit({send: true})" in script


def kept_chats(tmp_path: Path, *names: str) -> tuple[FakeSession, ChatFolder]:
    """Return a session that keeps a chat of one turn for each of *names*."""
    session = FakeSession()
    session.answer = citing(chunk("alpha"))
    store = ChatFolder(tmp_path / "chats")
    session.chat_store = lambda: store
    now = time.time()
    for number, name in enumerate(names):
        turn = StoredTurn(name, f"About {name}.", f"About {name}.")
        # In the past, so an unpin, which counts as an update now, is newer.
        updated = now - 100 + number
        store.save(StoredChat(name, session.place, now - 100, updated, (turn,)))
    return session, store


def menu_of(user: User, name: str, marker: str) -> Any:
    """Return the item *marker* of the menu of the kept chat *name*."""
    for item in user.find(marker="kept-item").elements:
        if any(isinstance(e, ui.label) and e.text == name for e in item.descendants()):
            return next(e for e in item.descendants() if marker in e._markers)
    raise AssertionError(f"no kept chat {name}")


def item_text(item: Any) -> str:
    """Return the text of the menu item *item*."""
    return " ".join(str(e.text) for e in item.descendants() if hasattr(e, "text"))


async def until(check: Any, what: str) -> None:
    """Wait for *check* to hold, as a click runs its handler as a task."""
    for _ in range(100):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(what)


class TestTheMenuOfAKeptChat:
    """Each kept chat has a menu: pin or unpin the chat, and delete it."""

    def test_pin_lists_the_chat_first_under_pinned_and_unpin_undoes_it(
        self, tmp_path: Path
    ) -> None:
        session, store = kept_chats(tmp_path, "boot", "reset")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await user.should_see("boot", marker="kept-chat")
            assert [k.id for k in view.kept] == ["reset", "boot"]
            pin = menu_of(user, "boot", "chat-pin")
            assert item_text(pin) == "Pin chat"
            UserInteraction(user, {pin}, None).click()
            await user.should_see("Pinned")
            await user.should_see(marker="chat-pinned")
            assert store.load("boot").pinned
            assert [k.id for k in view.kept] == ["boot", "reset"]
            assert user.notify.contains("Pinned the chat: boot")
            unpin = menu_of(user, "boot", "chat-pin")
            assert item_text(unpin) == "Unpin chat"
            UserInteraction(user, {unpin}, None).click()
            await user.should_not_see(marker="chat-pinned")
            assert not store.load("boot").pinned

        simulate(session, test, tmp_path)

    def test_the_row_and_the_more_button_open_the_one_menu(
        self, tmp_path: Path
    ) -> None:
        session, _store = kept_chats(tmp_path, "boot")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await user.should_see("boot", marker="kept-chat")
            row = user.find(marker="kept-chat").elements.pop()
            listened = {
                listener.type: listener.js_handler
                for listener in row._event_listeners.values()
            }
            assert listened["contextmenu"] == chat.ROW_MENU_SCRIPT
            assert listened["keydown"] == chat.ROW_MENU_SCRIPT
            for key in ("ContextMenu", "F10", "ish-chat-more"):
                assert key in chat.ROW_MENU_SCRIPT
            more = user.find(marker="chat-more").elements.pop()
            assert more.props["aria-label"] == "More for boot"
            assert len(user.find(marker="chat-menu").elements) == 1

        simulate(session, test, tmp_path)

    def test_a_title_with_a_break_a_quote_and_a_backslash_lists(
        self, tmp_path: Path
    ) -> None:
        title = 'say "why"\nC:\\temp\\'
        session, store = kept_chats(tmp_path, "boot")
        store.save(replace(store.load("boot"), title=title))

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await user.should_see(marker="chat-more")
            more = user.find(marker="chat-more").elements.pop()
            assert more.props["aria-label"] == f"More for {title}"

        simulate(session, test, tmp_path)

    def test_delete_asks_first_and_cancel_keeps_the_chat(self, tmp_path: Path) -> None:
        session, store = kept_chats(tmp_path, "boot", "reset")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            await user.should_see("boot", marker="kept-chat")
            UserInteraction(user, {menu_of(user, "boot", "chat-delete")}, None).click()
            await user.should_see("Delete this chat?")
            await user.should_see("You cannot undo it.")
            user.find(marker="delete-cancel").click()
            assert store.load("boot") is not None
            UserInteraction(user, {menu_of(user, "boot", "chat-delete")}, None).click()
            # Each delete builds a dialog of its own. The second one asks now.
            confirm = list(user.find(marker="delete-confirm").elements)[-1]
            UserInteraction(user, {confirm}, None).click()
            await until(lambda: store.load("boot") is None, "no delete")
            view = window.chat_view
            await until(lambda: [k.id for k in view.kept] == ["reset"], "no list")
            assert user.notify.contains("Deleted the chat: boot")

        simulate(session, test, tmp_path)

    def test_a_delete_of_the_open_chat_starts_a_new_chat(self, tmp_path: Path) -> None:
        session, store = kept_chats(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "first?")
            await user.should_see("first?", marker="kept-chat")
            gone = view.conversation.chat.id
            assert view.open_chat().id == gone
            with user:
                await view.delete_kept(view.open_chat())
            assert store.load(gone) is None
            assert view.turns == []
            assert view.conversation.chat.id != gone
            assert view.open_chat() is None
            await sent(window, "second?")
            assert [c.turns[0].question for c in store.chats()] == ["second?"]

        simulate(session, test, tmp_path)

    def test_a_reply_that_runs_keeps_the_open_chat(self, tmp_path: Path) -> None:
        session, store = kept_chats(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await sent(window, "first?")
            kept = view.open_chat()
            view.conversation._replying = True
            with user:
                await view.delete_kept(kept)
            assert user.notify.contains(DELETE_WHILE_REPLYING)
            assert store.load(kept.id) is not None

        simulate(session, test, tmp_path)

    def test_a_change_that_fails_says_why(self, tmp_path: Path, monkeypatch) -> None:
        session, store = kept_chats(tmp_path, "boot")

        def full(_session, _chat_id):
            raise OSError("disk full")

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            await user.should_see("boot", marker="kept-chat")
            [kept] = view.kept
            monkeypatch.setattr(chat.chat_log, "pin_chat", full)
            with user:
                await view.pin_kept(kept)
            assert user.notify.contains("disk full")
            # A chat that no longer lists after its pin gives no row the focus.
            monkeypatch.undo()
            monkeypatch.setattr(chat.chat_log, "kept", lambda _session: [])
            with user:
                await view.pin_kept(kept)
            assert store.load("boot").pinned
            assert view.kept == []
            store.delete("boot")
            with user:
                await view.delete_kept(kept)
            assert user.notify.contains("No chat 'boot' of this tree is kept.")

        simulate(session, test, tmp_path)

    def test_the_palette_pins_and_deletes_the_open_chat(self, tmp_path: Path) -> None:
        session, store = kept_chats(tmp_path)

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            view = window.chat_view
            assert view.chat_actions() == []
            await sent(window, "first?")
            await user.should_see("first?", marker="kept-chat")
            titles = [a.title for a in window.palette_actions()]
            assert "Pin this chat" in titles
            assert "Delete this chat..." in titles
            open_id = view.conversation.chat.id
            # Through the palette, as a person runs it: the coroutine of the
            # action runs as a task, in the slot of the page.
            await run_title(user, window, ">pin this chat")
            await until(lambda: user.notify.contains("Pinned the chat: first?"), "pin")
            assert store.load(open_id).pinned
            await until(lambda: view.kept and view.kept[0].pinned, "no redraw")
            assert view.chat_actions()[0].title == "Unpin this chat"
            await run_title(user, window, ">delete this chat")
            await user.should_see("Delete this chat?")

        simulate(session, test, tmp_path)


class TestAnInvalidSourceStopsNoWindow:
    """An invalid entry of ``sources`` shows as text in the Chat view."""

    WHY = "The 'sources' option entry 'nourl' has no URL"

    @pytest.fixture()
    def session(self, tmp_path: Path) -> Iterator[Any]:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "one.py").write_text("def one():\n    pass\n")
        settings = of_the_user(Settings(git=False, sources=("nourl",)))
        with Ish(tree, settings=settings) as made:
            yield made

    def test_a_question_says_why_it_failed(self, session: Any, tmp_path: Path) -> None:
        async def test(user: User, window: app.Window) -> None:
            await sent(window, "what is one?")
            (reply,) = replies(user)
            assert f"The question failed: {self.WHY}" in reply

        simulate(session, test, tmp_path)

    def test_a_kept_chat_says_why_it_does_not_open(
        self, session: Any, tmp_path: Path
    ) -> None:
        turn = StoredTurn("what is one?", "A function.", "A function.", ())
        now = time.time()
        # The store drops an old chat, so this one is new.
        session.chat_store().save(StoredChat("c1", session.place, now, now, (turn,)))

        async def test(user: User, window: app.Window) -> None:
            await user.should_see("what is one?", marker="kept-chat")
            user.find(marker="kept-chat").click()
            # The status line holds the text too, so read the notice alone.
            assert any(self.WHY in said for said in user.notify.messages)
            assert window.chat_view.conversation is None
            assert window.chat_view.turns == []

        simulate(session, test, tmp_path)
