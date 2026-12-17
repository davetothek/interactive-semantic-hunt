"""Test the direction of each import between the layers.

``interfaces`` imports ``application`` and ``domain``, ``application``
imports ``domain`` and its ports, and ``domain`` imports nothing of ish
but itself. Only ``bootstrap.py`` joins a use case to an adapter.
"""

import pytest

from tests.unit.imports import imported, violations


def test_the_domain_imports_no_other_layer() -> None:
    found = violations(
        "ish.domain",
        forbidden=("ish",),
        allowed=("ish.domain",),
    )
    assert found == []


def test_the_application_imports_no_adapter_and_no_interface() -> None:
    found = violations(
        "ish.application",
        forbidden=("ish.adapters", "ish.interfaces", "ish.bootstrap"),
    )
    assert found == []


def test_an_interface_imports_no_adapter() -> None:
    assert violations("ish.interfaces", forbidden=("ish.adapters",)) == []


class TestTheGuardReadsEachImport:
    """Make sure the guards see each form of an import."""

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("import ish.paths", ["ish.paths"]),
            ("import os", []),
            (
                "from ish.application import ranking",
                ["ish.application", "ish.application.ranking"],
            ),
            (
                "def f():\n    from ish.runtime import runtime_dir",
                ["ish.runtime", "ish.runtime.runtime_dir"],
            ),
            (
                "from . import _words",
                ["ish.adapters.vector_store", "ish.adapters.vector_store._words"],
            ),
            (
                "from ..ranking import rank",
                ["ish.adapters.ranking", "ish.adapters.ranking.rank"],
            ),
        ],
    )
    def test_names(self, source: str, expected: list[str]) -> None:
        assert list(imported(source, "ish.adapters.vector_store")) == expected
