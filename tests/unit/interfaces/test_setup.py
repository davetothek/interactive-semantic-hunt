"""Test the steps of ish setup: how each stands, what it offers, what it writes."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ish.interfaces import setup
from ish.interfaces.doctor import FAIL, OK, Check
from ish.settings import Settings

URL = "https://ish.example.com/mcp"


class Config:
    """A config file as a dict: what a step wrote, and what it removed."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.removed: list[str] = []

    def write(self, path: Path, name: str, value: Any) -> Any:
        self.values[name] = value
        return value

    def remove(self, path: Path, name: str) -> None:
        self.removed.append(name)


def made(
    config: Config,
    *,
    embedder_ok: bool = True,
    signed: Any = None,
    which: Any = lambda _n: "/bin/claude",
    environ: dict[str, str] | None = None,
    pulled: list | None = None,
) -> list[setup.Step]:
    check = Check("Embedder", OK if embedder_ok else FAIL, "found", "start it")

    def signed_in(_settings: Settings) -> Any:
        if isinstance(signed, Exception):
            raise signed
        return signed

    return setup.steps(
        path=Path("/config.toml"),
        write=config.write,
        remove=config.remove,
        check_embedder=lambda _s: [check],
        pull=lambda s: (pulled if pulled is not None else []).append(s),
        signed_in=signed_in,
        which=which,
        environ=environ or {},
    )


def step(steps: list[setup.Step], name: str) -> setup.Step:
    return setup.named(steps, name)


def choice(s: setup.Step, settings: Settings, value: str) -> setup.Choice:
    return next(c for c in s.offer(settings) if c.value == value)


class TestAnswers:
    def test_no_model_is_not_done(self) -> None:
        answers = step(made(Config()), "answers")
        assert answers.stand(Settings()).done is False

    def test_a_model_that_is_not_allowed_is_not_done(self) -> None:
        stood = step(made(Config()), "answers").stand(
            Settings(language_model="claude-cli")
        )
        assert (stood.done, stood.fix) == (False, "Choose it again here to allow it.")

    def test_an_allowed_model_is_done_and_says_where_text_goes(self) -> None:
        stood = step(made(Config()), "answers").stand(
            Settings(
                language_model="claude-cli", allowed_language_models=("claude-cli",)
            )
        )
        assert stood.done
        assert "Anthropic, through the claude command" in stood.detail

    def test_claude_on_the_path_is_recommended(self) -> None:
        answers = step(made(Config()), "answers")
        assert answers.recommended(Settings()).value == "claude-cli"

    def test_a_key_with_no_claude_recommends_the_api(self) -> None:
        answers = step(
            made(
                Config(),
                which=lambda _n: None,
                environ={"ANTHROPIC_API_KEY": "sk-example"},
            ),
            "answers",
        )
        assert answers.recommended(Settings()).value == "anthropic"

    def test_with_neither_nothing_is_recommended(self) -> None:
        answers = step(made(Config(), which=lambda _n: None), "answers")
        assert answers.recommended(Settings()) is None
        notes = [c.note for c in answers.offer(Settings())]
        assert "not on the path" in notes[0]
        assert "Set ANTHROPIC_API_KEY first." in notes[1]

    def test_a_choice_sets_and_allows_the_model(self) -> None:
        config = Config()
        answers = step(made(config), "answers")
        settings = Settings(allowed_language_models=("ollama",))
        said = answers.apply(settings, choice(answers, settings, "claude-cli"), "")
        assert config.values == {
            "language_model": "claude-cli",
            "allowed_language_models": ["ollama", "claude-cli"],
        }
        assert said[0].startswith("Answers come from claude-cli.")

    def test_the_api_gets_models_the_settings_do_not_name(self) -> None:
        config = Config()
        answers = step(made(config), "answers")
        settings = Settings(answer_model="mine")
        answers.apply(settings, choice(answers, settings, "anthropic"), "")
        assert config.values["rerank_model"] == "claude-haiku-5-5"
        assert "answer_model" not in config.values

    def test_none_removes_the_model(self) -> None:
        config = Config()
        answers = step(made(config), "answers")
        answers.apply(Settings(), choice(answers, Settings(), "none"), "")
        assert config.removed == ["language_model", "allowed_language_models"]

    def test_consent_names_another_backend_as_it_is(self) -> None:
        assert setup.consent("other").endswith("to other.")
        assert "Ollama daemon" in setup.consent("ollama")


class TestTheSettingsOfAnOpenSession:
    def test_they_take_the_options_of_an_answer_alone(self) -> None:
        held = Settings(limit=7, type=("doc",), answer_model="older")
        written = Settings(
            limit=3,
            language_model="anthropic",
            allowed_language_models=("anthropic",),
            answer_model="writer",
            rerank_model="ranker",
        )
        assert setup.with_answers(held, written) == replace(
            written, limit=7, type=("doc",)
        )

    def test_every_option_that_the_step_writes_is_one_of_them(self) -> None:
        config = Config()
        answers = step(made(config), "answers")
        answers.apply(Settings(), choice(answers, Settings(), "anthropic"), "")
        assert set(config.values) == set(setup.ANSWER_OPTIONS)


class TestEmbedding:
    def test_it_stands_as_the_check_of_doctor(self) -> None:
        embedding = step(made(Config(), embedder_ok=False), "embedding")
        assert embedding.stand(Settings()) == setup.Standing(False, "found", "start it")

    def test_ollama_offers_the_pull(self) -> None:
        pulled: list = []
        embedding = step(made(Config(), pulled=pulled), "embedding")
        chosen = embedding.recommended(Settings())
        assert chosen is not None and chosen.value == "pull"
        assert embedding.apply(Settings(), chosen, "")
        assert pulled[0].ollama_pull is True

    def test_a_pull_that_is_off_is_not_offered(self) -> None:
        """``ish setup`` takes a recommended choice and asks nothing."""
        pulled: list = []
        embedding = step(made(Config(), pulled=pulled), "embedding")
        settings = Settings(model="host.example.com/name", ollama_pull=False)
        [only] = embedding.offer(settings)
        assert only.value == setup.SKIP
        assert only.note.endswith("ollama pull host.example.com/name")
        assert embedding.recommended(settings) is None
        assert embedding.apply(settings, only, "") == []
        assert pulled == []

    def test_another_backend_offers_nothing_to_do(self) -> None:
        embedding = step(made(Config()), "embedding")
        settings = Settings(embedder="st")
        [only] = embedding.offer(settings)
        assert only.value == setup.SKIP
        assert embedding.apply(settings, only, "") == []


class TestServer:
    def test_no_server_recommends_naming_one(self) -> None:
        server = step(made(Config()), "server")
        assert server.stand(Settings()).done is False
        assert server.recommended(Settings()).value == setup.TYPED

    def test_a_server_with_no_login_recommends_the_sign_in(self) -> None:
        server = step(made(Config()), "server")
        settings = Settings(remote=URL)
        stood = server.stand(settings)
        assert (stood.done, stood.fix) == (False, "Run: ish remote login")
        assert server.recommended(settings).value == "login"
        assert server.apply(settings, choice(server, settings, "login"), "") == [
            "Run: ish remote login"
        ]

    def test_a_login_is_done(self) -> None:
        server = step(made(Config(), signed=SimpleNamespace(user="me")), "server")
        assert server.stand(Settings(remote=URL)).detail.endswith("as me.")

    def test_a_login_that_cannot_be_read_is_not_done(self) -> None:
        server = step(made(Config(), signed=OSError("locked")), "server")
        assert "locked" in server.stand(Settings(remote=URL)).detail

    def test_a_typed_url_is_written(self) -> None:
        config = Config()
        server = step(made(config), "server")
        said = server.apply(Settings(), choice(server, Settings(), setup.TYPED), URL)
        assert config.values == {"remote": URL}
        assert said[-1] == "Sign in next: ish remote login"

    def test_a_typed_word_that_is_no_url_is_refused(self) -> None:
        server = step(made(Config()), "server")
        with pytest.raises(ValueError, match="https://"):
            server.apply(Settings(), choice(server, Settings(), setup.TYPED), "ish")

    def test_no_server_writes_nothing(self) -> None:
        config = Config()
        server = step(made(config), "server")
        assert (
            server.apply(Settings(), choice(server, Settings(), setup.SKIP), "") == []
        )
        assert config.values == {}


class TestStatus:
    def test_each_step_with_its_choices_as_data(self) -> None:
        report = setup.status(made(Config()), Settings())
        assert [r["name"] for r in report] == ["embedding", "answers", "server"]
        assert report[1]["choices"][0] == {
            "value": "claude-cli",
            "label": "Claude, through the claude command",
            "note": setup.consent("claude-cli"),
            "recommended": True,
        }

    def test_a_check_that_fails_is_not_done(self) -> None:
        steps = made(Config())
        steps[0].stand = lambda _s: (_ for _ in ()).throw(OSError("down"))
        assert setup.status(steps, Settings())[0]["detail"] == "The check failed: down"

    def test_the_defaults_reach_the_real_modules(self, tmp_path: Path) -> None:
        steps = setup.steps(path=tmp_path / "config.toml")
        assert [s.name for s in steps] == ["embedding", "answers", "server"]


class TestSeveralServers:
    OTHER = "https://other.example.invalid/mcp"

    def test_the_first_server_with_no_login_decides(self) -> None:
        settings = Settings(remotes=(f"lab={URL}", f"other={self.OTHER}"))
        server = step(made(Config()), "server")
        assert server.stand(settings).fix == "Run: ish remote login --url lab"
        assert server.apply(settings, choice(server, settings, "login"), "") == [
            "Run: ish remote login --url lab",
            "Run: ish remote login --url other",
        ]
        signed = step(made(Config(), signed=SimpleNamespace(user="me")), "server")
        assert signed.stand(settings).detail == (
            "Signed in to lab as me. Signed in to other as me."
        )

    def test_a_remote_that_is_no_url_still_asks_for_a_login(self) -> None:
        server = step(made(Config()), "server")
        assert "word is set" in server.stand(Settings(remote="word")).detail
