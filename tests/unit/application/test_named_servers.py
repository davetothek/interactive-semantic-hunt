"""Test the servers that the ``remotes`` option names."""

import pytest

from ish.application import named_servers
from ish.application.named_servers import NamedServer

LAB = "https://lab.example.invalid/mcp"
DOCS = "https://docs.example.invalid/mcp"
BOTH = (f"lab={LAB}", f"docs={DOCS}")


class TestTheEntries:
    def test_each_entry_is_a_name_and_a_url(self) -> None:
        assert named_servers.parse_servers(BOTH) == (
            NamedServer(LAB, "lab"),
            NamedServer(DOCS, "docs"),
        )

    @pytest.mark.parametrize(
        ("entries", "said"),
        [
            (("=" + LAB,), "no usable name"),
            (("my lab=" + LAB,), "no usable name"),
            (("list=" + LAB,), "no usable name"),
            (("lab=lab.example.invalid",), "http:// or https://"),
            (("lab-1=" + LAB, "LAB.1=" + DOCS), "two names that read as one"),
            (("lab=" + LAB, "docs=" + LAB), "one URL two names"),
        ],
    )
    def test_an_entry_that_names_no_server_is_refused(self, entries, said) -> None:
        with pytest.raises(ValueError, match=said):
            named_servers.parse_servers(entries)

    def test_the_refusal_shows_no_password(self) -> None:
        with pytest.raises(ValueError) as refused:
            named_servers.parse_servers(["my lab=https://me:hidden@lab.invalid/mcp"])
        assert "hidden" not in str(refused.value)

    @pytest.mark.parametrize("entry", ["me:hidden@lab.invalid", "hidden!", "a hidden"])
    def test_a_refusal_quotes_no_entry_without_a_url(self, entry: str) -> None:
        """The report of the doctor showed the password of such an entry."""
        with pytest.raises(ValueError, match="no usable name, number 2. ") as refused:
            named_servers.parse_servers([f"lab={LAB}", entry])
        assert "hidden" not in str(refused.value)

    def test_no_name_is_a_command_or_a_source_of_a_tool(self) -> None:
        """A name stands where the command and the source stand."""
        from ish.interfaces.cli.remote import COMMANDS
        from ish.interfaces.mcp.server import SOURCES

        assert {*COMMANDS, *SOURCES} <= named_servers.RESERVED


class TestTheChoice:
    @pytest.mark.parametrize(
        ("remote", "entries", "url"),
        [
            ("", (), ""),
            (LAB, (), LAB),
            # The only server needs no name.
            ("", BOTH[:1], LAB),
            ("", BOTH, ""),
            ("docs", BOTH, DOCS),
            (LAB, BOTH, LAB),
            ("other", BOTH, "other"),
        ],
    )
    def test_remote_chooses(self, remote: str, entries, url: str) -> None:
        assert named_servers.chosen(remote, entries) == url

    def test_a_url_with_no_name_is_one_more_server(self) -> None:
        third = "https://third.example.invalid/mcp"
        assert named_servers.servers(third, BOTH)[-1] == NamedServer(third)
        assert len(named_servers.servers(LAB, BOTH)) == 2
        assert named_servers.servers("no-url", ()) == ()

    @pytest.mark.parametrize(
        ("remote", "entries", "said"),
        [
            ("", (), "No server is set."),
            ("", BOTH, "Several servers are set. Name one of: lab, docs."),
            ("other", BOTH, "No server has the name 'other'. Name one of: lab, docs."),
            # With no names, the client of the server judges the URL.
            ("other", (), ""),
            (LAB, BOTH, ""),
        ],
    )
    def test_the_problem_names_what_to_type(self, remote, entries, said) -> None:
        problem = named_servers.problem(remote, entries)
        assert problem.startswith(said)
        assert bool(problem) == bool(said)


class TestTheLogin:
    def test_a_named_server_has_a_token_and_a_line_of_its_own(self) -> None:
        assert named_servers.name_of(DOCS, BOTH) == "docs"
        assert named_servers.name_of("https://x.invalid", BOTH) == ""
        assert named_servers.token_variable("TOKEN", "my-lab.1") == "TOKEN_MY_LAB_1"
        assert named_servers.token_variable("TOKEN", "") == "TOKEN"
        assert named_servers.login_line("lab") == "ish remote login --url lab"
        assert named_servers.login_line("") == "ish remote login"
