from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.cli.main import main


class StubBackend:
    """Stand in for a backend in the registry, without a model or a daemon."""

    @classmethod
    def from_option(cls, model: str, context_tokens=None, pull=False, runtime=None):
        from unittest.mock import MagicMock

        return MagicMock(model_name=f"stub:{model}")


@pytest.fixture(autouse=True)
def indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the tree as indexed. The mocked search stores no index to find."""
    from ish.interfaces.python.api import Ish

    monkeypatch.setattr(Ish, "no_index", lambda self: None)


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    foo = tmp_path / "foo.py"
    foo.write_text("def foo(): pass\n")
    return tmp_path


def test_query_output(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the CLI correctly wires and outputs a query search."""
    from unittest.mock import MagicMock

    from ish.domain.chunk import Chunk

    # Mock Search to avoid ML dependencies
    mock_search_class = MagicMock()
    mock_search_instance = MagicMock()
    mock_search_class.return_value = mock_search_instance

    c1 = Chunk(
        kind="function",
        language="python",
        symbol="foo",
        path=Path("foo.py"),
        start_line=1,
        end_line=2,
        text="pass",
    )
    mock_search_instance.build_index.return_value = 1
    mock_search_instance.search.return_value = [(c1, 0.95)]

    monkeypatch.setattr("ish.bootstrap.Search", mock_search_class)

    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubBackend)

    exit_code = main(["my search", str(project)])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "[0.95] foo.py:1-2  function  foo" in out
    # The run reports its progress, so the callback is the busy line.
    mock_search_instance.build_index.assert_called_once()
    root, on_progress = mock_search_instance.build_index.call_args.args
    assert root == project.resolve()
    assert callable(on_progress)
    mock_search_instance.search.assert_called_once_with(
        "my search", 5, keep=None, hybrid=None
    )


def test_query_output_ollama(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the CLI correctly wires and outputs using the Ollama embedder."""
    from unittest.mock import MagicMock

    from ish.domain.chunk import Chunk

    # Mock Search to avoid ML dependencies
    mock_search_class = MagicMock()
    mock_search_instance = MagicMock()
    mock_search_class.return_value = mock_search_instance

    c1 = Chunk(
        kind="function",
        language="python",
        symbol="foo",
        path=Path("foo.py"),
        start_line=1,
        end_line=2,
        text="pass",
    )
    mock_search_instance.build_index.return_value = 1
    mock_search_instance.search.return_value = [(c1, 0.95)]

    monkeypatch.setattr("ish.bootstrap.Search", mock_search_class)

    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubBackend)

    exit_code = main(["my search", str(project), "--embedder", "ollama"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "[0.95] foo.py:1-2  function  foo" in out
    mock_search_instance.build_index.assert_called_once()
    root, on_progress = mock_search_instance.build_index.call_args.args
    assert root == project.resolve()
    assert callable(on_progress)
    mock_search_instance.search.assert_called_once_with(
        "my search", 5, keep=None, hybrid=None
    )


def test_query_output_st(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the CLI correctly wires and outputs using the ST embedder."""
    from unittest.mock import MagicMock

    from ish.domain.chunk import Chunk

    mock_search_class = MagicMock()
    mock_search_instance = MagicMock()
    mock_search_class.return_value = mock_search_instance

    c1 = Chunk(
        kind="function",
        language="python",
        symbol="foo",
        path=Path("foo.py"),
        start_line=1,
        end_line=2,
        text="pass",
    )
    mock_search_instance.build_index.return_value = 1
    mock_search_instance.search.return_value = [(c1, 0.95)]
    monkeypatch.setattr("ish.bootstrap.Search", mock_search_class)

    monkeypatch.setitem(bootstrap.EMBEDDERS, "st", StubBackend)

    exit_code = main(["my search", str(project), "--embedder", "st"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "[0.95] foo.py:1-2  function  foo" in out
