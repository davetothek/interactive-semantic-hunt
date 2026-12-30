"""Remember each page that a wiki lists and gives no text of.

The search of a wiki can name a page that the wiki then refuses, or whose text
it cannot send. The index holds no such page, so each refresh asks for it
again, and no pass over the tree reaches its end.

So a page that fails for a quarter of an hour gets a result with no text. A
page that is gone leaves the listing. Any other one gets a stamp of its own,
and a source gives a note for that stamp with no request. ish asks for the page
again when it has a new version, and every six hours.

The file holds failures and no pages, so a failure writes no large list.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ish.adapters.file_source.confluence import _limits as limits
from ish.adapters.file_source.confluence._address import Tree
from ish.adapters.file_source.confluence._listing import AGAIN_SECONDS, WHOLE_SECONDS
from ish.adapters.file_source.confluence._own_file import OwnFile
from ish.adapters.file_source.confluence._pages import (
    Edition,
    stamp_of,
    stamp_without_text,
)
from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp


@dataclass(frozen=True, slots=True)
class Failure:
    """How long one version of a page gives no text.

    Attributes:
        version: The version that ish asked for.
        since: When it failed first, in seconds.
        last: When it failed last, in seconds.
        gone: True when the wiki says that there is no such page.
    """

    version: int
    since: int
    last: int
    gone: bool = False

    def is_final(self) -> bool:
        """Return True when the page failed for so long that ish gives it up."""
        return self.last - self.since >= AGAIN_SECONDS

    def rests(self, now: float) -> bool:
        """Return True when ish gave the page up, and does not ask for it *now*.

        A time that is still to come does not count, because somebody can set
        a clock back.
        """
        return self.is_final() and 0 <= now - self.last < WHOLE_SECONDS


class FailedFile:
    """The failures of one tree, in a file beside its kept list."""

    def __init__(self, directory: Path, tree: Tree, now: Callable[[], float]) -> None:
        self._file = OwnFile(directory, tree, ".failed.json")
        self._now = now

    def load(self) -> dict[str, Failure]:
        """Return the failure of each page by its number. A bad file holds none."""
        found = self._file.read()
        if found is None:
            return {}
        try:
            return {
                row.number(): Failure(
                    row.count("version"),
                    row.count("since"),
                    row.count("last"),
                    "gone" in row,
                )
                for row in found[0].each("failed")
            }
        except FileSourceError as exc:
            self._file.refuse(exc)
            return {}

    def editions(self) -> set[Edition]:
        """Return the page and the version of each failure."""
        return {(number, each.version) for number, each in self.load().items()}

    def applied(self, listed: Mapping[str, FileStamp]) -> Mapping[str, FileStamp]:
        """Return *listed* as a run sees it, with a result for each failure."""
        now = self._now()
        resting = {
            stamp_of(number, failure.version): failure
            for number, failure in self.load().items()
            if failure.rests(now)
        }
        if not resting.keys() & set(listed.values()):
            return listed
        given: dict[str, FileStamp] = {}
        for path, stamp in listed.items():
            failure = resting.get(stamp)
            if failure is None:
                given[path] = stamp
            elif not failure.gone:
                given[path] = stamp_without_text(stamp)
        return given

    def note(self, edition: Edition, *, gone: bool) -> bool:
        """Keep that *edition* failed now. Return True when ish gives it up.

        Keep at most ``FAILED`` pages, so a wiki in trouble cannot put a note
        on every page. A page that no run asked for since twice the time of
        its rest makes room.
        """
        number, version = edition
        now, failures = int(self._now()), self.load()
        before = failures.pop(number, None)
        since = now
        if before is not None and before.version == version:
            since = min(before.since, now)
        if len(failures) >= limits.FAILED:
            old = now - 2 * WHOLE_SECONDS
            failures = {n: each for n, each in failures.items() if each.last > old}
        if len(failures) >= limits.FAILED:
            return False
        failures[number] = Failure(version, since, now, gone)
        self._save(failures)
        return failures[number].is_final()

    def forget(self, number: str) -> None:
        """Drop the failure of page *number*, because it gave a text."""
        failures = self.load()
        if failures.pop(number, None) is not None:
            self._save(failures)

    def _save(self, failures: Mapping[str, Failure]) -> None:
        rows = [
            {"id": number, "version": e.version, "since": e.since, "last": e.last}
            | ({"gone": True} if e.gone else {})
            for number, e in failures.items()
        ]
        self._file.write({"failed": rows})
