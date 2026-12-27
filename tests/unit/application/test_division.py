"""Verify when this ish leaves a stored index that it must not divide again."""

from pathlib import Path

import pytest

from ish.application.division import division_of, reason_to_leave

TREE = Path("/tmp/tree/repo")
NEWER = (
    f"A newer ish divided the files of {TREE}. This ish leaves the index as it is. "
    f"Update ish, or run: ish index --reindex {TREE}"
)


class TestANewerIsh:
    """Two releases took one index from each other in turn, for ever."""

    @pytest.mark.parametrize(
        "stored", ["15:8000:1000", "unfinished:0a1b2c3d:15:8000", "15", "100:8000"]
    )
    def test_a_higher_version_is_left(self, stored: str) -> None:
        assert reason_to_leave("14:8000:1000", stored, TREE) == NEWER

    @pytest.mark.parametrize(
        "stored",
        [
            "14:8000:1000",
            "14:2000:1000:windows",
            "unfinished:0a1b2c3d:14:2000",
            "13:8000:1000",
            "9:8000:1000",
            "",
            "kept",
            ":8000",
        ],
    )
    def test_every_other_stamp_is_taken(self, stored: str) -> None:
        assert reason_to_leave("14:8000:1000", stored, TREE) == ""

    @pytest.mark.parametrize("own", ["", "mine"])
    def test_a_program_with_no_version_leaves_nothing(self, own: str) -> None:
        assert reason_to_leave(own, "15:8000", TREE) == ""

    def test_a_person_who_asks_takes_it(self) -> None:
        assert reason_to_leave("14:8000", "15:8000", TREE, asked=True) == ""

    def test_a_tree_on_a_server_names_the_command_that_asks_the_server(self) -> None:
        told = reason_to_leave("14:8000", "15:8000", TREE, on_a_server=True)
        assert told.endswith(f"or run: ish --refresh --reindex {TREE}")


class TestAMissingPackage:
    """Two installs, one without the package, added and removed its files in turn."""

    STORED = "14:8000:1000:extensions=ish-wiki==1.0,ish-notes==2.1:windows"

    def test_an_index_that_needs_it_is_left(self) -> None:
        told = reason_to_leave(
            "14:8000:1000", self.STORED, TREE, extensions=("ish-wiki",)
        )
        assert told == (
            "This ish has no parser of the package ish-wiki, which the option "
            f"extensions names. An ish with that package made the index of {TREE}, "
            "so this ish leaves the index as it is. "
            "Install ish-wiki beside this ish, or remove it from extensions."
        )

    def test_each_missing_package_is_named(self) -> None:
        own = "14:8000:1000:extensions=ish-other==1.0"
        named = ("ish-wiki", "ish-other", "ish-notes")
        told = reason_to_leave(own, self.STORED, TREE, extensions=named)
        assert "Install ish-wiki, ish-notes beside this ish" in told

    def test_an_unfinished_pass_names_it_too(self) -> None:
        stored = f"unfinished:0a1b2c3d:{self.STORED}"
        assert reason_to_leave("14:8000", stored, TREE, extensions=("ish-wiki",))

    def test_a_person_who_asks_does_not_take_it(self) -> None:
        """The refresh would remove each file that only the package reads."""
        assert reason_to_leave(
            "14:8000", self.STORED, TREE, extensions=("ish-wiki",), asked=True
        )

    def test_it_comes_before_the_version(self) -> None:
        """The command of the other text does not take such an index."""
        stored = self.STORED.replace("14", "15", 1)
        told = reason_to_leave("14:8000", stored, TREE, extensions=("ish-wiki",))
        assert "--reindex" not in told

    @pytest.mark.parametrize(
        ("own", "named"),
        [
            # The person took the package out of the option.
            ("14:8000", ()),
            # Another version of a package has no order.
            ("14:8000:extensions=ish-wiki==0.9,ish-notes==2.1", ("ish-wiki",)),
            # The index holds no file of this package.
            ("14:8000", ("ish-typo",)),
        ],
    )
    def test_every_other_difference_takes_the_index(
        self, own: str, named: tuple[str, ...]
    ) -> None:
        assert reason_to_leave(own, self.STORED, TREE, extensions=named) == ""


def test_the_division_of_an_unfinished_pass_is_its_new_stamp() -> None:
    assert division_of("unfinished:0a1b2c3d:14:8000") == "14:8000"
    assert division_of("14:8000") == "14:8000"
