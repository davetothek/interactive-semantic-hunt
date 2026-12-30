"""Complete a filter word typed into a query.

The filters are worth little if their values have to be remembered, and
the names a repository uses are not guessable: `lang:` takes a parser
name or one of its aliases, `type:` takes one of four words, `label:`
takes a label of a source, and `under:` takes a directory path. A `-`
before a label leaves it out, so `label:-` takes each label too.

Complete the way a shell does. One candidate finishes the word and adds
a space; several finish as far as they agree, so pressing again after
typing one more character keeps making progress.
"""

import unicodedata
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path

from ish.application.beneath import directories_in
from ish.application.categories import known_types
from ish.application.files import Served
from ish.application.filters import parse_under
from ish.application.named_sources import may_be_of_a_package, parse_sources
from ish.domain.labels import EXCEPT, label_of, label_words
from ish.domain.words import nfc
from ish.settings import Settings

# The filters a query may carry. `parse_query()` reads these same words.
KEYS = ("lang:", "type:", "label:", "under:")

# How many directories deep to offer for `under:`. A path filter is
# usually a subtree of the project, not a leaf.
UNDER_DEPTH = 2

# Returns each label that the sources give themselves to a file of an index.
Given = Callable[[], Collection[str]]


def complete(
    text: str,
    settings: Settings,
    root: Path,
    served: Served | None = None,
    given: Given | None = None,
) -> str:
    """Return *text* with its last word completed, or unchanged.

    Leave the text alone when nothing matches, so pressing the key is
    never destructive. With *served*, the gate of a server over HTTP,
    offer only a directory that the gate passes.

    *given* gives the labels of the open sources of a session. Without it,
    build the sources that can give some. Only ``label:`` asks, because the
    question can import a package.
    """
    prefix, word = _last_word(text)
    key, colon, value = word.partition(":")
    if colon and f"{key}:" in KEYS:
        candidates = _choices(f"{key}:", value, settings, root, served, given)
        grown, exact = _grow(value, candidates)
        return f"{prefix}{key}:{grown}{' ' if exact else ''}"

    grown, exact = _grow(word, KEYS)
    # A key ends in a colon, which is where the value goes, so no space.
    return f"{prefix}{grown}" if grown else text


def candidates(
    text: str,
    settings: Settings,
    root: Path,
    served: Served | None = None,
    given: Given | None = None,
) -> list[str]:
    """Return what the last word could still become.

    A completion that cannot choose should still say what it was
    choosing between, or pressing the key looks like nothing happened.
    *served* and *given* are those of ``complete()``.
    """
    _prefix, word = _last_word(text)
    key, colon, value = word.partition(":")
    if colon and f"{key}:" in KEYS:
        offered = _choices(f"{key}:", value, settings, root, served, given)
        typed = nfc(value)
    else:
        offered, typed = list(KEYS), word
    matching = [c for c in offered if c.startswith(typed)]
    return [] if len(matching) < 2 else matching


def values(
    key: str,
    settings: Settings,
    root: Path,
    served: Served | None = None,
    given: Given | None = None,
) -> list[str]:
    """Return every value that the filter *key* takes, in order, uncut.

    *key* is a filter key with its colon, such as ``lang:``. A word that
    is no filter key has no value. An editor reads this list to finish
    the word after a command, where ``candidates()`` leaves out a single
    match and an exact one. *served* and *given* are those of ``complete()``.
    """
    if key not in KEYS:
        return []
    return list(_values_for(key, settings, root, served, given))


def label_choices(typed: str, labels: Sequence[str]) -> list[str]:
    """Return what the value *typed* of a label filter can become.

    Each one is a whole value, because a client puts it in the place of all that
    follows the key: the labels before the last comma, then one of *labels*. It
    keeps the ``-`` that the person typed, and offers no label twice.
    """
    head, comma, last = nfc(typed).rpartition(",")
    sign = EXCEPT if last.startswith(EXCEPT) else ""
    named = {label_of(word) for word in label_words(head)}
    return [f"{head}{comma}{sign}{label}" for label in labels if label not in named]


def _choices(
    key: str,
    typed: str,
    settings: Settings,
    root: Path,
    served: Served | None,
    given: Given | None,
) -> Sequence[str]:
    """Return what the value *typed* of the filter *key* can become."""
    found = _values_for(key, settings, root, served, given)
    return label_choices(typed, found) if key == "label:" else found


def _last_word(text: str) -> tuple[str, str]:
    """Return *text* up to its last word, and that word.

    Any white space ends a word, because a question of a chat can have
    more than one line. The first part keeps its white space. The word is
    empty when *text* ends in white space.
    """
    words = text.rsplit(maxsplit=1)
    if not words or text[-1].isspace():
        return text, ""
    return text[: -len(words[-1])], words[-1]


def _values_for(
    key: str,
    settings: Settings,
    root: Path,
    served: Served | None = None,
    given: Given | None = None,
) -> Sequence[str]:
    """Return what may follow *key*."""
    if key == "type:":
        return sorted(types(settings))
    if key == "label:":
        of_sources = _given_by_packages(settings) if given is None else given()
        return [label for label in labels(settings, of_sources) if _shown_whole(label)]
    if key == "lang:":
        from ish import bootstrap

        return bootstrap.build_vocabulary(settings).spellings
    # Each source joins every search, and `under` matches a file of one
    # by its name, so offer each name, and each folder of names too.
    found = [*_directories(root, served), *_names(settings)]
    return [nfc(value) for value in found if _shown_whole(value) and _takes(value)]


def _shown_whole(value: str) -> bool:
    """Return True when *value* holds no control character.

    A terminal gets a text without its control characters, so it would
    show a value that matches nothing.
    """
    return not any(unicodedata.category(character) == "Cc" for character in value)


def _takes(value: str) -> bool:
    """Return True when `under` takes *value*, so a completion is valid input."""
    try:
        parse_under(value)
    except ValueError:
        return False
    # A comma joins two paths, so a name that holds one is two values.
    return "," not in value


def types(settings: Settings) -> tuple[str, ...]:
    """Return the built-in types, then each type the rules of *settings* name."""
    return known_types(settings.type_patterns, settings.path_types)


def labels(settings: Settings, of_sources: Iterable[str] = ()) -> list[str]:
    """Return each label of a source or of a ``path_labels`` rule, sorted.

    *of_sources* holds the labels that the sources give themselves to a file of an
    index.
    """
    found = {label for s in parse_sources(settings.sources) for label in s.labels}
    found.update(of_sources)
    for rule in settings.path_labels:
        given = rule.partition("=")[0]
        found.update(word.strip() for word in given.split(",") if word.strip())
    return sorted(found)


def _given_by_packages(settings: Settings) -> Collection[str]:
    """Return each label that a source of a package gives to a file of its index.

    No source that ish has built in gives one. So load nothing for a tree with
    no source of a package, because a terminal starts a program for each key.
    """
    urls = [source.url for source in parse_sources(settings.sources)]
    if not settings.extensions or not any(map(may_be_of_a_package, urls)):
        return ()
    from ish import bootstrap

    return bootstrap.given_labels(settings, bootstrap.build_files(settings))


def _names(settings: Settings) -> list[str]:
    """Return each source, and each folder above one, as ``/NAME/``."""
    found: dict[str, None] = {}
    for source in parse_sources(settings.sources):
        parts = source.name.split("/")
        for end in range(1, len(parts) + 1):
            found["/" + "/".join(parts[:end]) + "/"] = None
    return list(found)


def _directories(root: Path, served: Served | None = None) -> list[str]:
    """Return the subtrees of *root*, written as a path filter would be.

    `under` names a directory from the top of the tree, so offer the
    form the documentation uses and a reader would write by hand. With
    *served*, leave out a directory that it does not pass, such as a
    link that points out of the tree, and each directory in it. A link
    can replace a directory that passed, so *served* judges it again and
    lists the directory that it judged.
    """
    names_in = directories_in if served is None else served.within.directories
    found: list[str] = []

    def walk(directory: Path, depth: int) -> None:
        if depth > UNDER_DEPTH:
            return
        try:
            names = names_in(directory)
        except OSError:
            return
        for entry in (directory / name for name in names):
            if entry.name.startswith("."):
                continue
            if served is not None and not served(entry):
                continue
            found.append(f"/{entry.relative_to(root).as_posix()}/")
            walk(entry, depth + 1)

    walk(root, 1)
    return found


def _grow(typed: str, candidates: Sequence[str]) -> tuple[str, bool]:
    """Return how far *typed* can grow, and whether it is now complete.

    Grow to the longest opening every match shares, which is what a
    shell does: it never chooses for the reader.
    """
    composed = nfc(typed)
    matching = [c for c in candidates if c.startswith(composed)]
    if not matching:
        return typed, False
    if len(matching) == 1:
        return matching[0], True

    shared = matching[0]
    for candidate in matching[1:]:
        while not candidate.startswith(shared):
            shared = shared[:-1]
    return shared, False
