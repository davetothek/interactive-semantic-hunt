"""Test which variables of a program the daemon gets."""

import pytest

from ish.adapters.starter._environment import kept_back, passed_on
from ish.settings import CONFIG_ENV_VAR, LDAP_PASSWORD_ENV_VAR, MCP_TOKEN_ENV_VAR


def test_the_allowed_names_pass() -> None:
    environ = {
        "PATH": "/usr/bin",
        "HOME": "/home/ada",
        "LC_ALL": "C.UTF-8",
        "XDG_RUNTIME_DIR": "/run/user/1",
        "SSH_AUTH_SOCK": "/run/agent",
        "GIT_CONFIG_GLOBAL": "/home/ada/git",
        "HF_HUB_OFFLINE": "1",
        "OMP_NUM_THREADS": "2",
        "NO_PROXY": "localhost, .example",
    }
    assert passed_on(environ) == environ


@pytest.mark.parametrize(
    "name",
    [
        MCP_TOKEN_ENV_VAR,
        LDAP_PASSWORD_ENV_VAR,
        CONFIG_ENV_VAR,
        "ISH_CACHE_DIR",
        "ISH_WATCH_TREES",
        "ANTHROPIC_API_KEY",
        "GITHUB_TOKEN",
        "GIT_ASKPASS",
        "GIT_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "PYTHONPATH",
        "A_NAME_NOBODY_KNOWS",
    ],
)
def test_each_other_name_stays(name: str) -> None:
    assert passed_on({name: "hunter2"}) == {}


@pytest.mark.parametrize(
    "name",
    ["OLLAMA_HOST", "HTTP_PROXY", "https_proxy", "ALL_PROXY"],
)
def test_an_address_passes_only_with_no_secret(name: str) -> None:
    for open_ in ("127.0.0.1:11434", "gpu.example", "http://proxy.example:3128/"):
        assert passed_on({name: open_}) == {name: open_}
    for secret in (
        "http://ada:hunter2@proxy.example:3128",
        "ada:hunter2@proxy.example:3128",
        "http://hunter2@proxy.example",
        "http://ada:hun/ter2@proxy.example",
        "http://ada:hunter2%40proxy.example",
        "http://proxy.example/?key=hunter2",
    ):
        assert passed_on({name: secret}) == {}


def test_each_address_that_is_kept_back_is_named_with_no_value() -> None:
    environ = {
        "https_proxy": "http://bob:hunter2@proxy.example",
        "HTTP_PROXY": "http://proxy.example/?key=hunter2",
        "OLLAMA_HOST": "gpu.example:11434",
        "API_KEY": "hunter2",
    }
    assert kept_back(environ) == ["HTTP_PROXY", "https_proxy"]
    assert kept_back({}) == []
