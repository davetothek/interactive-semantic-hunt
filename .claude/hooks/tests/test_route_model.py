"""Test the model router: one row per rule, plus the override."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import route_model
from route_model import HAIKU, OPUS, SONNET

HOOK = Path(route_model.__file__)


def call(prompt: str = "Fix the thing.", **fields) -> dict:
    return {"description": "a task", "prompt": prompt, **fields}


@pytest.mark.parametrize(
    ("tool_input", "model", "rule"),
    [
        (call(subagent_type="Explore"), HAIKU, "read-only agent"),
        (call(subagent_type="Plan"), OPUS, "design agent"),
        (call("Change bootstrap.py to wire it"), OPUS, "protected: bootstrap.py"),
        (
            call("Touch application/ports/parser.py"),
            OPUS,
            "protected: application/ports",
        ),
        (call("Bump SCHEMA_VERSION"), OPUS, "protected: SCHEMA_VERSION"),
        (call("Bump VECTORS_VERSION"), OPUS, "protected: VECTORS_VERSION"),
        (call("Tune SEMANTIC_WEIGHT"), OPUS, "protected: SEMANTIC_WEIGHT"),
        (call("Edit the task prefixes table"), OPUS, "protected: prefixes"),
        (call("Refactor the scan"), OPUS, "design word: refactor"),
        (call("Explain why this is slow"), OPUS, "design word: why"),
        (call("Write a spec for X"), OPUS, "design word: spec"),
        (call("x" * (route_model.LONG_PROMPT_CHARS + 1)), OPUS, "long prompt"),
        (call("Add a test for the empty case"), SONNET, "bounded change"),
        (call("Rename foo to bar in scan.py"), SONNET, "bounded change"),
        (call("Fix issue #64: one warning per file"), SONNET, "bounded change"),
    ],
)
def test_one_rule(tool_input: dict, model: str, rule: str) -> None:
    assert route_model.route(tool_input) == (model, rule)


def test_an_explicit_model_is_left_alone() -> None:
    assert route_model.route(call(subagent_type="Explore", model="opus")) is None
    assert route_model.route(call("Change bootstrap.py", model="haiku")) is None


def test_the_read_only_agent_wins_over_a_design_word() -> None:
    """Explore cannot write, so its prompt's words do not raise the tier."""
    tool_input = call("Find where the schema is designed", subagent_type="Explore")
    assert route_model.route(tool_input) == (HAIKU, "read-only agent")


def test_a_protected_path_inside_a_quoted_issue_still_routes_up() -> None:
    prompt = 'The issue says: "the bug is in ranking.py". Fix the typo in README.'
    assert route_model.route(call(prompt))[0] == OPUS


def test_the_description_is_read_too() -> None:
    assert (
        route_model.route({"description": "refactor scan", "prompt": "do it"})[0]
        == OPUS
    )


def test_a_design_word_inside_another_word_does_not_fire() -> None:
    assert route_model.route(call("Write the specification section"))[0] == SONNET


def _agent(directory: Path, file: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{file}.md"
    path.write_text(text, encoding="utf-8")
    return path


SONNET_AGENT = "---\nname: checker\ndescription: Check.\nmodel: sonnet\n---\n\nBody.\n"
PLAIN_AGENT = "---\nname: checker\ndescription: Check.\n---\n\nmodel: opus\n"
REFACTOR = (OPUS, "design word: refactor")


class TestAnAgentKeepsTheModelItDeclares:
    """A model in the call wins over the model of the definition, so add none."""

    @pytest.mark.parametrize(
        "text",
        [
            SONNET_AGENT,
            "---\nname: checker\nmodel: 'haiku'\n---\n",
            '---\r\nname: "checker"\r\nmodel: "opus"\r\n---\r\n',
            "---\nname: checker  # the reviewer\nmodel: inherit\n---\n",
            "\ufeff---\nname: checker\nmodel: sonnet\n---\n",
        ],
    )
    def test_a_definition_with_a_model_is_left_alone(
        self, tmp_path: Path, text: str
    ) -> None:
        _agent(tmp_path, "checker", text)
        tool_input = call("Refactor the scan", subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path]) is None

    @pytest.mark.parametrize(
        "text",
        [
            PLAIN_AGENT,
            "---\nname: checker\nmodel:\n---\n",
            "---\nname: checker\nmodel: null\n---\n",
            "---\nname: checker\nmodel: ~\n---\n",
            "---\nname: checker\nmodel: ''\n---\n",
            "---\nname: checker\ndescription: >\n  Check.\n  model: opus\n---\n",
            "---\nname: checker\n# model: opus\n---\n",
            "name: checker\nmodel: sonnet\n",
            "---\nname: checker\nmodel: sonnet\n",
            "",
        ],
    )
    def test_a_definition_with_no_model_is_routed(
        self, tmp_path: Path, text: str
    ) -> None:
        _agent(tmp_path, "checker", text)
        tool_input = call("Refactor the scan", subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path]) == REFACTOR

    def test_a_file_with_no_name_is_not_a_definition(self, tmp_path: Path) -> None:
        _agent(tmp_path, "checker", "---\nmodel: 'haiku'\n---\n")
        tool_input = call("Refactor the scan", subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path]) == REFACTOR

    def test_the_name_field_names_the_definition(self, tmp_path: Path) -> None:
        _agent(tmp_path / "review" / "deep", "reviewer", SONNET_AGENT)
        _agent(tmp_path, "checker", "---\nname: other\nmodel: opus\n---\n")
        assert route_model.route(call(subagent_type="checker"), [tmp_path]) is None
        assert route_model.route(call(subagent_type="other"), [tmp_path]) is None
        assert route_model.route(call(subagent_type="reviewer"), [tmp_path]) == (
            SONNET,
            "bounded change",
        )

    def test_a_missing_definition_is_routed(self, tmp_path: Path) -> None:
        tool_input = call(subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path / "none"]) == (
            SONNET,
            "bounded change",
        )

    def test_a_built_in_agent_is_routed(self, tmp_path: Path) -> None:
        _agent(tmp_path, "checker", SONNET_AGENT)
        tool_input = call(subagent_type="Explore")
        assert route_model.route(tool_input, [tmp_path]) == (HAIKU, "read-only agent")

    def test_the_project_definition_wins_over_the_user_definition(
        self, tmp_path: Path
    ) -> None:
        project, user = tmp_path / "project", tmp_path / "user"
        _agent(project, "plain", PLAIN_AGENT)
        _agent(user, "checker", SONNET_AGENT)
        tool_input = call(subagent_type="checker")
        assert route_model.route(tool_input, [project, user]) == (
            SONNET,
            "bounded change",
        )
        assert route_model.route(tool_input, [tmp_path / "none", user]) is None

    def test_an_unreadable_file_is_skipped(self, tmp_path: Path) -> None:
        (tmp_path / "folder.md").mkdir(parents=True)
        (tmp_path / "bytes.md").write_bytes(b"---\nname: checker\nmodel: \xff\n---\n")
        tool_input = call(subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path]) == (SONNET, "bounded change")
        _agent(tmp_path, "z", SONNET_AGENT)
        assert route_model.route(tool_input, [tmp_path]) is None

    def test_a_name_too_long_for_a_file_is_routed(self, tmp_path: Path) -> None:
        _agent(tmp_path, "checker", SONNET_AGENT)
        tool_input = call(subagent_type="a" * 300)
        assert route_model.route(tool_input, [tmp_path]) == (SONNET, "bounded change")

    def test_an_error_of_the_file_system_is_routed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _agent(tmp_path, "checker", SONNET_AGENT)

        def fail(self: Path, pattern: str) -> list[Path]:
            raise OSError(36, "File name too long")

        monkeypatch.setattr(Path, "rglob", fail)
        tool_input = call(subagent_type="checker")
        assert route_model.route(tool_input, [tmp_path]) == (SONNET, "bounded change")

    def test_the_project_and_user_directories(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        assert route_model.agent_dirs(str(tmp_path), home) == [
            tmp_path / ".claude" / "agents",
            home / ".claude" / "agents",
        ]
        assert route_model.agent_dirs("", home) == [home / ".claude" / "agents"]


def _run(payload: dict, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


class TestProcess:
    def test_the_whole_input_is_echoed_with_the_model(self, tmp_path: Path) -> None:
        tool_input = {
            "description": "a task",
            "prompt": "Add a test",
            "subagent_type": "general-purpose",
            "run_in_background": True,
        }
        result = _run(
            {
                "tool_name": "Agent",
                "tool_input": tool_input,
                "scratchpad_dir": str(tmp_path),
            }
        )
        assert result.returncode == 0
        updated = json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]
        assert updated == {**tool_input, "model": SONNET}

    def test_a_decision_is_logged(self, tmp_path: Path) -> None:
        _run(
            {
                "tool_name": "Agent",
                "tool_input": call("Add a test"),
                "scratchpad_dir": str(tmp_path),
            }
        )
        line = json.loads(
            (tmp_path / "model-routing.jsonl").read_text().splitlines()[0]
        )
        assert line["model"] == SONNET
        assert line["rule"] == "bounded change"
        assert "prompt" not in line

    def test_an_explicit_model_writes_nothing(self, tmp_path: Path) -> None:
        result = _run(
            {
                "tool_name": "Agent",
                "tool_input": call(model="opus"),
                "scratchpad_dir": str(tmp_path),
            }
        )
        assert result.returncode == 0
        assert result.stdout == ""
        assert not (tmp_path / "model-routing.jsonl").exists()

    def test_no_scratchpad_still_routes(self) -> None:
        result = _run({"tool_name": "Agent", "tool_input": call("Add a test")})
        assert result.returncode == 0
        assert json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]["model"]

    def test_garbage_input_allows(self) -> None:
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input="{",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert result.stdout == ""


class TestProcessFindsTheAgentDefinition:
    """The hook reads the definitions in the project and user folders."""

    @staticmethod
    def _env(home: Path, project: Path | None) -> dict:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        env["HOME"] = str(home)
        if project is not None:
            env["CLAUDE_PROJECT_DIR"] = str(project)
        return env

    @staticmethod
    def _payload(tmp_path: Path, cwd: Path | None = None) -> dict:
        payload = {
            "tool_name": "Agent",
            "tool_input": call(subagent_type="checker"),
            "scratchpad_dir": str(tmp_path / "scratch"),
        }
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return payload

    def _assert_left_alone(
        self, result: subprocess.CompletedProcess, tmp_path: Path
    ) -> None:
        assert result.returncode == 0
        assert result.stdout == ""
        assert not (tmp_path / "scratch" / "model-routing.jsonl").exists()

    def test_the_project_directory_of_the_session(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        _agent(project / ".claude" / "agents", "checker", SONNET_AGENT)
        result = _run(
            self._payload(tmp_path, cwd=tmp_path),
            self._env(tmp_path / "home", project),
        )
        self._assert_left_alone(result, tmp_path)

    def test_the_cwd_without_the_project_variable(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        _agent(project / ".claude" / "agents", "checker", SONNET_AGENT)
        result = _run(
            self._payload(tmp_path, cwd=project), self._env(tmp_path / "home", None)
        )
        self._assert_left_alone(result, tmp_path)

    def test_the_user_directory(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        _agent(home / ".claude" / "agents", "checker", SONNET_AGENT)
        result = _run(self._payload(tmp_path), self._env(home, tmp_path / "project"))
        self._assert_left_alone(result, tmp_path)

    def test_a_definition_with_no_model_is_routed(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        _agent(project / ".claude" / "agents", "checker", PLAIN_AGENT)
        result = _run(self._payload(tmp_path), self._env(tmp_path / "home", project))
        assert result.returncode == 0
        updated = json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]
        assert updated["model"] == SONNET
