"""Test what ish finds in the packages that the user names."""

from importlib.metadata import EntryPoint

from ish.adapters import _extensions
from ish.adapters._extensions import entry_points, problem_of, shown, version_of
from tests.unit.packages import Packages

GROUP = "ish.parsers"


class TestEntryPoints:
    def test_they_come_in_the_order_of_the_option(self, packages: Packages) -> None:
        packages.install("ish-a", {GROUP: {"a": "a:x"}, "other": {"n": "n:x"}})
        packages.install("ish-b", {GROUP: {"b": "b:x"}})
        found = entry_points(("ish-b", "ish-a", "ish-b"), GROUP)
        assert [entry.name for entry in found] == ["b", "a"]
        assert [problem_of(name) for name in ("ish-a", "ish-b")] == ["", ""]
        assert version_of("ish-a") == "1.0"

    def test_a_package_that_nobody_named_gives_nothing(
        self,
        packages: Packages,
    ) -> None:
        packages.install("ish-a", {GROUP: {"a": "a:x"}})
        assert entry_points((), GROUP) == []

    def test_a_package_that_is_not_installed_warns_once_and_the_rest_load(
        self,
        packages: Packages,
        caplog,
    ) -> None:
        packages.install("ish-a", {GROUP: {"a": "a:x"}})
        for _ in range(2):
            (entry,) = entry_points(("ish-absent", "ish-a"), GROUP)
            assert entry.name == "a"
        (record,) = caplog.records
        assert record.levelname == "WARNING"
        assert record.getMessage() == problem_of("ish-absent")
        assert "'extensions'" in record.getMessage()
        assert "'ish-absent', which is not installed" in record.getMessage()
        assert version_of("ish-absent") == ""

    def test_a_name_that_no_package_can_have_warns(
        self,
        packages: Packages,
        caplog,
    ) -> None:
        assert entry_points(("",), GROUP) == []
        assert "cannot be read" in caplog.text


class TestOutdated:
    """A process keeps the modules that it imported, so it must start again."""

    def test_a_package_with_another_version_is(self, packages: Packages) -> None:
        packages.install("ish-one", {})
        assert not _extensions.outdated()
        _extensions.entry_points(["ish-one"], "ish.parsers")
        assert not _extensions.outdated()
        found = packages.directory / "ish_one-1.0.dist-info" / "METADATA"
        found.write_text(found.read_text().replace("1.0", "1.1"))
        assert _extensions.outdated()

    def test_a_package_that_came_is(self, packages: Packages) -> None:
        _extensions.entry_points(["ish-one"], "ish.parsers")
        assert not _extensions.outdated()
        packages.install("ish-one", {})
        assert _extensions.outdated()


class TestShown:
    def test_a_message_names_the_package_and_the_object(
        self,
        packages: Packages,
    ) -> None:
        packages.install("ish-a", {GROUP: {"a": "a:x"}})
        (entry,) = entry_points(("ish-a",), GROUP)
        assert shown(entry) == "ish-a (a:x)"

    def test_an_entry_of_no_package_names_its_group(self) -> None:
        assert shown(EntryPoint("a", "a:x", GROUP)) == "ish.parsers (a:x)"
