"""Test ish setup on a terminal: the defaults, --url, --ask, and --status."""

import json
from pathlib import Path

import pytest

from ish.interfaces import setup
from ish.interfaces.cli import run
from ish.interfaces.cli import setup as program
from ish.settings import Settings

URL = "https://ish.example.com/mcp"


class Recorded:
    """Steps whose state lives in a dict, as a config file would hold it."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    def load(self) -> Settings:
        return Settings(**{k: v for k, v in self.held.items() if k != "signed"})

    def steps(self) -> list[setup.Step]:
        def server_stand(s: Settings) -> setup.Standing:
            return setup.Standing(
                bool(s.remote) and self.held.get("signed") == "1", "s"
            )

        def apply_server(s: Settings, c: setup.Choice, typed: str) -> list[str]:
            if c.value == setup.TYPED:
                if not typed.startswith("https://"):
                    raise ValueError("A server URL starts with https://")
                self.held["remote"] = typed
            return [f"server {c.value}"]

        def apply_answers(s: Settings, c: setup.Choice, typed: str) -> list[str]:
            self.held["language_model"] = c.value
            return [f"answers {c.value}"]

        return [
            setup.Step(
                "answers",
                "Answers",
                "Which?",
                lambda s: setup.Standing(bool(s.language_model), "a"),
                lambda s: [
                    setup.Choice("claude-cli", "Claude", "note", recommended=True),
                    setup.Choice(setup.SKIP, "No"),
                ],
                apply_answers,
            ),
            setup.Step(
                "server",
                "Server",
                "Server?",
                server_stand,
                lambda s: [
                    setup.Choice(setup.TYPED, "Name one", recommended=True),
                    setup.Choice(setup.SKIP, "None"),
                ],
                apply_server,
                typed_label="URL",
            ),
        ]


@pytest.fixture
def recorded(monkeypatch) -> Recorded:
    found = Recorded()
    monkeypatch.setattr(program, "load_settings", found.load)
    return found


def answers(*replies: str):
    given = list(replies)
    return lambda _prompt: given.pop(0)


class TestDefaults:
    def test_no_flag_takes_each_recommended_choice_and_asks_nothing(
        self, recorded, capsys
    ) -> None:
        def never(_prompt: str) -> str:
            raise AssertionError("asked")

        assert program.main([], steps=recorded.steps(), ask=never) == 0
        assert recorded.held == {"language_model": "claude-cli"}
        out = capsys.readouterr().out
        assert "None. Add the server of your team: ish setup --url URL" in out

    def test_url_sets_the_server_and_signs_in(self, recorded, capsys) -> None:
        logins: list[bool] = []

        def login() -> int:
            logins.append(True)
            recorded.held["signed"] = "1"
            return 0

        code = program.main(["--url", URL], steps=recorded.steps(), login=login)
        assert code == 0
        assert recorded.held["remote"] == URL
        assert logins == [True]
        assert f"Sign in to {URL}:" in capsys.readouterr().out

    def test_a_failed_sign_in_fails(self, recorded) -> None:
        assert (
            program.main(["--url", URL], steps=recorded.steps(), login=lambda: 1) == 1
        )

    def test_a_url_that_is_no_url_is_not_written(self, recorded, capsys) -> None:
        program.main(["--url", "ish"], steps=recorded.steps(), login=lambda: 0)
        assert "remote" not in recorded.held
        assert "Not done: A server URL starts with https://" in capsys.readouterr().out

    def test_a_done_step_is_left_alone(self, recorded, capsys) -> None:
        recorded.held.update(language_model="x", remote=URL, signed="1")
        assert program.main(["--url", URL], steps=recorded.steps()) == 0
        assert recorded.held["language_model"] == "x"
        assert "ok  Server: s" in capsys.readouterr().out

    def test_another_url_replaces_the_server(self, recorded) -> None:
        recorded.held.update(remote="https://old.example.com/mcp", signed="1")
        program.main(["--url", URL], steps=recorded.steps(), login=lambda: 0)
        assert recorded.held["remote"] == URL


class TestAsk:
    def test_enter_takes_the_recommended_choice(self, recorded, capsys) -> None:
        code = program.main(
            ["--ask"], steps=recorded.steps(), ask=answers("", "9", "2")
        )
        assert code == 0
        assert recorded.held == {"language_model": "claude-cli"}
        out = capsys.readouterr().out
        assert "1. Claude (recommended)" in out
        assert "Type a number from 1 to 2." in out

    def test_a_typed_value_is_asked_for(self, recorded) -> None:
        program.main(["--ask"], steps=recorded.steps(), ask=answers("2", "1", URL))
        assert recorded.held["remote"] == URL

    def test_one_step_by_name(self, recorded) -> None:
        assert program.main(["answers"], steps=recorded.steps(), ask=answers("1")) == 0
        assert program.main(["answers"], steps=recorded.steps(), ask=answers("2")) == 1

    def test_a_refused_value_says_why(self, recorded, capsys) -> None:
        program.main(["server"], steps=recorded.steps(), ask=answers("1", "ish"))
        assert "Not done:" in capsys.readouterr().out


class TestStatus:
    def test_status_says_how_each_step_stands(self, recorded, capsys) -> None:
        recorded.held["language_model"] = "x"
        assert program.main(["--status"], steps=recorded.steps()) == 0
        assert capsys.readouterr().out == "ok  Answers: a\n--  Server: s\n"

    def test_json_is_the_data_of_the_steps(self, recorded, capsys) -> None:
        program.main(["--status", "--json"], steps=recorded.steps())
        read = json.loads(capsys.readouterr().out)
        assert [r["name"] for r in read] == ["answers", "server"]

    def test_a_config_that_cannot_be_read_stops(self, monkeypatch, capsys) -> None:
        from ish.settings import ConfigError

        def broken() -> Settings:
            raise ConfigError("bad toml")

        monkeypatch.setattr(program, "load_settings", broken)
        assert program.main(["--status"], steps=[]) == 1
        assert "bad toml" in capsys.readouterr().err


class TestOffer:
    def test_a_script_is_not_asked(self, recorded) -> None:
        assert program.offer("answers", interactive=lambda: False) is False

    def test_no_runs_nothing(self, recorded) -> None:
        assert not program.offer(
            "answers",
            interactive=lambda: True,
            ask=answers("n"),
            steps=recorded.steps(),
            load=recorded.load,
        )
        assert recorded.held == {}

    def test_yes_runs_the_step(self, recorded) -> None:
        assert program.offer(
            "answers",
            interactive=lambda: True,
            ask=answers("", "1"),
            steps=recorded.steps(),
            load=recorded.load,
        )
        assert recorded.held == {"language_model": "claude-cli"}

    def test_the_defaults_read_the_real_steps(self, monkeypatch) -> None:
        monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
        assert program.offer("server") is False


class TestEntry:
    def test_the_line_ish_setup_runs_the_program(self, monkeypatch) -> None:
        given: list = []
        monkeypatch.setattr(program, "main", lambda words: given.append(words) or 0)
        assert run(["setup", "--status"]) == 0
        assert given == [["--status"]]

    def test_the_login_is_ish_remote_login(self, monkeypatch) -> None:
        from ish.interfaces.cli import remote

        monkeypatch.setattr(
            remote, "main", lambda words: 7 if words == ["login"] else 0
        )
        assert program._login() == 7

    def test_a_path_under_the_home_is_written_from_tilde(self) -> None:
        assert program._tilde(Path.home() / "x") == "~/x"
        assert program._tilde(Path("/etc/x")) == "/etc/x"


class TestACommandThatFindsTheSettingMissing:
    """A command that stops for a missing setting offers the step that sets it."""

    def test_ish_remote_with_no_server_offers_the_server_step(
        self, monkeypatch
    ) -> None:
        from ish.interfaces.cli import remote

        offered: list[str] = []
        monkeypatch.setattr(program, "offer", lambda name: offered.append(name))
        assert remote.main(["search", "boot"]) == 1
        assert offered == ["server"]

    def test_a_question_with_no_model_offers_the_answers_step(
        self, monkeypatch, tmp_path
    ) -> None:
        from ish.interfaces.cli import main

        offered: list[str] = []
        monkeypatch.setattr(program, "offer", lambda name: offered.append(name))
        assert main.main(["ask", "what boots", str(tmp_path), "--no-cache"]) == 1
        assert offered == ["answers"]

    def test_another_error_offers_nothing(self) -> None:
        from ish.interfaces.cli import main

        assert main._no_model(ValueError("x")) is False


class TestNothingRecommended:
    def test_a_step_with_no_recommendation_is_left_as_it_is(self, capsys) -> None:
        applied: list = []
        step = setup.Step(
            "answers",
            "Answers",
            "?",
            lambda s: setup.Standing(False, "none"),
            lambda s: [
                setup.Choice("anthropic", "API"),
                setup.Choice(setup.SKIP, "No"),
            ],
            lambda s, c, t: applied.append(c) or [],
        )
        assert program.take_default(step, Settings()) is False
        skipping = setup.Step(
            "embedding",
            "Search",
            "?",
            step.stand,
            lambda s: [setup.Choice(setup.SKIP, "Leave it", recommended=True)],
            step.apply,
        )
        assert program.take_default(skipping, Settings()) is False
        assert applied == []


def test_no_text_of_a_config_file_steers_the_terminal(monkeypatch, capsys) -> None:
    from ish.settings import ConfigError

    def broken() -> Settings:
        raise ConfigError("bad\x1b[2J toml")

    status = [{"name": "server", "title": "Server", "detail": "s\x1b[2J", "done": True}]
    monkeypatch.setattr(program.setup, "status", lambda steps, settings: status)
    assert program.main(["--status"], steps=[]) == 0
    assert capsys.readouterr().out == "ok  Server: s[2J\n"
    monkeypatch.setattr(program, "load_settings", broken)
    assert program.main(["--status"], steps=[]) == 1
    assert capsys.readouterr().err == "ish setup: bad[2J toml\n"


@pytest.mark.parametrize("flags", [[], ["--ask"]])
def test_no_text_of_a_choice_steers_the_terminal(
    flags: list[str], monkeypatch, capsys
) -> None:
    odd = setup.Choice("m", "model\x1b[2J", "note\x9b2J", recommended=True)
    step = setup.Step(
        "answers",
        "Answers",
        "Which?",
        lambda s: setup.Standing(False, "none\x1b[2J"),
        lambda s: [odd],
        lambda s, choice, typed: ["wrote /odd\x1b[2J"],
    )
    monkeypatch.setattr(program, "load_settings", Settings)
    assert program.main(flags, steps=[step], ask=lambda prompt: "") == 0
    out = capsys.readouterr().out
    assert "model[2J" in out and "wrote /odd[2J" in out
    assert out.replace("\n", "").isprintable()
