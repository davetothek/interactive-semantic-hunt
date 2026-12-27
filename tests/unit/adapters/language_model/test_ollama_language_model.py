"""Test the Ollama language model against a faked HTTP layer."""

import io
import json
import urllib.error

import pytest

from ish.adapters import _http
from ish.adapters.language_model import LANGUAGE_MODELS, _grounded
from ish.adapters.language_model._prompts import load as load_prompts
from ish.adapters.language_model.ollama import OllamaLanguageModel
from ish.application.ports.language_model import (
    Claim,
    LanguageModelError,
    Source,
    Verdicts,
)

PROMPTS = load_prompts()

SOURCES = [Source("1", "/d/a.adoc:1-9 A", "It starts at boot.")]


def _response(payload: dict | bytes):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return _Resp(data)


class Recorder:
    def __init__(self) -> None:
        self.requests: list = []
        self.reply: dict | bytes = {
            "message": {
                "content": json.dumps(
                    {
                        "covered": True,
                        "summary": {"text": "", "source_ids": []},
                        "sections": [
                            {
                                "heading": "",
                                "style": "prose",
                                "passages": [{"text": "At boot.", "source_ids": ["1"]}],
                                "columns": [],
                                "rows": [],
                            }
                        ],
                        "gaps": [],
                    }
                )
            },
            "prompt_eval_count": 80,
            "eval_count": 9,
        }
        self.error: Exception | None = None

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return _response(self.reply)


@pytest.fixture()
def recorder(monkeypatch) -> Recorder:
    rec = Recorder()
    monkeypatch.setattr(_http, "open_request", rec)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    return rec


def _model(**kwargs) -> OllamaLanguageModel:
    return OllamaLanguageModel("qwen3:8b", timeout=5, **kwargs)


class TestConfiguration:
    def test_the_registry_names_the_backend(self) -> None:
        assert LANGUAGE_MODELS["ollama"] is OllamaLanguageModel

    def test_no_model_is_chosen_for_the_operator(self) -> None:
        with pytest.raises(LanguageModelError, match="answer_model"):
            OllamaLanguageModel("")

    @pytest.mark.parametrize(
        "host", ["localhost:11434", "http://127.0.0.1:11434", "http://[::1]:11434"]
    )
    def test_a_local_host_is_accepted(self, host) -> None:
        assert _model(host=host).host.startswith("http://")

    @pytest.mark.parametrize("host", ["http://gpu.example.com:11434", "10.0.0.5:11434"])
    def test_a_host_elsewhere_is_refused(self, host) -> None:
        with pytest.raises(LanguageModelError, match="only sends text to this machine"):
            _model(host=host)

    def test_ollama_host_elsewhere_is_refused(self, monkeypatch) -> None:
        monkeypatch.setenv("OLLAMA_HOST", "gpu.example.com:11434")
        with pytest.raises(LanguageModelError, match="gpu.example.com"):
            OllamaLanguageModel("qwen3:8b")

    def test_a_refused_host_shows_no_secret(self) -> None:
        """The model is built with no request, so `ish doctor` sees it too."""
        said = "http://gpu.example: the address is not valid"
        with pytest.raises(LanguageModelError, match=said) as caught:
            _model(host="bob:hunter2@gpu.example?key=hunter2")
        assert "hunter2" not in str(caught.value)

    def test_the_default_host_is_local(self, recorder) -> None:
        assert OllamaLanguageModel("qwen3:8b").host == "http://localhost:11434"


class TestAnswer:
    def test_the_request_fixes_the_schema_and_the_prompt(self, recorder) -> None:
        reply = _model().answer("How?", SOURCES)
        request, timeout = recorder.requests[0]
        body = json.loads(request.data)
        assert request.full_url == "http://localhost:11434/api/chat"
        assert timeout == 5
        assert body["format"] == _grounded.SCHEMA
        assert body["stream"] is False
        assert body["messages"][0] == {
            "role": "system",
            "content": PROMPTS.answer,
        }
        assert body["messages"][1]["content"] == _grounded.prompt("How?", SOURCES)
        assert reply.covered
        assert reply.passages[0].source_ids == ("1",)
        assert (reply.input_tokens, reply.output_tokens) == (80, 9)

    def test_the_window_holds_a_full_answer_budget(self, recorder) -> None:
        """Ollama drops what does not fit its window, with no signal."""
        from ish.adapters.language_model.ollama import CONTEXT_TOKENS
        from ish.application.answer import DEFAULT_BUDGET_CHARS

        _model().answer("q", SOURCES)
        body = json.loads(recorder.requests[0][0].data)
        assert body["options"]["num_ctx"] == CONTEXT_TOKENS
        # Four characters a token, and room left for the prompt and reply.
        assert CONTEXT_TOKENS > DEFAULT_BUDGET_CHARS // 4 + 4_000

    def test_an_empty_reply_is_an_error(self, recorder) -> None:
        recorder.reply = {}
        with pytest.raises(LanguageModelError, match="did not reply in the JSON"):
            _model().answer("q", SOURCES)


class TestFailures:
    def _fails(self, recorder, error, message) -> None:
        recorder.error = error
        with pytest.raises(LanguageModelError, match=message):
            _model().answer("q", SOURCES)
        assert len(recorder.requests) == 1

    def test_a_timeout(self, recorder) -> None:
        self._fails(recorder, TimeoutError(), "within 5 s")

    def test_a_missing_model_says_how_to_pull_it(self, recorder) -> None:
        error = urllib.error.HTTPError("u", 404, "nf", None, io.BytesIO(b"not found"))
        self._fails(recorder, error, "ollama pull qwen3:8b")

    def test_a_refusal_shows_the_reason_and_not_the_json(self, recorder) -> None:
        body = io.BytesIO(b'{"error":"model \\"qwen3:8b\\" not found"}')
        error = urllib.error.HTTPError("u", 404, "nf", None, body)
        self._fails(
            recorder,
            error,
            r'^Ollama refused the request \(404\): model "qwen3:8b" not found\. '
            r"Pull it with 'ollama pull qwen3:8b'\.$",
        )

    def test_another_refusal_shows_the_detail(self, recorder) -> None:
        error = urllib.error.HTTPError("u", 500, "e", None, io.BytesIO(b"boom"))
        self._fails(recorder, error, r"\(500\): boom\.$")

    def test_an_unreachable_daemon(self, recorder) -> None:
        self._fails(recorder, urllib.error.URLError("refused"), "refused")

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (TimeoutError(), "did not answer within"),
            (urllib.error.URLError("refused"), "Cannot reach Ollama at"),
            (None, "reply that is not JSON"),
        ],
    )
    def test_each_message_shows_the_address_through_shown_url(
        self, recorder, error, message
    ) -> None:
        """This path can work, and ``shown_url()`` reads it as a password."""
        recorder.error = error
        recorder.reply = b"<html>"
        with pytest.raises(LanguageModelError, match=message) as caught:
            _model(host="127.0.0.1:1/hunter2@api").answer("q?", SOURCES)
        assert "http://...@api" in str(caught.value)
        assert "hunter2" not in str(caught.value)

    def test_an_address_that_is_not_valid_gets_no_request(self, recorder) -> None:
        with pytest.raises(LanguageModelError, match="address is not valid") as caught:
            _model(host="127.0.0.1:1?key=hunter2").answer("q?", SOURCES)
        assert "hunter2" not in str(caught.value)
        assert recorder.requests == []

    def test_a_reply_that_is_not_json(self, recorder) -> None:
        recorder.reply = b"<html>"
        with pytest.raises(LanguageModelError, match="not JSON"):
            _model().answer("q", SOURCES)


class TestSelect:
    def test_select_sends_the_select_schema(self, recorder) -> None:
        recorder.reply = {
            "message": {"content": '{"ids": ["1"]}'},
            "prompt_eval_count": 40,
            "eval_count": 3,
        }
        selection = _model().select("q", SOURCES, 5)
        body = json.loads(recorder.requests[0][0].data)
        assert body["format"] == _grounded.SELECT_SCHEMA
        assert body["messages"][0]["content"] == PROMPTS.select
        assert body["messages"][1]["content"] == _grounded.select_prompt(
            "q", SOURCES, 5
        )
        assert selection.ids == ("1",)
        assert (selection.input_tokens, selection.output_tokens) == (40, 3)


class TestStep:
    def test_step_sends_the_step_schema(self, recorder) -> None:
        recorder.reply = {
            "message": {
                "content": '{"covered": false, "passages": [], "search": ["x"]}'
            }
        }
        reply = _model().step("q", SOURCES, ["done"], 1)
        body = json.loads(recorder.requests[0][0].data)
        assert body["format"] == _grounded.STEP_SCHEMA
        assert body["messages"][0]["content"] == PROMPTS.step
        assert body["messages"][1]["content"] == _grounded.step_prompt(
            "q", SOURCES, ["done"], 1
        )
        assert reply.searches == ("x",)

    def test_step_sends_the_notes_of_ish(self, recorder) -> None:
        recorder.reply = {
            "message": {
                "content": '{"covered": false, "passages": [], "search": ["x"]}'
            }
        }
        _model().step("q", SOURCES, [], 1, notes=("Fix the claim.",))
        body = json.loads(recorder.requests[0][0].data)
        assert body["messages"][1]["content"].endswith(
            "Notes from ish:\n\nFix the claim."
        )


class TestCheck:
    def test_check_sends_the_check_schema_and_reads_each_verdict(
        self, recorder
    ) -> None:
        recorder.reply = {
            "message": {"content": '{"verdicts": [{"id": "1", "verdict": "implied"}]}'},
            "prompt_eval_count": 40,
            "eval_count": 5,
        }
        claims = [Claim("1", "It starts early.", ("It starts at boot.",))]
        verdicts = _model().check(claims)
        body = json.loads(recorder.requests[0][0].data)
        assert body["format"] == _grounded.CHECK_SCHEMA
        assert body["messages"][0]["content"] == PROMPTS.check
        assert body["messages"][1]["content"] == _grounded.check_prompt(claims)
        assert verdicts == Verdicts(("implied",), 40, 5)


class TestTitle:
    def test_title_sends_the_title_schema(self, recorder) -> None:
        recorder.reply = {
            "message": {"content": '{"title": "\\"Watchdog reset\\"."}'},
            "prompt_eval_count": 25,
            "eval_count": 4,
        }
        title = _model().title("Q: watchdog\nA: It resets.")
        body = json.loads(recorder.requests[0][0].data)
        assert body["format"] == _grounded.TITLE_SCHEMA
        assert body["messages"][0]["content"] == PROMPTS.title
        assert body["messages"][1]["content"] == _grounded.title_prompt(
            "Q: watchdog\nA: It resets."
        )
        assert (title.text, title.input_tokens, title.output_tokens) == (
            "Watchdog reset",
            25,
            4,
        )


class TestQuery:
    def test_query_sends_the_query_schema(self, recorder) -> None:
        recorder.reply = {
            "message": {"content": '{"query": "watchdog reset value"}'},
            "prompt_eval_count": 30,
            "eval_count": 6,
        }
        query = _model().query("and its reset?", "Q: watchdog")
        body = json.loads(recorder.requests[0][0].data)
        assert body["format"] == _grounded.QUERY_SCHEMA
        assert body["messages"][0]["content"] == PROMPTS.query
        assert body["messages"][1]["content"] == _grounded.query_prompt(
            "and its reset?", "Q: watchdog"
        )
        assert (query.text, query.input_tokens, query.output_tokens) == (
            "watchdog reset value",
            30,
            6,
        )


class TestOptions:
    def test_a_larger_budget_gets_a_window_that_fits_it(self, recorder) -> None:
        """A budget past the window would lose the last sources with no signal."""
        from ish.adapters.language_model._calls import CallOptions

        _model(options=CallOptions(budget_chars=200_000)).answer("q", SOURCES)
        body = json.loads(recorder.requests[0][0].data)
        assert body["options"]["num_ctx"] == 200_000 // 4 + 4_096

    def test_the_timeout_of_the_options_wins(self, recorder) -> None:
        from ish.adapters.language_model._calls import CallOptions

        _model(options=CallOptions(timeout=42)).answer("q", SOURCES)
        assert recorder.requests[0][1] == 42
