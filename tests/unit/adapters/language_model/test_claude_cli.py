"""Test the claude-cli backend against a faked subprocess."""

import json
import subprocess
from pathlib import Path

import pytest

from ish.adapters.language_model import LANGUAGE_MODELS, _grounded, claude_cli
from ish.adapters.language_model._calls import (
    DEFAULT_READ_USD,
    CallOptions,
    write_trace,
)
from ish.adapters.language_model._prompts import load as load_prompts
from ish.adapters.language_model.claude_cli import (
    ClaudeCliLanguageModel,
    command,
    environment,
    usage_of,
)
from ish.application.ports.language_model import (
    Claim,
    LanguageModelError,
    Source,
    Verdicts,
)

PROMPTS = load_prompts()

SOURCES = [Source("1", "/d/a.adoc:1-9 A", "It starts at boot.")]


class Runner:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.stdout = json.dumps(
            {
                "is_error": False,
                "result": "{}",
                "structured_output": {
                    "covered": True,
                    "summary": {"text": "At boot.", "source_ids": ["1"]},
                    "sections": [],
                    "gaps": [],
                },
                "usage": {
                    "input_tokens": 2,
                    "cache_creation_input_tokens": 300,
                    "cache_read_input_tokens": 50,
                    "output_tokens": 40,
                },
            }
        )
        self.stderr = ""
        self.returncode = 0
        self.error: Exception | None = None
        # The replies of the next calls, one each, before stdout.
        self.replies: list[str] = []
        # Events a streamed call writes before its reply.
        self.events: list[dict] = []

    def __call__(self, args, **kwargs):
        if self.replies:
            self.stdout = self.replies.pop(0)
        self.calls.append(
            {"args": args, **kwargs, "cwd_existed": Path(kwargs["cwd"]).is_dir()}
        )
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(
            args, self.returncode, self.stdout, self.stderr
        )


class Streamed:
    """A claude that streams the next reply of a Runner, as a resumed call reads it."""

    def __init__(self, runner: Runner) -> None:
        self.runner = runner

    def __call__(self, args, **kwargs):
        import io

        runner = self.runner
        if runner.replies:
            runner.stdout = runner.replies.pop(0)
        events = [*runner.events, json.loads(runner.stdout) | {"type": "result"}]
        call = {"args": args, **kwargs, "input": ""}
        runner.calls.append(call)
        process = type("Process", (), {})()
        process.stdin = io.StringIO()
        close = process.stdin.close

        def closed() -> None:
            call["input"] = process.stdin.getvalue()
            close()

        process.stdin.close = closed
        process.stdout = iter(json.dumps(e) + "\n" for e in events)
        process.returncode = 0
        process.wait = lambda: 0
        process.poll = lambda: 0
        process.kill = lambda: None
        return process


@pytest.fixture()
def runner(monkeypatch) -> Runner:
    made = Runner()
    monkeypatch.setattr(claude_cli.subprocess, "run", made)
    monkeypatch.setattr(claude_cli.subprocess, "Popen", Streamed(made))
    monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    return made


class TestConfiguration:
    def test_the_registry_names_the_backend(self) -> None:
        assert LANGUAGE_MODELS["claude-cli"] is ClaudeCliLanguageModel

    def test_an_empty_model_runs_the_newest_sonnet(self, runner) -> None:
        assert ClaudeCliLanguageModel("").model_name == "sonnet"

    def test_a_missing_command_is_named(self, monkeypatch) -> None:
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: None)
        with pytest.raises(LanguageModelError, match="'claude' command"):
            ClaudeCliLanguageModel("sonnet")


class TestCommand:
    """The model reads the sources and nothing else."""

    def test_every_tool_server_and_settings_file_is_off(self) -> None:
        args = command("/usr/bin/claude", "sonnet", PROMPTS.answer, _grounded.SCHEMA)
        flags = dict(zip(args[1::1], args[2::1], strict=False))
        assert args[0] == "/usr/bin/claude"
        assert "--print" in args
        assert flags["--tools"] == ""
        assert flags["--setting-sources"] == ""
        assert "--strict-mcp-config" in args
        assert "--no-session-persistence" in args
        assert flags["--model"] == "sonnet"
        assert flags["--system-prompt"] == PROMPTS.answer
        assert flags["--output-format"] == "json"
        assert json.loads(flags["--json-schema"]) == _grounded.SCHEMA

    def test_the_question_goes_on_stdin_in_an_empty_directory(self, runner) -> None:
        reply = ClaudeCliLanguageModel("sonnet", timeout=5).answer("How?", SOURCES)
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "sonnet", PROMPTS.answer, _grounded.SCHEMA
        )
        assert call["input"] == _grounded.prompt("How?", SOURCES)
        assert call["timeout"] == 5
        assert call["cwd_existed"]
        assert call["env"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
        assert call["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert call["env"]["PATH"]
        assert not Path(call["cwd"]).exists()
        assert reply.covered
        assert reply.passages[0].source_ids == ("1",)
        assert (reply.input_tokens, reply.output_tokens) == (352, 40)


class TestReadingTheTree:
    """An answer may read the files of its tree, and of no other place.

    A model that saw only the chunks a search found wrote what those
    chunks implied. Reading the section around a source and following its
    references found what the chunks left out.
    """

    def test_the_tools_are_reads_scoped_to_the_working_directory(self) -> None:
        args = command("/usr/bin/claude", "sonnet", "S", {}, tools=True)
        at = args.index("--tools")
        assert args[at + 1] == "Read,Grep,Glob"
        allowed = args[
            args.index("--allowedTools") + 1 : args.index("--max-budget-usd")
        ]
        assert allowed == ["Read(./**)", "Grep(./**)", "Glob(./**)"]
        assert args[args.index("--max-budget-usd") + 1] == str(DEFAULT_READ_USD)

    def test_an_answer_runs_in_the_tree_with_the_tools_prompt(
        self, runner, tmp_path: Path
    ) -> None:
        model = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path)
        model.answer("How?", SOURCES)
        call = runner.calls[0]
        assert call["cwd"] == str(tmp_path)
        system = call["args"][call["args"].index("--system-prompt") + 1]
        assert system == f"{PROMPTS.answer}\n\n{PROMPTS.tools}"
        assert "Read,Grep,Glob" in call["args"]

    def test_the_rounds_of_reading_are_counted(self, runner, tmp_path: Path) -> None:
        """A reader of the answer sees whether the model read anything."""
        body = json.loads(runner.stdout) | {"num_turns": 5}
        runner.stdout = json.dumps(body)
        reading = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path)
        assert reading.answer("How?", SOURCES).reads == 3
        assert (
            ClaudeCliLanguageModel("sonnet", timeout=5).answer("How?", SOURCES).reads
            == 0
        )

    def test_the_cache_use_is_kept_apart(self, runner, tmp_path: Path, caplog) -> None:
        """Of 352 tokens in, claude wrote 300 to its cache and read 50 from it."""
        caplog.set_level("INFO", logger=claude_cli.__name__)
        model = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path)
        reply = model.answer("How?", SOURCES)
        assert reply.input_tokens == 352
        assert (reply.cache_write_tokens, reply.cache_read_tokens) == (300, 50)
        assert (
            "claude sonnet read 352 tokens in 1 requests: 2 uncached, 300 written "
            "to the cache, 50 read from it. It wrote 40, for $0.0000"
        ) in caplog.text

    def test_a_step_keeps_its_cache_use(self, runner, tmp_path: Path) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"covered": False, "passages": [], "search": []},
                "usage": {
                    "cache_creation_input_tokens": 7,
                    "cache_read_input_tokens": 3,
                },
            }
        )
        reply = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path).step(
            "q", SOURCES, [], 1
        )
        assert (reply.cache_write_tokens, reply.cache_read_tokens) == (7, 3)

    def test_a_step_reads_the_tree_too(self, runner, tmp_path: Path) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"covered": False, "passages": [], "search": []},
            }
        )
        ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path).step(
            "q", SOURCES, [], 1
        )
        assert runner.calls[0]["cwd"] == str(tmp_path)

    def test_a_check_reads_nothing_but_its_message(
        self, runner, tmp_path: Path
    ) -> None:
        """The judge reads a claim beside its quotes alone."""
        runner.stdout = json.dumps(
            {"is_error": False, "structured_output": {"verdicts": []}}
        )
        ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path).check([])
        call = runner.calls[0]
        assert call["cwd"] != str(tmp_path)
        assert call["args"][call["args"].index("--tools") + 1] == ""

    def test_the_tools_prompt_names_the_form_of_a_citation(self) -> None:
        assert '"path:first-last"' in PROMPTS.tools
        assert "Read, Grep, and Glob" in PROMPTS.tools


class TestFailures:
    def _fails(self, message: str) -> None:
        with pytest.raises(LanguageModelError, match=message):
            ClaudeCliLanguageModel("sonnet", timeout=5).answer("q", SOURCES)

    def test_not_logged_in(self, runner) -> None:
        runner.stdout = json.dumps(
            {"is_error": True, "result": "Not logged in · Please run /login"}
        )
        self._fails("Not logged in")

    def test_no_structured_output(self, runner) -> None:
        runner.stdout = json.dumps({"is_error": False, "result": "plain text"})
        self._fails("did not answer: plain text")

    def test_output_that_is_not_json(self, runner) -> None:
        runner.stdout, runner.stderr, runner.returncode = "", "boom", 1
        self._fails("exited 1 without a JSON reply: boom")

    def test_a_timeout(self, runner) -> None:
        runner.error = subprocess.TimeoutExpired("claude", 5)
        self._fails("within 5 s")

    def test_output_of_the_wrong_shape(self, runner) -> None:
        runner.stdout = json.dumps({"is_error": False, "structured_output": {"x": 1}})
        self._fails("did not reply in the JSON")


class TestSelect:
    def test_select_runs_the_select_prompt_and_schema(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"ids": ["2", "1"]},
                "usage": {"input_tokens": 500, "output_tokens": 8},
            }
        )
        selection = ClaudeCliLanguageModel("haiku", timeout=5).select("q", SOURCES, 1)
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "haiku", PROMPTS.select, _grounded.SELECT_SCHEMA
        )
        assert call["input"] == _grounded.select_prompt("q", SOURCES, 1)
        assert selection.ids == ("2",)
        assert (selection.input_tokens, selection.output_tokens) == (500, 8)

    def test_select_keeps_every_tool_off(self) -> None:
        args = command("/c", "m", PROMPTS.select, _grounded.SELECT_SCHEMA)
        assert args[args.index("--tools") + 1] == ""
        assert args[args.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in args


class TestEnvironment:
    """A server keeps secrets in its environment, and a call gets none."""

    def test_only_the_allowed_names_pass(self) -> None:
        env = claude_cli.environment(
            {
                "PATH": "/usr/bin",
                "HOME": "/home/u",
                "HTTPS_PROXY": "http://proxy.example.com:8080",
                "ISH_MCP_TOKEN": "secret-EXAMPLE",
                "ANTHROPIC_API_KEY": "sk-ant-EXAMPLE",
                "AWS_SECRET_ACCESS_KEY": "EXAMPLE",
            }
        )
        assert env == {
            "PATH": "/usr/bin",
            "HOME": "/home/u",
            "HTTPS_PROXY": "http://proxy.example.com:8080",
            **claude_cli.NO_MEMORY,
            **claude_cli.CACHE_VARIABLES["5m"],
        }

    def test_a_call_gets_no_secret_of_the_server(self, runner, monkeypatch) -> None:
        monkeypatch.setenv("ISH_MCP_TOKEN", "secret-EXAMPLE")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-EXAMPLE")
        ClaudeCliLanguageModel("sonnet", timeout=5).answer("q", SOURCES)
        env = runner.calls[0]["env"]
        assert "ISH_MCP_TOKEN" not in env
        assert "ANTHROPIC_API_KEY" not in env
        assert not any(name.startswith("ISH_") for name in env)


class TestStep:
    def test_step_runs_the_step_prompt_and_schema(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {
                    "covered": False,
                    "passages": [],
                    "search": ["where is it handled"],
                },
                "usage": {"input_tokens": 70, "output_tokens": 6},
            }
        )
        reply = ClaudeCliLanguageModel("haiku", timeout=5).step("q", SOURCES, [], 2)
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "haiku", PROMPTS.step, _grounded.STEP_SCHEMA
        )
        assert call["input"] == _grounded.step_prompt("q", SOURCES, [], 2)
        assert reply.searches == ("where is it handled",)

    def test_step_sends_the_notes_of_ish(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"covered": False, "passages": [], "search": []},
            }
        )
        model = ClaudeCliLanguageModel("haiku", timeout=5)
        model.step("q", SOURCES, [], 0, notes=("Fix the claim.",))
        assert runner.calls[0]["input"] == _grounded.step_prompt(
            "q", SOURCES, [], 0, ("Fix the claim.",)
        )


class TestCheck:
    def test_check_runs_the_check_prompt_and_schema(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {
                    "verdicts": [{"id": "1", "verdict": "unsupported"}]
                },
                "usage": {"input_tokens": 50, "output_tokens": 4},
                "total_cost_usd": 0.003,
            }
        )
        claims = [Claim("1", "It reads a queue.", ("It starts at boot.",))]
        verdicts = ClaudeCliLanguageModel("haiku", timeout=5).check(claims)
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "haiku", PROMPTS.check, _grounded.CHECK_SCHEMA
        )
        assert call["input"] == _grounded.check_prompt(claims)
        assert verdicts == Verdicts(("unsupported",), 50, 4, 0.003)


class TestTitle:
    def test_title_runs_the_title_prompt_and_schema(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"title": "Watchdog\nreset"},
                "usage": {"input_tokens": 60, "output_tokens": 4},
                "total_cost_usd": 0.0002,
            }
        )
        title = ClaudeCliLanguageModel("haiku", timeout=5).title("Q: w\nA: x")
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "haiku", PROMPTS.title, _grounded.TITLE_SCHEMA
        )
        assert call["input"] == _grounded.title_prompt("Q: w\nA: x")
        assert (title.text, title.input_tokens, title.cost_usd) == (
            "Watchdog reset",
            60,
            0.0002,
        )


class TestQuery:
    def test_query_runs_the_query_prompt_and_schema(self, runner) -> None:
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"query": "watchdog reset"},
                "usage": {"input_tokens": 90, "output_tokens": 5},
                "total_cost_usd": 0.0003,
            }
        )
        query = ClaudeCliLanguageModel("haiku", timeout=5).query("and it?", "Q: w")
        call = runner.calls[0]
        assert call["args"] == command(
            "/usr/bin/claude", "haiku", PROMPTS.query, _grounded.QUERY_SCHEMA
        )
        assert call["input"] == _grounded.query_prompt("and it?", "Q: w")
        assert (query.text, query.input_tokens, query.cost_usd) == (
            "watchdog reset",
            90,
            0.0003,
        )


class TestCost:
    """claude says what each call would cost at the prices of the API."""

    def test_each_kind_of_call_keeps_the_cost(self, runner) -> None:
        body = json.loads(runner.stdout)
        runner.stdout = json.dumps({**body, "total_cost_usd": 0.0123})
        model = ClaudeCliLanguageModel("sonnet", timeout=5)
        assert model.answer("q", SOURCES).cost_usd == 0.0123
        assert model.step("q", SOURCES, [], 0).cost_usd == 0.0123
        runner.stdout = json.dumps(
            {
                "is_error": False,
                "structured_output": {"ids": ["1"]},
                "total_cost_usd": 0.002,
            }
        )
        assert model.select("q", SOURCES, 1).cost_usd == 0.002

    def test_a_reply_with_no_cost_costs_nothing_known(self, runner) -> None:
        assert (
            ClaudeCliLanguageModel("sonnet", timeout=5).answer("q", SOURCES).cost_usd
            == 0.0
        )


def _events(structured: dict, result: dict | None = None) -> list[str]:
    """Return the lines claude writes when it streams *structured*."""
    text = json.dumps(structured)
    lines = ["Warning: no stdin data received in 3s.\n"]
    lines.append(
        json.dumps({"type": "stream_event", "event": {"type": "message_start"}})
    )
    for start in range(0, len(text), 9):
        delta = {"type": "input_json_delta", "partial_json": text[start : start + 9]}
        lines.append(
            json.dumps(
                {
                    "type": "stream_event",
                    "event": {"type": "content_block_delta", "delta": delta},
                }
            )
        )
    lines.append(
        json.dumps({"type": "stream_event", "event": {"type": "message_stop"}})
    )
    lines.append('["not", "an", "event"]')
    if result is not None:
        lines.append(json.dumps(result))
    return [line if line.endswith("\n") else line + "\n" for line in lines]


class Process:
    """A claude that writes its stream, and records how it was run and stopped."""

    def __init__(
        self, lines: list[str], returncode: int = 0, stops: bool = True
    ) -> None:
        import io

        self.stdin = io.StringIO()
        self.stdout = iter(lines)
        self.lines = lines
        self.returncode: int | None = None
        self._final = returncode
        self._stops = stops
        self.killed = False
        self.args: list[str] = []
        self.written = ""

    def __call__(self, args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        errors = kwargs["stderr"]
        errors.write("claude broke")
        errors.flush()
        original = self.stdin.close

        def close() -> None:
            self.written = self.stdin.getvalue()
            original()

        self.stdin.close = close
        return self

    def wait(self) -> int:
        if self._stops:
            self.returncode = self._final
        return self.returncode or 0

    def poll(self):
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


STRUCTURED = {
    "covered": True,
    "summary": {"text": "At boot.", "source_ids": ["1"]},
    "sections": [
        {
            "heading": "",
            "style": "prose",
            "passages": [{"text": "It starts at boot.", "source_ids": ["1"]}],
            "columns": [],
            "rows": [],
        }
    ],
    "gaps": [],
    "terms": [],
}
RESULT = {
    "type": "result",
    "is_error": False,
    "structured_output": STRUCTURED,
    "usage": {"input_tokens": 5, "output_tokens": 30},
    "total_cost_usd": 0.004,
}


class TestStreaming:
    """A reader gets each block as claude writes it, and the reply at its end."""

    @pytest.fixture()
    def process(self, monkeypatch) -> Process:
        made = Process(_events(STRUCTURED, RESULT))
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        return made

    def test_each_block_streams_and_the_reply_is_the_whole(self, process) -> None:
        blocks: list = []
        reply = ClaudeCliLanguageModel("sonnet", timeout=5).answer(
            "q", SOURCES, on_block=blocks.append
        )
        assert tuple(blocks) == reply.blocks
        assert [b.kind for b in blocks] == ["summary", "prose"]
        assert (reply.input_tokens, reply.output_tokens, reply.cost_usd) == (
            5,
            30,
            0.004,
        )
        assert process.args == command(
            "/usr/bin/claude", "sonnet", PROMPTS.answer, _grounded.SCHEMA, stream=True
        )
        assert process.written == _grounded.prompt("q", SOURCES)
        assert not process.killed

    def test_a_step_streams_as_an_answer_does(self, process) -> None:
        blocks: list = []
        ClaudeCliLanguageModel("sonnet", timeout=5).step(
            "q", SOURCES, [], 0, on_block=blocks.append
        )
        assert [b.kind for b in blocks] == ["summary", "prose"]

    def test_a_streamed_answer_reads_the_tree(self, process, tmp_path: Path) -> None:
        ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path).answer(
            "q", SOURCES, on_block=lambda block: None
        )
        assert "Read,Grep,Glob" in process.args

    def test_the_stream_arguments(self) -> None:
        args = command("/c", "m", "s", {}, stream=True)
        at = args.index("--output-format")
        assert args[at + 1 : at + 4] == [
            "stream-json",
            "--verbose",
            "--include-partial-messages",
        ]

    def test_a_stream_with_no_reply_says_what_claude_wrote(self, monkeypatch) -> None:
        made = Process(_events(STRUCTURED), returncode=1)
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        with pytest.raises(
            LanguageModelError, match="exited 1 without a JSON reply: claude broke"
        ):
            ClaudeCliLanguageModel("sonnet", timeout=5).answer(
                "q", SOURCES, on_block=print
            )

    def test_a_reply_that_is_an_error_is_one(self, monkeypatch) -> None:
        failed = {"type": "result", "is_error": True, "result": "You've hit your limit"}
        made = Process(_events(STRUCTURED, failed))
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        with pytest.raises(LanguageModelError, match="You've hit your limit"):
            ClaudeCliLanguageModel("sonnet", timeout=5).answer(
                "q", SOURCES, on_block=print
            )

    def test_a_call_past_its_time_is_stopped(self, monkeypatch) -> None:
        made = Process([], stops=False)
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")

        class Now:
            """A timer that fires at once, as if the call took too long."""

            def __init__(self, seconds, call, args) -> None:
                self.call, self.args = call, args

            def start(self) -> None:
                self.call(*self.args)

            def cancel(self) -> None:
                pass

        monkeypatch.setattr(claude_cli.threading, "Timer", Now)
        with pytest.raises(LanguageModelError, match="did not answer within 5 s"):
            ClaudeCliLanguageModel("sonnet", timeout=5).answer(
                "q", SOURCES, on_block=print
            )
        assert made.killed

    def test_a_reader_that_stops_stops_claude(self, monkeypatch) -> None:
        made = Process(_events(STRUCTURED, RESULT), stops=False)
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")

        def stop(block) -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            ClaudeCliLanguageModel("sonnet", timeout=5).answer(
                "q", SOURCES, on_block=stop
            )
        assert made.killed


class TestCallOptions:
    """The settings of a call reach claude as variables and flags."""

    @pytest.mark.parametrize(
        ("cache", "set_", "unset"),
        [
            ("5m", "FORCE_PROMPT_CACHING_5M", "DISABLE_PROMPT_CACHING"),
            ("off", "DISABLE_PROMPT_CACHING", "FORCE_PROMPT_CACHING_5M"),
        ],
    )
    def test_the_cache_is_a_variable(self, cache, set_, unset) -> None:
        env = environment({"PATH": "/bin"}, cache)
        assert env[set_] == "1" and unset not in env

    def test_an_hour_is_what_claude_does_unasked(self) -> None:
        env = environment({"PATH": "/bin", "FORCE_PROMPT_CACHING_5M": "1"}, "1h")
        assert "FORCE_PROMPT_CACHING_5M" not in env
        assert "DISABLE_PROMPT_CACHING" not in env

    def test_a_call_caches_for_five_minutes_unless_told(self, runner) -> None:
        ClaudeCliLanguageModel("sonnet", timeout=5).answer("How?", SOURCES)
        assert runner.calls[0]["env"]["FORCE_PROMPT_CACHING_5M"] == "1"

    def test_a_call_takes_its_cache_and_its_cost_of_reading(
        self, runner, tmp_path: Path
    ) -> None:
        options = CallOptions(prompt_cache="off", read_usd=0.25)
        model = ClaudeCliLanguageModel(
            "sonnet", timeout=5, tree=tmp_path, options=options
        )
        model.answer("How?", SOURCES)
        call = runner.calls[0]
        assert call["env"]["DISABLE_PROMPT_CACHING"] == "1"
        assert call["args"][call["args"].index("--max-budget-usd") + 1] == "0.25"

    def test_an_unknown_cache_is_refused(self) -> None:
        with pytest.raises(LanguageModelError, match="prompt_cache 'forever'"):
            CallOptions(prompt_cache="forever")


class TestTrace:
    """A trace lets a reader follow the data of an answer call by call."""

    def test_each_call_leaves_one_file(self, runner, tmp_path: Path) -> None:
        trace = tmp_path / "trace"
        model = ClaudeCliLanguageModel(
            "sonnet", timeout=5, tree=tmp_path, options=CallOptions(trace=trace)
        )
        model.answer("How?", SOURCES)
        runner.stdout = json.dumps(
            {"is_error": False, "structured_output": {"verdicts": []}}
        )
        model.check([])
        first, second = sorted(trace.iterdir())
        assert (first.name, second.name) == ("001-answer.json", "002-check.json")
        record = json.loads(first.read_text())
        assert (record["kind"], record["model"], record["tools"]) == (
            "answer",
            "sonnet",
            True,
        )
        assert record["tree"] == str(tmp_path)
        assert "Question: How?" in record["prompt"]
        assert record["system"].endswith(PROMPTS.tools)
        assert record["schema"] == _grounded.SCHEMA
        assert record["usage"] == {
            "uncached": 2,
            "written": 300,
            "cached": 50,
            "wrote": 40,
        }
        assert record["reply"]["covered"] is True and record["error"] == ""
        assert json.loads(second.read_text())["tree"] == ""

    def test_a_call_that_fails_is_traced_too(self, runner, tmp_path: Path) -> None:
        runner.stdout = json.dumps({"is_error": True, "result": "limit"})
        model = ClaudeCliLanguageModel(
            "sonnet", timeout=5, options=CallOptions(trace=tmp_path)
        )
        with pytest.raises(LanguageModelError, match="limit"):
            model.answer("How?", SOURCES)
        record = json.loads((tmp_path / "001-answer.json").read_text())
        assert (record["error"], record["reply"]) == ("limit", None)

    def test_a_name_that_is_taken_is_passed_over(self, tmp_path: Path) -> None:
        (tmp_path / "002-check.json").write_text("{}")
        assert write_trace(tmp_path, "check", {}).name == "003-check.json"

    def test_usage_that_is_not_a_table(self) -> None:
        used = usage_of({"usage": "none", "num_turns": 3})
        assert (used.read, used.requests) == (0, 3)


class TestEffort:
    """Each kind of call asks for the effort its setting names."""

    def _args(self, runner, kind: str, options: CallOptions) -> list[str]:
        model = ClaudeCliLanguageModel("sonnet", timeout=5, options=options)
        if kind == "check":
            runner.stdout = json.dumps(
                {"is_error": False, "structured_output": {"verdicts": []}}
            )
            model.check([])
        elif kind == "select":
            runner.stdout = json.dumps(
                {"is_error": False, "structured_output": {"ids": []}}
            )
            model.select("q", SOURCES, 1)
        else:
            model.answer("q", SOURCES)
        return runner.calls[-1]["args"]

    @pytest.mark.parametrize(
        ("kind", "effort"), [("answer", "high"), ("check", "low"), ("select", "max")]
    )
    def test_the_effort_of_each_kind(self, runner, kind, effort) -> None:
        options = CallOptions(
            answer_effort="high", check_effort="low", rerank_effort="max"
        )
        args = self._args(runner, kind, options)
        assert args[args.index("--effort") + 1] == effort

    def test_no_effort_asks_for_none(self, runner) -> None:
        assert "--effort" not in self._args(runner, "answer", CallOptions())

    def test_a_fallback_model(self, runner) -> None:
        args = self._args(runner, "answer", CallOptions(fallback_model="haiku"))
        assert args[args.index("--fallback-model") + 1] == "haiku"
        assert "--fallback-model" not in self._args(runner, "answer", CallOptions())

    def test_an_unknown_effort_is_refused(self) -> None:
        with pytest.raises(LanguageModelError, match="check_effort 'huge'"):
            CallOptions(check_effort="huge")

    def test_the_effort_and_the_fallback_are_traced(self, runner, tmp_path) -> None:
        options = CallOptions(trace=tmp_path, answer_effort="low", fallback_model="h")
        ClaudeCliLanguageModel("sonnet", timeout=5, options=options).answer(
            "q", SOURCES
        )
        record = json.loads((tmp_path / "001-answer.json").read_text())
        assert (record["effort"], record["fallback_model"]) == ("low", "h")


class TestCommandAndTimeout:
    def test_the_command_is_found_by_its_setting(self, runner, monkeypatch) -> None:
        looked: list[str] = []

        def which(name: str) -> str:
            looked.append(name)
            return f"/opt/{name}"

        monkeypatch.setattr(claude_cli.shutil, "which", which)
        options = CallOptions(claude="claude-beta")
        ClaudeCliLanguageModel("sonnet", timeout=5, options=options).answer(
            "q", SOURCES
        )
        assert looked == ["claude-beta"]
        assert runner.calls[0]["args"][0] == "/opt/claude-beta"

    def test_a_missing_command_is_named_by_its_setting(self, monkeypatch) -> None:
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: None)
        with pytest.raises(LanguageModelError, match="'claude-beta' command"):
            ClaudeCliLanguageModel("sonnet", options=CallOptions(claude="claude-beta"))

    def test_the_timeout_of_the_options_wins(self, runner) -> None:
        options = CallOptions(timeout=42)
        ClaudeCliLanguageModel("sonnet", timeout=5, options=options).answer(
            "q", SOURCES
        )
        assert runner.calls[0]["timeout"] == 42


class TestReadsLeaveOutTheReplyRound:
    """The reply that the schema fixes takes two requests of every call.

    A rerank with no tool reported 2 requests, so a call that read no file
    counted one round of reading, and an answer of four turns that read
    the tree once counted five.
    """

    @pytest.mark.parametrize(("requests", "reads"), [(1, 0), (2, 0), (3, 1), (6, 4)])
    def test_the_reply_round_is_no_reading(
        self, runner, tmp_path: Path, requests, reads
    ) -> None:
        runner.stdout = json.dumps(json.loads(runner.stdout) | {"num_turns": requests})
        model = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path)
        assert model.answer("How?", SOURCES).reads == reads


STEP = {"covered": False, "passages": [], "search": ["more"]}
FIRST = Source("1", "/d/a.adoc:1-9 A", "It starts at boot.")
SECOND = Source("2", "/d/b.adoc:1-5 B", "A reset clears it.")


def _sessions(runner: Runner, *ids: str) -> None:
    """Give each next call of claude the next session id, as claude gives them."""
    runner.replies = [
        json.dumps(
            {
                "is_error": False,
                "structured_output": STEP,
                "session_id": session,
                "usage": {"input_tokens": 1},
            }
        )
        for session in ids
    ]


class TestResume:
    """A later call of a conversation reads what the call before wrote, from the cache.

    Each turn of an answer was a new call that sent every source again,
    and claude wrote all of it to the cache at a price above an uncached
    token. Only the instructions and the tool definitions were read back.
    """

    @pytest.fixture()
    def config(self, tmp_path: Path, monkeypatch) -> Path:
        home = tmp_path / "claude"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
        return home

    def _model(
        self, tmp_path: Path, tree: bool = True, **options
    ) -> ClaudeCliLanguageModel:
        where = tmp_path / "tree"
        where.mkdir(exist_ok=True)
        return ClaudeCliLanguageModel(
            "sonnet",
            timeout=5,
            tree=where if tree else None,
            options=CallOptions(resume=True, **options),
        )

    def _file(self, config: Path, session: str) -> Path:
        path = config / "projects" / "-tree" / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        return path

    def test_a_later_turn_resumes_and_sends_only_what_is_new(
        self, runner, tmp_path, config
    ) -> None:
        _sessions(runner, "s1", "s1")
        model = self._model(tmp_path)
        model.step("How?", [FIRST], [], 2, conversation="c")
        model.step("How?", [FIRST, SECOND], ["more"], 1, conversation="c")
        first, second = (c["args"] for c in runner.calls)
        assert "--no-session-persistence" not in first and "--resume" not in first
        assert second[second.index("--resume") + 1] == "s1"
        sent = runner.calls[1]["input"]
        assert "A reset clears it." in sent and "It starts at boot." not in sent
        assert "Question: How?" in sent and "- more" in sent

    def test_the_sources_of_a_follow_up_come_in_any_order(
        self, runner, tmp_path, config
    ) -> None:
        """A chat searches again, and the search orders what it finds its own way."""
        _sessions(runner, "s1", "s1")
        model = self._model(tmp_path)
        model.step("How?", [FIRST], [], 2, conversation="c")
        model.step("Why?", [SECOND, FIRST], [], 1, conversation="c")
        sent = runner.calls[1]["input"]
        assert "--resume" in runner.calls[1]["args"]
        assert "A reset clears it." in sent and "It starts at boot." not in sent

    def test_a_call_with_no_conversation_starts_fresh(
        self, runner, tmp_path, config
    ) -> None:
        """A question asked again in one process got the session of the first answer."""
        _sessions(runner, "s1", "s2")
        model = self._model(tmp_path)
        model.step("How?", [FIRST], [], 0)
        model.step("How?", [FIRST], [], 0)
        for call in runner.calls:
            assert "--no-session-persistence" in call["args"]
            assert "--resume" not in call["args"]

    def test_a_changed_source_starts_again(self, runner, tmp_path, config) -> None:
        _sessions(runner, "s1", "s2")
        old = self._file(config, "s1")
        model = self._model(tmp_path)
        model.step("How?", [FIRST], [], 2, conversation="c")
        changed = Source("1", FIRST.title, "It starts later.")
        model.step("How?", [changed, SECOND], [], 1, conversation="c")
        assert "--resume" not in runner.calls[1]["args"]
        assert "It starts later." in runner.calls[1]["input"]
        assert not old.exists()

    def test_a_call_of_another_kind_starts_again(
        self, runner, tmp_path, config
    ) -> None:
        """An answer and a turn have their own instructions."""
        _sessions(runner, "s1", "s2")
        runner.replies[0] = json.dumps(json.loads(runner.stdout) | {"session_id": "s1"})
        model = self._model(tmp_path)
        model.answer("How?", [FIRST], conversation="c")
        model.step("How?", [FIRST], [], 0, conversation="c")
        assert "--resume" not in runner.calls[1]["args"]

    def test_another_conversation_is_apart(self, runner, tmp_path, config) -> None:
        _sessions(runner, "a", "b", "a")
        model = self._model(tmp_path)
        model.step("How?", [FIRST], [], 2, conversation="one")
        model.step("How?", [FIRST], [], 2, conversation="two")
        model.step("How?", [FIRST], [], 1, conversation="one")
        assert "--resume" not in runner.calls[1]["args"]
        third = runner.calls[2]["args"]
        assert third[third.index("--resume") + 1] == "a"

    def test_a_call_that_reads_no_file_resumes_in_one_directory(
        self, runner, tmp_path, config
    ) -> None:
        """claude finds a session by the directory it ran in."""
        answer = json.loads(runner.stdout)
        runner.replies = [json.dumps(answer | {"session_id": "s1"})] * 2
        model = self._model(tmp_path, tree=False)
        model.answer("How?", [FIRST], conversation="chat")
        model.answer("And then?", [FIRST, SECOND], conversation="chat")
        first, second = runner.calls
        assert first["cwd"] == second["cwd"]
        assert "--resume" in second["args"] and "--tools" in second["args"]
        assert second["args"][second["args"].index("--tools") + 1] == ""
        model.forget()
        assert not Path(first["cwd"]).exists()

    def test_the_oldest_conversation_goes_past_the_limit(
        self, runner, tmp_path, config
    ) -> None:
        ids = [f"s{n}" for n in range(claude_cli.MAX_CONVERSATIONS + 1)]
        _sessions(runner, *ids)
        files = [self._file(config, session) for session in ids]
        model = self._model(tmp_path)
        for n in range(len(ids)):
            model.step("How?", [FIRST], [], 1, conversation=f"c{n}")
        assert not files[0].exists() and all(f.exists() for f in files[1:])
        model.forget()
        assert not any(f.exists() for f in files)

    def test_no_resume_without_the_setting(self, runner, tmp_path) -> None:
        _sessions(runner, "s1", "s2")
        plain = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tmp_path)
        plain.step("How?", [FIRST], [], 1, conversation="c")
        plain.step("How?", [FIRST, SECOND], [], 0, conversation="c")
        for call in runner.calls:
            assert "--no-session-persistence" in call["args"]
            assert "--resume" not in call["args"]

    def test_a_kept_session_compacts_at_its_size(
        self, runner, tmp_path, config
    ) -> None:
        _sessions(runner, "s1", "s1", "s2")
        model = self._model(tmp_path, autocompact=100_000)
        model.step("How?", [FIRST], [], 1, conversation="c")
        model.step("How?", [FIRST], [], 0, conversation="c")
        model.step("How?", [FIRST], [], 0)
        kept, resumed, alone = (c["args"] for c in runner.calls)
        assert kept[kept.index("--autocompact") + 1] == "100000"
        assert "--autocompact" in resumed and "--autocompact" not in alone

    def test_the_trace_names_the_session_it_resumed(
        self, runner, tmp_path, config
    ) -> None:
        _sessions(runner, "s1", "s1")
        model = self._model(tmp_path, trace=tmp_path / "trace")
        model.step("How?", [FIRST], [], 2, conversation="c")
        model.step("How?", [FIRST, SECOND], [], 1, conversation="c")
        records = [
            json.loads(p.read_text()) for p in sorted((tmp_path / "trace").iterdir())
        ]
        assert [r["resumed"] for r in records] == ["", "s1"]

    def test_the_session_files_are_found_under_the_config(self, tmp_path) -> None:
        path = tmp_path / "projects" / "-x" / "s9.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        assert claude_cli.session_files("s9", {"CLAUDE_CONFIG_DIR": str(tmp_path)}) == [
            path
        ]
        assert claude_cli.session_files("s9", {}) == sorted(
            (Path.home() / ".claude" / "projects").glob("*/s9.jsonl")
        )

    def test_a_streamed_turn_keeps_its_session(self, monkeypatch, tmp_path) -> None:
        made = Process(_events(STRUCTURED, RESULT | {"session_id": "s1"}))
        monkeypatch.setattr(claude_cli.subprocess, "Popen", made)
        monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        model = self._model(tmp_path)
        model.step(
            "How?", [FIRST], [], 0, on_block=lambda block: None, conversation="c"
        )
        assert "--no-session-persistence" not in made.args


class TestAResumedCallCostsItsOwnPart:
    """claude reports the cost of the whole session on a resumed call.

    Summed over the turns, the cost of each earlier turn counted again on
    every turn after it, and an answer that cost $0.107 reported $0.206.
    """

    def test_each_turn_reports_its_own_cost(
        self, runner, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
        totals = [0.0135, 0.0201, 0.0652]
        runner.replies = [
            json.dumps(
                {
                    "is_error": False,
                    "structured_output": STEP,
                    "session_id": "s1",
                    "total_cost_usd": total,
                }
            )
            for total in totals
        ]
        tree = tmp_path / "tree"
        tree.mkdir()
        options = CallOptions(resume=True, trace=tmp_path / "trace")
        model = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tree, options=options)
        costs = [
            model.step("How?", [FIRST], [], 2, conversation="c").cost_usd,
            model.step("How?", [FIRST, SECOND], [], 1, conversation="c").cost_usd,
            model.step("How?", [FIRST, SECOND], [], 0, conversation="c").cost_usd,
        ]
        assert costs == pytest.approx([0.0135, 0.0066, 0.0451])
        last = json.loads(sorted((tmp_path / "trace").iterdir())[-1].read_text())
        assert last["cost_usd"] == pytest.approx(0.0451)
        assert last["session_cost_usd"] == 0.0652


class TestACompactedSessionGetsItsSourcesAgain:
    """After a compaction a session holds a summary, not the sources it was sent.

    Sent only what was new, a later call would answer from the summary of
    an old source, whose words the model no longer sees.
    """

    def test_the_sources_go_again_after_a_compaction(
        self, runner, tmp_path, monkeypatch, caplog
    ) -> None:
        caplog.set_level("INFO", logger=claude_cli.__name__)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
        _sessions(runner, "s1", "s1", "s1")
        tree = tmp_path / "tree"
        tree.mkdir()
        options = CallOptions(resume=True, trace=tmp_path / "trace")
        model = ClaudeCliLanguageModel("sonnet", timeout=5, tree=tree, options=options)
        model.step("How?", [FIRST], [], 2, conversation="c")
        runner.events = [
            {"type": "system", "subtype": "status", "status": "compacting"},
            {"type": "system", "subtype": "status", "compact_result": "success"},
        ]
        model.step("How?", [FIRST, SECOND], [], 1, conversation="c")
        runner.events = []
        model.step("How?", [FIRST, SECOND], [], 0, conversation="c")
        assert "It starts at boot." not in runner.calls[1]["input"]
        # claude compacts before it sends the message of a call. The
        # summary took the place of FIRST, and SECOND came after it.
        third = runner.calls[2]["input"]
        assert "It starts at boot." in third and "A reset clears it." not in third
        assert "compacted the session" in caplog.text
        records = [
            json.loads(p.read_text()) for p in sorted((tmp_path / "trace").iterdir())
        ]
        assert [r["compacted"] for r in records] == [False, True, False]

    def test_a_failed_compaction_keeps_what_the_session_holds(self) -> None:
        failed = {"type": "system", "subtype": "status", "compact_result": "failed"}
        assert claude_cli._compacted(failed) is False
