<p align="center">
  <img src="https://raw.githubusercontent.com/davetothek/interactive-semantic-hunt/main/contrib/vscode/icon.png" alt="The ish icon: a magnifying glass over a tree of linked nodes" width="128">
</p>

# ish — Interactive Semantic Hunt

Semantic search for code, inspired by `fzf`. Point `ish` at a directory. It parses
each source file into named chunks, embeds them with a local model, and ranks them
against your query. Everything runs on your machine.

Languages: Python, C and C++, Verilog and SystemVerilog, Markdown, AsciiDoc,
YAML, and JSON. Office files: Word, PowerPoint, and Excel. PDF files, with
their tables through docling. Documentation and
configuration are indexed beside the code they describe, so one query searches
all of it.

## Install

```sh
pip install interactive-semantic-hunt
```

Nothing in that install compiles: the default backend reaches Ollama over
HTTP with the standard library. A backend that runs the model in this
process is an extra — `[llama]` for llama.cpp, `[st]` for
sentence-transformers. A server that signs users in to an LDAP directory
needs `[ldap]`. A PDF read with its tables, `pdf_parser = "docling"`,
needs `[pdf]`. The desktop window needs `[gui]`:

```sh
pipx install 'interactive-semantic-hunt[gui]'
```

On Linux the window draws with Qt or GTK. The first `ish gui` asks which
one, and installs it.

`ish update` installs a newer ish with the tool that installed it: uv,
pipx, or mise. The window and the picker say when one is out.

The default embedding backend is Ollama, which keeps the model resident so no
run pays a model load. Start the daemon once:

```sh
ollama serve
```

The default model is `nomic-embed-text`. When the daemon does not have it,
the first search or index run pulls it, about 270 MB. Set
`ollama_pull = false` to pull it yourself with `ollama pull nomic-embed-text`.
Set `ollama_host` in your config file, or the variable `OLLAMA_HOST`, to
[reach a daemon elsewhere](https://davetothek.github.io/interactive-semantic-hunt/configuration/#name-the-ollama-daemon).

Two other backends need no daemon:

- `embedder = "llama.cpp"` downloads a GGUF model and loads it per run. Slower per
  query, faster for a first index of a large tree. Needs the `[llama]` extra.
- `embedder = "st"` uses sentence-transformers. Needs the `[st]` extra.

Set it in [a config file](https://davetothek.github.io/interactive-semantic-hunt/configuration/#options-that-decide-what-an-index-holds),
such as `~/.config/ish/config.toml`.

## Set up

```sh
ish setup
```

It checks that the embedding model answers, and pulls it when it is
missing. It lets Claude answer questions when the `claude` command is on
the path, and says where an answer sends text. When your team keeps a
tree on an ish server, name the server, and ish signs you in:

```sh
ish setup --url https://ish.example.com/mcp
```

`ish setup --ask` asks each step in place of the recommended choice.

## Use

List every chunk under a path:

```sh
ish src/
```

```
src/ish/domain/chunk.py:7-28  class  Chunk
```

Search for a query:

```sh
ish "parse a python file" src/
```

```
[0.71] src/ish/adapters/parser/python.py:14-31  method  PythonParser.parse
```

Run the interactive picker and open the selection in your editor:

```sh
nvim $(ish -i src/)
```

Type to search, `up`/`down` to move, `enter` to choose, `escape` to quit.

Open the desktop window, with views for search, chat, the trees and their
service, what works beside ish, the health of the setup, and the settings:

```sh
ish gui src/
```

See [open the window](https://davetothek.github.io/interactive-semantic-hunt/usage/#open-the-window).

Answer a question from the chunks a search finds, with each claim cited to
its source. A language model writes the answer, and only one that you
allow in the configuration gets any text:

```sh
ish ask "how does the release branch get its version" docs/
```

See [answer questions](https://davetothek.github.io/interactive-semantic-hunt/configuration/#answer-questions).
`ish chat` asks again from each answer, and keeps the conversation while it
runs.

A search reads the index that `ish index PATH` built, and answers at once. Behind
it, the ish daemon parses the files that changed and embeds only new text. The next
search finds them. See
[indexing](https://davetothek.github.io/interactive-semantic-hunt/indexing/).

Check what ish needs on this machine, and how to fix what is wrong:

```sh
ish doctor
```

### Narrow a search

Write a filter into the query. It works the same in every interface:

```text
lang:cpp state machine transitions     only C and C++
under:/system/ state                only the system directory
type:doc how do I configure this       only prose
type:test,doc retry backoff            the tests and what they document
```

`type:` takes `code`, `doc`, `test`, and `config`.

Press Tab to finish a filter word: `ty` becomes `type:`, `lang:cp` becomes
`lang:cpp`.

## Use it from your editor or your code

| from | how | read |
|---|---|---|
| a window | `ish gui`, a desktop window on Linux, macOS, and Windows | [use](https://davetothek.github.io/interactive-semantic-hunt/usage/#open-the-window) |
| Neovim | `ish install nvim`, an fzf-lua picker | [clients](https://davetothek.github.io/interactive-semantic-hunt/clients/#use-from-neovim) |
| VS Code | `ish install vscode`, a QuickPick on `Ctrl+Alt+I` | [clients](https://davetothek.github.io/interactive-semantic-hunt/clients/#use-from-vs-code) |
| Python | `from ish.interfaces.python.api import Ish` | [clients](https://davetothek.github.io/interactive-semantic-hunt/clients/#use-from-python) |
| an agent | `ish mcp`, a Model Context Protocol server | [clients](https://davetothek.github.io/interactive-semantic-hunt/clients/#use-from-an-agent) |
| a server | `ish remote search`, `ish remote ask`, and `ish remote mcp` read the tree of an `ish mcp --http` server. `ish remote login` signs in | [ask a server](https://davetothek.github.io/interactive-semantic-hunt/usage/#ask-a-server) |

To keep the indexes of large trees current in the background, name them once
and let a service of the user start `ish daemon` at login:

```sh
ish watch ~/src/firmware ~/src/specs
ish install service
```

The daemon then refreshes these trees also when nobody searches them. See
[indexing](https://davetothek.github.io/interactive-semantic-hunt/indexing/#keep-the-index-current).

## Configure

Every command-line option is also a key in `.ish/config.toml` at the root of
your repository:

```toml
limit = 10
ignore = [".git", ".venv", "build", "node_modules"]

# Regular expressions, searched against the path.
exclude = ["/vendor/", "/generated/", "_pb2\\.py$"]
```

Keep generated code out of the index. It is large, nobody searches it by
meaning, and embedding costs about one chunk per second.

A file in a tree cannot set `remote`, the server of `ish remote`, because a
tree you cloned would choose where your token goes. Set it in
`~/.config/ish/config.toml`.

## Documentation

- [Use](https://davetothek.github.io/interactive-semantic-hunt/usage/):
  every filter, every option, the picker themes, the window, and
  `ish doctor`.
- [Clients](https://davetothek.github.io/interactive-semantic-hunt/clients/):
  Neovim, VS Code, Python, and MCP.
- [Configure](https://davetothek.github.io/interactive-semantic-hunt/configuration/):
  config files and their order, keeping generated code out, the model's
  context window.
- [Index](https://davetothek.github.io/interactive-semantic-hunt/indexing/):
  where the index lives, federation, worktrees, and `ish daemon`, in a
  terminal or as a service.
- [Extend](https://davetothek.github.io/interactive-semantic-hunt/extending/):
  add a language or an embedding backend.

## Develop

```sh
uv sync
uv run poe check   # lint, typecheck, test, hooks
uv run poe nvim    # the tests of the Neovim client, with nvim on PATH
uv run --group docs mkdocs serve   # preview the documentation site
```

The architecture is ports and adapters. `.claude/CLAUDE.md` describes the
layers, the composition root, and the decisions behind them.
