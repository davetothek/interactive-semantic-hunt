"""Test that the session of a tree here and of a server keep one contract."""

import inspect

import pytest

from ish.interfaces.python import api, session
from ish.interfaces.python.api import Ish
from ish.interfaces.python.remote import RemoteIsh
from ish.interfaces.python.session import Reach, Session

MEMBERS = sorted(
    name
    for name, value in vars(Session).items()
    if not name.startswith("_") and (callable(value) or isinstance(value, property))
)


def _parameters(owner: type, name: str) -> list[tuple[str, object, object]]:
    """Return the name, the kind, and the default of each parameter of a method."""
    signature = inspect.signature(getattr(owner, name))
    return [(p.name, p.kind, p.default) for p in signature.parameters.values()]


class TestTheSessionsKeepOneContract:
    def test_the_contract_names_what_a_front_end_calls(self) -> None:
        assert {"ask", "reach", "prepare", "query_for", "text_of"} <= set(MEMBERS)

    @pytest.mark.parametrize("name", MEMBERS)
    @pytest.mark.parametrize("owner", [Ish, RemoteIsh])
    def test_each_session_has_each_member(self, owner: type, name: str) -> None:
        member = getattr(owner, name)
        assert isinstance(member, property) == isinstance(
            getattr(Session, name), property
        )

    @pytest.mark.parametrize(
        "name", [n for n in MEMBERS if not isinstance(getattr(Session, n), property)]
    )
    @pytest.mark.parametrize("owner", [Ish, RemoteIsh])
    def test_each_method_takes_the_parameters_of_the_contract(
        self, owner: type, name: str
    ) -> None:
        assert _parameters(owner, name) == _parameters(Session, name)

    def test_the_settings_are_a_member_of_each(self) -> None:
        assert "settings" in Session.__annotations__


class TestReach:
    def test_the_session_of_a_tree_here_names_the_same_reach(self) -> None:
        assert api.Reach is session.Reach is Reach
