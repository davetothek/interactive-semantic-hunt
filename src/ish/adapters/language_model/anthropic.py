"""Answer from sources with the Anthropic Messages API and its native citations.

Each source goes to the model as one plain-text document with citations
on. The model returns text blocks, and each citation in a block names
the document it quotes by index. That index maps back to a source id.

The endpoint is fixed. Text of a document goes to the Anthropic API and
nowhere else, so there is no option that points this backend at another
host. The key comes from ``ANTHROPIC_API_KEY`` and never from a config
file, which may be shared or committed.
"""

import os
from collections.abc import Sequence
from pathlib import Path

from ish.adapters import _http
from ish.adapters.language_model import _grounded
from ish.adapters.language_model._calls import CallOptions
from ish.adapters.language_model._prompts import NOT_COVERED, Prompts
from ish.adapters.language_model._prompts import load as load_prompts
from ish.application.ports.language_model import (
    Claim,
    LanguageModelError,
    OnBlock,
    Passage,
    Query,
    Quote,
    Reply,
    Selection,
    Source,
    Title,
    Verdicts,
)
from ish.domain.stop import Stop

ENDPOINT = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
KEY_VARIABLE = "ANTHROPIC_API_KEY"

# A long answer with its thinking fits well inside this. A reply cut at
# the limit is an error, not an answer.
MAX_TOKENS = 16_000
TIMEOUT_SECONDS = 300


class AnthropicLanguageModel:
    """Write answers with a Claude model through the Messages API."""

    def __init__(
        self,
        model: str = "",
        *,
        prompts: Prompts | None = None,
        timeout: float = TIMEOUT_SECONDS,
        tree: Path | None = None,
        options: CallOptions | None = None,
    ) -> None:
        """Use *model*, a Claude model id such as ``claude-sonnet-5-5``.

        Require the model. A default chosen here would decide the cost of
        every answer without the operator saying so.
        The model reads no file, so *tree* changes nothing. Of *options*,
        the backend takes the timeout. It keeps no prompt cache and writes
        no trace.
        """
        if not model:
            raise LanguageModelError(
                "Set answer_model to a Claude model id for the anthropic backend."
            )
        self.model_name = model
        self._prompts = prompts or load_prompts()
        self._timeout = (options.timeout if options else 0.0) or timeout

    def answer(
        self,
        question: str,
        sources: Sequence[Source],
        on_block: OnBlock | None = None,
        conversation: str = "",
        stop: Stop | None = None,
    ) -> Reply:
        """Answer *question* from *sources*, with a citation per claim.

        Stream nothing: *on_block* gets no block, and the reply holds them all.
        Keep no session: each call sends everything, whatever *conversation*.
        """
        body = self._post(
            _request(self.model_name, self._prompts.answer_cited, question, sources),
            stop,
        )
        reason = body.get("stop_reason")
        if reason == "refusal":
            raise LanguageModelError(f"{self.model_name} declined to answer.")
        if reason == "max_tokens":
            raise LanguageModelError(
                f"{self.model_name} reached {MAX_TOKENS} tokens before it finished."
            )
        usage = body.get("usage") or {}
        passages = _passages(body.get("content") or [], sources)
        text = "".join(p.text for p in passages).strip()
        return Reply(
            passages=passages,
            covered=bool(text) and not text.startswith(NOT_COVERED),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
        )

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
        """Answer, or ask for searches, with structured output.

        A turn that may ask for searches replies in JSON, which rules out
        native citations. The passages name their sources by id instead.
        Keep no session: each call sends everything, whatever *conversation*.
        """
        text, read, wrote = self._structured(
            self._prompts.step,
            _grounded.STEP_SCHEMA,
            _grounded.step_prompt(question, sources, searched, turns_left, notes),
            stop,
        )
        return _grounded.parse_step(text, self.model_name, read, wrote)

    def check(self, claims: Sequence[Claim], stop: Stop | None = None) -> Verdicts:
        """Judge each claim against its quotes, with structured output."""
        text, read, wrote = self._structured(
            self._prompts.check,
            _grounded.CHECK_SCHEMA,
            _grounded.check_prompt(claims),
            stop,
        )
        return _grounded.parse_verdicts(text, self.model_name, claims, read, wrote)

    def _structured(
        self,
        system: str,
        schema: dict[str, object],
        prompt: str,
        stop: Stop | None = None,
    ) -> tuple[str, int, int]:
        """Send one request fixed to *schema*, and return its text and tokens."""
        body = self._post(
            {
                "model": self.model_name,
                "max_tokens": MAX_TOKENS,
                "system": system,
                "output_config": {"format": {"type": "json_schema", "schema": schema}},
                "messages": [{"role": "user", "content": prompt}],
            },
            stop,
        )
        if body.get("stop_reason") in ("refusal", "max_tokens"):
            raise LanguageModelError(
                f"{self.model_name} did not finish ({body.get('stop_reason')})."
            )
        text = "".join(
            str(b.get("text") or "")
            for b in body.get("content") or []
            if b.get("type") == "text"
        )
        usage = body.get("usage") or {}
        return (
            text,
            int(usage.get("input_tokens") or 0),
            int(usage.get("output_tokens") or 0),
        )

    def select(
        self,
        question: str,
        candidates: Sequence[Source],
        limit: int,
        stop: Stop | None = None,
    ) -> Selection:
        """Choose at most *limit* candidates, with structured output.

        Choosing cites nothing, so this call can fix the reply to a JSON
        schema, which the answer call cannot do beside citations.
        """
        text, read, wrote = self._structured(
            self._prompts.select,
            _grounded.SELECT_SCHEMA,
            _grounded.select_prompt(question, candidates, limit),
            stop,
        )
        return _grounded.parse_ids(text, self.model_name, limit, read, wrote)

    def query(self, question: str, history: str, stop: Stop | None = None) -> Query:
        """Write one search query, with structured output."""
        text, read, wrote = self._structured(
            self._prompts.query,
            _grounded.QUERY_SCHEMA,
            _grounded.query_prompt(question, history),
            stop,
        )
        return _grounded.parse_query(text, self.model_name, read, wrote)

    def title(self, turn: str) -> Title:
        """Write the title of a chat, with structured output."""
        text, read, wrote = self._structured(
            self._prompts.title, _grounded.TITLE_SCHEMA, _grounded.title_prompt(turn)
        )
        return _grounded.parse_title(text, self.model_name, read, wrote)

    def _post(self, payload: dict[str, object], stop: Stop | None = None) -> dict:
        """Send one request, which *stop* ends, and return the decoded reply."""
        key = os.environ.get(KEY_VARIABLE, "")
        if not key:
            raise LanguageModelError(
                f"Set {KEY_VARIABLE} to use the anthropic backend."
            )
        try:
            return _http.post_json(
                ENDPOINT,
                payload,
                timeout=self._timeout,
                headers={"x-api-key": key, "anthropic-version": API_VERSION},
                stop=stop,
            )
        except _http.Timeout as exc:
            raise LanguageModelError(
                f"The Anthropic API did not answer within {self._timeout:g} s."
            ) from exc
        except _http.Refused as exc:
            raise LanguageModelError(
                f"The Anthropic API refused the request ({exc.code}): {exc.detail}"
            ) from exc
        except _http.Unreachable as exc:
            raise LanguageModelError(
                f"Cannot reach the Anthropic API: {exc.reason}"
            ) from exc
        except _http.NotJson as exc:
            raise LanguageModelError(
                "The Anthropic API returned a reply that is not JSON."
            ) from exc


def _request(
    model: str, system: str, question: str, sources: Sequence[Source]
) -> dict[str, object]:
    documents: list[dict[str, object]] = [
        {
            "type": "document",
            "source": {"type": "text", "media_type": "text/plain", "data": s.text},
            "title": s.title,
            "citations": {"enabled": True},
        }
        for s in sources
    ]
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [
            {
                "role": "user",
                "content": [*documents, {"type": "text", "text": question}],
            }
        ],
    }


def _passages(content: list[dict], sources: Sequence[Source]) -> tuple[Passage, ...]:
    """Turn the text blocks of a reply into passages that cite source ids.

    Skip blocks that are not text, such as thinking. Map each citation by
    its document index, and skip an index outside the sources sent. Keep
    the text each citation quotes, so a check can find it in the source.
    """
    passages = []
    for block in content:
        if block.get("type") != "text":
            continue
        ids: list[str] = []
        quotes: list[Quote] = []
        for citation in block.get("citations") or []:
            index = citation.get("document_index")
            if isinstance(index, int) and 0 <= index < len(sources):
                source_id = sources[index].id
                if source_id not in ids:
                    ids.append(source_id)
                cited = str(citation.get("cited_text") or "")
                if cited.strip():
                    quotes.append(Quote(source_id, cited))
        passages.append(
            Passage(
                text=str(block.get("text") or ""),
                source_ids=tuple(ids),
                quotes=tuple(quotes),
            )
        )
    return tuple(passages)
