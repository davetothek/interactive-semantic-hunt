"""Answer from sources with a generation model that a local Ollama daemon serves.

Ollama has no citation feature, so the model replies in the JSON that
``_grounded`` fixes, with ``format`` set to its schema.

The text of a document stays on this machine. ``ollama_host`` or
``OLLAMA_HOST`` may name a daemon elsewhere, which suits embedding vectors
but not sending text, so this backend refuses any host that is not a
loopback address.
"""

from collections.abc import Sequence
from pathlib import Path

from ish.adapters import _http
from ish.adapters._ollama import (
    BadAddress,
    check_host,
    error_text,
    is_loopback,
    post,
    resolve_host,
)
from ish.adapters.language_model import _grounded
from ish.adapters.language_model._calls import CallOptions
from ish.adapters.language_model._prompts import Prompts
from ish.adapters.language_model._prompts import load as load_prompts
from ish.application.ports.language_model import (
    Claim,
    LanguageModelError,
    OnBlock,
    Query,
    Reply,
    Selection,
    Source,
    Title,
    Verdicts,
)
from ish.domain.address import shown_url
from ish.domain.stop import Stop

# The window the daemon gives the model. Ollama starts a model with a
# window of a few thousand tokens and drops what does not fit without a
# signal, so an answer would read only the first sources. An answer may
# send 60,000 characters, about 15,000 tokens, plus the prompt and the
# reply. A larger budget of characters gets a window that fits it.
CONTEXT_TOKENS = 20_480

# Tokens of a call beside its sources: the instructions, the question,
# and the reply.
PROMPT_TOKENS = 4_096

# The characters that make one token of English text, on average.
CHARS_PER_TOKEN = 4

# A generation model on a CPU writes slowly. An answer of a few hundred
# tokens can take minutes.
TIMEOUT_SECONDS = 600


class OllamaLanguageModel:
    """Write answers with a generation model on the local Ollama daemon."""

    def __init__(
        self,
        model: str = "",
        *,
        host: str | None = None,
        prompts: Prompts | None = None,
        timeout: float = TIMEOUT_SECONDS,
        tree: Path | None = None,
        options: CallOptions | None = None,
    ) -> None:
        """Use *model*, such as ``qwen3:8b``, on the daemon at *host*.

        Without *host*, take the one of *options*, then ``OLLAMA_HOST``.
        Require the model, and refuse a host that is not this machine.
        The model reads no file, so *tree* changes nothing. Of *options*,
        the backend also takes the timeout and the budget of characters,
        which sets the window of the model. It keeps no prompt cache and writes
        no trace.
        """
        if not model:
            raise LanguageModelError(
                "Set answer_model to an Ollama generation model for the ollama backend."
            )
        options = options or CallOptions()
        chosen = resolve_host(host or options.ollama_host)
        self._shown = shown_url(chosen)
        try:
            check_host(chosen)
        except BadAddress as exc:
            raise LanguageModelError(
                f"Cannot reach Ollama at {self._shown}: {exc}."
            ) from exc
        if not is_loopback(chosen):
            raise LanguageModelError(
                f"The ollama language model only sends text to this machine, "
                f"and {self._shown} is another. Point the option ollama_host or "
                f"the variable OLLAMA_HOST at a local daemon."
            )
        self.model_name = model
        self._prompts = prompts or load_prompts()
        self.host = chosen
        self._timeout = options.timeout or timeout
        self._window = max(
            CONTEXT_TOKENS, options.budget_chars // CHARS_PER_TOKEN + PROMPT_TOKENS
        )

    def answer(
        self,
        question: str,
        sources: Sequence[Source],
        on_block: OnBlock | None = None,
        conversation: str = "",
        stop: Stop | None = None,
    ) -> Reply:
        """Answer *question* from *sources* in the JSON the schema fixes.

        Stream nothing: *on_block* gets no block, and the reply holds them all.
        Keep no session: each call sends everything, whatever *conversation*.
        """
        text, read, wrote = self._chat(
            self._prompts.answer,
            _grounded.SCHEMA,
            _grounded.prompt(question, sources),
            stop,
        )
        return _grounded.parse(text, f"Ollama model {self.model_name}", read, wrote)

    def step(
        self,
        question: str,
        sources: Sequence[Source],
        searched: Sequence[str],
        turns_left: int,
        on_block: OnBlock | None = None,
        notes: Sequence[str] = (),
        conversation: str = "",
        stop: Stop | None = None,
    ) -> Reply:
        """Answer, or ask for searches, in the JSON the schema fixes.

        Keep no session: each call sends everything, whatever *conversation*.
        """
        text, read, wrote = self._chat(
            self._prompts.step,
            _grounded.STEP_SCHEMA,
            _grounded.step_prompt(question, sources, searched, turns_left, notes),
            stop,
        )
        return _grounded.parse_step(
            text, f"Ollama model {self.model_name}", read, wrote
        )

    def check(self, claims: Sequence[Claim], stop: Stop | None = None) -> Verdicts:
        """Judge each claim against its quotes, in the JSON the schema fixes."""
        text, read, wrote = self._chat(
            self._prompts.check,
            _grounded.CHECK_SCHEMA,
            _grounded.check_prompt(claims),
            stop,
        )
        return _grounded.parse_verdicts(
            text, f"Ollama model {self.model_name}", claims, read, wrote
        )

    def select(
        self,
        question: str,
        candidates: Sequence[Source],
        limit: int,
        stop: Stop | None = None,
    ) -> Selection:
        """Choose at most *limit* candidates, in the JSON the schema fixes."""
        text, read, wrote = self._chat(
            self._prompts.select,
            _grounded.SELECT_SCHEMA,
            _grounded.select_prompt(question, candidates, limit),
            stop,
        )
        return _grounded.parse_ids(
            text, f"Ollama model {self.model_name}", limit, read, wrote
        )

    def query(self, question: str, history: str, stop: Stop | None = None) -> Query:
        """Write one search query, in the JSON the schema fixes."""
        text, read, wrote = self._chat(
            self._prompts.query,
            _grounded.QUERY_SCHEMA,
            _grounded.query_prompt(question, history),
            stop,
        )
        return _grounded.parse_query(
            text, f"Ollama model {self.model_name}", read, wrote
        )

    def title(self, turn: str) -> Title:
        """Write the title of a chat, in the JSON the schema fixes."""
        text, read, wrote = self._chat(
            self._prompts.title, _grounded.TITLE_SCHEMA, _grounded.title_prompt(turn)
        )
        return _grounded.parse_title(
            text, f"Ollama model {self.model_name}", read, wrote
        )

    def _chat(
        self,
        system: str,
        schema: dict[str, object],
        prompt: str,
        stop: Stop | None = None,
    ) -> tuple[str, int, int]:
        """Send one chat turn, and return its text and token counts."""
        body = self._post(
            {
                "model": self.model_name,
                "stream": False,
                "format": schema,
                "options": {"num_ctx": self._window},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
            },
            stop,
        )
        message = body.get("message") or {}
        return (
            str(message.get("content") or ""),
            int(body.get("prompt_eval_count") or 0),
            int(body.get("eval_count") or 0),
        )

    def _post(self, payload: dict[str, object], stop: Stop | None = None) -> dict:
        """Send one chat request, which *stop* ends, and return the decoded reply."""
        try:
            return post(
                self.host, "/api/chat", payload, timeout=self._timeout, stop=stop
            )
        except _http.Timeout as exc:
            raise LanguageModelError(
                f"Ollama at {self._shown} did not answer within {self._timeout:g} s."
            ) from exc
        except _http.Refused as exc:
            hint = (
                f" Pull it with 'ollama pull {self.model_name}'."
                if exc.code == 404
                else ""
            )
            raise LanguageModelError(
                f"Ollama refused the request ({exc.code}): "
                f"{error_text(exc.detail)}.{hint}"
            ) from exc
        except _http.Unreachable as exc:
            raise LanguageModelError(
                f"Cannot reach Ollama at {self._shown}: {exc.reason}"
            ) from exc
        except _http.NotJson as exc:
            raise LanguageModelError(
                f"Ollama at {self._shown} returned a reply that is not JSON."
            ) from exc
