# CLAUDE.md — ish project guide

`ish` (Interactive Semantic Hunt) is an interactive semantic search tool for
code, in the style of `fzf`. It is released. This file is the map of the code
and the evidence behind its rules. The rules live in `.claude/rules/`, the
procedures in `.claude/skills/`, and the work plan in `spec-next.md` at the
root. Read `src/` before a substantial change.

## Where to look

| you want to | read or run |
|---|---|
| know what you must and must not do | `.claude/rules/` — three files load always, the rest when you open a matching file |
| close an issue | `/work-issue N` |
| deliver issues through agents, from brief to merge | `/deliver #N` |
| run every check the way CI does | `/check` |
| add a language or a backend | `/add-language`, `/add-embedder` |
| prove a ranking change kept accuracy | `/benchmark` |
| prove what a parser change did to the chunks | `/chunk-diff` |
| take the before/after number a commit body needs | `/measure` |
| open a pull request, cut a release | `/pr`, `/release` — only the user invokes these. `/release` deduces the version and runs `/release-vscode` when the extension owes a release |
| rewrite prose into the house style | `/ste-writing` |

Three hooks run on every matching tool call: `route_model` picks the cheapest
model for a subtask, `guard_git` stops an honest mistake with git or gh, and
`guard_version` blocks a version bump outside a release branch. `guard_git`
blocks a push to `main`, a push with `--force`, `-f`, or a `+` refspec, a
tag push other than one merged release, a push whose new commits add a
secret or a word of `~/.config/ish/private-words`, a commit that skips the
git hooks below, `git checkout -- <path>`, `git restore <path>`,
`git reset --hard`, `git stash drop`, `git clean -f`, and a `gh api` write
to the refs, a merge, or a branch protection, and a `gh repo edit`,
`gh repo create`, or `gh api` call that makes a repository public. It asks before
`--force-with-lease`. It reads the plain form of each command. It is not a
sandbox, and a command that tries to get past it can.
`poe hooks` tests the hooks. The git hooks below scan each commit, and the
`secrets` workflow runs gitleaks on every push, so the public repository
gets no secret that skipped the guard.

Two git hooks in `.githooks/` scan each commit, from a session or from a
terminal. Run `git config core.hooksPath .githooks` once in each clone.
Each worktree of the clone then uses them too. Claude Code writes the
absolute path of `.githooks` in the main checkout to `core.hooksPath`
when it makes a worktree. git then runs the scan of the main checkout,
which can differ from the scan on the branch of the worktree.
`guard_git` accepts that path in each worktree when the main checkout
holds both git hooks and `.claude/hooks/secret_scan.py`. `pre-commit` reads the
name and the added lines of each staged file. While a merge is under
way, it reads the lines that the index adds beyond the automatic merge
of the two parents, and the push scan reads the same lines in each merge
commit. A cherry-pick, a rebase, or a revert gets no check at commit
time. The push scan reads each such commit as an ordinary commit. `commit-msg` reads each
line of the message, except a line that starts with the comment
character of git. Each stops a commit that adds a secret or a private
word. `commit-msg` also stops a subject over 72 characters, a subject
that ends with a full stop, and a line that credits an assistant. The push scan of `guard_git` uses the same scan,
`.claude/hooks/secret_scan.py`. `guard_git` judges the hooks only in a
clone whose top holds `.githooks/pre-commit`, so another repository
keeps its own hooks. A commit
on a branch with no `.githooks` directory, in a clone whose
`core.hooksPath` is `.githooks`, runs no hook. `guard_git` allows it with
one warning that the scan is off. The push scan still reads the commit.

`commit-msg` and the push scan also read the name and the email address of
the author and the committer, against the private list alone. When the
private list is missing, cannot be read, or holds a line that does not
compile, each scan writes one warning line to stderr and goes on. The line
names the path and the number of the line, never its text. `poe scan-all`
reads all that `HEAD`, `origin`, and the tags reach, and `--github` adds
the issues, pull requests, comments, and releases. It exits 2 when the
list is not in use. `/release` runs it before the release commit.

## The five interfaces

| | run with | notes |
|---|---|---|
| CLI | `ish "query" path` | one shot, ~380 ms including interpreter start |
| TUI | `ish -i path` | the primary one, an `fzf`-style picker |
| GUI | `ish gui path` | a NiceGUI desktop window: a rail of search, chat, and trees, with the daemon, embedder, and health cards in trees, settings behind a gear, and a setup flow at the first start |
| MCP | `ish-mcp` | resident, ~58 ms a call, for an agent or an editor |
| Python | `from ish.interfaces.python.api import Ish` | holds the index open |

`ish-complete` and `ish daemon` are two more programs, not interfaces.
The first finishes a filter word rather than searching. The second is the one
process of a user that refreshes the stored indexes. It keeps the trees of
`watch_trees`, and each index that a program used in the last 10 minutes, with at
most two refreshes at a time. A watched path means its own trees, and no other
checkout of the repository. It answers no query. A search, a listing, the picker, a
chat, the window, and `ish-mcp` only read an index. They then ask the daemon over
its channel to refresh it, and hear its state from there. They start one when none
runs.

`ish watch` and `ish unwatch` choose its trees. `ish daemon status`, `stop`, and
`restart` act on the one that runs. `ish doctor` checks the setup, and
`ish install` sets up the daemon as a service of the user, a launcher, the
completion of the shell, and the Neovim client. All are programs of the CLI, not
interfaces. `Ish` is the session the other four are built on. Nothing
beyond these is built. `ish-mcp --http` serves the MCP tools over HTTP
behind a bearer token, and a REST API stays out by decision.

`ish ask` and the `ask` MCP tool answer a question from the chunks a
search finds, with citations. A language model writes the answer, and
only a backend that `allowed_language_models` names is ever built. Only
the stdio server offers `ask`, and `chat`, which answers one turn of a
chat in a call.

`ish remote` searches the tree of an `ish-mcp --http` server, through
the `RemoteIsh` session. For a question, the server returns chunks with
their text and runs no model. The model of the machine that asks writes
the answer, under the same allowlist. `ish remote mcp` serves the tools
that read a server on stdio the same way, for an agent or an editor.

## Architecture

Hexagonal, ports and adapters. `interfaces → application → domain`, with
`adapters` implementing `application.ports` from below and `bootstrap.py` the
one module that joins them. In `adapters/`, a plain module name is a backend
and an underscore is machinery. `.claude/rules/architecture.md` has the rule.

| Layer | Path | Purpose |
|---|---|---|
| Domain | `src/ish/domain/chunk.py` | `Chunk`, one named region of a file |
| Domain | `src/ish/domain/match.py` | `Match`, a chunk with its score |
| Domain | `src/ish/domain/location.py` | `Location`, where a chunk sits: lines, pages, slides, cells, sections |
| Domain | `src/ish/domain/definition.py` | `Definition`, one meaning of an acronym and the chunk that writes it |
| Domain | `src/ish/domain/text.py` | `decode()`, the text of a source file: a byte order mark, UTF-8, then the `encodings` option. `split_lines()`, the lines of a text split at LF alone, which every parser uses, and `lines_of()`, the same for a few lines of a file, which every reader of the lines of a chunk uses. `fences()` and `fenced_lines()`, the fenced blocks of code of a Markdown text, which the parser of a model reply, the layout of an answer, the terminal, and the window read |
| Domain | `src/ish/domain/words.py` | `words_in()` and `camel_words()`, the one definition of a word for names and queries of any script, `is_identifier()`, whether a word names something, and `nfc()` |
| Domain | `src/ish/domain/rows.py` | `row_names()`, the names that the rows of the tables of each chunk of a file define |
| Domain | `src/ish/domain/labels.py` | `is_label()`, the one rule of what a label is. `label_test()`, the one rule of whether the labels of a file pass a label filter, with a `-` before each label that it leaves out, and `label_words()` and `label_groups()`, the words of one group and of a whole filter |
| Domain | `src/ish/domain/address.py` | `shown_url()` and `words_of()`: the address of a source and the words of a server as a message or a listing shows them, on one line, with no control character and no user part or query of a URL. `credit_text()`: the credit of a source on one line, which keeps all but a password |
| Domain | `src/ish/domain/release.py` | `newer()`, the one order of two releases |
| Domain | `src/ish/domain/stamp.py` | `FileStamp`, one version of a file, known without reading it. A store and a file source both use it |
| Domain | `src/ish/domain/stop.py` | `Stop`, the handle by which a person ends the work of a model, and `Stopped`. It travels with each call, and a backend registers how it ends its own request |
| Composition | `src/ish/bootstrap.py` | Composition root — wiring, selects from the six registries |
| Composition | `src/ish/settings.py` | Option set — one source of truth for CLI flags and TOML keys |
| Composition | `src/ish/config_file.py` | Write one option to a config file and keep its comments |
| Composition | `src/ish/paths.py` | The config and data directories of the user: XDG on Linux and macOS, `%APPDATA%` and `%LOCALAPPDATA%` on Windows |
| Composition | `src/ish/runtime.py` | The directory where the processes of one user share files while they run |
| Composition | `src/ish/programs.py` | Start another program, never one that the working directory holds, name the Python that runs ish, name the directory outside every tree for a program that reads the one it starts in, and end this process when the one that started it goes |
| Port | `src/ish/application/ports/parser.py` | `Parser` Protocol, `ParseError`, and `ParserUnavailable` |
| Port | `src/ish/application/ports/embedder.py` | `Embedder` Protocol, and `ModelUnavailable`, the error of a model that this machine does not have |
| Port | `src/ish/application/ports/vector_store.py` | `VectorReader`, `VectorStore`, and `Stores` Protocols, `ResultFilter`, `FileFilter`, a filter that also judges a whole file by its path, `Ranker`, the policy a store runs, and `StoreUnreadable`, the error of an index that this ish cannot read |
| Port | `src/ish/application/ports/language_model.py` | `LanguageModel` Protocol, `Source`, `Reply`, and `Title`, the short name a model writes for a chat |
| Port | `src/ish/application/ports/link.py` | `LinkResolver` Protocol |
| Port | `src/ish/application/ports/file_source.py` | `FileSource` Protocol and `FileSourceError`: the files of a tree on a server. `Credited`, the optional credit of a source, `WebOriginal`, a source whose files hold the text of web pages, `Labeled`, a source that gives each of its files labels of its own, `Keeping`, a source that keeps its listing from one refresh to the next, and `Caching`, a source that can drop the files that it fetched |
| Port | `src/ish/application/ports/chunk_source.py` | `ChunkSource` Protocol, `ChunkSourceError`, and `Sources` with its `ChunkText` |
| Port | `src/ish/application/ports/authenticator.py` | `Authenticator` and `SignIn` Protocols, `Identity`, and the two refusals of a sign-in |
| Port | `src/ish/application/ports/login_store.py` | `LoginStore` Protocol and `Login`, the hash of a login token as a server keeps it |
| Port | `src/ish/application/ports/login.py` | `Login` Protocol, `SignedIn`, and `LoginError`: sign this machine in to a server |
| Port | `src/ish/application/ports/chat_store.py` | `ChatStore` Protocol and `StoredChat`: the chats a user keeps |
| Port | `src/ish/application/ports/indexer.py` | `Indexer` Protocol, `Owner`, `Plan`, `Job`, `Attempt`, one parse of one version of a file, `IndexerFailed`, and `IndexerStopped`: plan a refresh, and refresh one index at a time, until the caller wants no more. How long an indexer may give no sign. The lines of JSON between a program and the process of its indexer |
| Port | `src/ish/application/ports/index_catalog.py` | `IndexCatalog` Protocol, `IndexEntry`, and `RepositoryCheckout`: which stored index describes which tree, and whether it holds a file |
| Port | `src/ish/application/ports/channel.py` | `Channel` and `Doorway` Protocols: one line of text between a program and the daemon, its limits, and the errors with a kind and no sentence. `DaemonRecord`, where a program finds the daemon, or why no program can reach it |
| Port | `src/ish/application/ports/daemon.py` | `Daemon` Protocol, what a front end asks of the one process that writes the indexes, with `TreeState`, `DaemonState`, `Problem`, and `NoDaemon`. The parts of each message between a program and the daemon, written and read side by side. `Absence` names each reason for no answer, with its fields. `fit_of()`, the one rule of what a program does with a daemon of another release. `interfaces/daemon/` answers the calls, and `adapters/daemon/mcp.py` makes them |
| Port | `src/ish/application/ports/starter.py` | `Starter` Protocol and `CannotStart`: start the program that keeps the indexes current |
| Port | `src/ish/application/ports/service_manager.py` | `ServiceManager` Protocol, a `Starter` that also installs, removes, restarts, and reads the service of the user, with `ServiceState` and `ServiceError` |
| Port | `src/ish/application/ports/watch_list.py` | `WatchList` Protocol: the paths that the daemon keeps current |
| Application | `src/ish/application/files.py` | `Files`: read a file from the disk, or from the source whose root holds it, and name each source, place, and folder. `credit_of()`: whom the text of a path comes from. `readable()`: whether a path that a kept chat names may be read. `served()` and `find_served()`: whether a server over HTTP serves a path that a call names. `Served`: the one gate of what a reply over HTTP holds. `Within`, the rule of what a server serves and what an include may read, and `Confined`, the reader that keeps an include to it. `Holders`, which of some directories holds a path |
| Application | `src/ish/application/beneath.py` | Open a file of the disk for a read, and refuse a pipe or a device. `open_beneath()` and `directories_beneath()`: follow no link on the way, for each read and each name that a reply over HTTP shows. `open_found()`: the file that a walk found, for an index run |
| Application | `src/ish/application/named_sources.py` | `NamedSource`, `parse_sources()`: the places of the `sources` option |
| Application | `src/ish/application/named_servers.py` | `NamedServer`, `parse_servers()`: the servers of the `remotes` option, the one that `remote` chooses, and the token variable and login line of each |
| Application | `src/ish/application/scan.py` | Scan use case: discover, accept, parse |
| Application | `src/ish/application/index.py` | Index use case: staleness, orphans, embedding |
| Application | `src/ish/application/windows.py` | Divide a long chunk of a document into windows, each with a vector of its own |
| Application | `src/ish/application/division.py` | `reason_to_leave()`: whether this ish may divide the files of a stored index again. `IndexLeft`, the refresh that must not |
| Application | `src/ish/application/freshness.py` | `freshness_of()`, the one decision of how old an index is and what a read says of it, the texts about the age and the state of an index, for every interface, `no_daemon()`, why no daemon answers, `old_service()`, and `ago()`, a span of time as text |
| Application | `src/ish/application/starting.py` | `DaemonStarter`: start the daemon through its service, or else as a process of its own, unless the option `daemon` is `never` |
| Application | `src/ish/application/search.py` | Search use case: refresh once, then query |
| Application | `src/ish/application/ranking.py` | The one ranking policy every store runs, `reorder()`, the order of the candidates from the type, the words, and the name of each one, and `with_rows()`, which puts the chunks with a row that the query names near the top |
| Application | `src/ish/application/filters.py` | `Filters`, `parse_query()`, the result filter |
| Application | `src/ish/application/wordbook.py` | `Wordbook`: words that mean the same, as a person writes them in `words.txt`, and the query with the other words in it. `Books`, the books of a tree as one, and the edits of a book. `BookFile`, where a book is, which follows no link in a tree |
| Application | `src/ish/application/grepable.py` | `Grepable`: paths the index leaves out, and what they hold, for a model to grep |
| Application | `src/ish/application/grep.py` | Grep use case: find a literal text in the files of the indexes and in the grepable ones, within a time, and say what it did not read. `Common` is what the greps of one program share: `Kept`, the files of servers for the next call, `Listings`, the lists of their grepable files, and the turns |
| Application | `src/ish/application/excerpts.py` | The lines around a name of a question, for an answer from a server: which words are a name, which files come first, and how the excerpts stand among the results of the search |
| Application | `src/ish/application/categories.py` | `type:` — code, doc, test, config, and the types a rule names |
| Application | `src/ish/application/globs.py` | A glob of a path, and the labels the globs of `path_labels` give |
| Application | `src/ish/application/languages.py` | Resolve a spelling to a registered language |
| Application | `src/ish/application/progress.py` | `Progress`, what an index run reports |
| Application | `src/ish/application/preview.py` | Read the source a chunk points at, and the texts of the best candidates of a search |
| Application | `src/ish/application/answer.py` | Answer use case: search, read, fit the budget, ask the model |
| Application | `src/ish/application/grounding.py` | Check that each claim of an answer rests on the words of a source, by the words themselves and by a second model |
| Application | `src/ish/application/asking.py` | `ask()`, the one answer path of both sessions: the width of the search, the plan of a chat, and the use case |
| Application | `src/ish/application/candidates.py` | The candidates of a reranked answer: the best overall, and the best of each type |
| Application | `src/ish/application/access.py` | Access use case: admit a request, sign a user in, give a login token |
| Application | `src/ish/application/sources.py` | Sources use case: the chunks a search found, with their text and terms |
| Application | `src/ish/application/glossary.py` | What the terms of a tree mean, from the definitions that its texts write |
| Application | `src/ish/application/chat.py` | Chat use case: the history, the searches of a follow-up, and `/more` |
| Application | `src/ish/application/overview.py` | What a whole tree holds, for a question about the tree itself: each source with the sentence of its owner, and each folder with its chunks. `asks_for_overview()`, whether a question asks that |
| Application | `src/ish/application/about.py` | What the owners of a tree wrote about it, in the about files beside its config file, and what `/about` and the `about` tool show of it |
| Application | `src/ish/application/stored.py` | Which stored indexes a search reads: below, covering, of one checkout, of the sources beside. `owner()`: the tree whose index holds a path. The tree that the includes of a text stay in, and the trees whose config reads it, by the index that holds the chunk, the outer one first. Forget an index, and sweep the vectors no index references |
| Application | `src/ish/application/select_stores.py` | `select_stores()`: open the stored indexes a search reads, or those of a refresh with the one that it writes, from one listing of the catalog |
| Application | `src/ish/application/refresh.py` | Refresh use case: the owners that a refresh visits, in what order, and the visit of each. `NotRefreshed`, the error of an index that stays as it is |
| Application | `src/ish/application/following.py` | `refreshed()`: ask the daemon for a refresh, and give its states as steps of `Progress`. `used()`: say that a program reads indexes, and follow the round of each |
| Application | `src/ish/application/watching.py` | `Watching`: which index is due now, and when the next one is. The watch list, the use of an index, the wait after a failure, and the requests that share one round |
| Application | `src/ish/application/keeping.py` | `Keeping`: the loop of `ish daemon`. It reads the watch list again, starts the plan or the round that comes next on a free `Indexer`, notes how each one ended, and posts what happens to the `Board`. Any thread can note a use of a tree, or ask for a round and wait for its `Request` |
| Application | `src/ish/application/ending.py` | `Ending`: when `ish daemon` ends by itself, and why: no use, failures alone, or a change on the disk |
| Application | `src/ish/application/slots.py` | `Slots`: which work gets the next free `Indexer`, which round must stop for others, and the queue of the long rounds |
| Application | `src/ish/application/attempts.py` | `Attempts`: the parses that a run leaves, because each one ended the process of its parser, and who gets the name of each other parse |
| Application | `src/ish/application/board.py` | `Board`: the last state of each index, and a `Listener` for each program that follows it |
| Application | `src/ish/application/problems.py` | `problem_of()` and `text_of()`: what stopped a refresh, with a text only for an error that ish wrote for a person |
| Adapter | `src/ish/adapters/_http.py` | One JSON request over HTTP, and the four ways it fails. `read_within()` and `decoded()`: the body of a reply within a bound of bytes and of time, for each client of a server |
| Adapter | `src/ish/adapters/_extensions.py` | The entry points of the installed packages that the `extensions` option names, for the parsers and the file sources |
| Adapter | `src/ish/adapters/_file_lock.py` | Take and free the lock of an open file, on POSIX and on Windows. The lock of an index and the lock of the daemon both use it |
| Adapter | `src/ish/adapters/indexer/process.py` | `ChildIndexer`: refresh each index in a child process, end it when it gives no sign for too long, and say which parse it died in |
| Adapter | `src/ish/adapters/watch_list/config_file.py` | `ConfigFileList`, the watch list as `watch_trees` of the config file of the user |
| Adapter | `src/ish/adapters/service_manager/__init__.py` | `SERVICE_MANAGERS` — the manager of the service for each system, and the recipe for adding one |
| Adapter | `src/ish/adapters/service_manager/systemd.py`, `launchd.py`, `task_scheduler.py` | The service as a unit of systemd, a LaunchAgent, or a task of the Task Scheduler, on `Manager` of `_manager.py` |
| Adapter | `src/ish/adapters/_deferred.py` | `Deferred` and `Backends`: a registry entry as `module:name`, whose module loads at the first use |
| Adapter | `src/ish/adapters/_ollama.py` | The address of the daemon, and the one request to it, that the Ollama embedder and language model share |
| Adapter | `src/ish/adapters/parser/__init__.py` | `PARSERS` — every language, and the recipe for adding one |
| Adapter | `src/ish/adapters/parser/python.py` | Python AST parser |
| Adapter | `src/ish/adapters/parser/markdown.py` | Markdown sections |
| Adapter | `src/ish/adapters/parser/asciidoc/` | AsciiDoc sections and figures in `parser.py`, the includes in `_includes.py`, and the tables in `_tables.py` |
| Adapter | `src/ish/adapters/parser/cpp.py` | C and C++ through Tree-sitter |
| Adapter | `src/ish/adapters/parser/systemverilog.py` | Verilog and SystemVerilog through Tree-sitter |
| Adapter | `src/ish/adapters/parser/docx.py`, `pptx.py`, `xlsx.py` | Word sections, PowerPoint slides, and Excel blocks of rows |
| Adapter | `src/ish/adapters/parser/pdf/` | PDF sections and tables: `parser.py`, pypdfium2 in `_text.py`, the docling document in `_docling.py`, chunks in `_blocks.py`, the child process in `_convert.py` and `_child.py`, the kept documents in `_kept.py` |
| Adapter | `src/ish/adapters/parser/yaml.py`, `json.py` | YAML and JSON documents |
| Adapter | `src/ish/adapters/parser/_sections.py` | The section walk Markdown and AsciiDoc share |
| Adapter | `src/ish/adapters/parser/_structured.py` | The entry splitter YAML and JSON share |
| Adapter | `src/ish/adapters/parser/_ooxml.py` | The parts of an Office package, read within limits, and the lines of a file with none |
| Adapter | `src/ish/adapters/parser/_tree_sitter.py` | The Tree-sitter walk, for any grammar |
| Adapter | `src/ish/adapters/parser/_limits.py` | `SizeLimited` and `CountLimited`, the chunk size and count caps, and `Names`, the bound on the names of the chunks of one file |
| Adapter | `src/ish/adapters/parser/_lines.py` | `Lines`, the text of a run of lines, within a bound on what the chunks of one file repeat |
| Adapter | `src/ish/adapters/parser/_plugins.py` | Parsers of a package that the user named, and parsers a user wrote |
| Adapter | `src/ish/adapters/embedder/__init__.py` | `EMBEDDERS` — every backend, and the recipe for adding one |
| Adapter | `src/ish/adapters/embedder/ollama.py`, `llama_cpp.py`, `sentence_transformer.py` | One embedding backend each. The last two load a model in the process, and `_hub.py` keeps its download quiet |
| Adapter | `src/ish/adapters/embedder/_prefixes.py` | `PrefixingEmbedder`, task prefixes, query cache |
| Adapter | `src/ish/adapters/embedder/_turn.py` | The marker a query leaves, and the wait a document batch takes |
| Adapter | `src/ish/adapters/language_model/__init__.py` | `LANGUAGE_MODELS` — every backend, and the recipe for adding one |
| Adapter | `src/ish/adapters/language_model/anthropic.py` | Messages API with native citations |
| Adapter | `src/ish/adapters/language_model/ollama.py` | A generation model on the local daemon |
| Adapter | `src/ish/adapters/language_model/claude_cli.py` | The Claude Code CLI in print mode |
| Adapter | `src/ish/adapters/language_model/_grounded.py` | Schema and parser for a backend without citations, and `BlockStream` |
| Adapter | `src/ish/adapters/language_model/_calls.py` | `CallOptions`, what each call of a model may do, and the trace that a call leaves |
| Adapter | `src/ish/adapters/language_model/_json_stream.py` | Each JSON object of a streamed reply, once it is whole |
| Adapter | `src/ish/adapters/language_model/_prompts.py`, `prompts/*.md` | The instructions a model receives, as files `prompt_dir` replaces |
| Adapter | `src/ish/adapters/link/file_uri.py`, `base_url.py`, `tree_page.py` | Link a chunk to its file, to a published tree, or to the web page of a file of a tree on a server |
| Adapter | `src/ish/adapters/authenticator/__init__.py` | `AUTHENTICATORS` — every way a server admits a request, and the recipe for adding one |
| Adapter | `src/ish/adapters/authenticator/token.py` | The static token of the operator |
| Adapter | `src/ish/adapters/authenticator/ldap.py` | A bind to an LDAP directory, by a name made from the user name or found by a service account, with python-ldap of the `ldap` extra |
| Adapter | `src/ish/adapters/login_store/file.py` | The logins of a server, as a file of JSON lines in the data directory |
| Adapter | `src/ish/adapters/chat_store/file.py` | The chats of a user, as one JSON file each in the data directory |
| Adapter | `src/ish/adapters/login/http.py` | Sign in on the path beside `/mcp`, and keep the login token |
| Adapter | `src/ish/adapters/_logins.py` | The login tokens of this machine, one for each server, in a file only the user can read |
| Adapter | `src/ish/adapters/chunk_source/mcp.py` | Chunks from the index of an ish server, over MCP |
| Adapter | `src/ish/adapters/chunk_source/_client.py` | One tool call to an MCP server over HTTP, and the ways it fails |
| Adapter | `src/ish/adapters/_mcp.py` | What each client of an MCP server sends: the opening, and the form of a request |
| Adapter | `src/ish/adapters/starter/detached.py`, `_environment.py` | `DetachedStarter`: start the daemon in a session of its own, with no stream of the program, and on Windows through a first process that ends, `_first.py`. `passed_on()`, the variables that the daemon gets |
| Adapter | `src/ish/adapters/daemon/mcp.py` | `McpDaemon`: find the daemon that runs, call it over a channel, and say why no answer comes. It starts one when the program gives it a start, one for all its threads, and replaces an older one as `fit_of()` says. One thread gives the states of the trees that a program follows |
| Adapter | `src/ish/adapters/channel/unix.py` | A channel and a doorway over a Unix socket: who may connect, the limits of a line, and a peer that does not read |
| Adapter | `src/ish/adapters/channel/pipe.py` | A channel and a doorway over a named pipe of Windows, through `multiprocessing.connection` with no pickle: the key that each side proves, and a peer that does not read or says nothing. Tests on Linux run it over a Unix socket |
| Adapter | `src/ish/adapters/channel/_daemon_lock.py` | `DaemonLock`, which lets one daemon run for each data directory, and raises where the disk has no locks |
| Adapter | `src/ish/adapters/channel/_daemon_file.py` | Write, read, and delete the record of the daemon that runs, a JSON file in the data directory. On Windows it holds the key of the pipe |
| Adapter | `src/ish/adapters/channel/_parts.py` | `part_of()`: the name of a file of the daemon before its rename, and the delete of the parts that a kill left |
| Adapter | `src/ish/adapters/channel/_errors.py` | An error of the system as an error of the channel port |
| Adapter | `src/ish/adapters/vector_store/sqlite/` | Persistent vector store (default): the writer in `store.py`, the reader in `reader.py`, the queries of both in `_queries.py`, how a file opens to read in `_open.py`, the tables in `_schema.py`, its matrix file in `_matrix.py`, the lock of its writer in `_lock.py`, the time of its last complete check in `_checked.py` |
| Adapter | `src/ish/adapters/vector_store/sqlite/_lock.py` | `writing()`: the lock file beside an index, which lets one writer in at a time, across processes and threads. `sweeping()`: the lock of the vectors store that indexes share |
| Adapter | `src/ish/adapters/vector_store/pure_python.py` | In-memory vector store (`--no-cache`, tests) |
| Adapter | `src/ish/adapters/vector_store/federated.py` | Read several indexes as one |
| Adapter | `src/ish/adapters/vector_store/_words.py` | The words of a name that the lexical index holds, and the key of the name of a row |
| Adapter | `src/ish/adapters/vector_store/_catalog.py` | Which index file describes which tree |
| Adapter | `src/ish/adapters/file_source/__init__.py` | `FILE_SOURCES` — every server a tree is read from, and the recipe for adding one |
| Adapter | `src/ish/adapters/file_source/_names.py` | `is_name()`: whether a name that a server gives can name a file in its folder |
| Adapter | `src/ish/adapters/file_source/_silence.py` | `Silence`: after one timeout, fail each later request to that server at once. `SourceTimeout`, the error that starts one |
| Adapter | `src/ish/adapters/file_source/_guarded.py` | The file sources of the packages that the user named, by kind, and `GuardedSource`, which holds each to the port |
| Adapter | `src/ish/adapters/file_source/_requests.py` | `failures()`: the ways one request of a source over HTTP fails, each as a `FileSourceError` with no raw words of the server |
| Adapter | `src/ish/adapters/file_source/_connections.py` | `Connections`: keep the connections to a server open across the requests of a source |
| Adapter | `src/ish/adapters/file_source/_credentials.py` | `git_credentials()`: ask git for the login that it keeps for an address. ish keeps none |
| Adapter | `src/ish/adapters/file_source/svn.py` | A tree of a Subversion repository, through `svn list` and `svn cat` |
| Adapter | `src/ish/adapters/file_source/git/` | A tree of a git repository over HTTP, as a partial clone in memory: `source.py`, the protocol in `_protocol.py`, packs in `_pack.py`, trees in `_tree.py`, files of Git LFS in `_lfs.py`, the limits on what a server sends in `_limits.py`, and requests, signed in when the server asks, in `_transport.py` |
| Adapter | `src/ish/adapters/file_source/confluence/` | The pages of a Confluence wiki over its REST API, each as a Markdown file: `source.py`, the address in `_address.py`, requests with the token in `_api.py`, the list of every page in `_listing.py`, the pages by number in `_pages.py`, a path for each in `_paths.py`, the storage format as Markdown in `_storage.py`, the limits on what a wiki sends in `_limits.py`. `_kept.py` keeps the list from one refresh to the next, and `_failed.py` the pages with no text, each in a file of the user, `_own_file.py` |
| Adapter | `src/ish/adapters/vcs/git.py` | Ask git what it ignores |
| Interface | `src/ish/interfaces/python/api.py` | `Ish`, the session every interface shares, with the settings of the owner of its index |
| Interface | `src/ish/interfaces/python/remote.py` | `RemoteIsh`, the session for the tree of a server |
| Interface | `src/ish/interfaces/python/session.py` | `Session`, the contract `Ish` and `RemoteIsh` both keep, `Reach`, and `Reread`, the lines of a source of a kept chat read again |
| Interface | `src/ish/interfaces/format.py` | Shared output formatting, the sources of an answer as a terminal lists them, `credit_lines()`, the credit of each source once, `citations()`, the one rule of what a citation of an answer is, and `cut_left()`, a path cut from the left for the picker and the window |
| Interface | `src/ish/interfaces/stream.py` | An answer shown a block at a time, as the model writes it |
| Interface | `src/ish/interfaces/editor.py` | `launch()`, the one choice of the program that opens a source for every interface, and `start()` |
| Interface | `src/ish/interfaces/clipboard.py` | Put a text on the clipboard of the desktop through the command of the platform, for the desktop window of the GUI |
| Interface | `src/ish/interfaces/launcher.py` | A launcher of the GUI in the application menu of Linux, macOS, or Windows |
| Interface | `src/ish/interfaces/icons.py`, `assets/` | The icons that the window and the launcher show |
| Interface | `src/ish/interfaces/plain.py` | `plain()` and `plain_line()`: a text of a file, a file name, or a server with no terminal control character, for every place that writes one to a terminal |
| Interface | `src/ish/interfaces/log.py` | Logging setup, shared by every entry point, and each argument of a log message as one plain line |
| Interface | `src/ish/interfaces/log_file.py` | The log file of a daemon that nobody watches: private, with one old file, and with no text of an error that ish did not raise but the reason of the system |
| Interface | `src/ish/interfaces/busy.py` | The busy line: spinner, step, rate, and time left |
| Interface | `src/ish/interfaces/protocol.py` | MCP JSON-RPC dispatch, for `ish-mcp` and for `ish daemon`. Each server decides what a client hears of an error |
| Interface | `src/ish/interfaces/daemon/__init__.py`, `__main__.py` | `ish daemon`, the one process that keeps the indexes of `watch_trees` current, until ctrl+c, SIGTERM, a `stop` call, or an end of its own. `ENDS`: the exit code of each reason |
| Interface | `src/ish/interfaces/daemon/serving.py` | `Entrance`, the doorway of `ish daemon` that opens again when its file goes, and `Serving`, its connections: the limits of each, and the last message at the end |
| Interface | `src/ish/interfaces/daemon/tools.py` | `ControlTools`: `watch`, `unwatch`, `index`, `status`, and `stop` for one connection, and the notifications that it gets |
| Interface | `src/ish/interfaces/daemon/_threads.py` | `on_a_thread()`: a thread whose error logs no text |
| Interface | `src/ish/interfaces/indexer.py` | A child of `ish daemon`, which refreshes one index at a time and leaves after a change |
| Interface | `src/ish/interfaces/signals.py` | SIGTERM as an interrupt, so `ish daemon`, its indexer, `ish-mcp`, and `ish remote mcp` run each `finally` and stop the children they started, and the picker and the chat give the terminal back. `not_terminated()`, under which `ish update` reaches its end |
| Interface | `src/ish/interfaces/threads.py` | `cap_blas_threads()`, the count of OpenBLAS threads that numpy starts with. `rules/interfaces.md` names each caller |
| Interface | `src/ish/interfaces/completion.py` | Finish a filter word |
| Interface | `src/ish/interfaces/cli/args.py` | Argument parsing, derived from `Settings` |
| Interface | `src/ish/interfaces/cli/__init__.py` | `ish` entry point: hand the line to the program its first word names |
| Interface | `src/ish/interfaces/cli/main.py` | The search program: search, ask, pick, list |
| Interface | `src/ish/interfaces/cli/remote.py` | The remote program: search a server, or answer from it |
| Interface | `src/ish/interfaces/cli/chat.py` | The loop of `ish chat` and `ish remote chat` |
| Interface | `src/ish/interfaces/cli/opening.py` | How the programs of the terminal open a tree or the server: the settings of its own config files, with the options of the line over them |
| Interface | `src/ish/interfaces/cli/actions.py` | Act on an answer of `ish ask`: `--copy` through OSC 52, and the keys of `ask_actions` read in raw mode |
| Interface | `src/ish/interfaces/cli/complete.py` | `ish-complete` entry point |
| Interface | `src/ish/interfaces/cli/terminal.py` | An answer rendered for a terminal: the compact form of `ish ask` in 80 columns, with one line for each file of its sources and a one-line footer, the rendered reply of a chat, and the grey of the timing table |
| Interface | `src/ish/interfaces/tui/app.py` | Textual TUI (`ish -i`): the picker, its layout, and its keys |
| Interface | `src/ish/interfaces/places.py` | The places a front end can read, the trees and the server: the rows of the list, the trees opened last, a search of either side, `Refresh` of an open tree, and `Places` with `in_turn()`, which show one app of the terminal after another in one process |
| Interface | `src/ish/interfaces/vocabulary.py` | The words that the picker, the chat of the terminal, and the window share: the state of an index, its line in `ish daemon status` and `ish doctor`, the side a search reads, and the shared keys in one order with one label each |
| Interface | `src/ish/interfaces/results.py` | The results as the picker, the chat, and the window lay them out: grouped by file, the tag or label of a kind, where a chunk starts, the lines that hold a word of the query, and `marks_of()`, the lines of a result in a preview and the hits among them |
| Interface | `src/ish/interfaces/nothing.py` | What a front end says when a search finds nothing: the reason, and the next step. `beside_results()`: what it says beside the results for a label to leave out that no file has. `kept_values()`: the values of a filter that an open window keeps, with the labels read each time |
| Interface | `src/ish/interfaces/tui/frame.py` | What the picker and the chat share: the status line, the boxes, the field and its normal mode, the key bar, the list with its bar, the preview, the theme kept, F1 and F2, and the open of a source in this terminal |
| Interface | `src/ish/interfaces/tui/hints.py` | The hints of a window: a key, what it does, and a click that does it, in the key bar, below a reply, and on the border of a box |
| Interface | `src/ish/interfaces/terminal_replies.py` | Tell the reply of a terminal about its background from the keys beside it, and keep those keys for the window that opens next |
| Interface | `src/ish/interfaces/tui/late.py`, `reply_parser.py` | Keep a late reply of the terminal out of the field, and keep each early key. `ReplyParser` builds on the private parser of Textual, so `late.py` alone imports it |
| Interface | `src/ish/interfaces/editing.py`, `assets/editing.js` | The keys of the normal mode of Vim as pure rules on a text and a cursor, in Python and in JavaScript. One table of cases tests both |
| Interface | `src/ish/interfaces/_editing/` | The parts of `editing.py`, one job each: characters and words in `text.py`, the tables of `motions.py` and `objects.py`, `d`, `c`, and `y` in `operators.py`, the keys with no motion in `edits.py`, the pending keys in `keys.py`, and what a field keeps in `state.py` |
| Interface | `src/ish/interfaces/assets/editing_field.js` | The keys of the normal mode in a textarea of a browser: the modes, the block cursor, and the actions of the view, over `editing.js` |
| Interface | `src/ish/interfaces/tui/keymap.py` | The keymaps `standard` and `vim`, and the mode of the field of a window |
| Interface | `src/ish/interfaces/tui/cursor.py` | `BeamDriver`, the one writer of the cursor of the terminal: a beam in the insert mode of `vim`, and the shape of the user again at each way out |
| Interface | `src/ish/interfaces/tui/screens.py` | The keys on F1, the settings on F2, which write one option to the config file of the user, and the kept chats on `ctrl+l` of the chat, to open, pin, or delete one. `ClosingScreen`, the one place that reads the key that closes a screen, closes it once, and passes on the keys after it |
| Interface | `src/ish/interfaces/tui/rows.py` | One line of the result list, laid out at the width it gets: kind, name, place, score. One source of a reply in the chat |
| Interface | `src/ish/interfaces/tui/source.py` | The source in the preview of the picker and the chat, with the lines of a result marked |
| Interface | `src/ish/interfaces/tui/theme.py` | The Textual themes `ish-paper` and `ish-ink`, the Pygments theme of the preview, and the theme a TUI keeps as it ends |
| Interface | `src/ish/interfaces/palettes.py` | Paper and Ink, the palettes and code styles of the scheme `ish` that the GUI and the TUI share, `contrast()`, and `keeps()`, the one rule of whether a text on a selected row keeps its color |
| Interface | `src/ish/interfaces/tui/chat.py` | The chat of `ish chat` on a terminal: the replies, the sources below them or beside them from 120 columns, and the question |
| Interface | `src/ish/interfaces/tui/replies.py` | The box of the questions and the replies of the chat, and what it keeps in view |
| Interface | `src/ish/interfaces/tui/question.py` | The question field of that chat: several lines, one widget for the small and the large size, and the keys that write a new line |
| Interface | `src/ish/interfaces/conversation.py` | One chat as a window shows it: each reply, and its sources apart, the commands that keep and reuse a chat: /pin, /unpin, /why, /fork, and /export, `delete_chat()` of a kept chat, which starts a new chat for the open one, `CHAT_COMMANDS`, the one list of the commands with what each takes and does, and `read_kept()`, a source of a kept chat read again |
| Interface | `src/ish/interfaces/chat_log.py` | Keep each chat of every front end, list the kept chats, go on with one, fork a chat, export it as Markdown or JSON, and pin, unpin, or delete a kept chat |
| Interface | `src/ish/interfaces/cli/daemon.py` | `ish daemon` entry point: with no word the daemon itself, else `status`, `stop`, or `restart` of the one that runs |
| Interface | `src/ish/interfaces/daemon_control.py` | End, start, restart, and describe the daemon, for `ish daemon` and the Daemon card, and hold its lock during an update. The paths of `watch_trees`, what the daemon does with each one, and whether a daemon runs |
| Interface | `src/ish/interfaces/words.py` | Find, add, remove, and suggest the words of a wordbook, for `ish words` and the `words` tool |
| Interface | `src/ish/interfaces/cli/words.py` | `ish words` entry point |
| Interface | `src/ish/interfaces/cli/watch.py` | `ish watch` and `ish unwatch` entry point |
| Interface | `src/ish/interfaces/doctor.py` | The checks of `ish doctor` and of the Embedder and Health cards of the GUI, each with an end in time |
| Interface | `src/ish/interfaces/processes.py` | The processes of ish that stay, for `ish doctor`: each `ish-mcp`, the daemon, and its indexer, and whether a pid is an ish daemon of the user: from `/proc` on Linux, from `ps` on macOS |
| Interface | `src/ish/interfaces/installed.py` | The version of ish, whether the disk holds another one now, and the tool that installed it: uv, pipx, mise, or another |
| Interface | `src/ish/interfaces/extras.py` | Install an extra of ish the way ish was installed |
| Interface | `src/ish/interfaces/updates.py` | A newer ish on PyPI, asked once a day, and `apply()`, the update with the tool that installed ish, while no daemon runs |
| Interface | `src/ish/interfaces/cli/update.py` | `ish update` entry point |
| Interface | `src/ish/interfaces/cli/version.py` | `ish --version` with no other word, and the lines that each `--version` prints |
| Interface | `src/ish/interfaces/cli/doctor.py` | `ish doctor` entry point |
| Interface | `src/ish/interfaces/setup.py` | The steps of `ish setup`: search, answers, and a server, each with its choices |
| Interface | `src/ish/interfaces/cli/setup.py` | `ish setup` entry point, and the offer of a step when a command finds its setting missing |
| Interface | `src/ish/interfaces/install.py` | The targets of `ish install`: the service, a launcher, the completion, the Neovim client, the VS Code extension, and the Claude Code plugin |
| Interface | `src/ish/interfaces/cli/install.py` | `ish install` and `ish uninstall` entry point |
| Interface | `src/ish/interfaces/clients/` | The files a target copies: the Lua modules of the Neovim client, the completions of zsh and bash, and the Claude Code plugin with its two skills |
| Interface | `src/ish/interfaces/copies.py` | Where a source opens: its file, its own program, its web page in the browser, or a private copy of the text a server sent |
| Interface | `src/ish/interfaces/worker.py` | `DaemonWorker`, the one search thread of the TUI and the GUI, and `join()`, the wait for its last call |
| Interface | `src/ish/interfaces/refresher.py` | `Refresher`, the following of the refresh that the daemon does, on a thread behind the field of the picker, the chat of the terminal, the line chat, and the GUI |
| Interface | `src/ish/interfaces/gui/app.py` | NiceGUI window (`ish gui`): the rail of three places, Settings behind the gear, the Setup flow, the status line with its freshness pill and the keys of Search, the theme, and the state the views share |
| Interface | `src/ish/interfaces/gui/address.py` | The host and the address of the window, whether a port is free, and the line on stderr that names the address once the server listens |
| Interface | `src/ish/interfaces/gui/guard.py` | `OwnWindowOnly`, which refuses each request and each socket that the window did not send, by its `Host`, its `Origin`, and its `Sec-Fetch-Site` |
| Interface | `src/ish/interfaces/gui/home.py` | `Home`, what a view of the window may read and call, `View`, what the window asks of each view, and `dialog_open()` and `reveal()`, which every view shares |
| Interface | `src/ish/interfaces/gui/keys.py` | The keys that every view shares: `KeyBar` in the status line, `KeyCard` on F1 and `?`, and `tip()`, the tooltip of a button |
| Interface | `src/ish/interfaces/gui/offer.py` | `IndexOffer`: what Search and Chat show of an open tree with no index, and the button that builds it |
| Interface | `src/ish/interfaces/gui/state.py` | What the window remembers between runs, in the state directory, apart from the config of the person |
| Interface | `src/ish/interfaces/gui/search.py` | The Search view: a query with its filters as chips, the switch of the side, the results by file with facets of their types, a preview that marks the hits, the keys of the picker, and the queries searched last |
| Interface | `src/ish/interfaces/gui/source_view.py` | The source view that Search and Chat share: the whole file of a result in a dialog, read as `Session.whole()` gives it, in a bounded part around the result, with its lines marked |
| Interface | `src/ish/interfaces/gui/chat.py` | The Chat view, the one place of the window that asks: the kept chats, the chat with a chip for each citation, and the sources of one answer |
| Interface | `src/ish/interfaces/gui/trees.py` | The Trees view: the cards, each tree of this machine with its pill and its switch Watch, and the sign-in to the server |
| Interface | `src/ish/interfaces/gui/pill.py` | `pill_of()`, the pill of a tree: the decision of `freshness_of()` from the last read of the tree and what the daemon said, in the words of `vocabulary.py` |
| Interface | `src/ish/interfaces/gui/daemon.py` | The Daemon card of Trees: what the daemon does, its start and its end, the start at login, and the trees that ish watches |
| Interface | `src/ish/interfaces/gui/setup.py` | The Setup flow: the steps of `ish setup`, and the targets of `ish install` |
| Interface | `src/ish/interfaces/gui/health.py` | The Embedder and Health cards of Trees: the checks of `ish doctor`, and the fix of a finding |
| Interface | `src/ish/interfaces/gui/palette.py` | The command palette on `ctrl+k`, `cmd+k` on macOS: the actions of the window by group, found by the start of a word with no case or accent, each run through the function the window already uses |
| Interface | `src/ish/interfaces/gui/settings.py` | The Settings view behind the gear: a form built from `Settings`, which writes each change, and a way back to the setup |
| Interface | `src/ish/interfaces/gui/config.py` | Write one option to the config file of the user |
| Interface | `src/ish/interfaces/gui/theme.py` | The color schemes (ish: Paper and Ink from `palettes.py`, the default; gruvbox, solarized, nord, catppuccin) in dark and light, their roles, and the base CSS of the Quasar components |
| Interface | `src/ish/interfaces/cli/gui.py` | `ish gui` entry point |
| Interface | `src/ish/interfaces/mcp/transport.py` | MCP framing: stdio, and HTTP behind a token |
| Interface | `src/ish/interfaces/mcp/server.py` | MCP tools (`ish-mcp`): this tree, and with `remote` set the server too, by the `source` of a call, and `about`. The idle release of the indexes |
| Interface | `src/ish/interfaces/mcp/in_memory.py` | `InMemory`, the index of an `ish-mcp` with `no_cache`: the look at the files before a call, and the one refresh on a thread |
| Interface | `src/ish/interfaces/mcp/chats.py` | The chats of one MCP host, each continued by its id, and the `chats` tool that lists, pins, unpins, and deletes a kept chat |
| Interface | `src/ish/interfaces/mcp/remote.py` | The tools that read a server, on stdio (`ish remote mcp`) |

Servers of a tree: `svn`, `git`, `confluence`.
Languages: `python`, `markdown`, `asciidoc`, `cpp`, `systemverilog`, `yaml`, `json`, `docx`, `pptx`, `xlsx`, `pdf`. Backends: `ollama` (default), `llama.cpp`, `st`.
Language models: `anthropic`, `ollama`, `claude-cli`, none by default.

## Tooling

`uv` manages the environment and `uv.lock`. `ruff` lints and formats, `ty` checks
types, `pytest-cov` holds the suite at 100 %, and `poethepoet` names the tasks.

| Command | What it does |
|---|---|
| `poe test` | pytest with coverage, fails under 100 % |
| `poe hooks` | the hook tests under `.claude/hooks/tests` |
| `poe lint`, `poe format` | ruff over `src`, `tests`, `scripts`, `.claude/hooks` |
| `poe typecheck` | ty over `src` and `scripts` |
| `poe nvim` | the tests of the Neovim client, in `nvim --headless --clean`. It needs `nvim` on PATH, and the `nvim` job of CI runs it |
| `poe check` | lint → typecheck → test → hooks |
| `poe scan-text FILE` | the secret and private-word scan of a pull request, issue, or comment text |
| `poe scan-all [--github]` | the same scan over the history, the tags, and with `--github` the text on GitHub |
| `poe release [X.Y.Z]` | the version bump on its own branch. `--next` prints the version the changelog asks for |
| `poe release-vscode [X.Y.Z]` | the version bump of the VS Code extension on its own branch |

The CLI prints one line per chunk: `src/foo.py:12-27  function  parse_config`.

## The evidence

Each rule in `.claude/rules/` exists because something was measured or
something broke. This is that record, so a rule is never argued from taste.

### Chunking

- A YAML or JSON document is split at the first list of things it holds.
  Measured on 40 queries against 110 real specifications: one chunk per test
  case instead of per file moved top-1 retrieval from 30 % to 90 % and MRR
  from 0.393 to 0.914. Size was never the problem. One embedding standing for
  ten unrelated purposes was.
- `SizeLimited` wraps every parser in one place. Before that the cap lived
  only in the structured parser, and C and C++ lost 53 % of their characters
  past the window. One generated struct held 2,949,177 characters and was
  read to 8,000. It now splits into 374 pieces.
- `MAX_CHUNK_CHARS` is 8,000 because Ollama launches an embedding model with
  `-c 2048`. A model reads a fixed number of tokens and drops the rest with
  no signal: a 120 KB document and the same document with a distinct tail
  embedded to cosine 1.000000. `context_tokens` scales the cap and reaches
  the backend. nomic-embed-text accepts 8192. The retrieval gain of the
  wider window is not yet measured, so the default stays at 2048.
- A header is mostly declarations. Emitting a chunk for a function
  declaration took `widget.h` from 1 chunk to 5.
- A C header of macros has no definition, so it gave no chunk, and no
  search found a stack size in it. Of 18,844 C and C++ files of six public
  trees, 2,394 gave none. With one `file` chunk for a file that defines a
  value, 1,421 of them give 1,902 chunks, and no other chunk moved. 158
  more files hold an include guard with the body `1` and no value, and
  still give none. In a private firmware tree, 421 of 470 such files give
  2,826 chunks, 1,486 of them from 23 generated headers. A refresh of
  2,212 public headers embedded 154 texts, against 21,648 for the whole
  index. Hence `_values()` in `cpp.py`.
- One vector for a whole file of values stood for none of them. In a private
  firmware tree, 245 such headers gave 782 chunks beside 58,189 others. 150
  random values, asked for by name, by the words of the name, and in a
  question, with embeddinggemma-2:270m. The first number counts the first
  places, the second the first five:

  | a header is | chunks | name | words | question |
  |---|---|---|---|---|
  | one chunk | 782 | 50, 82 | 39, 59 | 41, 62 |
  | cut at blank lines, every line kept, 600 characters | 938 | 76, 123 | 62, 96 | 62, 91 |
  | blocks with a value, 1,500 characters | 857 | 91, 120 | 84, 110 | 75, 110 |
  | the same, 800 characters | 900 | 95, 126 | 86, 115 | 76, 117 |
  | the same, 400 characters | 946 | 96, 133 | 90, 119 | 83, 118 |
  | the same, no least length | 1,146 | 102, 133 | 87, 120 | 87, 125 |

  The other sizes also took a comment across a blank line, which moved at
  most 4 of the 150. 17 other questions kept each of their ten results.
  Over 7,987 files of public headers, 1,300 changed, 1,814 chunks became
  5,403, no other chunk moved, and none of the files lost all of its
  chunks. Hence `_blocks()`, and 400 characters, because a chunk for each
  short run adds 200 chunks for 6 more, 3 fewer, and 4 more first places.
  Text that the grammar reads as no value, such as a function declared
  through a macro, is in no block.
- A header of 7.0 MB with a blank line between its groups gave 880 chunks
  as pieces of 8,000 characters, and 1 chunk as blocks, because the blocks
  came on top of the pieces and passed `max_chunks`. The largest public
  header that gains by its blocks has 0.4 MB. Hence `MOST_BLOCKS` and
  `MOST_DIVIDED`.
- One generated JSON register map of 26.3 MB produced 32,768 chunks in 76 s.
  One index run logged 12,795 warnings for values that could not be divided,
  which is why the parser now reports once per file.
- A parser takes many times the memory of its text. A Python file of
  0.5 MB in lines of one letter took 488 MB in `ast`, and one of 4 MB
  passed 3.8 GB. A Markdown or C++ file of 64 MB of empty lines passed
  3.7 GB. With at most 1,000,000 words and signs for `ast`, and at most
  16 Mi characters for any parser: one chunk each, and at most 1,640 MB
  for a text of 16 MB. The longest text in ten public trees has 3.4
  million characters, and the longest Python file of 5,889 has 199,156
  words and signs. Hence `MAX_SOURCE_CHARS` and `MAX_TOKENS`.
- A YAML file of 1.1 KB, ten levels of nine aliases each, did not finish
  in 60 s, and the same with merge keys did not in 40 s. Both stop in
  0.01 s once the aliases are counted, each value once. Of 1,979 YAML and
  JSON files of eight public trees, 3 repeat a value, 5 at most. A file of
  19.5 KB just inside a bound of 100,000 takes 0.48 s and 364 MB. Inside
  1,000,000 it took 3.4 GB. Hence `MAX_REPEATED`. The date `2024-13-45`
  raised a ValueError in PyYAML, and a document with one now keeps its
  chunks, because the loader converts nothing but text.
- A Markdown title of 1 MB above 20,000 headings, a file of 1.1 MB, took
  more than 4 GB, because each chunk carries the title in its name. So
  did a JSON title, a C++ namespace, a Verilog module, a Python class, and
  a Word heading, the last in a file of 7.8 KB. With the names counted as
  they are joined, each stops in 0.04 to 2.1 s at 99 to 148 MB. Of 8,315
  files of eight public trees, the most is 65,126 characters of names in
  895 chunks. Hence `MAX_NAME_CHARS`, 64 Mi characters.
- That bound is for one file. 60 Markdown files of 72 KB, each with a
  title of 60,000 characters, took an index run past 4 GB in 2.8 s. With
  each name cut at 2,000 characters, the run keeps their 59,460 chunks, in
  6.6 s and 528 MB. The longest name in ten public trees is a heading path
  of 751 characters. Hence `LONGEST_NAME`.
- The walk of Tree-sitter gave each depth a new list of the names above.
  33,000 namespaces in 429 KB took 3.9 GB and a MemoryError, and each
  refresh then read the file again. With one joined name that stops at
  `LONGEST_NAME`, 0.27 s and 83 MB. Hence `Names.under()`.
- A definition repeats the text of each one inside it. A C++ file of
  20 MB, 400 namespaces around its comments, took more than 4 GB in
  11.4 s. A Python file of 50 MB in 95 nested classes and a Verilog file
  of 33 MB in 400 modules did so too. With the text counted before it is
  copied, each stops in 1.5 to 2.6 s. Of 7,477 text files of eight public
  trees, the chunks of one file hold at most 1.7 million characters, and
  at most 3.5 times its text. Hence `Lines`, with a bound of 16 times the
  file and never less than 64 Mi characters.
- 20,000 C++ functions on one line of 329 KB took more than 4 GB,
  because the size cap made a copy of the line for each function. With
  each text divided once: one chunk in 0.15 s and 57 MB. A one-line JSON
  file of 1.2 MB with 20,000 entries took 29.0 s against 5.5 s, nearly
  all of it the YAML reader. 900 functions on one line of 10 MB then
  parsed in 81 MB, and the index run took more than 4 GB, because it kept
  the text under each name. With each text held once, 900 values on one
  line of 1.0 MB take 1.5 s and 95 MB, and of 10.0 MB 16.0 s and 671 MB,
  because the run hashes the line for each name. A MkDocs search index of
  113,667 bytes on one line has 612 chunks and 69.6 million characters.
  With the bound of `Lines`, 64 Mi, it lost the name of each page. Hence
  a bound of its own, `MAX_SHARED_CHARS` of 1 Gi.
- A definition with no name spends nothing of `MAX_NAME_CHARS`. 30,000
  such namespaces around 500 long lines, 4.3 MB, became 15 million pieces
  of 190 bytes before `CountLimited` counted them, in 17.9 s and 2.8 GB.
  Stopped at 1,000,000 pieces, 1.2 s and 219 MB. Hence `MAX_PIECES`,
  counted before the pieces are made.
- A text that a bound of its parser stopped gave no chunk, so no search
  found its name. A generated file of 1,000 chunks or more already gives
  one chunk with its name and its head. A YAML file of 1.1 KB whose aliases
  multiply, a C++ file of 20 MB in 400 namespaces, and a Python file of
  100,000 signs gave 0 chunks each, and give 1 each. Hence `PastBound`.
- PyYAML makes an object for each value and each sign, about 14 us and
  600 bytes a token. 4 MB of `[1,2],` took 61.87 s and 2,693 MB for one
  chunk, and a GeoJSON file of 25.7 MB took 102 s and 4,070 MB. Stopped at
  700,000 tokens: 4.23 s and 241 MB, and 5.44 s and 309 MB, the same one
  chunk. A document just inside the bound takes 10.0 s and 453 MB. Of
  1,979 YAML and JSON files of the public trees, the most tokens is
  71,054. Hence `MAX_TOKENS`. 300 open keys above 4 MB of spaces took
  39.0 s, because each key stepped back over the spaces, and take 2.12 s
  with the answer kept for each end.
- A docx file of 61 KB with a first row of 1 MB above 6,000 long rows, and
  a workbook of 99 KB of the same shape, each took more than 4 GB, because
  each piece of a table repeats the first row. With a bound, each stops
  in 0.35 s at 258 and 303 MB. The Office file of the Apache POI test data
  with the most text gives 2.3 million characters. Hence a bound of
  128 Mi characters in `Rendering`.
- A deck of 121 KB that names one slide 2,000 times took more than 4 GB,
  and a deck of 30,000 slides ran past 60 s, because each lookup of a part
  walked the entries. With the parts counted and found in one lookup:
  1.5 s and 411 MB, and 1.4 s and 99 MB. A Word part of 60 MB of
  `<a b=""/>` packs to 123 KB, and its tree took 2.5 GB. The parts
  read of one file of the Apache POI test data hold at most 15 MB, and at
  most 32 times the file. The largest tree has 0.9 million elements and
  attributes. Hence `Package` and `MAX_NODES`. A deck of 149 KB lists one missing slide 3 million
  times, under a name of 10 MB, and each lookup read the name again. It ran
  past 60 s, and stops in 5.0 s with the length of each name counted.
- The count of bytes does not bound the time of the parses. A workbook of
  40 KB with 5,000 sheets on one part took 35.5 s, a deck of 23 KB with
  4,000 slides on one part 29.1 s, and one slide of 2.4 KB with 4,000
  frames on one diagram 23.1 s. With each part read once: 0.09, 0.02, and
  0.42 s. Of 650 public Office files, none names a sheet, a slide, notes,
  or a diagram twice. A program that copies a slide can leave its notes
  or its diagram to both slides, so both keep that text. Hence
  `Package.is_new()`, and the kept texts of `pptx.py`.
- A Word file of 9.6 KB with a namespace address of 8 MB and 500 tags took
  more than 4 GB, because the XML parser writes the address into each
  different name. A part of 4 million different names took 2.2 GB. A
  workbook of 62 KB with elements outside its rows took 1.4 GB, because
  only `parse_part()` counted the nodes. A document type after 4,096
  spaces was read. With the bounds of `_xml()` and `_Tree`: 45, 141, and
  822 MB, and the document type fails. In the Apache POI test data every
  part is UTF-8, the longest address has 73 bytes, and one part has at most
  251 different names. The 650 Office files give the same chunks, in 4.7 s
  against 3.7 s, because the count of the names is Python. Hence
  `MAX_ADDRESS` and `MAX_NAMES`.
- Of 60,000 damaged copies of three small Office files, about 18,000 raised
  an error of zlib, and a few an error of zipfile, of zstd, or of a name
  that is not UTF-8. Hence one `ParseError` that names the part, for each
  error of a codec.
- A workbook of 961 bytes with a cell in column `ZZZZZZZ`, number 8.4
  billion, took more than 4 GB, because a row writes a cell for each column
  up to its last. 200,000 rows with a value in the columns `A` and `XFD`
  ran past 60 s. With `XFD` as the last column and the cells counted
  before they are written: 0.0 s and 30 MB, and 1.2 s and 134 MB.
- A deck of 3,314 bytes holds 20,000 paragraphs, each inside the one
  before it, above a text of 1 MB. Each paragraph gave the text of all
  inside it: 10.0 s, then a MemoryError at 4 GB. With each text read
  once: 0.06 s and 1 chunk. A deck of 1,200 nested groups raised a
  RecursionError. Hence `descend()`.
- A Word file of 489 bytes with 1,200 nested runs, and one of 18 KB with
  a chain of 3,000 styles, raised a RecursionError. 400 paragraphs, each
  inside the one before it, in one table cell above a text of 10 MB gave
  that text 400 times: a MemoryError at 4 GB from 10.8 KB. With loops and
  each text read once: 1 chunk each, at most 0.1 s and 61 MB.
- The effect of an included file of attributes was the difference that it
  made to the first document that read it. An attribute that the first
  document had already set to the same value was in no difference, so the
  next document left `{name}` in its path and lost the include. No chunk
  of 1,779 public AsciiDoc files moved. Hence an effect that holds the
  value of each name the file defines.
- Four patterns of the includes started again at each character of a long
  run, so a line of 400,000 spaces, letters, or `tag::` was still in the
  parser when a limit of 60 s stopped it. So was an include of 100,000
  ranges, tested one by one against each of 100,000 lines. With patterns
  that read a line once, and the ranges taken in order: at most 0.05 s.
  On 300,000 random lines, option lists, and markers both readings gave
  the same result.
- An AsciiDoc file of 715 bytes, whose attributes each repeat the one
  before twice, took 2,078 MB and stopped the run. Nine files that each
  include the next one 20 times were stopped at 60 s. So was one tag of
  a file of 200,000 lines, included 20,000 times. With a budget for each
  expansion: 0.03 s, 4.1 s, and 2.4 s, at most 94 MB. The largest of
  1,779 public files spends 138,649 steps and 3,129,120 characters. Hence
  `_Budget`.
- A budget of 1.5 Mi steps, ten times the largest public file, took text
  from real specifications. In a private tree of 2,781 AsciiDoc files, 76
  spend more, and the largest spends 3,695,089 steps, because it sets
  files of attributes with about 430,000 lines together again in each
  chapter. Over the 2,851 files that the tree gives the parsers, 25 files
  changed, and 48 `table` chunks were lost. With one budget of 16 Mi
  steps, no chunk was lost, but five small documents that share one
  include that fans out took 61.9 s of processor time against 5.8. Of the
  steps of a real document, at most 472,357 are not for a file of
  attributes, and at most 3,222,732 are. With 2 Mi steps for the first
  kind and 16 Mi for the second, all 14,048 chunks are the ones that a
  parser with no budget gives, and the five documents take 7.7 s. The
  slowest of 26 hostile shapes of at most 32 MB sets 1 million names
  again, 9.0 s against 1.4. Hence `MAX_DEFINING_STEPS`.
- A step for each 256 characters of a definition did not pay for the
  search for its references, which starts again at each brace. A file of
  1.5 MB, in five documents of 1,100 includes each, took 66.4 s within
  16 Mi steps, and takes 0.2 s with a step for each brace. Hence the
  braces in the steps of `_definitions()`.
- One expansion kept each effect that it paid for. A file of 1 MB with one
  emoji, included 1,000 times with another value each time, took 3,855 MB
  within 16 Mi steps, and takes 298 MB with a bound on what it keeps. The
  largest real document keeps 39 MB. Hence `MAX_APPLIED_BYTES`, which
  counts four bytes for each character of a text that is not ASCII.
- The size of an effect left out the values that it reads, which its key
  keeps. A run over 160 documents, 0.06 MB together, took 5,183 MB, and
  takes 318 MB with these counted. Hence the key in the size of `_Effect`.
- An AsciiDoc file of 37 bytes that includes 60 MB of empty lines took
  6.25 s and 3,817 MB, because the list of lines was made before the
  budget judged it. With the length and the line ends of the text judged
  first: 0.09 s and 145 MB, and the same 2 chunks.
- `max_chunks` does not count a `table` chunk, so an AsciiDoc file of 420
  KB that includes one part of 930 bytes 20,000 times gave 10,847 chunks
  within its budget. The most tables of a public file are 40, in a Word
  file, and one specification has 966. Hence `INCLUDED_TIMES`, 10 times
  the limit, and one chunk past it.
- An AsciiDoc section with a large include copied the lines of the whole
  file. 10,000 such sections in 390 KB took 19.57 s, and take 1.33 s
  with no copy. One section of 20,000 tables tested each table for each
  include, 7.69 s, and takes 2.60 s in one pass over both.
- A C initializer of 1,500 terms raised RecursionError in the walk of the
  tree, because each term nests one level. Tree-sitter finds the sibling
  before a node from the root, so 80,000 lines of comments above one
  function took 13.82 s in C++ and 12.53 s in SystemVerilog. With loops
  that keep the open nodes: 0.09 s and 0.10 s, and 11 public trees gave
  the same chunks.
- The search for the title of an outline entry folded its page again for
  each entry. A PDF of 507 KB with 1,000 entries on one page of 339,000
  characters took 42.21 s in the process that indexes, and takes 0.15 s
  with the page folded once. The blocks of 300,000 random outlines are
  the same. Hence `Titles`. An outline built to spend `MAX_SEARCHED`
  takes 2.17 s.
- A PDF of 788 KB with 5,000 pages of 61,000 characters filled the memory
  of the child while it made the JSON, after the phase that reads. The
  parent took that for a reader that does not work. It rested every PDF
  for an hour, so a good PDF beside it gave 0 chunks. With the JSON made
  in the phase that reads, the file fails alone and the good PDF gives
  its chunk.
- A grammar that can read a text in several ways follows each of them.
  40 KB of `a<b>::` in a C++ file took 31.79 s and 2,411 MB, and 4 MB of
  `a<` ended the process with a segmentation fault under a limit of 4 GB.
  With a bound on the calls that Tree-sitter makes to its progress
  callback: 0.49 s and 78 MB, and 1.04 s and 712 MB, one `file` chunk
  each. The most calls of 4,663 real files is 2,317, for 114,060 bytes,
  and the most for one byte is 0.024. The callback works only with a
  source that is a function. 3,142 files of three public trees gave the
  same chunks, in 4.71 s against 4.51 s. Hence `_Allowance`.
- An exception that leaves a callback of tree-sitter 0.26.0 ends the
  process with a segmentation fault, and ctrl+c raises one in the main
  thread. From 0.26.1, one that leaves the callback that reads arrives as
  a `SystemError`, which counts as one file that does not parse, so the
  run goes on past a ctrl+c. A parse in a thread of its own took 0.2 to
  0.4 ms more a file. To hold the signals back until the parse ends takes
  0.05 ms. Hence `_signals_held()`.
- tree-sitter 0.26.0 passes an argument to the progress callback in a form
  that only Python 3.14 has. On 3.12 and 3.13 the first long parse ended
  the process with a segmentation fault. 0.26.1 and 0.27.0 pass the 875
  parser tests on 3.12, 3.13, and 3.14. Over 6,372 files of four public
  trees, 64,547 chunks, 0.26.1 reads 4 files in another way and 0.27.0
  reads 6. The largest change is an assembly header read as C++, which
  loses 26 declarations with the names of registers. 0.26.1 keeps the
  text that the callback returns: 20 parses of 124 KB left 3.7 MB, and
  0.27.0 left 128 bytes. docling-core of the `pdf` extra allows no
  version from 0.27.0. Hence the floor of 0.26.1, and two versions in the
  lock.
- The callbacks of Tree-sitter run Python, so another thread can enter the
  parser that is open. Two threads that read 4,000 C++ functions with one
  parser ended the process in 3 of 3 runs. 12 changed files and two first
  searches did so in `ish-mcp --http` and in one `Ish` session. A new
  parser takes 0.27 us, and 3,114 files of three public trees parsed in
  the same time with one parser and with one for each file. Hence a new
  parser for each parse.
- Tree-sitter also searches for a way out of an error, and on text that is
  no code the time is the square of the length. 104 KB of plain words in a
  C++ file took 2.55 s, 208 KB took 10.21 s, and 416 KB took 40.11 s. The
  calls do not show it: 100 KB of plain words made 769 calls, 0.008 a
  byte, fewer than real code. The slowest of 3,173 real files took 0.077 s
  of processor time, and 4 to 6 MB of generated code within the bound of
  the calls took 0.8 to 1.0 s. Stopped at 20 s, 400 KB and 1.6 MB of plain
  words took 20.0 s, one `file` chunk each. That is tree-sitter 0.26.0.
  From 0.26.1 the time grows with the length alone, and 400 KB of plain
  words takes 0.9 s. With no bound on the time, 1 MB of `a?b:` in a
  SystemVerilog file still takes 41.8 s with 0.26.1 and 12.9 s with
  0.27.0. A look at the clock takes
  0.22 us, at most 100,000 times a file. The clock is that of the thread,
  so only a slow machine can give another answer. Hence `MAX_SECONDS`.

- One fence pattern served Markdown and AsciiDoc, so a `----` thematic
  break or a `====` heading underline opened a code block in Markdown
  that never closed, and every later heading was hidden. Over 14,370
  files of six trees, 9 Markdown files read as 9 chunks and read as 61
  with a fence for each language. No other chunk moved.

- The C++ grammar drops a K&R definition, which the C grammar reads.
  With the C grammar as a fallback for a `.c` file that holds an error,
  16,358 files of eight trees kept every chunk. Six `.c` files that the two
  grammars read differently held no K&R definition. They were dense with
  macros, and the C grammar read each with more errors, so the C++ reading
  stayed. Hence the rule that a fallback wins only with fewer errors.

- The C++ grammar read `SC_MODULE(stimulus) {` as a function named
  `SC_MODULE`. In the SystemC reference tree, 1,243 chunks were named
  after a macro, and a constructor or a process inside a module had no
  chunk. With each macro written as the C++ it stands for before the
  parse, 978 files of 2,866 changed: 1,215 functions became 1,186 structs
  and 1,919 methods, 0 chunks are named after a macro, and 13 files give
  an error before and after. Every file that changed uses a macro.

- Two grammars read Verilog. Over 815 files of three public cores, Ibex,
  PicoRV32, and ZipCPU, tree-sitter-systemverilog left fewer errors than
  tree-sitter-verilog in 539 files, as many in 271, and more in 5. On the
  81 files of ZipCPU, 80 of them Verilog, it left an error in 35 against
  76. The Verilog grammar names no node, so a fallback to it needs rules
  of its own for 5 files. Hence one grammar.
- With a chunk only for each definition, 81 of the 815 files gave none:
  headers of `localparam` and `` `define ``, and settings files. With such a
  file as one `file` chunk, 1 file gives an error and 2 files of comments
  give nothing. 8,613 chunks in 1.9 s.

- The Office parsers ran over the 596 Word, PowerPoint, and Excel files of
  the Apache POI test data, many of them written to break a reader. 3,161
  chunks in 6.3 s, a peak of 168 MB, and no crash. 53 files fail: 43 are
  not a zip, as an encrypted Office file is not, 5 declare a document type,
  4 are damaged, and 1 is the file below.
- One test workbook shares one string of 1 MB among 8,100 cells. Each part
  is small, but the sheet shows about 8 GB of text. Read as it shows, it
  took 2.9 GB before the interpreter stopped it. Hence a workbook may show
  no more text than one part may hold, and it fails in 0.02 s.
- One workbook names its entries `xl\sharedstrings.xml` and `_rels\.rels`.
  Hence a part is also found by its name with forward slashes in lower case.
- SmartArt keeps its text in a part of its own. Five POI decks hold real
  text there, Euclid's five postulates among it, and the slide read
  without it holds a title alone.

- A PDF, FIPS 197 of NIST: 46 pages, 54 outline entries, tables, on 24
  cores, median of 5. `text` read it in 0.157 s in its child, 0.078 s
  in the process before. `docling` read it in 92.4 s, 2.0 s a page with
  the start of the child and its models, as 48 sections and 18 tables.
  The kept document is 0.18 MB, gzip of 2.07 MB, and reads back in
  0.026 s. Hence the kept document.
- A PDF of 1 MB whose content stream expands to 1 GB of spaces took
  2,078 MB in the process that indexed, and one of 3 MB took 4,061 MB in
  2.2 s, for 0 chunks. The text of 1,000 pages of FIPS 197 took 130 MB
  of address space in its child, in 1.6 s. Under a limit of 512 MB both
  bombs stop in 0.7 s, and the index process stays at 22 MB. Hence each
  reader in a child process, with a limit of address space.
- 1,000 pages of a PDF of 157 KB share one content stream of 8,000,000
  operators, and pdfium reads the stream again for each page: 211.6 s
  for 12,000 characters. The run waits for it. With a limit of 60 s for
  `text`, about 37 times the 1,000 pages of FIPS 197: the file fails at
  60.1 s, and the run goes on. Hence `wall` in `TEXT_LIMITS`.
- A tree of 471 files switched from `text` to `docling` with no extra
  read every file on every refresh, 0.31 s against 0.03 s, embedded
  nothing, and moved the generation each time, which drops the matrix of
  every reader. The PDF files held the new stamp back. With the stamp
  recorded past them: one pass of 0.107 s, then 0.013 s, 0 files parsed,
  and the generation unchanged. Hence a waiting file that holds no stamp
  back. The PDF kept the stamp of its `text` pass, so it was never stale
  again, and kept its `text` chunks under the `docling` stamp after the
  extra arrived. Hence `forget_stamps()`.
- A failure of the text reader on one PDF backed off every PDF of the
  process for an hour, `read_place()` of an answer too, and a
  RuntimeError with `alloc` in it marked a file read on any platform.
  Hence a failure classed by the phase of the child, not by its text.
- The docling child of FIPS 197 held 2.42 GB and 10.0 GB of address
  space. With `MALLOC_ARENA_MAX=2` it held 2.30 GB and 8.46 GB, in the
  same time. `OMP_NUM_THREADS=4` changed neither. Hence two arenas and
  a limit of 12 GB.
- A spike over two private specifications of 70 and 262 pages found that
  about half of the headings docling gives are false without the
  outline: note labels, table captions, running headers. Hence the
  outline first, then the numbered headings alone.
- docling writes its log to standard output. The first child wrote a log
  line before the JSON, and the parse failed. Hence a child that keeps
  its standard output for the document alone.
- A torchvision from PyPI beside the torch of the CPU index failed to
  load: `operator torchvision::nms does not exist`. Hence both from the
  CPU index in the lock.

### Indexing

- Pruning on absence from a walk was a real defect: a subdirectory that
  turned unreadable for one run silently pruned its files.
- An unparseable file that was never stamped was read again on every
  refresh, for ever, while `files_parsed` read as a clean no-op.
- A scan caught only the two errors of the parser port. Nine files, each
  under 101 KB, each raised another one: a ValueError for a YAML date with
  a month 13, a zlib error for a damaged docx, a RecursionError for 1,200
  brackets of JSON. In a tree with 6 good files, the first one ended the
  run with 0 chunks, and each later query of the tree failed. With each
  error counted as one file that does not parse: 6 chunks of the 6 good
  files, one warning with the count of 9, and the next refresh parses 0.
  A MemoryError is no such answer. Another program can hold the memory,
  and a good file then lost its chunks until somebody changed it.
- `json.dumps` writes an emoji as the two escapes `\ud83d\ude80`, and
  PyYAML reads them as two halves of a character. A title with one ended
  the run of its tree with a UnicodeEncodeError in the hash of the chunk.
  A file name that is not UTF-8 did the same. A tree of three files, one
  with such a title, gave 0 chunks, and now gives 5, with the emoji in the
  name. Hence `storable()`.
- 1,100 nested directories ended a run with a RecursionError and 0
  chunks. As a loop, the walk finds the file at the bottom, in 0.24 s for
  the whole run. A directory of mode 444 ended a run on Python 3.12 with
  a PermissionError. Hence a walk with its open directories in a list.
- Opening an index used to write to it. A refresh of four indexes wrote to
  all four with no file changed, that write was the second writer in a stall
  that ran for minutes, and it moved `PRAGMA data_version`, which cost every
  reader a 118 ms matrix rebuild per index.
- A search of `core/platform` once began a second index of 1,596
  chunks with nothing reused, because a vector is shared only within one
  index file. Hence the covering-index lookup.
- A parent that refreshed nothing and said nothing served an integration
  test index left one-fifth built as the answer to every root search for
  hours. Hence the warning.
- Refreshing a child under the parent's options pruned everything the parent
  rejected. `TestRefreshReadsEachTreeConfig` pins it against a real git
  repository, because the child has to be ignored, not merely untracked.
- Dropping a table without a vacuum kept the old source text readable on
  disk. `TestMigrationErasesOldContent` pins it.
- A stopped run keeps the expensive half. Restarting a killed firmware index
  reported `Embedding 6136 new chunks (256 reused)`.
- Embedding is bound by tokens, not by cores. On 14 cores with
  nomic-embed-text: 32 chunks of 3 tokens cost 0.8 s, of 50 tokens 5.3 s, of
  1300 tokens 236 s. Ollama pins an embedding model to one slot, so
  `OLLAMA_NUM_PARALLEL` changes nothing. About 270 tokens per second.
- The request batch is how long a search waits during an index run. Over 64
  definitions: 97 s at a batch of 64, 23 s at 16, 12 s at 8, while the whole
  run cost 97.2, 95.8, and 96.9 s. Vectors are bit-identical at every size,
  verified over 32 texts from 17 to 8,409 characters. The batch is 8.
- Under WAL a reader is never blocked by a writer. Against a writer
  committing 168k vectors, a second process opened in 0.4 ms, searched in
  120 ms, and listed chunks in under 1 ms. When a search feels blocked, look
  at the embedding queue.
- An index run once waited on a dead socket for 10 hours while the daemon
  stayed healthy. Hence the request timeout and the retry.
- A call against an index under a writer waited without a limit. One run
  held `index_status` for 1800 s, and the client gave up with no error. A
  store now waits 2 s for the lock and names the file. A status call also
  stopped bringing the index up to date first, which is what it was waiting
  for.
- Cold index of this repo (33 files, 104 chunks): ~87 s with Ollama, ~51 s
  with llama.cpp. A real firmware project (10k files, 30,317 chunks): 14 s to
  scan and parse, then about one chunk per second to embed. A whole tree is
  hours. Index the subtrees that matter and federate.
- A matrix file stamped with row counts alone cannot tell a replaced file:
  swapping the vectors behind two chunks leaves every count the same, and
  SQLite's own change counter does not move in WAL mode. Hence the
  `generation` row in `meta`, bumped by every write transaction.
- On a monorepo, a tree of two worktrees, 6260 and 6266 chunks, shares
  100 % of its chunk hashes with the main index: 0 to embed, 0.9 s to
  parse. A vector was shared only inside one index file, so each would
  have embedded for hours. Hence one vectors store per repository, keyed by
  the common directory every worktree reports alike. Moving 81,958 vectors
  of the 7 main indexes into it took one query of 2.4 s, and the
  testing index went from 163 MB to 19 MB.
- A scan rooted under `.claude/worktrees/` found 0 of 6260 chunks while
  `ignore` and `exclude` judged the whole path. Judged from the scan root
  instead, the main firmware tree grew from 6266 to 8152 chunks, because
  patterns that name the tree, such as `core/include/gen`, stopped
  matching when that tree was the one scanned. Hence the top of the
  checkout as the anchor, which gives 6260 and 6266.
- A worktree index under that monorepo joined every root search and nested
  under the main tree, which put the count of a root query back on the
  listing path. Hence a search reads the indexes of its own checkout.
- A server of 4 vCPUs with no GPU, 2,799 files of specifications. The
  schema of 0.11.0 kept all 11,626 vectors, reused 8,161, and embedded
  856 chunks at 0.3 a second. `doc_windows` then started the index
  again: 41,156 new vectors, nearly all windows, at 1.5 to 1.7 a second,
  about 7 hours. Search returned nothing at the start of each run and
  then only the files the run had reached.
- A pass that read every file again cleared the store first. On the 386
  files of the asciidoctor tree, 1,017 chunks, with a stub embedder of
  2 ms a text, a process that counted the chunks every 10 ms during a
  new chunk cap saw part of the index in 223 of 360 counts, and none of
  it in 25, three runs alike. With each file kept until its new rows
  replace it: 0 of 360, and the pass took 2.48 s against 2.49 s. Hence
  a full pass that never clears the store.
- A refresh dropped the files that were gone before it wrote the new
  ones. On the same tree, with `docs/` moved to `manual/` and 76 other
  files edited, a process that counted the 491 chunks of the folder found
  none of them in 175 to 189 counts of about 690, three runs. With the
  drop after the writes: all 491 in every count, 0.31 s a refresh either
  way. Hence a prune after the writes.
- A schema change dropped the vectors of an index with no shared store,
  which is every tree on a server. The same tree outside a repository,
  opened under a new schema: 996 texts embedded again in 2.2 s with a
  stub of 2 ms a text, three runs alike. With the vectors set aside and
  copied into the new tables: 0 embedded, 0.2 s. At the 1.5 a second of
  the server above, 41,156 vectors are 7.6 hours. Hence
  `VECTORS_VERSION` apart from `SCHEMA_VERSION`.
- Two releases that divide files in another way took one index from each
  other in turn, and so did two installs, one without a package of
  `extensions`. An index of 736 chunks, a copy of the code with a higher
  `CHUNKING_VERSION`: each turn read every file again and moved the
  generation by 53. With the older one leaving the index, two turns left
  every row as it was. The older code also dropped every table of an index
  with a higher schema. In one process, on 17,660 chunks, a refresh with
  no change took 27.3 ms against 26.5, a cold search 29.4 against 28.7,
  and a warm one 0.50 against 0.48, median of 9 runs of 25, or of 50 warm
  searches, in turns. Hence `division.py` and `StoreTooNew`.
- A server of an older ish left such an index and stayed the server that
  keeps it. A newer client then left each refresh to it: a new file was in
  no search, and `ish index` ended with exit 0, until the server stopped.
  Hence a daemon that gives the reason to each program that asks, and
  `ProblemKind.LEFT`.
- A newer ish built its tables after an older one had read the version and
  before it dropped a table. The older one then dropped the new tables. In
  a server that held the file open, each search gave "no such column".
  Hence `_alone()` and `_readable()` in `store.py`.
- A move of the vectors to the shared store in one transaction with the drop of
  the old table lost all of them. With a bound on the file size in place of a
  full disk, the index committed the drop and the shared store failed: 3,000 of
  3,000 vectors gone. A rebuild for a new schema lost 300 of 300 when another
  program held the shared store, or when the disk was full. With a copy that
  commits first, and a failed copy that stops the move: 0 in each case. Hence
  `_share_vectors()`.
- With every drop in one transaction, an index of an older schema with one
  damaged page of 300 vectors never opened again, and each open said that ish
  embeds the vectors again. SQLite takes no write in a transaction after it
  met damage. A server refreshed no tree after the damaged one. A shared store
  with such a page cost an index its 300 good vectors. With the table read
  first, and an error that names the file: the good vectors stay, and the next
  tree is current. Hence `StoreDamaged`.
- The copy to a shared store passes over each key that the store has. With a
  damaged page of data there, 299 of 300 vectors came out, and the index had
  dropped its own. With each vector read back before the drop, the index keeps
  its 300. On 20,000 vectors of 768 dimensions, the one move takes 374 ms
  against 335, median of 7. Hence `SHARED_VECTORS`.
- One damaged index gave a search of the folder above it exit 1 and no result,
  while one with newer tables gave a warning and 5 results. Hence
  `StoreUnreadable`, the base that each caller catches.
- An open session of that folder gave 0 of 50 chunks of the index after a person
  deleted it and built it again, because the new file got the same inode. After
  the delete of a damaged shared store, the index file itself stays the same one.
  A look at the mark of an index that a search leaves out takes 0.3 ms, and a
  session that leaves out none takes no look. Hence `IndexEntry.mark`.
- An index run parsed every stale file before it embedded any. The
  tree was three PDFs: FIPS 197 and its two halves. docling read them,
  with a stub embedder of 2 ms a text. The first PDF chunk came at the
  end of the run, 194.2 s, median of 5. With the parsed files written
  after each 30 s of parsing, it came after the first PDF, at 98.5 s.
  The whole run took 196.0 s against 194.3 s. The bound is a time, not
  a count of chunks. A tree that parses in seconds then has one parse
  and one embedding, and the progress line keeps its total. Hence
  `PARSE_SECONDS`. Inside the bound, a fast file before a slow one
  waited for the slow parse. With a fake clock, a file of 1 s before a
  parse of 3000 s was written at 3001 s. Hence the `slow` hint of a
  parser, and a write before each slow parse.
- A run kept each chunk that it parsed until it ended, and each text to
  embed. A tree of 871 MB of Markdown, 200 files, with a stub embedder,
  took a peak of 1,803 MB. 60 JSON files of one line each, 7 MB, gave 991
  chunks a file with the text of the line, and each chunk had a copy of
  it to embed: a run with no other bound ended at 4 GB. With each text
  held once, and a write at 64 Mi characters: 186 MB in the same 13.7 s,
  and 81 MB. The chunks of the largest of ten public trees hold 18 million
  characters, so such a tree still embeds in one batch. Hence
  `BATCH_CHARS`.

- A sparse JSON file of 20 GB, which takes no space on the disk, ended an
  index run with a MemoryError in 0.03 s. One of 1 GB took 2,080 MB and
  gave no chunk. With the size asked of the open file before the read:
  one chunk each, in 0.02 s and 31 MB. The largest file of ten public
  trees holds 6.2 MB. Hence `MAX_FILE_BYTES`.
- Python holds a text with one emoji in four bytes for each character. A
  Markdown file of 250 MB with one emoji took 1,222 MB before the bound of
  16 Mi characters applied. UTF-8 takes at most four bytes for a
  character, so its size answers first: 32 MB. Hence `MAX_TEXT_BYTES`.
- A preview split its whole file for the lines of one chunk. For two
  lines of a file of 99 MB in lines of three bytes, it took 2.63 s and
  3,660 MB. With the line ends counted and only the lines of the chunk
  cut out: 0.16 s and 219 MB. Hence `lines_of()`.
- One file that no encoding decodes held the new chunking stamp back, so
  each refresh read every file again. A tree of 3,318 files, 27 of them
  not in UTF-8, 13,075 chunks: a refresh of 30 s wrote about 480 MB, and
  a service made more than 4,000 passes and wrote 2 TB in under three
  days. A scratch tree of 300 files and one file in Latin-1, a stub
  embedder, a new stamp, median of 5: the third refresh wrote 449.7 MB in
  747 ms, parsed 300 files, and moved the generation in 5 of 5 runs.
  With each file that has no parse result left stale on its own and the
  stamp recorded at the end of the pass: 0 bytes in 7 ms, 0 files parsed,
  and the generation unchanged in 5 of 5. The second refresh, the one
  full pass, cost 445.6 MB and 746 ms either way. Hence a pass that
  records the stamp when it reaches its end.
- A refresh stores the vectors of a batch, and then the rows that name
  them. An `ish --sweep` between the two deleted 1 vector of a tree of two
  files. The new chunk stayed without a vector after one more refresh,
  because its file was not stale. With one lock for the whole work of a
  writer, the sweep waits, deletes 0, and each chunk has its vector. A
  refresh with no change, 2,775 files and 81,355 chunks, a stub embedder,
  median of 21 in turns, five rounds: 57.7 to 61.5 ms with the lock against
  58.0 to 60.6. To take and free the lock takes 9 us. Hence
  `sqlite/_lock.py`.
- An `ish index` opened its index and then waited for the lock, and an
  `ish --forget` that also waited got the lock first. SQLite then wrote to
  the deleted file: in 13 of 20 runs `ish index` exited with 0 and stored
  nothing. With the inode of the open file compared under the lock, and the
  index opened again: 0 of 20. Hence `StoreReplaced`.
- A sweep held the lock of each index that it listed, and the first
  `ish index` of a new worktree took only the lock of its own new index. It
  stored a vector before the prune and its row after: the sweep deleted 1
  vector, and one of 2 chunks had none after one more refresh. With a lock
  of the shared store that a new index passes once: 0 deleted, and each
  chunk has its vector. Hence `sweeping()`.
- The picker passed a held index by once. A file saved after the walk of the
  other program was then in no answer of the session, while the picker
  showed a fresh index. Hence `Ish.passed_by`, and a `Refresher` that looks
  again until the other program ends.
- An `ISH_*` variable of one shell decided how a stored index is divided. Four
  indexes of 374 files held `src`, `docs`, and `tests/unit/adapters` of this
  repository and a directory of `sources`, with a stub embedder. Two programs
  refreshed them in turn, one with `ISH_MAX_CHUNKS=5`: each of four runs of
  `ish serve --once` parsed 374 files. With the config files alone
  to decide: 0 files in each of four runs, and one warning. An index of
  origin/main with no such variable kept its rows, its stamp, and its
  generation. Hence `index_settings()`.
- The root of a source is an empty directory of this machine. A refresh of a
  home directory, with the source not in the user file, read that root as a
  tree of the disk and dropped its chunks. A program with `ISH_SOURCES` set
  knew the root, and one with no variable did not. Hence the test of
  `tree_base()` in `refresh_indexes()`. With the test after the plan, a home
  with no other index built nothing and said nothing. Hence `unnamed` of
  `plan()`.
- The model is in no stamp. A file edited under `ISH_MODEL` got a vector of
  the model of the files alone. After the person moved the model to the file,
  `ish serve`, `ish index`, and `--refresh` each embedded nothing, and no
  search found the file. With each chunk that lacks a vector read again: 1
  text embedded, and the file is found. Hence `paths_without_vectors()`. As an
  EXCEPT of two lists, the question took 25 ms on 70,000 chunks. It took 22 ms
  on 500 chunks beside 300,000 shared vectors, because it read each of them.
  With a lookup for each hash in the order of the index: 29 ms and 0.8 ms,
  median of 7. A refresh with no change of 385 files in three indexes took
  52.3 ms against 49.8.
- After a change of the model, `ish serve` filled the shared store for the main
  checkout, and a search of a worktree in between saved a matrix of 64 of its
  151 chunks. The worktree needed no write after that, so its generation
  stayed, and each later search missed the other 87. With a matrix that lacks a
  row never saved, and read again after a commit to the shared store: all 151.
  50,000 chunks of 768 dimensions, a random vector each, median of 9. A whole
  index: a warm query takes 3.4 ms against 3.6, and a cold one 7.6 against
  6.8. An index that lacks half of its vectors: a warm query takes 2.3 ms
  against 1.6. The next query after a commit of its own run takes 85 ms against
  84, and after a commit of another index 86 against 1.5. A cold query during a
  run takes 176 ms against 214, and with no run 175 against 4.3.
  Hence `_Kept.whole`.
- A config file with a syntax error in one tree that `ish serve` kept ended
  `ish --refresh` of its parent with an error, and the two trees beside it
  stayed old. `ish serve` with two trees ended with a traceback. With each such
  tree left out: one warning, and the others are current. Hence
  `Misconfigured`.
- `ish --refresh --max-chunks 2 "query"` said that the flag does not change
  the index. The search of the same line then refreshed the tree with the
  flag: 9 chunks became 3, and the next `ish serve` read every file again.
  Hence `Ish.take_as_current()`. `ish -i --refresh` and then ctrl+l gave a chat
  whose refresh did nothing, so it missed a file that came while the picker was
  open. Hence `after_a_refresh()`.
- A folder with a config file inside an indexed tree divided the files of the
  tree by its own rules. The tree was `src` of this repository, 262 files, with
  `max_chunks = 7` in a folder of 97 files, and a stub embedder. `ish index` of
  the folder and of the tree in turn, three rounds: each run wrote again all
  that it read, 168 and 3,980 chunks. With the settings of the tree for both:
  0 chunks in each of six runs. Hence `stored.owner()`.
- Two programs with two variables still divided an index through `ish index`
  and through a search on its way. An index of origin/main, 2,332 chunks of a
  tree with a config file, 68 of a second tree, and the documents of a source,
  kept each row, stamp, and generation through 24 runs of the commands, of
  `ish-serve`, and of the MCP tools, two with such an option set. A cold search
  through the CLI took 216 ms against 210, median of 9, and 215.0 against 212.5,
  median of 42, because it reads the config files once more. A warm search
  took 2.2 ms either way.
- One tree of rules for each path lost texts in both directions. A folder with
  an index of its own read the files that its outer index leaves out, and the
  rules of the outer tree gave no text of them. With the rules of the inner
  tree for each file below it, a config with `languages = ["python"]` there took
  the text of a Word file, of a note in cp1252, and of an include from a search
  of the outer tree. Hence `stored.rules_trees()`, which asks the index. It
  opens the index file for each text, about 0.2 ms, and only where two trees
  with different rules hold the path.
- The lines alone do not say which index holds a chunk. In a PDF that the outer
  index read with `docling` and the inner one with `text`, both had a chunk at
  lines 10 to 12. The section `4 Watchdog` of the outer one then showed the end
  of the section before it. Two encodings that both read one file did the same.
  Hence `Chunk.identity`, which the federated reader, the catalog, and the
  reader of the texts compare.
- An empty search of one folder read each name of the index to say that it holds
  nothing of the folder: 228 ms on 12,001 files, as long as the search. With one
  range of the sorted paths: 0.5 ms. Hence `holds_below()`.
- A search or `ish index` in the directory of a source that the user file does
  not name read an empty directory and dropped each chunk. Hence
  `of_no_source()`.

### Trees on a server

- The asciidoctor tree in a Subversion repository on `file://`, 386
  files, read as a tree with a stub embedder: the first refresh ran 1
  `svn info`, 1 `svn propget`, 1 `svn list`, and 193 `svn cat`, the
  includes among them, in 1.49 s. A second refresh with no commit ran the
  first three and no `svn cat`, 0.09 s. Its 1,001 chunks had the same
  text as the same files on disk, and the directory of the tree stayed
  empty. The disk scan had 16 chunks more, from a symbolic link to a
  file of the tree. `svn cat` gives a link as `link TARGET`, hence the
  listing leaves a link out.
- The same tree over HTTP from GitHub, at one commit, with the same stub:
  the first refresh sent 1 GET and 4 fetches, one of trees and three of
  files in batches of 64, in 1.39 s. A second refresh sent 1 GET and 1
  fetch of trees, 0.31 s. Its 1,001 chunks had the same text as a clone,
  and the directory of the tree stayed empty. The listing of 357 files
  took 0.58 s, and 175 files read in 0.42 s. git gives a link as a blob
  of its target name, hence the walk keeps only the modes of a file.
- urllib opens a new connection for each request. On a server, 21 s of
  45 s of fetches went to `connect` and the TLS handshake, about 1 s for
  each of 44 requests. The asciidoctor tree over HTTPS from GitHub, a
  listing and 20 reads of one file each, median of 5: 23 connections
  and 5.97 s with urllib, 1 connection and 4.02 s with the connections
  kept. Hence `_connections.py`.
- Nothing bounded an answer of a git server, what a pack expands to, or
  the files of a listing. With a limit on each, the 352 files and 175
  reads of the asciidoctor tree, replayed with no network, median of 5:
  a listing takes 0.72 ms against 0.66, and the reads 8.9 ms against
  10.9. The largest public tree tried, chromium, lists 526,157 files in
  4.4 s with a peak of 280 MB, a quarter of the limit of entries. Hence
  `_limits.py`.
- An answer of 14 KB that names one folder 4,990 times listed 4,990,000
  files at a peak of 1,672 MB, below a limit of 5,000,000 entries. An
  emoji in each path made each of its characters 4 bytes, which a limit
  on characters does not see. A listing of 100,000 files with paths of 55
  characters peaks at 66 MB, 25 MB of it the listing, and 9 MB the paths.
  With 2,000,000 entries and 256 MB of paths, a listing just below both
  peaks at 872 MB. Hence `TREE_ENTRIES` and `PATH_BYTES`.
- One fetch of 960 MB, 15 objects with no compression, peaked at 2,904
  MB: the answer, the pack joined from its lines, and a copy of the pack
  as `bytes`. With the joined pack itself read, 2,010 MB. Hence a
  `pack_of()` that returns a `bytearray`.
- A git pack of 63 KB whose deltas copy one byte at a time, 33,554,432
  instructions, took 11.7 s to read. The 1 GB limit of a pack alone
  allows about ten times as many. The whole history of this repository,
  12,193 objects and 9,239 deltas, holds 107,402. With a limit of
  10,000,000, the hostile pack stops after 3.9 s. The pack of this
  history takes 262 ms against 252, median of 9. Hence
  `DELTA_INSTRUCTIONS`.
- http.client reads a chunk whose size is not valid with no end. On
  this machine, `read(1000)` then gave 64 MB, all that the server sent,
  and `read1(1000)` gave 32 KB. The MemoryError of such a read ended the
  refresh of the trees after it. Hence `read_within()` for each body, and
  a refresh that goes on past a MemoryError of a tree on a server.
- http.client reads the status line, each header, each size line of a
  body in chunks, and each trailer as one line, and the timeout of a
  socket limits one packet. A server on this machine that sent one of
  them a byte each 0.1 s held a request with a limit of 2 s until the
  server stopped, after 12 s, on a kept connection and through urllib
  alike. With every read through a reader that knows a deadline: 2.0 s
  for each. A body of 400 MB takes 0.35 s over http with it and without
  it, and 0.54 s against 0.52 over https. One TLS record or one handshake
  that arrives a byte at a time ends at the timeout of the socket as a
  whole, on Python 3.12 to 3.15. Hence `set_up()` in `_http.py`.
- A server listed its tree and then stayed silent, and each changed file
  waited for its whole timeout, one after another. With 40 such files and
  a timeout of 0.5 s, a refresh took 20.2 s for git and 20.1 s for svn.
  With the real 600 s and 300 s, that is 6.7 and 3.3 hours before the next
  tree. With each request after the first timeout failed at once: 0.6 s
  and 0.5 s, all 40 chunks kept, and 1 warning. A process that reads files
  for an answer never calls `prepare()`, so a time ends the silence too.
  Hence `Silence`.
- `subprocess.run()` keeps all that a command writes. A program in the
  place of `svn` that wrote a file of 1,200 MB took a peak of 2,431 MB.
  Stopped past 512 MB, 537 MB. A listing of 2,000,000 files with paths of
  70 characters, about 460 MB of XML, peaked at 3,405 MB as one tree of
  elements and at 1,067 MB with each element emptied after its use, in
  14.2 and 12.5 s. A real `svn list` wrote 225 bytes a file with such
  paths. One `svn cat` takes 8 ms either way. Hence `OUTPUT_BYTES`. A
  kill of `svn` alone left the `ssh` that it started, which held the
  pipes. Hence a session for each command, and its end at the exit of ish.
- One file past a limit fails the whole batch it comes in. 300 small
  files and one such file, with one reader: 87 fetches, against 5 with
  no such file, because the batch stayed small. A read that waited for a
  small file of the batch got the error of the large one. With each blob
  of a failed batch asked for in smaller batches, and the others at full
  size: 13 fetches, 9 to 17 by the place of the file, and it fails alone.
  Hence `_share` in `source.py`.
- A refresh goes on past an `OSError` of a server alone. One damaged line
  of a pack raised an IndexError, and no tree after it was refreshed. A
  file name that is not UTF-8 raised a UnicodeEncodeError in the store. A
  tree entry with a mode that git does not write was left out of the
  listing, so its file was pruned. Hence a source that raises
  `FileSourceError` alone, and the tests with mutated replies.

### Answering

- A stored index holds where a chunk is, not what it says. On the first
  real question against a tree of 74,737 chunks, retrieval put the
  expected section first and second, and the model still said the
  documents did not cover it: every chunk had empty text, and the model
  read 696 tokens of titles for ten sources. Read from the file, the same
  question read 2,867 tokens and cited the expected section. Hence
  `read_lines` in the answer use case.
- Ollama starts a model with a window of a few thousand tokens and drops
  the rest of a prompt with no signal. An answer may send 60,000
  characters. Hence `num_ctx` of 20,480 on every request.
- A model with no citation feature cited a source by its title instead of
  its id, which the use case drops. Naming the id as the bare number in
  the prompt fixed it on claude-haiku-5-5 and qwen2.5-coder:7b.
- First scored run of `ask`, 25 questions over a private specification
  tree of 74,737 chunks, claude-sonnet-5-5 through claude-cli: the
  expected section cited for 14 of 21 answerable questions, all 4
  unanswerable ones refused, 5.4 s and 8,126 input tokens a question,
  median. Six of the seven misses never reached the model: the expected
  section was not in the ten chunks retrieved. Given the section, the
  model cited it 14 times in 15. Retrieval is the limit, not the model.
  claude-haiku-5-5 scored the same 14, question by question.
- Recall over the same 21 questions: 16 at 10 chunks, 20 at 30, 21 at 50.
  The expected spec ranked 15th to 32nd behind test cases that share the
  wording. A cap per file reached 17. A rerank by claude-haiku-5-5 of the
  top 50, from the first 300 characters of each, put all 21 in its ten:
  21 of 21 cited, 21 of 21 answered, 4 of 4 refused, in three runs out of
  three. 13,984 rerank and 7,639 answer input tokens, 11.6 s, median.
  At 30 candidates it fell to 19, because one source ranked 32nd. Hence
  `rerank_model` and 50 `rerank_candidates`.
- Follow-up searches, the same 25 questions, rerank and claude-haiku-5-5,
  `ask_turns = 3`: 19 answered in one turn. The model searched again for
  2 hard questions and for all 4 uncovered ones, and still refused the 4.
  20 of 21 cited, the miss the q07 label that accepts one of several
  sources. 14.8 s against about 13, 0.4 cents against 0.3 an answer. An
  agent that greps the tree found a firmware handler that ish cannot,
  for 211k input tokens, because the handler is one case of a switch
  that one chunk holds whole.
- A register table that a specification assembled with `include::` held
  the directives and none of the values, so the question "which registers
  control the watchdog timer, with reset values" found the names and no
  values. 21,820 includes over 2,488 AsciiDoc files, 90 % through an
  attribute path. With includes resolved, the same question found all 13
  registers with precision and reset value in the first search, where it
  had needed three follow-up turns. A register table split by the cap kept
  its header only in the first piece, and one table holds one embedding of
  up to a dozen registers. The re-index embedded 6,841 chunks in 85 minutes,
  about 1.3 a second, and the other trees parsed again in under a minute.
  The 25 questions scored 20 of 21 cited, 21 of 21 answered, 4 of 4
  refused, the miss a label that names one section of two valid ones.
  Answer input rose from 9,839 to 16,203 tokens, output from 2,747 to
  4,257, 0.43 to 0.5 cents. Hence `asciidoc/_includes.py`.
- The miss was the cost of resolving includes into prose. A section of
  1,109 characters of prose and four includes grew to 15,417, its first
  chunk mostly register rows, and it fell from the top 50 to rank 141 for
  the question its prose answers. With an include of more than 600
  characters split into a `table` chunk of its own, the 25 questions
  scored 21 of 21 cited, 21 of 21 answered, 4 of 4 refused, the register
  question still found its 13 rows in the first search, and an answer read
  9,388 input tokens and wrote 3,254, 0.45 cents. Hence `INLINE_CHARS`.
- An include named any file that the process could read, and its text
  entered the index and the replies of a server over HTTP under the path
  of the including file. With each include kept in the tree of the index
  and the sources, five public trees of 2,557 AsciiDoc files gave the
  same 35,980 chunks before and after. A subtree whose includes leave it
  changed only in the chunks that such an include reaches: 2 of 106, 1 of
  726, and 2 of 35. A parse of 303 files that resolve most of their
  includes took 0.85 s against 0.72 s, median of 5, because each read
  resolves the path again. Hence `Within` and `Confined`.
- A server on a directory of a tree reads the index of the whole tree. A
  chunk of that index can count, rank, or divide by an include outside
  the served directory. Its symbol, its heading, and its terms come only
  from the lines of its own file, so no text of the include reaches a
  reply once the server reads the text again under its own gate.
- `refresh_indexes()` reads the configuration beside each tree again, and
  only *overrides* survive it, so a `cache_dir` set on the settings it is
  given is lost and the run writes to the default index. A test run that
  meant to fill a copy refreshed the index a resident server kept. Hence
  `cache_dir` from the given settings in `_open_to_refresh()`.
- `claude -p` run inside a tree loaded the auto memory of that tree with
  `--setting-sources ""`, and on 2.1.296 also with
  `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`:
  5,534 input tokens either way. Run in an empty directory, it loaded none,
  2,300 tokens. A managed policy of an organization still loads. Hence an
  empty directory for every call, and the Anthropic API for a server.
- `claude --bare` skips the login as well as the hooks. The claude-cli
  backend turns off settings, tools, and MCP servers one by one instead,
  and runs in an empty directory.

- An answer read each chunk from its file, parsed again with its
  includes resolved, and kept 32 files. On a 4-vCPU server with
  claude-cli, one answer spent 20.0 s reading cold and 8.0 s on the next
  question, against 5 s for the rerank and 9 to 12 s for the answer.
  Parsing the 1,882 files of the tree once at start took 87.5 s and a
  peak of 645 MB, and the next answer read in 0.0 s: 21.9 s against
  37.5 s. Hence `ask_files` and `ask_warm`.

- An answer used acronyms such as AE, AGC, and SHT, and the ten chunks it
  read never spelled them out: asked to list the terms its sources
  define, the model listed none. The tree held 61 files with an
  abbreviations or glossary section, and spelled out AE in 10 files. A
  glossary built from the tree, with the test of Schwartz and Hearst
  (2003) for each definition, found 131 acronyms in two local
  specification trees and 129 on the server, and named AE and AGC in the
  same answer, each cited to the chunk that spells it out. It added
  15 s to the 87.5 s that parsing the tree at start took. Hence
  `application/glossary.py`, and a meaning only from the results.

- One search ranks every chunk on one scale. For a question about one
  test mode of a firmware tree of ten indexes, the 50 candidates held 25
  docs, 25 tests, and no code: the best code chunk scored 0.751 against
  0.755 for the 50th, while 29 firmware files handle the mode. 15 of
  the 50 repeated another candidate word for word, and the rerank was
  told to prefer a rule over a test, so 6 answers of 6 read 10 docs.
  With a fifth of the candidates kept for each of doc, test, and code,
  one copy of each text, and the type in each title, the 25 questions
  scored 21 of 21 cited against 20, 4 of 4 refused both times, and 6
  questions that need code or tests 6 of 6 against 4. An answer wrote
  2,223 tokens against 1,587, took 25.2 s against 18.3, median, and
  cost $0.070 against $0.061, mean, as claude reports it. Hence
  `application/candidates.py`.
- 17 follow-ups of a chat, each labeled with a section of the tree:
  searched alone, the expected section was among the 50 candidates for
  8, joined to the question before it for 13 in two searches, and in
  one search for a query that claude-haiku-5-5 wrote from the history
  for 15, MRR 0.073, 0.222, and 0.269, for $0.0003 a follow-up. The
  written query differs from run to run, and so does its rank: one
  follow-up ranked 1st in one run and 11th in the next. Run as chats,
  with brief replies, 13 of the 17 follow-ups cited the expected
  section and 14 read it, at $0.048 a follow-up. Two of the misses have
  labels that no query found. Hence `query.md` and `query_for()`.
- 41 questions, answered by claude-haiku-5-5 in place of
  claude-sonnet-5-5: 37 of 37 cited, 4 of 4 refused, at $0.0074 an
  answer against $0.0699, and 36.3 s against 26.0, median, because haiku
  thinks for about half of what it writes. A judge that read both
  answers to 10 questions beside the expected section scored sonnet 20
  of 20 correct and 19 of 20 complete, and haiku 19 and 18. Accuracy
  comes first, so sonnet answers, and haiku reranks and writes the
  query of a follow-up.
- With a candidate of each type, 41 questions used one turn, except
  one hard question and the four the tree does not cover. Those five
  with `ask_turns = 1` against 3: the hard one cited in 41 s against
  63, the four refused in 20 to 25 s against 22 to 40, and $0.369
  against $0.553 for the five. Hence 1 in the example of the docs.
- Answers that say in one or two sentences what code does or what a
  test checks: 37 of 37 cited on the same 41, 1,959 output tokens
  against 2,409, $0.0605 against $0.0699, 23.6 s against 26.0.
- 10 more questions over six topics, whose answers sit in code or tests,
  scored 10 of 10 with the candidates of each type, after one label
  that named one function of two that answer was widened. $0.068 and
  28.2 s an answer.
- Each turn of a `claude-cli` answer was a new process that wrote its
  whole message to the prompt cache again, and the next turn read none of
  it. On one question the cache writes were 76 % of the cost of the
  answer, written for 1 hour at twice the price of an uncached token.
  Hence `prompt_cache` of `5m` by default.
- claude puts a cache breakpoint only at the end of the system prompt
  and at the end of the message. A probe of two calls that share 7k
  tokens read none of them from the cache with one message or with
  separate content blocks. It read them with the shared part in the
  system prompt, and with `--resume` of the first session. Hence
  `resume_turns`: on 7 questions, the same questions cited at a third
  less cost.
- A resumed call reports `total_cost_usd` for the whole session, so a
  turn first counted the turns before it again. Hence the cost of a
  resumed turn is the total less what the session spent before.
- A chat, 3 follow-ups each 6 minutes after the first question, all
  cited in every arm. A follow-up cost $0.070 when it resumed the session
  with a cache of 1 hour, against $0.088 as a new process with a cache of
  5 minutes. A resumed 5-minute cache read 0 tokens after 6 minutes,
  because it had expired. The first question costs more with the longer
  cache, so one follow-up comes out even and each more saves. Hence
  `chat_prompt_cache` of `1h` and one session for a chat.
- With `--autocompact 100000`, claude summarized a session at about 73k
  tokens. It refuses to summarize a session of one large turn, and
  resuming that session still works. After a summary, the model holds
  only a summary of the earlier sources. Hence a chat sends a source
  again after a summary, when a later question needs it.
- claude-haiku-5-5 as the checker of claims accepted 12 of 86 claims
  that their quotes do not support. Hence `check_model` stays as it is.

### Embedding

- Task prefixes: measured on this repo with nomic-embed-text over 16 queries,
  top-1 accuracy 62 % without, 75 % with.
- Importing the `ollama` package cost 176 ms, 71 % of a warm query, while the
  request itself takes ~38 ms. Hence `urllib`.

### Ranking

- A person often searches with another word than the documents use. Over 61
  labeled questions on a private tree, a wordbook of 8 groups touched 24. The
  expected place was in the first ten for 39 against 37, and the MRR of the 41
  older questions was 0.572 against 0.563. 6 places moved up and 9 down, most
  of these by a few places. For 7 missed questions with words chosen for them,
  the widened query found 2 in the first ten against 0. Joined with the order
  of the plain query, by the places in both, it found 1, and took two searches.
  Hence one search, for the widened query alone. To read the words of a book
  of 2,000 groups takes 6 us a query.
- The abbreviations that a tree spells out, added with nobody to choose, moved
  10 places up and 8 down. One of them was a pun that the text makes of a
  product name, and the question with that name lost its place. Hence
  `ish words suggest`, which adds nothing.
- The first wordbook of a tree followed a link. A server over HTTP then gave
  `Also searched: hunter2.` for a link to a file with `PASSWORD = hunter2`, and
  `ish words add` wrote a line to the goal of a link in a cloned tree. Hence
  `BookFile.real()`.
- `definitions()` split the text before each acronym from the start of the
  file. One line of 200 KB took 34.8 s. With at most 1,000 characters read
  before each, 220 KB take 0.3 s. Hence `BEFORE`.
- `hidden_types` also hid the one table that defines the name a query gives.
  On an index of 28,700 chunks, 28 questions: with the lookup of a row past
  the hidden types, one question found its place at 2, where the first 50
  did not hold it, and one other moved from 34 to 35. With the whole type
  shown, 11 of 20 places moved down and 1 moved up.
- Removing filler words, such as "how", "the", and "please", from 27
  labeled questions moved the expected section lower for 8 and higher
  for 3: MRR 0.628 against 0.607, 25 against 24 in the top 50. The
  embedding model reads those words as part of what is asked. So a
  query keeps its words.
- The result filter used to run after the top slice. `--type code` returned
  nothing at a limit of 20 and two results at 100, because no code chunk sat
  in the slice.
- The `is_code_like` gate, measured on this repo over 20 queries:

  | ranking | conceptual | identifier | combined |
  |---|---|---|---|
  | vector only | 90 % / MRR .925 | 90 % / MRR .910 | 90 % / MRR .918 |
  | hybrid, always on | 80 % / MRR .883 | 90 % / MRR .950 | 85 % / MRR .917 |
  | hybrid, gated (shipped) | 90 % / MRR .925 | 90 % / MRR .950 | 90 % / MRR .938 |

  Fusing a lexical order into a plain description costs 10 points of top-1.
  A 3:1 weight sweep still lost 5. The gate is not a nicety.
- Symbol names and a heading path are indexed for the lexical half. Dropping
  the body cost nothing measurable.

- The lexical half kept the ASCII letters alone, so `særlige` gave `s
  rlige` and a name in Cyrillic gave no word. On 200,000 random ASCII
  texts and the 16,924 ASCII names of this repository, the words of any
  script are the words of before. The benchmark did not move: 50 % and
  MRR 0.631 over 20 queries. 16,965 names past ASCII split in 96 ms
  against 25. On 10,000 chunks, to write the words of an older index
  again takes 7 ms with no name past ASCII, 22 ms with 1,000, and 151 ms
  with 10,000, once. Hence `WORDS_VERSION` apart from the schema and the
  chunking stamp. An older release opens the index. The rows that it
  writes after that keep its words until their file changes.

- A test repeats the words of the code that it tests, so it ranked above
  that code. 170 questions, each written from the source with no search
  result in view, nomic-embed-text. The first result was right, before and
  with `reorder()`: 40 % and 60 % of 90 over this repository, 45 % and 52 %
  of 40 over httpx, 30 % and 45 % of 40 over LevelDB, which chose no value.
  MRR 0.485 to 0.668, 0.520 to 0.636, and 0.412 to 0.548. The 20 older
  queries went from 55 % to 80 %. By kind, over all 170: behavior 14 % to
  38 %, names 70 % to 100 %, tests 50 % to 55 %, and questions that a guide
  answers 64 % to 45 %. Of three parts, on 45 questions held back: the
  names alone 47 %, with the types 53 %, with the words in place of the
  types 49 %, all three 64 %. 50 to 200 texts read, 100 to 400 candidates,
  and a gain of 0.05 to 0.1 for the words gave the same within two
  questions. Hence `reorder()`.
- An exact name alone was not enough. A query of one name reads no text, so
  `parse_config` lost the lift of the lexical half for `parse_config_file`.
  165 names of the three trees, each cut by its last word: the symbol was
  first for 143 with no `reorder()`, and for 155 with a gain for a symbol
  that holds every word. Hence `PART_GAIN`.
- With 400 candidates and four times as many for each half, a name over 7
  indexes of 12,600 chunks built 11,222 chunks for one search. With 200 and
  a slice of at most 400, a fake embedder, warm, median of 15, with no step
  and with it: a name 5.0 and 24.9 ms, prose 2.2 and 25.9 ms, a name in a
  sentence 4.8 and 41.6 ms. A query of 5,300 different words took 2.3 s in
  the step, and takes 35 ms with the first 64 words alone. Hence
  `MAX_FUSION_WIDTH` and `READ_WORDS`.
- One chunk of a reference table holds dozens of names, and its vector
  cannot tell them apart. With a fake embedder, 100 names of rows, found
  among the first 5 results, the name alone and in a sentence: 5 and 3 on
  1,000 tables of 60 names, 31 and 11 on a public API specification, and 12
  and 1 on a public ISA specification. With the names in a table of their
  own: 100 and 100, 88 and 86, and 94 and 68. The names in `chunks_fts` found
  3 of 40, because the fusion gives the best keyword match place 124. Hence
  `rows_of()`. On 60,000 chunks, a log of 100 names took 227 ms against 15
  with one lookup for each name. With one lookup for all, it takes 10.4
  against 8.8. An AsciiDoc file of 72 KB that includes one part 3,000 times
  spent 19.5 s in `row_names()`, and spends 0.1 s with the steps of a file
  counted. Hence `MOST_ROW_STEPS`. A server on a folder told by the place of
  a result whether a file outside the folder has a row of a name, for 20 of
  20 names. Hence no lookup in the index of a tree above it.

### Latency

Profiled against a real 7,834-chunk index across three federated indexes:

| | |
|---|---|
| process floor (`ish --version`) | 60–80 ms |
| numpy import | 54 ms |
| yaml import | 22 ms |
| build embedder, open indexes | 33 ms |
| embed the query (HTTP to Ollama) | 54 ms |
| scan every vector | 48 ms, was 276 ms |
| whole CLI query | ~380 ms |

- The scan grew linearly with the index. Scoring it as one matrix and reading
  only the winners brought 276 ms to 48 ms. The multiplication is 1.3 ms.
- On 23,215 chunks over 8 federated indexes: TUI startup 0.77 s, keystroke to
  results 0.16 s, was 0.42 s. Three things paid: the scored matrix is kept
  between queries (reading 71 MB of blobs cost 118 ms a query), the store
  over-fetches only when something trims (a plain query built 2,311 chunks
  to return 50), and a recent query is not embedded twice (a backspace costs
  a lookup, not 79 ms).
- Typing 24 characters against a slow backend once ran 24 searches. With a
  generation stamp it runs 9.
- One widget per chunk cost 2.4 s before the first keystroke on 11,543
  chunks. Capped at a page, 0.82 s.
- The query field usable at 0.34 s against 0.77 s when it waited for the
  index.
- `ish-complete` costs ~107 ms a Tab, nearly all interpreter start.
- MCP: ~58 ms per `search_code`, against ~190 ms for the same query through
  the CLI. A resident server answers in about 130 ms. `build_index` per call
  once cost 390 ms through Neovim against 135 now.
- On the same monorepo, 7 sibling indexes, 9,231 files, 72,995 chunks,
  224 MB of vectors, a root query through the CLI, cold, median of 5: 1110 ms → 629 ms
  when the federated count became a sum of counts rather than a listing of
  73,000 chunks; 670 ms → 213 ms when the matrix came from a mapped file
  beside each index rather than from the blobs. The mapped file loads in
  18 ms against 310 to 460 ms for the blobs, and the first run after a
  change writes it in about 1.2 s.
- After one changed file, a query read every vector again. A scratch index
  of 50,000 chunks of 768 dimensions, a hash stub, one file of 100 chunks
  written, median of 10 runs in turns: the next query took 343 ms in the
  process that wrote, and 470 ms in another process that held the matrix,
  which also wrote the file of 154 MB. With the matrix brought up to date
  from the hash of each row: 72 ms and 72 ms, and the file waits for
  close. 26 ms of it reads the id and the hash of each row, and 26 ms
  copies the rows. A cold query with the file in place took 7.5 against
  7.6 ms, a warm query with no change 4.00 against 3.96 ms, and the write
  20.3 against 20.4 ms. Hence `updated()` in `_matrix.py`. A hash names
  one vector only while no prune and no new table come between, so
  `add_vectors` keeps a stored vector, and `_proof()` reads both.
- A search of a parent opened each index to write, converted its tables, and
  wrote its matrix file. With a reader for each, on 70,000 chunks of 768
  dimensions in 7 indexes, a stub embedder, in turns: a cold search took
  57.0 ms against 56.6, median of 41, a warm one 6.6 against 6.6, median of 165,
  and the first one after a write 9.5 against 9.8, median of 45. For one tree
  of 10,000 chunks, 36.4 against 36.5 ms cold, and 0.88 against 0.87 warm. With no
  matrix file, a cold search of the parent took 361 ms against 429, median of
  9. A second one then took 60 ms before, and a reader takes 361 again, until
  a search of each tree or a refresh that changes it writes the file.
- SQLite cannot open a file in WAL mode with `mode=ro` in a directory of mode
  555, unless its WAL files are there. `immutable=1` opens it, and beside a
  `-wal` file it missed each commit that waited there. Hence a choice for
  each file alone, in `_open.py`.
- A search read the ids of the best chunks in one statement and their rows in the
  next. A program that writes a file again gives its chunks new ids. So a search
  between the two statements lost a file that was there all the time: 4 of 13,590
  searches beside edits and `ish index --reindex`, in 5 minutes. In one transaction:
  0 of 54,002 in 20 minutes, beside 110 moves of a folder, 43 `--reindex` runs, and
  62 ends of the daemon, 30 of them by SIGKILL. That leaves out the time from a
  forget of the index to the end of its build. Hence `_in_one_state()`.
- A session kept each search that it replaced open. While another program
  forgot and built one index again, its descriptors went from 17 to 210 in 16
  turns. With each one closed once no thread reads it: 17. Hence
  `Ish._drop()`. The error of an index that a search leaves out held the
  readers of that search. In a directory that takes no new file, with three
  trees beside, one of them of such an index, 300 questions took a session to
  245 descriptors. With no traceback and no context in the error: 17.
- A session of a parent searched for 20 s while another program committed,
  vacuumed, forgot, and built one index below it again, 1,352 changes. At the
  end it gave 1 name of 27, because it had looked between the file of the index
  and the tree in it. With such a file asked again: 27 of 27 after 2,318
  changes in 30 s, and no error. Hence `IndexCatalog.unnamed()`.
- The matrix file of format 2 first took the name of format 1. An older
  release beside it read the file as damaged, and so did the new one: each
  read every blob and wrote its own file, 435 to 470 ms for a first query
  against 17 to 22 ms, and a peak of about 400 MB against 217 MB, on
  50,000 chunks. Hence a name for each format in `MATRIX_SUFFIXES`.
- A query inside the firmware tree of 6,266 chunks walked the tree before
  it answered: 691 ms cold, median of 5. Beside an `ish-serve` that keeps
  the tree it reads what is stored, 274 ms. At the root, which never
  walked, 323 ms against 329 ms. `index_status` at the root built 74,459
  chunks to count them by language, 981 ms a call, and a repeated call
  costs 2 ms while the count and the last finish of the server stand.
- A search only reads, and the daemon refreshes behind it. A tree of 6,250
  chunks in 625 files outside git, a stub embedder, cold processes, median of
  5, the two versions in turns. Beside a daemon that runs: 177 ms to the first
  result and 216 ms to the end of the process, against 196 and 218 ms for the
  search that walked first. With no daemon, the search starts one after its
  results: 175 and 428 ms, against 198 and 222 ms. With `daemon = "never"`: 177
  and 214 ms, against 197 and 221 ms. Hence the results first, then the daemon.
- A Python script that searched and closed its session at once told nobody. The
  close ended the call before it connected: 0 of 5 trees got their edit, beside a
  daemon that ran. With a close that waits for the call: 5 of 5. The wait took 1 to
  5 ms beside a daemon that ran, 0.3 s when the call started one, and 2.0 s beside
  one that hung, one tree of 3 chunks. Hence `TELL_SECONDS`.
- A cold search of a parent reads the rows of an index that has no current
  matrix file, such as during a first index. Three indexes of 6,250 chunks at
  rest took 185 ms to the first result. While the daemon made a fourth one,
  the search took 207 ms with 3,000 chunks of it stored, 252 with 12,000, 301
  with 20,000, 356 with 30,000, and 477 with 50,000. The search that could write
  took 189 to 489 ms for the same steps, so this cost is not new.
- Ollama serves one embedding request at a time. Beside an index run
  embedding 64 chunks of about 250 tokens in requests of 8, a picker
  keystroke 0.3 s after the last cost 605 ms, median of 5 trials, against
  15 ms beside an idle daemon. With the marker a query leaves and the run
  waits for between requests, 23 ms. The first keystroke still waits for
  the request in flight, 601 ms, and the run of 64 chunks takes 11.0 s
  against 7.2 s, the time the person typed plus the 2 s hold. One text a
  request takes the first keystroke to 115 ms beside chunks of about 250
  tokens, and to 45 ms, worst 135 ms, beside chunks of about 1000 tokens,
  because the daemon reads a long text in pieces. The run pays for it on small
  chunks: 64 chunks of about 250 tokens embed in 9.1 s one at a time against
  7.5 s in requests of 8, 16 chunks of about 1000 tokens in 9.3 s either
  way, and alone or in a request of 8 the vectors differ by 0.0.
- Returning a table to fzf-lua stopped Neovim redrawing for 160 ms a
  keystroke.
- A search filtered by type walks the order until enough chunks pass,
  89,126 for `type:code` on a firmware tree of ten indexes, and built a
  path and read the type of each again: 871 ms against 57 ms unfiltered,
  median of 5. With one Path for each file and the type of each path and
  language kept, 465 ms for code, 338 for test, and 299 for doc, the same
  results in all 15 searches. Reading the rows in larger slices saved
  nothing more, 465 against 468 ms, because the cost is in each row.
- A search filtered by `under` or `label` walked the same order, though
  both read the path alone. On 70,490 synthetic chunks of 7,000 files in
  7 federated indexes, a fake embedder, 10 results, warm, median of 6
  processes: an `under` of one folder took 265 ms, one that no file
  passes 302, and a label of one folder 674, against 6 with no filter.
  With each file asked once and only the chunks of the files that pass
  walked: 23, 20, and 71 ms, with the same results. A cold CLI process
  took 268 ms against 514 for the folder. A wide `under` fills its page
  from the first rows, 11.9 ms against 11.7, so the store asks the files
  only when the rows it expects to read outnumber them. The cost: on
  10,070 chunks a folder took 4.2 ms against 3.7, and an `under` of all
  7 trees, with a language that no chunk has, 281 ms against 268. Hence
  `FileFilter`.
- Rich takes 61 ms to import, median of 7, against about 380 ms for a
  whole CLI query. Hence its import inside `rendered()`, which only an
  answer with `--render` on a terminal reaches.
- The GUI, `ish doctor`, and `ish service` brought NiceGUI, pywebview, and
  tomlkit, and tomlkit became a dependency of every install. A filter
  query on this repository took 260 ms on main and on the branch, median
  of 15, run by run in turn at a load average of 5, and a search loaded
  the same 268 modules on both. Hence these imports stay inside the
  programs that use them, and a test in a fresh interpreter checks it.
- A leading `\b` or IGNORECASE stops the fast search of re for a
  literal start. On 5,000 new files of 40 lines, 200,000 added lines,
  about 16 MB of diff and near the byte cap of the scan, with the
  private list, `pre-commit` took 1,378.9 ms, median of 7.
  Each `\b` tested by hand, the password pattern read on a folded copy,
  a literal start for each private word, and one regex for the added
  lines of each file took it to 584.9 ms, with the same match on each
  text of a test corpus. `git diff` spends about 300 ms of it. A whole
  commit took 621.7 ms against 12.9 ms with no hooks. On a change of 9
  files, 123.4 ms against 55.9 ms.
- Python compiles a script on each run, and keeps the bytecode of an
  imported module only. With its 1,515 lines in the script, the
  `guard_git` process took 41.5 to 43.8 ms on `ls -la` and 56.8 to
  63.4 ms on `git push -u origin claude/x`, median of 9 warm runs in
  three rounds. With the rules in `.claude/hooks/_guard_git.py` and a
  script that imports them: 32.9 to 35.1 ms and 46.4 to 54.9 ms. Hence
  the short script.
- Most of those 1,515 lines read a command that tries to get past the
  guard: wrappers such as `env` and `timeout`, `sh -c` and `eval`, git
  aliases, exported variables, `chmod` of a hook, and each heredoc body
  as a command. The guard denied a commit whose message, given as
  `-m "$(cat <<'EOF' ... EOF)"`, named `git push origin main` on a line.
  With the plain form of each rule and each heredoc body read as text,
  the rules took 928 lines. The process took 32.5 to 32.8 ms against
  32.7 to 33.5 ms on `ls -la`, and 50.9 to 55.6 ms against 51.4 to
  57.0 ms on a push of a branch, median of 9 in three rounds. Interpreter
  start is most of it. Hence a guard against an honest mistake, with the
  git hooks, the push scan, and gitleaks behind it.
- A server over HTTP resolved the path of each chunk in each call, about
  85 µs a file. On 3,000 files in 30 directories, warm, median of 5: a
  `type:test` search took 261 ms against 10 ms on stdio, `list types`
  258 against 7, and `about` 274 against 21. With each path decided from
  its parts and the links of its directory, kept while the stamp of each
  directory stays: 12, 10, and 26 ms against 10, 8, and 23. A directory
  changed in the last 2 s is read again in each call, because a file
  system stamps a change with a coarse clock, FAT to 2 s: 21 ms for the
  search while the tree is new. Hence `Served`.
- A stamp of a directory with its mtime as the time of change kept the
  answer for a file that became a link out of the tree. Any user can set
  an mtime back, and tar, `rsync -a`, and `cp -a` do. Over HTTP, a
  search then gave the text of the file outside. No user can set a ctime
  back. Hence the ctime in the stamp, and as the time of change.
- The gate judged a path once a call, and the read followed the path
  after that. A link that replaced the file, or a directory above it,
  between the two put the text of a file outside in a reply over HTTP.
  With each read opening the file that it judged, on 3,000 files in 30
  directories, warm, median of 5 rounds of 41 calls run in turn: a
  `type:test` search took 4.01 ms against 3.45, and a `sources` call of
  10 chunks 4.61 against 3.31. Hence `Files.guarded()`.
- A link to a file outside joins the index, and the gate drops its
  chunks. A plain file of the same time and size that replaced the link
  had an equal stamp, so the refresh kept the heading of the file
  outside, and the gate passed it. An index run also listed and read by
  path, so a directory that became a link during the run put the names
  and headings of the files outside in the index. With the path that a
  link leads to in its stamp, and each file opened as the walk found it,
  neither enters the index. A tree of 1,095 AsciiDoc files, a fake
  embedder, median of 3: the first run took 1.51 s against 1.44, a
  refresh with no change 40 ms either way, and it parsed 0 files. A tree
  of 303 files: 1.01 s against 0.94, and 17 ms against 15. Hence
  `Files.read_stamped()`.
- shlex reads a command in about 2 µs a character. On `echo` with a
  single-quoted argument of 200 KB, the guard took 395 ms in `judge()`,
  median of 5. A segment that starts with no command the guard judges
  now skips shlex, and the scan jumps to the end of a single quote:
  under 0.1 ms. The scan also tested each open quote and group for each
  character, so 200 KB of nested `$(` took 30.2 s for the process. With a
  running count of the open groups: 89.4 ms, median of 3.
- A refresh that finds no change built `Path` objects for each file of a
  walk. Four trees, a fake embedder, a refresh in a new scan, median of 9
  runs. This repository, 597 files: 56.2 ms against 49.9. A tree outside
  git, 17,440 files: 412 ms against 245. A tree of 13,320 tracked files in
  git: 1,108 ms against 788. A git tree of 4,360 files, most of them in an
  ignored folder: 194 ms against 56. The five changes, each alone, in the
  time to find the files (discover). The ignored name tested on the text
  and the path judged once: 182 to 131 ms on the ignored tree and 952 to
  768 ms on the tracked tree. An ignored file rejected before its relative
  path is built: 182 to 145 ms on the ignored tree, with no change on the
  others. A listing by `os.scandir` with the type of the entry, and the
  link test on the path as the walk enters it: 266 to 178 ms outside git,
  967 to 878 ms on the tracked tree, 183 to 158 ms on the ignored tree,
  and no gain on this repository (46 to 50 ms). File stamps given as text:
  54 to 13 ms on 17,440 files, and 2.6 to 0.6 ms for this repository. A
  directory with no visible file skipped: 182 to 59 ms on the ignored tree,
  with no change on the others. The list of files, the stale files, the
  removed files, and each warning are the same as before on all three
  trees, with `unignore`, `grepable`, `include`, `exclude`, `sources`,
  links, a nested repository, a directory of mode 444, and a name that is
  not UTF-8. A file that vanishes during the walk, or a path that is too
  long for the system, is now listed and gives one "Cannot stat" warning
  where it gave none. The walk of 1,100 nested directories still works,
  with one open listing at a time.
- The registries imported each parser and each language model at start, and
  the search program imported the answer path and the picker. On a copy of
  `src/ish`, 4,715 chunks, a stand-in for Ollama on a local port, both
  sides in turn, median of 15, load average 4.2 to 4.9 on 24 cores:
  `ish --version` took 147.2 ms against 62.4, a search 222.5 against 184.2,
  and `ish list types` 223.0 against 185.0. The first frame of the picker
  in a pseudo-terminal came after 427 ms against 407. A search with
  `--format text` took 289.9 ms against 261.6, but the quartiles overlap,
  so that is no proven gain. A search loads 118 modules of ish against 159.
  About 100 frozen dataclasses and numpy are most of the rest. Hence
  `Deferred` and `Backends`, and `cli/version.py`.

### Interfaces

- `ish chat` refreshed the index before it showed the window. On a copy
  of `src/ish`, 2,834 chunks with 1,820 of them stale and a fake
  embedder of 10 ms a text, the question field showed after 22.7 s,
  median of 5. With the refresh on a thread, as the picker does, it
  showed after 0.34 s, the first step of the refresh at 1.4 s, and the
  end of the refresh at 20.8 s. The first question of the Chat view of
  the GUI refreshed the tree on its way: 22.1 s to the reply against
  0.088 s with the refresh behind the window, median of 5, a fake model.
  Hence `Refresher`, and a question that reads what is stored while the
  refresh runs.
- Each interface opened a source of a server in its own way. The GUI
  and the Chat view of VS Code fell back to the page of the server,
  which asks for the token of the user, and a browser gave 401. The
  TUI wrote a copy that held the words "no text came". Three fixes in
  three places would have left the next interface to find the fault
  again. Hence `interfaces/copies.py`, where `opening()` decides for
  every interface, and the rule to generalize, then extend.
- `ish gui` listens on the loopback address, and NiceGUI judges neither
  the `Host` nor the `Origin` of a request. Its page, its polling, and
  its WebSocket answered each of five foreign combinations of the two,
  and a socket of such a page read the window and clicked in it. With
  `OwnWindowOnly`, each of the 15 gives 403, and the window at
  `127.0.0.1` and at `localhost` works as before. Hence `gui/guard.py`.
- A browser sends no `Origin` with most requests with GET. One such
  request of another site built the window again, and the open window
  lost its widgets. `Sec-Fetch-Site` tells the two apart, so
  `OwnWindowOnly` judges it too.
- The Python that uv installs builds readline on libedit, which ignores
  the GNU binding "tab: complete". In a pseudo-terminal, "/mo" and Tab
  gave the line '/mo\t', and with "bind ^I rl_complete", '/more'.
- A server ignores a tool argument it does not know. A server of 0.14.1
  read `label` as nothing and searched its whole tree, with no warning.
  Hence `RemoteClient.require()`, which reads the tool list of the
  server once, and only for a call with a label.
- A thread pool held the process open for as long as an index took, because
  it joins its threads at exit. Hence daemon threads the TUI owns.
- A schema rebuild once left the picker at "Loading index..." with 274
  chunks embedding behind it. Hence the progress callback.
- One firmware subdirectory printed 12 header warnings before any result.
  Hence one counted line.
- One firmware tree numbers its directories, so 7,395 test chunks were filed
  as code until `type_patterns` let a repository say what its paths hold.
- Reading only the nearest config file made a `git = false` for one tree
  drop the `type_patterns` the repository above had set.
- A client that found a server beside its tree nudged it, and gave the count from
  before the refresh. With the refresh in the daemon and its progress in the
  client, `ish index` waits for it, and one process writes the index. Hence
  `following.refreshed()`. The cost, on a copy of `src/ish`, 4,592 chunks and no
  change, a stub embedder, median of 5: 243 ms against 206 ms in the process of
  the command, and 572 ms when it starts the daemon first. Python compiles a
  source with no bytecode on each run, so compile both sides before such a
  measurement. A base copy with no bytecode took 363 ms.
- After a refresh, the child embeds a short query that keeps the model loaded.
  That query left the marker of a person, so each next index waited 2 s before it
  embedded. One new file in each of 5 indexes, a stub embedder, median of 5: `ish
  index` of their parent took 9.12 s, and takes 1.47 s with no marker. In the
  process of the command it takes 0.28 s, because the daemon starts a new child
  after each index that changed. Hence `for_a_person` of `build_embedder()`.
- One socket server for every client of that monorepo serialized them. A
  refresh asked for by one client embedded 696 chunks inside the server,
  342 s in all, while the picker polled `index_status` every second at
  1.2 to 1.9 s a call, and each query embedding waited behind a document
  batch of the one Ollama slot. Searches took 3 to 9 s against 128 to
  279 ms in-process. Hence `ish-serve` fills the index and answers
  nothing, and every client reads the index itself.
- A server refreshed only the indexes under its path, and a client found
  one only by walking up from the path it asked about. A worktree inside
  the main checkout walked its 669 files on every run beside a server
  that never touched it, and a worktree beside the checkout, where git
  puts one unless told otherwise, could not reach that server at all.
  Hence one daemon for each user, and clients that tell it which index they
  read. A server whose tree was deleted went on, and pruned every file from
  the index. Hence a daemon that leaves the index of a path that is gone as
  it is.
- `ish-serve` kept the memory of its first index run. This repository,
  530 files and 18,174 chunks, a stub of Ollama with 768 dimensions, median
  of 9 runs in turns: the server held 90 MB after the first index and 90 MB
  after 120 more rounds, an hour of the usual interval. With each refresh in
  a child process: 32 MB both times, beside a child of 40 MB while it waits.
  In private memory, 65 MB against 20 and 24. An idle round took 48.9 ms
  against 47.6. Its first step came after 8.4 ms against 5.2, and after
  125 ms when a new child starts, which a change causes. The first numpy
  import of a round is in the close of a changed index. Hence
  `interfaces/indexer.py`, which leaves after a change alone.
- `ish-serve` asked the disk about each tree every second, and it resolved each
  path at its start. A network disk that does not answer then stops the whole
  program. `ish-daemon` leaves each such call to its child. Trees of 200 files,
  a stub embedder, the default interval of 30 s, one run of 62 s each: with one
  tree the program holds 30 MB against 35 for `ish-serve`, and both spend
  0.05 s of CPU a minute. With seven trees, 30 MB against 35, and 0.16 s
  against 0.37. With its child, 0.91 s against 0.94. With an interval of 5 s,
  the row of a new file came 3.8 s after the save, median of 7, against 3.9.
  Hence `keeping.py` with no I/O.
- One child held each other tree for a first index of hours. A stub of Ollama
  that serves one request at a time, 20 ms a text, 10 chunks a file,
  `refresh_seconds` of 30, one run each. A first index of 3,000 chunks took 67 s
  alone. Two of them, started as one, ended at 95 and 132 s, because they share
  the slot of the backend. Beside two first indexes of 9,000 chunks, a save in a
  tree of 50 chunks reached its row after 57.5 s when both had just started, and
  after 30.3 and 30.2 s once one of the two waited in the long queue. A stop of
  the daemon with two children, one of them stopped by a signal, took 5.6 s.
  After SIGKILL of the daemon, both children were gone in 0.05 s. Hence
  `slots.py`.
- Two checkouts of one repository share one vectors store. With a round of each
  at the same time, both embedded the same texts. The same stub, a main checkout
  and a worktree of 3,500 texts, both under a new model, `refresh_seconds` of 0,
  one run each: 6,553 texts and 136 s. With one round after the other, 3,500
  texts and 79 s. Hence `Keeping._share_vectors()`.
- With no turns, three folders of a main checkout whose rounds overlapped held a
  worktree back. Each folder got new text every 12 s, 50 ms a text,
  `refresh_seconds` of 5: a save in the worktree had no row after 150 s, one run.
  With turns, 16 saves in two runs had one after 46.7 s, median, and 50.3 s at
  most. Hence the order in `Slots._line()`.
- Every client read the status file of a server to decide who refreshes, and wrote a
  nudge file to ask for a refresh. With the daemon as the one program that
  refreshes, nobody has to decide, and the daemon answers over its channel. Four
  programs ran for 630 s on one tree of 4,623 chunks, a stub embedder: a CLI search
  in a loop, a picker, a session as the window has it, and two `ish-mcp`, with 158
  edits. In looks at the file locks each 5 ms, only a child of the daemon held the
  lock of the index, and never two at once. After ten minutes, the private memory was
  20.4 MB for the daemon, 20.0 for its child, and 34.6 and 31.6 for the two servers.
  In 300 idle seconds with three watched trees, the daemon took 0.16 s of CPU, and
  its child 0.72. Hence no status file and no nudge.
- A status file did not stop a second daemon that started before the first one had
  written it. On a tree of 20 files, two that
  started 0 to 0.8 s apart both stayed. With a lock held from the start, one
  stayed at each of 7 delays up to 1.2 s. Hence `build_daemon_lock()` in
  `interfaces/daemon/`.
- `ish-daemon` with ten trees of one file each, a stub of Ollama, on 24 cores,
  three runs. It held 32.0 to 32.1 MB with the socket and its threads, against
  30.6 to 30.8 without. In three more runs, after an `index` call of each tree:
  32.1 to 32.3 MB with no connection, 34.7 to 34.9 with 64 that made their
  handshake, and 37.7 to 37.9 once each of the 64 watched the ten trees. A
  `status` call of the ten trees took 0.08 to 0.09 ms, median of 1,000, and 0.08
  to 0.11 beside 63 others. Hence one thread for each connection, and one more
  only for a program that watches.
- An idle `ish-daemon`, a stub of Ollama, on 24 cores, one run of 10 minutes,
  from 30 s after its start: 0.15 s of CPU with an empty list. With ten trees of
  one file each, refreshed every 30 s: 2.99 s, and 7.12 s in its two children. One
  look at the version and the index directory on the disk takes about 0.5 ms,
  median of 300 for each half. Hence a look before each job and every 30 s.
- SIGKILL, SIGTERM, and SIGINT at 7 moments of a first index, 0.05 to 1.3 s
  after the start, to the server, and SIGKILL to the child: no process stayed,
  and the next refresh completed the 100 files, in 28 of 28 runs. SIGTERM at
  60 moments in the first 1.2 s of a tree of 4,000 files: 54 stops took at
  most 0.11 s, and 6 took 5.1 s, the longest that a child has to end.
  `_by_steps()` of `beneath.py` closed a descriptor twice, and the error of
  the second close hid the interrupt. With each closed once, 180 of 180 stops
  took at most 0.12 s.
- Each MCP host starts an `ish-mcp` of its own and keeps it while it
  runs. One machine held seven, from 3 to 16 days old. With a fake
  embedder, median of 3, on a tree of 11k chunks in one index and on a
  root of 70k chunks over 7 indexes, one server held 29 MB after the
  handshake, 86 and 265 MB after a search, and 88 and 240 MB after 10
  idle minutes. Of the 265 MB, 206 MB were the mapped matrix files,
  about 43 MB the interpreter, numpy, and the imports, and about 35 MB
  the heap. The stores and the caches held 2 to 3 MB. With the indexes
  closed after 600 s with no call, and the heap trimmed, the servers
  held 56 MB, and 60 to 94 MB. The two of 93 MB had run a round that
  wrote to the index, and the trim gave back less of that heap. The
  first call after the release took 24 and 43 ms, and a warm call 11
  and 24 ms after it, against 9 and 20 ms before it. Hence
  `mcp_idle_seconds`.
- The first release closed each session, and that reset its flag that
  the index was brought up to date. With 20 files added during the idle
  time, the first search after the release refreshed the tree of 11k
  chunks on its way, 126 to 202 ms with a fake embedder that answers at
  once, and the watch refreshed it again. A real embedder makes that
  minutes. With `Ish.release()`, which keeps the flag, 17 to 26 ms, and
  the watch had the new files 0.05 s later. A search of a parent of
  several indexes refreshes nothing on its way, so the root of 7 indexes
  took 53 to 63 ms either way. Hence a release that keeps what the
  session knows.
- The watch of that root walked the 7 trees every 30 s with no call:
  9.9 s of CPU in 10 idle minutes, a burst of 0.5 s each time. Beside
  an `ish-serve`, 0.01 s in 4 minutes. With a watch that waits for a
  call after a round with no call, 0.55 to 0.77 s, the one round after
  the last call. Hence a watch that follows the calls.
- A watch in each `ish-mcp` walks a tree that the daemon also walks. With each
  refresh in the daemon, on 6,000 chunks of 768 dimensions, a stub embedder, median
  of 5 servers, twice in turn: the first search took 37 and 35 ms against 58 and 46,
  and a warm one 2.6 and 2.2 ms against 4.0 and 2.2. `index_status` took 4.4 and
  4.2 ms against 2.0 and 1.4, because it looks for the daemon. After a search the
  server held 54.9 MB of private memory against 53.8, and 34.5 against 33.8 after the
  idle release. 120 idle seconds after a search took 20 ms of CPU either way.
  40 `refresh_index` calls at once over HTTP gave 2 rounds. Hence no watch in
  `ish-mcp`.
- A poll of `index_status` waited for a daemon that does not answer: 2,015 ms each
  beside a stopped one, and 5,018 ms each while a program held its lock. On stdio a
  search waits for the poll. With the answer kept for a minute, the next poll took
  3 ms. Hence `QUIET_SECONDS`.
- One FTS5 expression that joins each word of a query with OR takes a
  time that grows with the square of the words that match many rows. On a
  copy of this repository, 13,352 chunks, one run each: 1,000 characters
  of short words took 0.18 s, 4,000 took 1.9 s, 8,000 took 7.2 s, and
  16,000 took 28 s. 8,000 characters of real code took 20 ms. FTS5 scores
  each word, so to drop a repeated word changes the ranking. Hence
  `MAX_QUERY_CHARS` over HTTP, where users share the index.
- A bound of 4,000 characters refused a person who pasted a log into
  `ish remote ask`. On 53,744 chunks of real code, a fake embedder, over
  HTTP, one run each, a query of 32,000 characters took 142 ms for a log,
  243 ms for code, 63 ms for prose, and 1.8 s for names that all differ.
  At 128,000 the log took 854 ms and the names 11.8 s. The worst case,
  names that match many chunks, took 3.7 s at 4,000 characters, 30.8 s
  at 16,000, and 114 s at 32,000. Hence 32,000, the least that holds a
  log of a few hundred lines. The next item bounds a name that repeats,
  and the item after it cuts the time of a long query of many names.
- A pasted log repeats one name hundreds of times, and each repeat was
  one more word for BM25. On an index of this repository, 15,434 chunks,
  warm, the lexical half for one word that matches 9,787 of them took
  10.1 s at 800 times, 36.6 s at 1,600, and 139.9 s at 3,200, one run
  each. With at most 8 of each word: 0.027 s at most for each, and for
  6,400 times, median of 5. A search for each of eleven logs, tracebacks,
  and blocks of code, 4,555 to 32,000 characters, with a stored vector in
  place of an embedder, warm, median of 5: a pytest log took 717 ms
  against 1,078, the output of a grep 300 against 746, and a traceback
  10 against 55. For 7 of the 11 the ten results were the same, and the
  others kept 6 to 9 of them. The 20 queries of the benchmark repeat no
  word more than twice, and each gives the same expression as before.
  Hence `MAX_REPEATS`.
- BM25 adds the scores of the words of a query. One search for each stem,
  with the scores added in the order of the query, gives the order and the
  scores of one expression, apart from rounding. The lexical half for a
  long query of many names, warm, median of 5, one run for a time over 5 s:

  | chunks | 4,000 characters | 32,000 characters |
  |---|---|---|
  | 12,608 | 422 ms → 22 ms | 3.02 s → 0.05 s |
  | 32,006 | 1,089 ms → 55 ms | 8.37 s → 0.12 s |
  | 53,744 | 1,509 ms → 79 ms | 12.3 s → 0.15 s |
  | 70,000 | 932 ms → 48 ms | 13.5 s → 0.21 s |

  32,000 characters of the names of the index of 32,006 chunks took
  0.29 s against 2.78. A short query is faster in one expression, which
  sorts inside SQLite and reads the first rows alone. On that index, 32
  common words took 40 ms of CPU in one expression and 54 one stem at a
  time. 64 words that repeat took 43 and 16, and 64 less common words 37
  and 27. Hence `JOINED_WORDS` of 64. The cost is a query of more than 64
  of the most common words, each once. On the first three indexes, 65 of
  them took 1.3 to 1.5 times as long one stem at a time, 105 ms against 69
  on 32,006 chunks. The two forms met between 160 and 256 words. With a
  filter that rejects each chunk, 65 words took 1.4 to 1.5 times as long,
  and the two forms met between 256 and 400. The worst case seen took
  115 ms against 71. A few long queries still take tens of seconds, the
  same as in one expression.
- The scores of the two forms are the same to the last bit only where the
  compiler of SQLite fuses no multiplication with an addition. On the
  SQLite of this machine, 110,716 comparisons of an order and 42,181 of a
  score found no difference. On a local x86 build with `-mfma`, the bits of
  a score differed in 300 of 400 queries, by at most 8.5e-14. The full
  order differed in 30, the first 200 results in 1, and the first 20 in
  none. Only chunks with scores equal apart from rounding traded places.
  An arm64 build can do the same, and no run tested one. Hence the probe
  `adds_exactly()` in the tests of a long query.
- On the same chunks, a `limit` of 1,000 took 83 ms as `grep` lines and
  303 ms as `text`, and 5,000 took 381 ms and 1.44 s. With a name in the
  query, 8,000 took 716 ms, and 8,200 failed: the fusion reads four times
  the limit, and SQLite takes 32,766 values in one statement. 5,000
  excerpts are 7.5 MB for real code, 65.7 MB for Chinese text, and
  128.7 MB at most, with `MAX_REPLY_BYTES` at 134.2 MB. Hence
  `MAX_RESULTS` of 5,000.
- Each directory that a call names kept a session for good. After 200
  directories, a server held 811 descriptors, 202 threads, and 680 MB,
  and a usual limit is 1,024 descriptors. With at most 16 sessions: 70,
  17, and 105 MB, and the same time for a call. Hence `MAX_SESSIONS`.
- A client read a reply of 600 MB whole, for a peak of 1,230 MB, and then
  said that it is not JSON. A legitimate reply is large too. A file of
  4 MiB takes 12.6 MB when each character is a quote and 29.4 MB when
  each is a control character, because the text is JSON inside JSON. 200
  sources of this repository take 0.5 MB, and at most about 38 MB with
  the longest chunks. The `text` listing takes 497 bytes a chunk. With a
  bound of 128 MiB, the same reply stops at a peak of 157 MB. Hence
  `MAX_REPLY_BYTES`.
- An answer from a server could not name the value of a register that only a generated
  file holds, because `grepable` keeps such a file out of the index. 20 questions over a
  private firmware tree of 10,138 files, set before any answer, claude-sonnet-5-5 with
  claude-haiku-5-5 as the rerank model, `ask_turns = 1`, one run each. Of 10 registers
  drawn at random, the answers gave the reset value, and the precision where asked, of
  4 with the search alone and of 10 with the excerpts. They cost $0.027 against $0.085
  and took 20 s against 35, median, because the model needs no second search. 6
  questions about a name that prose or code explains: 5 answered against 4, at $0.10
  against $0.08 and 55 s against 31. 4 names that no file holds: refused in both. The
  excerpts add 0.8 to 3.5 s to a search of that tree. Hence `application/excerpts.py`.
- In a chat with a rerank model, 8 excerpts pushed out 8 of the 10 code chunks that
  `candidates.py` keeps, because a chat cuts its merged searches to 50. With the
  excerpts added after the cut, all 10 stay. Hence `near_too()` in `asking.py`.
- That tree holds a generated file in a folder for each document. In path order, the
  8 excerpts of two names came from 3 file names, copies for the most part. With one
  excerpt for each file name before any second one, the register maps are among them.
- Each `ish-mcp` started 24 OpenBLAS threads, one for each core. A warm
  search of the 70k chunks, median of 25 in 5 processes: 38 ms and
  859 ms of CPU with no cap, 19 ms and 18 ms at 1 thread, 16 ms and
  31 ms at 2, 16 ms and 60 ms at 4. On the 11k chunks: 18 ms and 399 ms
  with no cap, 8 ms and 31 ms at 4. The threads spin after each
  product. Hence a cap of 4 where the user sets no count of threads.
- The cap was first set in the environment of the server, and with
  `OMP_NUM_THREADS` it reached the docling child of a PDF and torch.
  Set as `OPENBLAS_NUM_THREADS` alone while numpy loads, and taken away
  after, it gives a warm search of 18 ms and 68 ms of CPU on the 70k
  chunks, and 9 ms and 35 ms on the 11k, and a child sees no count.
  numpy then loads at the start, so a server holds 45 MB after the
  handshake in place of 29 MB.
- The same 24 threads started in `ish-serve`, the CLI, the TUI, and the
  GUI. The cap is one function, `interfaces/threads.py`, and
  `rules/interfaces.md` names each caller. A command that needs no numpy
  never calls it, and a test in a fresh interpreter checks that. Another
  test records the count at the first import of numpy on each path that
  loads it, because a refresh before a search loaded numpy before the
  cap did. With 24 threads (the count the user sets) against the cap,
  median of 5 runs: a CLI search of 70,000 chunks, 657 ms and 2.35 s of
  CPU against 649 ms and 1.09 s, and of 11,023 chunks, 230 ms and
  1.66 s against 206 ms and 0.49 s. A keystroke of the picker, 140 ms
  and 321 ms of CPU against 137 ms and 50 ms on 70,000 chunks, and
  138 ms and 265 ms against 134 ms and 36 ms on 11,023. A picker open
  for 29 s spent 46.7 s of CPU against 9.8 s. An `ish-serve --once`
  run of 4,800 chunks, 7.48 s and 6.19 s of CPU against 7.41 s and
  4.04 s. An `ish index` of the same chunks, median of 3, 7.12 s and
  6.03 s against 7.03 s and 3.94 s.
- The picker caps on its search thread and its index thread. The cap on
  its main thread put 24 ms before the first frame: main 1,337 ms to
  the first frame on 11,023 chunks, 1,361 ms with the cap on the main
  thread, 1,335 ms with the cap on the two threads, median of 5. On
  70,000 chunks, 1,334, 1,357, and 1,334 ms. A search leaves 4 threads.
- A client of a server could not show that no file holds a name, and a file of
  `grepable` was out of its reach. `grep` over HTTP, on 3,001 synthetic files of
  220 MB, half of them grepable, with the gate, warm, median of 5: a text on one line
  took 0.61 s, a text in every file 0.53, and a text in no file 0.60. With `case`:
  0.56, 0.48, and 0.53. A `word` that is only a part of words in every file took
  0.64 s, and 0.58 with `case`. A folder of 100 files took 0.08 s. A search took
  36 ms alone, and 86 ms beside a grep that ran without a pause, 138 at most. Hence
  no index for a grep, and a literal text that `str.find` and one regex with a
  literal start look for. To ask the index for the version of each file of a source
  took 87 us a file, so `read_stamps()` reads all of them at once.
- On the same files, a search beside 8 greps at once took 2,056 ms with no bound on
  them, and 147 ms with at most two at one time. Hence `AT_ONCE`.
- A grep of a tree of 4,664 files in six sources, three of them on a git server,
  took 5.55 s with each file in memory, and 4.9 s of 12.0 s under a profiler went to
  one question: which tree and which source holds a file. `Path.parents` makes an
  object for each directory above it. The names of a question have 5 s, and that
  search took 5.2 s. With the text of the paths compared, and no letter made small in
  a file that cannot hold the name: 2.32 s and 2.69 s, median of 5, with the same
  excerpts. Hence `Holders` and `_Matcher.misses()`.
- The first grep of that server after a start took 20.1 s, its limit, and left 906
  files. So did the first one after 10 idle minutes. With the files of the git server
  read at the start, and kept while nobody calls: 2.4 s, and no file left. The read
  took 23.4 s on a thread beside the parse of `ask_warm`. A grep 5 s after the start
  took 18.1 s and left no file. Hence `Ish.warm_grep()`, with `ask_warm` as its option.
- The first form of that warm-up went on while a store was full. With 384 files and
  room for about 70, it read 2,142 files in 15 rounds. It also took its turn back at
  once, so a grep of a user beside it got none in 5 of 5 tries. Hence the end at the
  first file with no room, and `WARM_PAUSE`.
- One git server that took 45 s for a request held a grep for 45.1 s with nothing
  read, because the clock was read only between requests. With the request on a
  thread: 20.0 s, with the files of the disk read, and a later call has the files
  that the request brought. Hence `_Fetch`.
- A session for each directory of a call kept its own copy of each file of a server.
  With 154 MB of them, a grep in the root and in six directories took the server to
  1,189 MB, and to 1,157 MB after its idle release, because the source objects kept
  the files too. With one store: 248 MB, and 71 MB after the release. Hence `Common`.
- That store did not bound the memory, because each git source object kept its files
  too, up to 512 MB each. Two git sources with 300 MB of grepable files each took a
  server to 731 MB for a store of 256 MB, one run. With the files dropped from the
  source once the store took or refused them: 350 to 455 MB. The cost: a call that
  repeats gets what the store has no room for from the server again, 10 s and more
  against 0.8 s. Hence `Caching`.
- A grep of a file of 59 MB with one emoji took a peak of 785 MB, and eight at once
  3,548 MB. With the file decoded in pieces of 4 MB: 209 MB, and 340 MB for eight
  calls, two at one time. Hence `PIECE_BYTES`.
