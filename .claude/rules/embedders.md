---
paths:
  - "src/ish/adapters/embedder/**"
---

# Embedders

## Adding a backend

1. Write a subclass of `PrefixingEmbedder` in a new module in this package.
   Implement `_embed(texts)`, one vector per text in order, and
   `from_option(model, context_tokens=None)`, which reads the `model` option
   the way this backend needs. Empty means the default. `context_tokens` is
   the window to ask the backend for, or None for the backend's own. A
   backend that cannot set it says so at WARNING and leaves it.
2. Add one `EMBEDDERS` entry in `__init__.py`, keyed by the `--embedder`
   name.

Then, when needed: an extra in `pyproject.toml` and a `[[tool.ty.overrides]]`
entry for its import, and a row in `_prefixes.py` when the model was trained
with task prefixes. The `add-embedder` skill walks through it.

## Rules

- Import the backend's library inside `__init__`, never at module scope. An
  extra may be absent, and `bootstrap.build_embedder()` turns the
  `ModuleNotFoundError` into a `ModelUnavailable` that names the module.
- Raise `ModelUnavailable` of the port for a model that this machine cannot
  get. A refresh then leaves out the one tree that names it.
- Do not add a client package for Ollama. Reach it with `urllib` through
  `adapters/_http.py`. Importing the `ollama` package cost 71 % of a warm
  query.
- Task prefixes are keyed by model name in `_prefixes.py`, because the
  convention belongs to the model, not to the backend serving it.
- A change to what the stored vectors of every model mean, such as the text
  handed to `_embed`, bumps `VECTORS_VERSION` in the SQLite adapter. Every
  index then embeds again. A change to how many texts a request carries does
  not, because each text is embedded on its own.
- A change to the prefixes of one model does not bump it. Add the model to
  `_LABELED_APART` in `_prefixes.py`, so `stored_name()` keeps its vectors
  with and without the prefixes apart. Only an index of that model embeds
  again. `TestStoredName` fails for a new row with no name of its own.
- `embed_documents` and `embed_query` stay separate. A stored text and a
  query take different prefixes.
- A query waits `QUERY_TIMEOUT_SECONDS`. An index run waits
  `TIMEOUT_SECONDS`. Somebody is watching the first.
- Send a batch again only when the daemon did not answer: a timeout, or an
  unreachable host. A refused request is not sent again. A query is sent
  once.
- `DEFAULT_BATCH_SIZE` is one text a request. It bounds how long a search
  waits behind an index run to one text, and it carries no accuracy cost:
  the vectors are the same bit for bit at any size.
- A query leaves the marker in `_turn.py` before it is sent, and an index run
  waits between requests while the marker is fresh. A query never waits for
  the marker. A backend that embeds in its own process needs neither. The
  query that keeps a model loaded after a refresh leaves no marker, because
  nobody waits for it. `build_embedder(for_a_person=False)` gives its embedder.
