"""Test what the window remembers between runs."""

import json
from pathlib import Path

import pytest

from ish.interfaces.gui import state


class TestState:
    def test_a_saved_state_loads_as_it_was(self, tmp_path: Path) -> None:
        path = tmp_path / "ish" / "gui.json"
        saved = state.State(
            "chat", False, True, types=["doc"], labels=["hwe"], server="https://x"
        )
        state.save(path, saved)
        assert state.load(path) == saved

    def test_the_queries_searched_last_load_newest_first(self, tmp_path: Path) -> None:
        path = tmp_path / "gui.json"
        state.save(path, state.State(queries=["type:doc fusion", "rank"]))
        assert state.load(path).queries == ["type:doc fusion", "rank"]

    @pytest.mark.parametrize("text", ["not json", "[1, 2]", ""])
    def test_a_damaged_file_starts_a_new_state(self, tmp_path: Path, text) -> None:
        path = tmp_path / "gui.json"
        path.write_text(text)
        assert state.load(path) == state.State()

    def test_no_file_starts_a_new_state(self, tmp_path: Path) -> None:
        assert state.load(tmp_path / "gone.json") == state.State()

    def test_a_value_of_the_wrong_kind_is_left_out(self, tmp_path: Path) -> None:
        path = tmp_path / "gui.json"
        path.write_text(
            json.dumps({"view": 3, "sidebar": "no", "types": ["a", 1], "labels": ["x"]})
        )
        assert state.load(path) == state.State(labels=["x"])

    def test_the_file_is_in_the_state_directory(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        assert state.default_path() == tmp_path / "ish" / "gui.json"
