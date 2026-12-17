"""Test that an adapter imports only the domain, the ports, and other adapters.

An adapter implements a port. It may not reach a use case, an
interface, or the composition root, and it gets a directory of the
user from ``bootstrap.py`` as an argument, not from ``ish.paths``.
"""

from tests.unit.imports import violations


def test_an_adapter_imports_no_layer_above_its_port() -> None:
    found = violations(
        "ish.adapters",
        forbidden=(
            "ish.application",
            "ish.interfaces",
            "ish.bootstrap",
            "ish.settings",
            "ish.paths",
            "ish.runtime",
        ),
        allowed=("ish.application.ports",),
    )
    assert found == []
