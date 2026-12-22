"""The replies that pin the one rule of Copy, and the check of that rule.

The chat of the terminal and the GUI copy a reply, new or kept, through
``conversation.copy_text()``. It gives the answer and the list of its
sources, in the form of ``ish ask --copy``. A kept chat writes each reply
below in a form of its own: a line that wraps before a citation, a brief
chat, a question that the documents do not cover, and follow-up searches
after the list of sources.
"""

import re

from ish.application.answer import Answer, AnswerBlock, AnswerPart
from ish.domain.chunk import Chunk
from ish.interfaces.format import CLOSEST_LEAD, NOT_COVERED

# The name of each reply, in the order of ``replies()``.
NAMES = ("wrap", "brief", "not covered", "searches")

# A citation as the rule writes it: ``[n]`` after a space or at the start
# of a line.
_CITATION = re.compile(r"(?<!\S)\[(\d+)\]")


def replies(first: Chunk, second: Chunk) -> dict[str, tuple[Answer, bool]]:
    """Return each answer by its name, with True for the answer of a brief chat."""
    said = AnswerPart("The watchdog resets the board.", (first,))
    # 75 characters before the first citation. The footnote of a kept
    # answer is one character longer than [1], so it wraps to a new line.
    wrap = AnswerPart("w " * 37 + "ww", (first,))
    return {
        "wrap": (
            Answer(
                parts=(wrap, AnswerPart(" next words here.", (second,))),
                covered=True,
                sources=(first, second),
            ),
            False,
        ),
        "brief": (
            Answer(
                parts=(said,),
                covered=True,
                sources=(first,),
                blocks=(AnswerBlock("summary", parts=(said,)),),
            ),
            True,
        ),
        "not covered": (Answer(parts=(), covered=False, sources=(first,)), False),
        "searches": (
            Answer(
                parts=(said,),
                covered=True,
                sources=(first,),
                searches=("watchdog kick",),
            ),
            False,
        ),
    }


# A footnote mark of a citation, and the definition of a source.
_MARK = re.compile(r"\[\^(\d+)\](?!:)")
_DEFINITION = re.compile(r"^\[\^(\d+)\]: ", re.MULTILINE)


def follows_the_copy_rule(name: str, copied: str) -> None:
    """Assert that *copied*, the copy of the reply *name*, keeps the rule of Copy.

    The answer, then the list of its sources as ``ish ask --copy`` writes
    it. Each citation in the text names a source of the list by its
    number, and no source stands twice. A list with no source has no
    heading. A reply that the documents do not cover lists its closest
    sources.
    """
    assert copied == copied.rstrip()
    assert copied.startswith("# ")
    numbers = _DEFINITION.findall(copied)
    assert len(numbers) == len(set(numbers))
    if name == "not covered":
        assert "## Closest sources" in copied
        assert "## Sources" not in copied
        assert numbers == []
        assert _MARK.findall(copied) == []
        return
    assert "## Sources" in copied
    cited = sorted(set(_MARK.findall(copied)))
    assert cited == (["1", "2"] if name == "wrap" else ["1"])
    assert sorted(numbers) == cited
    if name == "searches":
        assert copied.endswith("## Follow-up searches\n\n- watchdog kick")
    for heading in ("## Sources", "## Closest sources"):
        if heading in copied:
            after = copied.split(heading, 1)[1]
            assert after.strip(), "an empty list has no heading"


def follows_the_rule(name: str, copied: str) -> None:
    """Assert that *copied*, the copy of the reply *name*, keeps the one rule.

    No list of sources, each citation as ``[n]``, and no whitespace at the
    end. A reply that the documents do not cover ends on what it says, not
    on the sentence that leads into the closest sources.
    """
    assert "## Sources" not in copied
    assert "## Closest sources" not in copied
    assert "[^" not in copied
    assert copied == copied.rstrip()
    assert CLOSEST_LEAD not in copied
    numbers = sorted(set(_CITATION.findall(copied)))
    if name == "not covered":
        assert copied.endswith(NOT_COVERED)
        assert numbers == []
    else:
        assert numbers == (["1", "2"] if name == "wrap" else ["1"])
    if name == "searches":
        assert copied.endswith("## Follow-up searches\n\n- watchdog kick")
