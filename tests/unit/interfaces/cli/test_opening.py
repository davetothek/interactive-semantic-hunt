"""Test how the programs of the terminal open a tree or the server."""

import pytest

from ish import bootstrap
from ish.application.ports.chunk_source import ChunkSourceError
from ish.interfaces.cli import opening
from ish.interfaces.places import Opened, Place
from ish.settings import Settings

SERVER = "https://ish.example.com/mcp"


@pytest.fixture(autouse=True)
def capped(monkeypatch) -> list[bool]:
    """Record each cap of the threads of numpy, and load no numpy for one."""
    calls: list[bool] = []
    monkeypatch.setattr(opening, "cap_blas_threads", lambda: calls.append(True))
    return calls


class TestATreeOpensAsIfIshStartedThere:
    def test_its_own_config_file_holds_under_the_options_of_the_line(
        self, tmp_path, capped
    ) -> None:
        (tmp_path / "ish.toml").write_text("limit = 7\nmax_chunks = 9\n")
        opened = opening.open_tree({"limit": 3}, False, tmp_path)
        settings = opened.session.settings
        assert (settings.limit, settings.max_chunks) == (3, 9)
        assert opened.place == Place(str(tmp_path))
        assert opened.refresh is not None
        assert capped == [True]
        opened.session.close()

    def test_a_filter_of_its_config_filters_the_picker(self, tmp_path) -> None:
        (tmp_path / "ish.toml").write_text('type = ["doc"]\n')
        opened = opening.open_tree({}, False, tmp_path)
        assert opened.session.settings.type == ("doc",)
        assert opened.narrowing == {}
        opened.session.close()

    def test_a_filter_of_its_config_is_a_filter_of_the_chat(self, tmp_path) -> None:
        (tmp_path / "ish.toml").write_text(
            'type = ["doc"]\nchat_prompt_cache = "off"\n'
        )
        opened = opening.open_tree({}, True, tmp_path)
        assert opened.session.settings.type == ()
        assert opened.session.settings.prompt_cache == "off"
        assert opened.narrowing == {"type": ["doc"], "label": [], "under": ""}
        opened.session.close()

    def test_it_builds_no_index(self, tmp_path) -> None:
        (tmp_path / "a.md").write_text("# A\n\nText.\n")
        opened = opening.open_tree({}, False, tmp_path)
        assert opened.session.reach().missing
        assert opened.session.held() == 0
        opened.session.close()


class TestTheServerOpens:
    def test_no_filter_of_this_machine_goes_there(self, monkeypatch) -> None:
        monkeypatch.setenv("ISH_REMOTE", SERVER)
        monkeypatch.setenv("ISH_MCP_TOKEN", "a-token")
        monkeypatch.setenv("ISH_TYPE", "doc")
        opened = opening.open_server({"chat_prompt_cache": "off"}, True, SERVER)
        assert opened.place == Place(SERVER)
        assert opened.narrowing == {}
        assert opened.refresh is None
        assert opened.session.settings.prompt_cache == "off"

    def test_a_login_that_is_missing_fails_with_no_request(self, monkeypatch) -> None:
        monkeypatch.setenv("ISH_REMOTE", SERVER)
        with pytest.raises(ChunkSourceError, match="ish remote login"):
            opening.open_server({}, False, SERVER)


class TestThePlacesOfAProgram:
    def test_each_way_opens_with_the_options_of_the_line(self, tmp_path) -> None:
        class Client:
            place = SERVER

        here = opening.places(
            Opened(Client()), Settings(remote=SERVER), {"limit": 3}, chat=False
        )
        opened = here.open(Place(str(tmp_path)))
        assert opened.session.settings.limit == 3
        assert here.remote == SERVER
        opened.session.close()

    def test_the_version_of_the_program_is_kept_at_its_start(
        self, tmp_path, monkeypatch
    ) -> None:
        """An update can change the disk before the first tree asks for a daemon."""

        class Tree:
            place = str(tmp_path)

        built = []
        real = bootstrap.build_daemon

        def build(*given, **named):
            built.append(given)
            return real(*given, **named)

        monkeypatch.setattr(bootstrap, "build_daemon", build)
        settings = Settings()
        opening.places(Opened(Tree()), settings, {}, chat=False)
        assert built == [(settings,)]

    def test_the_list_says_whether_the_person_is_signed_in(self, tmp_path) -> None:
        class Tree:
            place = str(tmp_path)

        here = opening.places(Opened(Tree()), Settings(remote=SERVER), {}, chat=False)
        assert here.notes(here.rows())[SERVER] == "not signed in"
