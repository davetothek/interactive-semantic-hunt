---
paths:
  - "src/ish/interfaces/**"
  - "contrib/**"
---

# Interfaces

There are five: CLI, TUI, GUI, MCP, and the Python `Ish` session.
`ish-complete` finishes a filter word. Nothing else is added.

## Every interface

- Go through `Ish`. It calls `bootstrap.build_scan()` and
  `bootstrap.build_search()`. Do not construct an adapter in an interface.
- A front end that works with the tree here or with a server takes a
  `Session`. Call the method of the contract. Do not test which session
  it is to choose between two spellings of one call.
- Call `parse_query()` on the text you were given, so `lang:cpp type:doc`
  works the same everywhere.
- Accept only query-scope options per call: `lang`, `under`, `type`, `label`,
  `limit`, `no_hybrid`, `ask_turns`. `TestOnlyQueryScopeIsOverridable` derives the forbidden set
  from the settings metadata. The CLI is the exception, because a CLI call is
  the configuration for that run.
- Apply `build_result_filter()` to every listing as well as every search.
- Call `Search.close()`.
- A program that loads numpy for a search or an index calls
  `cap_blas_threads()` of `interfaces/threads.py` first. The callers are:
  - `ish-mcp`.
  - `interfaces/indexer.py`, the child of `ish daemon`, once a refresh embeds
    or changes an index. A refresh with no change loads no numpy. The server
    itself loads none.
  - `ish index`, `ish list sources|labels|types`, and `ish --sweep`.
  - The CLI search, answer, and chat, and `--refresh` before it refreshes.
    The chat that alt+enter of the picker starts is the CLI chat, so it
    calls the cap first.
  - The picker, on its search thread, and the refresh of
    `interfaces/refresher.py`, on its thread or the worker of the GUI.
  - The open of another tree in `interfaces/cli/opening.py`, on its thread.
  - The GUI.
- A count that the user set wins. No child process gets a count that the
  user did not set.
- A command that needs no numpy does not call the cap. `ish list .` and
  `ish doctor` are such commands.
- Report indexing progress through the `Progress` callback. A run of minutes
  with a fixed message cannot be told from a hang.
- A file of a tree on a server reads like a file on the disk. Pass the
  `files` of the session to every function of `interfaces/format.py` that
  writes a path or reads a text, so a path shows as `NAME/path` and a
  text comes from the server. Read a path argument through
  `bootstrap.locate()`, so `NAME/path` names a place in a source, and a
  folder of names names every source in it.
- Pass each text of a file, a file name, a server, or a model through
  `plain()` or `plain_line()` of `interfaces/plain.py` before it reaches
  a terminal. Clean the text before ish adds a color, and before Rich or
  Textual gets it. `plain_line()` is for a text that must stay on one
  line, such as a path. A log message needs no call, because
  `interfaces/log.py` cleans each argument. Each entry point calls
  `setup_logging()` before it reads its settings, because the settings
  warn while they load.
- A program opens the path that it reads, so give it the exact text: JSON
  output, each reply of MCP, and the grep shape and a selection in a pipe.
  The functions of `interfaces/format.py` that write a result give the
  exact text, and `render(terminal=True)` cleans it. In the CLI,
  `on_terminal()` decides.
- A file of a named directory on the disk shows as `NAME/path` only
  where a person reads it: the line and text shapes of the CLI, the
  picker list, an answer, and a chat. Pass `openable=False` there. The
  grep shape, a selection, and every MCP reply keep the path an editor
  opens, and a JSON entry adds its `name`.
- A source opens by one rule, which `copies.opening()` and
  `editor.launch()` decide for every front end but the VS Code
  extension. A text file opens whole in the editor, at the line of the
  source: the `editor` setting first, then `$VISUAL` or `$EDITOR` in the
  foreground on a terminal. With neither, a window shows the text with
  `editor.text_default()`. Never give a text file to `os.startfile`,
  which can run it. A document that is not text opens with the
  system opener in every mode. The language of the chunk decides, with
  its `place`, never its suffix: `Chunk.is_document()` against
  `bootstrap.build_documents()`, the languages whose parser reads the
  bytes of a file, such as a PDF, Word, PowerPoint, or Excel file. A
  document that `max_chunks` reads as one chunk has no place, and opens
  the same way. A file of this machine never opens as a copy. A text
  file of a tree on a server opens whole from a private copy, at the
  line of the source: a tree of git or svn through `read_whole()` and
  `Files`, and the tree of an ish server through its `read_file` tool.
  The copy holds the chunk alone, and `Opening.note` says why, for a
  file over `MAX_WHOLE_BYTES`, a file that does not read, a server of
  an older release, or a file the index of the server does not hold.
  Each front end shows the note in one line. The TUI chat and the GUI
  ask `opening()` of the session on the thread of their lists, show
  `OPENING`, and launch from the loop. A document of such a tree
  opens as the text of its chunk. The `copy` of a reply of `ish remote
  mcp` holds the chunk alone, because a reply writes a copy of each source
  before a person opens one. An editor client opens a source of a server
  through `open_source`, never through that copy. In the VS Code extension,
  `opening.ts` alone shows a source, for the picker, the Search view, and the
  Chat view. A front end calls the two functions, and decides nothing
  again. The link adapters give a document its place, or the marker
  `#document` when it has none, never `L` and lines. The Neovim client
  reads the fragment of a file or an http or https link alike: `L` and
  a line, or no fragment, is a text, which opens in a buffer, and any
  other fragment is a document, which goes to `vim.ui.open`. It keeps
  no list of extensions.
- `Ish.index()` alone refreshes an index because a person asked: `ish index`,
  `--refresh`, and Refresh and Build of the window. The daemon does the work, for
  each index at or below the path and for each source. With `here`, the
  process does it, and never while a daemon answers that writes the same indexes.
  `following.refreshed()` turns the states of the daemon into the steps of
  `Progress`, and asks again while another program writes an index. The stage
  `QUEUED` is a wait for the daemon, and `WAIT` is one for that program. An `index`
  call gets its first message at once and one at least each 5 s. So ctrl+c and
  the stop of a window know that the daemon has the work, and wait for no round.
- `Ish.index()` raises the reason of the index of its path, and warns of the
  others. A command that catches it prints one line. When a warning said it
  before, the command prints none. The text names `ish daemon restart` for the
  kinds `EMBEDDER` and `SOURCE` alone. `problem_of()` takes the kind from the type
  of the error, so `refresh_index()` raises the error of a model or a server.
- Before the files of an index go, `Ish.forget()` and `Ish.forget_own()` end its
  use in the daemon. They refuse the index of a path in `watch_trees`.
- A program that stays open makes its first call of `build_daemon()` as it starts,
  so an update of the disk does not change its version. `ish gui`, `places()` of
  `cli/opening.py`, and `main()` of `mcp/server.py` do so. The call also loads the
  modules of the channel, which an update can move. The last one also calls
  `build_starter()` and `load_readers()`, because a search fails when an update moved
  the modules of these. A server can wait for hours before its first call, so
  `mcp()` of `cli/remote.py` calls `load_readers()` too. A front end calls it
  through `Refresher`, once it shows what is stored. The chat window with no
  refresh calls `load_readers()` of `interfaces/refresher.py`, which runs it on a
  thread.
- A read of a stored tree opens each index to read, looks for no changed file, and
  writes nothing. Only an index in memory is filled on the way to an answer.
- Tell the daemon of each read, with the owner of the path and never a folder of it.
  `Ish.use()` sends `watch`, and each question of a session does so once a minute on
  a thread. A command that ends goes through `_tell_the_daemon()`: flush the
  results first, wait at most `DAEMON_SECONDS`, and then write how old the index is.
  That time is longer than `HANDSHAKE_SECONDS`, so the text can name a daemon that
  hangs. `Ish.close()` waits at most `TELL_SECONDS` for the thread of the last
  question, because a script can end at once. After `refresh_pending()` it does not
  wait, so a front end quits at once.
  A program that stays open goes through `Refresher`, and so through
  `Ish.refresh()` and `following.used()`. That one follows each round with
  `index(create=False)`, which ends in every case and never clears the wait of an
  index that failed.
- Never send `unwatch` as a program leaves a tree, because it ends the use of every
  program and stops a run. `Ish.hang_up()` closes the connection alone, and the use
  lapses in the daemon.
- `freshness_of()` alone decides the state and the text of an index that a read
  takes. `Reach.freshness` carries both. `state_of()` gives the word of a window,
  and `aged` the text. A front end shows them, and compares no time itself. The
  state is that of the indexes of the tree, `Ish.checks()`. A source beside the tree
  gives the text only when these give none. `Heard.missed` names a refresh that
  somebody asked for and no daemon did, so a check before it is never called current.
  A complete `Ish.index()` clears it, because a check counts whole seconds.
  What the daemon does now counts for `HEARD_SECONDS` after its answer, because a
  daemon that died says nothing more. So does a reason of `_PASSING` why no daemon
  answered, because it can end with no word. Any other reason stays until the next
  answer, and a failure until a check ends.
- A wrong word in the option `daemon` stops no read. `reach()` gives the text of the
  error, and `Ish.index()` raises it.
- For an index with older tables, a search of the CLI and a call of `ish-mcp` go
  through `Ish.convert()`. It has the daemon convert the index, and gives the text to
  show. No read converts one. When another index answers, no read fails. The use that
  `Ish` then tells the daemon also asks for a round of each older index that the search
  left out, because no check of it can be due. One whose last round failed gets none.
- A program with several sessions, such as `ish-mcp`, gives them one `Uses`, so each
  index has one use a minute. `Ish.used()` counts one for a read that goes past the
  index, such as `list_chunks`.
- A read builds no index and writes no file for a tree with no index.
  Only `ish index`, `--refresh`, `ish daemon`, the Refresh of the GUI,
  and the `refresh_index` tool build one, through `Ish.index()`
  or `bootstrap.refresh_indexes()`. `Ish.refresh()` never does.
- A read of a tree with no index shows the text of `Ish.no_index()`,
  which `application.freshness.no_index()` writes. No interface writes a
  text of its own for it, or calls `no_index()` itself.
- Put a new text about the age or the state of an index in
  `application/freshness.py`. The errors of a store keep their own text.
  `last_check()` gives the age. It names no tree and no path, because
  `index_status` gives it over HTTP too.
- `Ish.stored()` alone decides whether a tree has an index: its own,
  one below it, or one above it. An indexed source beside the tree is
  not its index.
- `Ish.status()` and `Ish.held()` report the tree itself. A tree with no
  index counts no chunk and no file, and its status carries the shared
  text in `missing` and what the sources beside it hold in `beside`.
  A caller shows what the session gives, and decides nothing again.
- `Ish.reach()` alone decides a partial answer: a tree with no index,
  read through the indexed sources beside it. Every front end that
  searches, answers, chats, or lists asks it, and shows what it gives.
  A partial answer gives the results of those sources and the shared
  text with them: the CLI on stderr with exit 3, `ish remote ask` too, the picker as a notice,
  the window after its count, `search_code` as its last line and as
  `note` in its `_meta`, and `ask`, `chat`, `sources`, and `list` as
  `note`. An editor client reads the `note` of `_meta` and the text of
  a failed call, and never a line of the text.
- `left` of a `Reach` says why a refresh left the index as it is, which is no
  failure: the index answers. `state_of()` gives `Index.LEFT`, and `notice`
  holds the text that a front end shows after the refresh. The window shows
  "Cannot read" for an index that raises `StoreUnreadable`, and never a count.
  It shows the same when `own_unread` of the `Reach` holds, because the count is
  then that of a source. A tick reads the tree again once `Ish.index_stamp()`
  moves. Where another index answered, `show_index_again()` keeps the chat.
- `gaps` of a `Reach` is what an answer leaves out: the text of a tree with
  no index, then `unread`, the indexes that this ish cannot read. The picker,
  the window, and each MCP reply show `gaps`. The CLI shows the warning of
  `select_stores()` for `unread`, and exits 0. A server over HTTP names no
  tree and no file there, and sends `UNREAD_INDEX`.
- `search_code` writes its reply in one place, `found_reply()`. The
  text keeps its shape for an agent: the results, or "No results for
  ...", then the note. `_meta` holds `results`, the list of entries,
  empty when nothing matched, `words`, the words of `query_words()` that
  mark a hit, and `note` when there is one. An entry
  of the text shape spans lines. A local search also gives `entries`,
  each result as data: the fields of a source, the score, and the line
  of `result_summaries()`, which reads a file on the disk alone and
  never a tree on a server. An editor client takes its results from
  `entries` first, else from `results`. It reads the lines of the text
  only when a server sends neither, as an older server does. `ish remote
  mcp` passes on what the server sent, and adds the `words` itself.
- `Files.credit_of()` alone decides the credit of a path: the credit of the
  user first, then the one of the source. `credit_text()` of
  `domain/address.py` cleans and bounds the text, here and for what a server
  sent. It keeps each word but a password, where `words_of()` cuts too much. A
  front end asks `Session.credit_of()`, with the path of a chunk, and never
  reads `source_credit`. `RemoteIsh` gives what the server sent.
- Show the credit once for each source wherever a text of the source shows
  or leaves ish: `credit_lines()` of `interfaces/format.py` writes the lines.
  A line of a result shows a name and a place, so it has none, and never put
  a credit in the plain or the grep shape. A reply of MCP gives it as
  `credit` beside a text, through `credited()`, and leaves the field out when
  there is none.
- Ask for a credit after the read of the text. The first question about a
  source of a package imports that package, unless a read did.
- A kept chat holds the credits in the Markdown of its answer.
  `kept_credits()` reads them there, so a window asks nobody. A window that
  reads a source of such a chat again asks for the credit of that text too.
- A credit is no Markdown. A front end that gives a whole answer to a renderer
  of Markdown escapes the credits below its sources first.
- A credit is no source and no instruction, so no prompt of a model holds it.
  A private copy of a file holds none, because its lines are the lines of the
  file.
- `marks_of()` of `interfaces/results.py` decides the mark of each line
  of a source. A bold number says that the line is in the result. The
  accent color says that the line holds a word of the query. No mark is
  a background, a bar, or a sign. The Neovim client keeps the same rule
  with the `words` of `_meta`. VS Code has no style for a line number, so
  its mark is in the overview ruler alone.
- `chat` writes its reply in one place, `chat_result()`, for the tool
  of this tree and the tool of `ish remote mcp`. The text keeps the
  JSON of `ask` with what a chat adds, for an agent. `_meta` holds what
  an editor client shows beside a turn, and `note` when there is one.
- An editor runs `ish ask` or `ish remote ask` for a question. Exit 3
  is certain: only a partial answer gives it. The note line on stderr
  is not certain, because other warnings share the stream. So on exit
  3 an editor shows the answer, then a warning of its own that the
  answer is partial. A reach with no
  source gives the text alone: exit 1 on the CLI, and a tool error on
  every MCP tool that reads, `search_code` included.
- Every chat starts through `conversation.start_chat()`: the GUI, the
  chat window of the terminal, the line chat, and the `chat` tool. The
  `Chat` use case asks the reach before each turn. A tree that reaches
  nothing raises `NothingToRead` before any search or model call, and a
  partial answer carries the text in the `note` of its turn. A window
  shows `Reply.shown`, the reply with its note.

## CLI

- Output one line per chunk: `path:start-end  kind  symbol`.
- `ish chat` and `ish remote chat` run the chat of the TUI,
  `tui/chat.py`, when their input and output are a terminal, and the line
  mode of `cli/chat.py` otherwise. Both run the `Chat` use case, and the
  window and the GUI share `interfaces/conversation.py`. Each reply goes through `ask` with a `Reading`, so the
  grounding of an answer holds for each turn. The history never reaches
  the model as a source. Only the parts of an answer that cite a
  chunk enter it. A follow-up searches for the query the rerank model
  writes from the history, through `query_for()` of the session, and the
  last question with the new one when no model can write it. A server
  gets that query, as it gets any query, and never an answer.
- Write the refresh line to stderr, rewritten in place and cleared at the
  end. stdout holds only results. The line lives in `interfaces/busy.py`,
  the one place a step is rendered with a rate and a time left.
- Count skipped files in one line at WARNING. Name them at `-v`.
- `--color` decides color for each stream apart: `auto` colors a terminal
  unless `NO_COLOR` is set.
- An answer is plain Markdown on every stream, so a copy from the terminal
  is the text that a pipe gets. Only `--render` shows it rendered, and only
  on a terminal, through `cli/terminal.py`. A chat is the exception: it
  renders each reply on a terminal, with its sources in grey, and marks a
  citation as `[n]` where an answer writes `[^n]`.
- Import Rich only inside the function that renders an answer. A search
  and a plain answer must not load it.
- `conversation.CHAT_COMMANDS` is the one list of the commands of a
  chat, each with what it takes and what it does. The help and the Tab
  of the line chat, the list that a `/` opens over the question in the
  TUI and the GUI, through `suggestions()` and `picked()`, and the
  commands of the `chat` tool read it. Enter of that list runs only a
  whole name, or one the arrows chose.
  The `chats` listing gives the list as `commands`, through
  `command_entries()`, and the VS Code extension shows the commands of
  it that the view runs. The extension keeps a list of its own only for
  an ish of 0.21.0 or older, which sends none.

## TUI

- `interfaces/editing.py` alone defines the keys of the normal mode of
  Vim. `assets/editing.js` holds the same rules for a browser. Change a
  rule in both, with a case in
  `tests/unit/interfaces/editing_cases.json`.
- The VS Code extension ships `assets/editing.js` and
  `assets/editing_field.js`. A change of these files needs a line in both
  changelogs: `CHANGELOG.md` and `contrib/vscode/CHANGELOG.md`.
- The picker, the chat of the terminal, the line chat, and the GUI
  show their field at once, and refresh the index of a tree here on a
  thread, through `Refresher` of `interfaces/refresher.py`. It marks the
  refresh through `Ish.refresh_pending()` before the work starts. A
  question during the refresh reads what is stored, and the reach of
  the session is stale, so a reply carries the text of the freshness as its note,
  or `REFRESHING` for a current index.
  Once marked, a session fills no index in memory on the way to a question. After
  a failed refresh in memory, a reply carries `not_refreshed()` as its note. A failure of the model is reported
  apart. Each front end calls `Refresher.stop()` before its session
  closes. It ends the following at once, and not the refresh of the daemon. The GUI
  waits for the end of the following before it closes the
  session of a tree it leaves, and switches one tree at a time, to the
  tree asked for last. A program that ends closes its session at once.
  The chat shows the step of the refresh in its status line, the GUI in
  its status line and pill, and the line chat on stderr while no reply
  runs and no person types at a terminal. `ish remote chat` refreshes
  nothing.
- `Places` of `interfaces/places.py` alone moves a program of the
  terminal to another tree or to the server: `ctrl+r` of the picker and
  the chat, and `/tree` and `/server` of the chat and the line chat.
  `cli/opening.py` opens the place, with the settings of its own config
  files under the options of the line.
- Open a place on a thread, and keep the old one in full use until the
  new one opens. The last choice wins. Close a place that nobody wants
  on the thread that opened it.
- One app shows one place. An app ends with a `Switch`, and `in_turn()`
  runs the next app in the same process. No app gets another session.
- To leave a tree, end its refresh, wait for the workers of its app, and
  then close its session, in that order, on a thread. To go to the
  server closes nothing.
- The query field keeps focus at all times. Navigate the list through app
  bindings, never by moving focus.
- `ENABLE_COMMAND_PALETTE` stays off. It would shadow `ctrl+p`.
- Filters are written into the query itself. There is no second input.
- Every thread the TUI starts is a daemon, and the TUI owns it. Never use a
  thread pool. Quitting must be immediate.
- Searching runs on one worker. Stamp a generation on each search and drop
  work nobody wants.
- Mount a page of the listing, capped at `tui_limit`, and name the total.
- Test with Textual's pilot. The TUI is not excluded from coverage.

## Doctor

- `ish doctor` and the Health card of the GUI render one report, the
  checks of `src/ish/interfaces/doctor.py`. A check reads a state and
  changes nothing: no start of a daemon, no index run, no model pull, no
  question to a model.
- Each check has an end in time, through `within()`. So has the read of the
  settings before them, which looks at each tree with an index. Each path of
  `watch_trees` is read on a thread of its own, because its disk can be away.
- The report asks the daemon once, through `ask_daemon()`. The text of a
  daemon that does not answer comes from `application/freshness.py`, and the
  line of an index from `index_line()` of `vocabulary.py`.
- The check of the environment never shows the value of a variable. `unheeded()` and
  `unheeded_by_the_daemon()` of `settings.py` decide which options do not count.
- `src/ish/interfaces/processes.py` alone lists the processes of ish that
  stay: each `ish-mcp`, the daemon, and its indexer. Only an `ish-mcp` can be
  an orphan. A listing never fails. A platform it cannot read gives
  None, and the report says so. `daemon_has()` of the same module alone says
  whether a pid is an ish daemon of the user. When it cannot tell, it says no.

## Service

- `ish install service`, `ish uninstall service`, and the switch Start at login
  of the GUI manage one service, `ish-daemon`, through `interfaces/install.py` and
  the `ServiceManager` of `bootstrap.build_service_manager()`. It runs the package
  `interfaces/daemon/`, which keeps `watch_trees`. No step needs the rights of an
  administrator.
- An install of the service ends a daemon that another program started, through
  `restart_daemon()`. The service that finds one ends at once with success, and
  systemd then starts it no more before the next login.
- `ish watch`, `ish unwatch`, and the window change `watch_trees` through
  the `WatchList` of `bootstrap.build_watch_list()` alone. It refuses a
  change while a variable or a named config file sets the option. No change
  restarts a daemon that runs. When no daemon runs, a path
  that the window adds starts one. `watched_line()` of
  `src/ish/interfaces/daemon_control.py` says what the daemon does with each path.
  It passes over the state of another checkout of the repository, because the path
  does not mean that one.
- Whether the service is installed comes from the system. Whether a daemon runs
  comes from its lock, through `daemon_runs()`, and what it does from its answer.
- `install()` and `uninstall()` of each manager remove the service of a release
  up to 0.29.0 too, so no two services start. `_manager.py` alone holds its name.

## Install

- `ish install`, `ish uninstall`, and the Setup flow of the GUI go
  through the targets of `src/ish/interfaces/install.py`. A target writes below the home
  directory of the user alone, and needs no rights of an administrator.
- A target reads its state from the system. It keeps no record of what
  it installed.
- A second install changes nothing. Uninstall removes what install
  wrote, and no file of the user.
- A target never edits a config file of the user, such as `~/.zshrc` or
  the config of Neovim. It prints the line to add.
- A file that a target copies lives under `src/ish/interfaces/clients/`
  and ships in the package. `TestThePackageShipsItsClients` checks it.

## Kept chats

- Every chat keeps its turns through `chat_log.recorder()`, and a fork
  through `chat_log.fork()`. `chat_log` alone writes a chat: the chat of
  the TUI, the line chat, the GUI, and the `chat` tool. The store comes from the session, through
  `bootstrap.build_chat_store()`.
- A kept chat holds each question, its answer, and the path and lines of
  each source. It holds no text of a source.
- A window shows a source of a kept chat through
  `conversation.read_kept()`: the GUI and the chat of the TUI. It reads
  the lines again through `reread()` of the session, from the file here
  or from the server, on a thread of the window, once while the chat
  shows, and says so above them. It marks them as changed when the file
  changed after the chat began, and says why when no lines show. A kept
  chat is a file anyone may write, so `Ish.reread()` reads a path of a
  tree the session reads alone, as `readable()` of
  `application/files.py` decides, and a window opens no source it did
  not read. A window opens a source of a kept chat through
  `conversation.kept_opening()`, with the lines and the path that
  `reread()` read. A source of a server opens its whole file at that
  path, or those lines when the whole file does not open, and a path as
  the chat wrote it can follow a link out of the tree.
- A chat of a server is kept on this machine. A server over HTTP keeps
  no chat of a client, and offers no `chats` tool.
- `chat_log.pin_chat()`, `unpin_chat()`, and `delete_chat()` alone change
  a kept chat: the list of `ctrl+l` in the TUI, the menu of a kept chat
  in the GUI, and the `action` of the `chats` tool, which the history of
  VS Code calls. A window deletes through `Conversation.delete_chat()`,
  which starts a new chat when the deleted chat is the open one. Each
  front end asks the person before a delete.

## Update

- `src/ish/interfaces/installed.py` alone decides which tool installed
  ish, and reads the version. `extras.py` and `updates.py` call it.
- Ask PyPI at most once a day, and never on the way to a search, an
  answer, or a tool call. The window and the picker ask on a thread.
  `ish --version` reads only what is kept. Send the question through
  `bootstrap.read_json()`, with a bound in bytes and an end in time for
  the head and the body of the reply.
- Run an update only when a person asks: `ish update`, or the button of
  the window. Show the command before it runs.
- `updates.apply()` holds the lock of the daemon while the tool runs, through
  `no_daemon_meanwhile()`. `ish update` and the button of the window call it. So no
  program starts a daemon from an install that is half new. It builds the starter and the
  service manager before the tool changes the files. It starts a daemon again on
  each way out when one ran before. A fault of the daemon never stops an update. With
  `daemon = "never"` and no service, nothing starts the next daemon, so it leaves the
  one that runs alone.
- `updates.apply()` runs under `not_terminated()` of `interfaces/signals.py`, not under
  `terminated_as_interrupt()`. An interrupt makes `subprocess.run` kill the tool, and
  that leaves a broken install. Do not ignore SIGHUP there, because the tool takes
  that over, and then dies at its first write to the closed terminal, in the middle
  of its work. The guard is around the end of the daemon as well.
- Run a command only for a tool that installed ish from PyPI. For any
  other install, say what is out and run nothing.

## Setup

- `src/ish/interfaces/setup.py` alone defines the steps of the setup.
  `ish setup`, the Setup flow of the GUI, and `ish setup --status --json`
  for the VS Code extension read them. A front end adds no step.
- With no flag, a step takes its recommended choice and asks nothing.
- The Answers step says where an answer sends text before it sets a
  model.
- No URL of a real server goes into the docs, the tests, or a commit.
  Write `https://ish.example.com/mcp`.

## GUI

- Refresh of the window waits for no other program on the thread that opens
  a tree. When the index is held, the wait goes to a `Refresher` with
  `build`, on a thread of its own, for the open tree and for a row of Trees.
  `TreesView.stop_refresh()` ends it when the person opens another tree, and
  when the person opens, removes, or deletes the tree of the row.
- `pill_of()` of `gui/pill.py` alone decides what the window shows of an index. It
  takes the state from `freshness_of()`, and its words from
  `interfaces/vocabulary.py`. No view writes a text of its own about an index.
- A row of Trees names no command for a terminal where the window has a button. It
  says nothing of a daemon that does not answer. The Daemon card says that once.
- The window calls the daemon on a thread, never on the loop. A tick asks for its
  status alone, which is no use of an index and starts no round. It also compares
  the time of the last check beside each index, so a refresh that no daemon did shows.
- A tick writes a new age into the label of the row. A row that a tick draws again
  closes the menu that the person opened.
- NiceGUI, pywebview, and tomlkit load only in `ish gui`. A search must
  not import them. `tests/unit/interfaces/cli/test_run.py` checks it in a
  fresh interpreter.
- Search runs on one `DaemonWorker`, with a generation stamp on each
  query, as in the TUI.
- The Settings view builds its form from `Settings`. A change goes
  through `option_value()` and `src/ish/interfaces/gui/config.py`, which writes one key and
  keeps the rest of the file.
  A list option whose `split` is a line end, such as `source_credit`, gets a
  field of several lines, because an item can hold a comma.
- The status line names the server once, in the place. What Search found
  goes through `Window.show_found()`, so no other view shows it.
- Every color is a role of a palette in `src/ish/interfaces/gui/theme.py`. A
  view names no color.
- No link in a reply leads the window away. A source shows in a dialog.
- The source view of `gui/source_view.py` reads a file through
  `Session.whole()`, off the loop, never by its path. It draws at most
  `MAX_LINES` lines, and its text reaches the page only as Pygments HTML.
- The server of the window answers its own window alone. Each request and
  each socket goes through `OwnWindowOnly` of
  `src/ish/interfaces/gui/guard.py`, because a page of another site in the
  browser reaches the loopback address too.
- `src/ish/interfaces/gui/address.py` alone holds the host and the address of
  the window. The server, the guard, and the line on stderr take it from there.
- In a browser, `announce()` writes the address once the server listens. A
  startup hook of NiceGUI runs before that. A desktop window writes nothing.
- `keymap_of()` of `settings.py` alone resolves the keymap of an
  interface from `keymap`, `tui_keymap`, and `gui_keymap`.
- The browser edits the question of the keymap `vim`, through
  `assets/editing_field.js`. The view gets an action, never a key.
- A write of the question by the program goes through `write_field()` in
  the TUI, and through `_write_question()` or `sent` in the window, so
  `u` fits the text.
- Test with NiceGUI's simulated user against a page. The GUI is not
  excluded from coverage.

## MCP

- Nothing writes to stdout except a protocol message. Logging goes to
  stderr. A test asserts every emitted line parses as JSON.
- The protocol layer is hand-written on the standard library. Do not add an
  MCP package.
- Hold one `Search` per root. `ish-mcp` refreshes no stored index in its process.
  `refresh_index` goes through `Ish.ask_index()`, which sends `index` with
  `wait=False` and returns at once. When no daemon can do it, the call fails with
  the reason. No connection to the daemon stays open between calls.
- `InMemory` of `interfaces/mcp/in_memory.py` alone refreshes the index of a
  `no_cache` server, and asks no daemon. A call looks at the files when the last
  look is older than `refresh_seconds`. `refresh_index` refreshes on a thread: one
  refresh runs, and one more waits at most.
- Count each tool call through `IshTools.calling()`. After
  `mcp_idle_seconds` with no call, release each session through
  `Ish.release()`, and keep the process, its tools, and
  each session object. A call never runs while a release does. A server that
  nobody calls has the one thread that waits for the release, and no other.
- Keep at most `MAX_SESSIONS` sessions open once a call ends, on stdio
  and over HTTP. Take a session through `IshTools._session_for()`, which
  holds it until the call ends. Close no session that a call, a refresh in
  memory, or an open chat uses.
- `index_status` reports what the index holds. It never builds one.
  A client polls it, so a call of it keeps the idle time, starts no
  daemon, and counts no use. `index_exists` and `about` count none either. It keeps
  the lines `refreshing:` and `chunks   :`, which both editor clients read.
  `following.doing()` alone turns the states of the daemon into the first one. It asks
  for each index of `Ish.trees_in_use()`, a source beside the tree too, and for the
  owner while the tree has none. After a daemon that did not answer, it asks none for
  `QUIET_SECONDS`, because each question takes seconds and holds back a search. A
  record of another daemon ends that time.
  It counts the chunks by language again only when `Ish.marks()` moves, and a check
  that finds no change moves none.
- Each tool that reads the index goes through `IshTools._reading()`, or through `_open()`
  when it takes no reach.
- An index another process holds is left out of a search above it, with a
  warning that names it. A search of the held tree itself raises `StoreBusy`.
  That is a store that does not open. The lock of a writer stops no read:
  see "One writer at a time" in `indexing.md`.
- Report a tool failure through `isError`, not a JSON-RPC error.
- `ish daemon` refreshes no index itself. It gives each one to a free
  `Indexer` of its two. `bootstrap.build_indexer()` makes each of
  them, and it runs `interfaces/indexer.py` in a child. The child leaves after a
  refresh that changed an index or failed, and when ish or an extension on the disk
  changed. It ends when its input closes.
  It sends a failure as a `Problem` of `application/problems.py`, with no
  traceback, and with a text only for an error that ish wrote for a person.
- `ish daemon` fills the index and answers no search. It keeps the paths of
  `watch_trees`, and takes no path on its line. `Keeping` reads the list
  again every `LIST_SECONDS` and before an end with no use, and keeps the last one
  when it does not read. `Keeping` of
  `application/keeping.py` alone decides what runs next: a plan of each path,
  then one round of each index that it means, from the start, on the
  interval of each, or when a program asks. A path means the indexes below it, or
  the one above it, and no other checkout of its repository. `Keeping` and
  the package `interfaces/daemon/` ask the disk nothing about a path of a
  tree: no stat, no resolve. The `Plan` of the `Indexer` gives the resolved
  path, its repository, and each interval. A test fails on each such call.
- `Ending` of `application/ending.py` alone decides when `ish daemon` ends by
  itself. `Keeping` tells it of each use, success, and failure, and asks it. A use
  is a call that names a tree. Each end goes through `Keeping.end()` with a
  `StopReason`. `ENDS` of `interfaces/daemon/__init__.py` alone holds the exit
  code and the sentence of each reason. A reason after which a service must start
  again has a code that is not 0.
- `ish daemon` looks at the version and the index directory on the disk before
  each job and every `LIST_SECONDS`. A look that fails ends nothing.
- `ish daemon --detached` logs through `interfaces/log_file.py`, and its children
  get `--for-a-file`. That module alone decides what a log file shows of an error.
  `main()` logs an error of its own thread before that log closes.
  Give an error to a log message as an argument, never inside the text, so that
  the module can see it.
- A program calls `ish daemon` over its channel: `watch`, `unwatch`, `index`,
  `status`, and `stop` of `interfaces/daemon/tools.py`. A call asks `Keeping` or
  reads the `Board`, and no more. `application/ports/daemon.py` alone writes and
  reads the parts of a message. A new field keeps `CONTROL`, and each end passes
  over a field that it does not know.
- `Keeping.use()`, `end_use()`, and `refresh()` hand their work to the thread of
  `Keeping.run()`. A tree in use that no path means has a plan of its own, such as
  a worktree. `refresh()` ends with a state for each tree, also when no index
  can be there. A round that `Slots` stops does not end it.
- No thread of a connection holds the loop, a round, or the end of the daemon.
  Each limit of a connection is one constant of `interfaces/daemon/serving.py`,
  `interfaces/daemon/tools.py`, or the channel port.
- `ish daemon` gives no text of an error that ish did not raise, on the socket or
  in its log. The reason that the system gives is the one exception. Its threads
  start through `on_a_thread()` of `interfaces/daemon/_threads.py`, and its
  `Server` gets `told()`.
- `interfaces/protocol.py` alone turns a message into its reply, for `ish-mcp`
  and `ish daemon`. It imports no transport and no front end.
- A daemon whose doorway does not open keeps its trees, and says so once. It
  still writes `daemon.json` with the reason, so a program learns why, and `stop`
  finds it. The connect of the program does not show each reason.
- `Slots` of `application/slots.py` alone decides which work runs in the two
  children, and which must stop. A plan comes first, then the first round of
  the long queue when no other round is long, then the other rounds. The
  thread of `Keeping.run()` alone holds this state. Each plan or round waits
  for its child on a thread of its own, which posts its steps and its end.
- A round stops for others also with no step, after `STEP_SECONDS`. So each
  round ahead of other work holds it for about 187 seconds at most, unless
  it is of the long queue. Four of them pass `IN_USE_SECONDS`. An index of the watch
  list stays due then. One that is only in use does not, and the daemon keeps
  none. A round that stopped is still owed, through `Watching.passed()`.
- Two checkouts of one repository take turns, the one that is due first before
  the other. They share one vectors store, so both would embed the same texts. A
  round that holds the vectors for `LONG_SECONDS` stops for the other checkout,
  also with a free slot. Only a round of the long queue does not, so the other
  checkout waits for its end, and rounds that share nothing with it go on. An index
  that left each plan has no checkout on record, so its last round waits for none.
- `application/ports/indexer.py` alone says how long an indexer may give no
  sign in each stage. Keep each limit above the longest honest work with no
  step: a docling read, an `svn list`, and the tries of an embedding request.
  `ChildIndexer` counts its looks for it, never a clock, because a machine
  that sleeps would pass the limit.
- An index whose round hangs, and a path with a plan whose next plan hangs or
  stops for other work, rest for `PARKED_SECONDS`. A path with no plan gets the
  usual waits.
- After a second interrupt, each child has `END_SECONDS` to end what it started.
  Then `Indexer.kill()` kills it. The thread that waits for the child gets no
  interrupt.
- The path of a file that ended its process goes to the log and to the next
  `Job`. No status, `Problem`, or notification holds it.
- The `Board` alone holds what a program hears of an index. No program writes the
  state of the daemon to a file. `daemon.json` says where the daemon is, and no more.
- Each program calls the daemon through `bootstrap.build_daemon()`. Of the
  commands of `ish daemon`, only `restart` starts one.
- A daemon that a program starts gets the variables of `passed_on()` alone, in
  `adapters/starter/_environment.py`. Add a name there only when its value holds
  no secret. No `ISH_*` variable passes, so such a daemon reads its options from
  the config file of the user.
- `Absence` of `application/ports/daemon.py` alone names the reasons for no
  answer, and `no_daemon()` of `application/freshness.py` alone writes their
  texts. `state_in_daemon()` of `interfaces/vocabulary.py` alone chooses the word
  for an index of the daemon.
- `src/ish/interfaces/daemon_control.py` alone ends, starts, and restarts the
  daemon for a person. `ish daemon` and the Daemon card of the GUI call it, and
  neither writes a text of its own for a failure.
- `end_daemon()` of `interfaces/daemon_control.py` alone sends a signal to a daemon. It
  asks the daemon first, and asks `processes.daemon_has()` before each signal,
  because another program can have the pid by then. It is False for each process of
  Windows, so ish sends no signal there. It also ends a daemon that
  waited for the lock and took it. `ish update` ends the daemon through it too. A
  free lock is the proof that
  the daemon writes no more. Its process can live a moment longer, so `ish daemon
  restart` calls `restart()` of the `ServiceManager` for a daemon of the service. A
  `start()` of a service that still runs does nothing. With `daemon = "never"`, it
  does so for each installed service, because a person asks for that start.
- One daemon runs for each data directory. It holds the lock of
  `bootstrap.build_daemon_lock()` for its life. Nothing else decides it. On a disk
  with no locks, a second one stays too, with a warning.
- `Keeping` builds an index only when the last plan found no check of it on
  record. So an index below a path stays deleted when a person deletes it. A
  path of the list gets its index again when it has a config file of its own,
  or when no other index below it is stored. `Keeping`
  compares the paths of the list by the resolved tree of each plan, and drops
  one inside another. It keeps another checkout of the same repository, because
  the outer plan does not name that one.
- The list can change while a round runs. Work that no path of the list needs
  after the change stops, and nothing owes it. A round that goes on can build an
  index that a person deleted.
- The daemon alone refreshes a stored index. A front end asks it through
  `Ish.index()`, `Ish.ask_index()`, or `Ish.refresh()`, and a read tells it which
  indexes it used. An editor client asks through the tools of `ish-mcp`.
- `ish-mcp` serves stdio by default. `ish-mcp --http HOST:PORT` serves the
  same tools over MCP Streamable HTTP at `/mcp`. Each request carries a
  bearer token that a method of `auth` admits, or a login token, through
  the `Access` of `bootstrap.build_access()`. The transport knows no
  method. `/login` beside `/mcp` lists the sign-in methods and signs a
  user in. No log line holds its body. Over
  HTTP it offers
  `sources` in place of `ask` and `chat`. It returns chunks with their
  text, and the server builds no language model. Over HTTP it also
  offers `read_file`, the whole text of one file, through
  `Ish.whole_file()`. It reads the tree the server serves and refuses a
  `path`. It gives only a text file that `held_file()` finds among the
  `chunk_paths()` of the index and that `readable()` allows, never a
  path as the call writes it, and never a document. It also offers `grep`,
  as the section "A server" says.
  A transport in
  `interfaces/mcp/transport.py` frames messages and nothing else, so a new
  one changes no tool. A REST API stays out.
- `IshTools` takes its transport when it is built, as `over_http`, so
  each tool it offers follows the rules of that transport.
- Over HTTP, a tool reads a `path` only in what the server serves: the
  tree it runs in, and each place and tree of its `sources` option.
  `served()` of `application/files.py` decides, after it resolves each
  `..` and each link. `IshTools._resolve()` asks it through
  `bootstrap.locate()` with `within`, which calls `find_served()`. It
  asks `served()` before the disk, so a refused path costs the same
  work whether it exists or not. It refuses every other path with one
  text, whatever error the disk gives, and expands no `~`. A refused
  path opens no session and builds no index.
- Over HTTP, `Served` of `application/files.py` is the one gate of what
  a reply holds. `bootstrap.build_served()` builds it, and each session
  of the server reads through it: the scope of its search, its scan,
  and the directories that `complete_filter` offers. The path of each
  chunk in a reply passes the gate, and each count counts only such
  chunks. A reply names the index file, or a tree that the daemon refreshes,
  only when the gate passes it. `about`
  and `list` leave out where each source is.
- Over HTTP, no reply says what the daemon said of itself. `Ish.freshness()`
  gives the text of `age_alone()`, `index_status` shows the step with no tree and
  no `problem`, and a `refresh_index` that fails gives `NOT_ANSWERED`. The daemon
  hears only of a path that `_resolve()` passed, or of the index that holds it.
- An include of a served file reads only what the gate passes. The
  session gives `Served.within` to its reader and to its scan, whatever
  tree the index belongs to.
- The gate judges a path, and the read comes later. So over HTTP a read
  of the disk judges the path again, and opens the file that it judged.
  `Files.guarded()` gives such files, and `Within.open()` opens each one
  through `application/beneath.py`. Read the text, the size, and the
  stamp of a file for a reply through `Ish.files`, never by its path.
  List a directory for a reply through `Within.directories()`. An index
  run that writes a stored index takes a link to a file outside too, so
  each process writes the same index. An index in memory holds text, so
  its run keeps to the guard.
- The gate gives the answer of `served()`, and decides a path in a
  served tree from its parts and the links of each directory. A
  junction of Windows is a link to the gate. It resolves a path with a
  link or a `..` on the way, and a path outside every tree. It keeps an
  answer from call to call while the stamp of each directory stays:
  device, inode, mtime, and ctime. It reads a directory again in each
  call for 2 s after its ctime. Any user can set an mtime back, and no
  user can set a ctime back.
- Over HTTP, a failed call gives the client the text of a `ValueError`,
  which is how a tool refuses a call. Any other error gives
  `NOT_ANSWERED`, and the log of the server holds the error.
- The server on stdio takes any path, and reads through no gate.

- `chat` is one turn of the `Chat` use case in a call, on a server on
  stdio alone. `interfaces/mcp/chats.py` holds the chats of a host by
  the id the first reply gave, at most `MAX_CHATS` of them, in the
  process. A chat stays with the tree it started on. An id that is not
  open goes on with the chat of that id that this machine kept.
- With `remote` set, `ish mcp` on stdio reads the tree and the server.
  Each tool of `ROUTED` takes `source`, and `IshTools.side()` alone
  decides where a call goes. A call to the server goes to the tools of
  `ish remote mcp`, built on the first such call, so a local server
  imports no client of a server until a call needs one. It offers
  `open_source` too. A server over HTTP never offers it, because it writes
  a file and names a path of its machine.
- With several servers, `source` also takes the name of each one, and so
  does `open_source`. `IshTools._url_of()` alone turns a source into a
  URL. `auto` reads no server that nobody chose.
- `about` says what each place holds, from the `about` settings and the
  stored counts. It starts no index and no refresh.

## A server

- `ish remote`, with `ish remote mcp`, goes through `RemoteIsh`, and
  nothing else does. It gets
  its chunks from `bootstrap.build_chunk_source()` and answers through
  `application.asking.ask()`, as a local answer does. Each session gives
  only where a chunk comes from, how a text is read, and the lookup.
- The `note` of a `sources` reply belongs to that call. It travels with
  the chunks, through `asking.ask()`, to `Answer.note` and the note of a
  turn. No session keeps a note between calls. A note can give the age of the
  index alone. `complete` of the reply then says that the chunks leave nothing out,
  and `ish remote ask` ends with 0. A server of an older
  release sends none. A chat asks the reach once a turn, before the search.
- Build the language model before the first request. A machine with no
  allowed model reads no text of the server.
- `application/named_servers.py` alone reads `remotes`: which servers are
  set, which one `remote` chooses, and what to say when it chooses none.
  `load_settings()` turns a name in `remote` into its URL, so no other
  code sees a name there. The only server that is set needs no name. With
  several, no program reads one that nobody chose.
- A server with a name gets the token of its own variable, from
  `token_variable()`, and never `ISH_MCP_TOKEN`. `login_line()` gives the
  command that signs in to it.
- A place, a status, or a message shows a server through
  `name_of_server()` or `Place.name`. A question for a password shows the
  host too, through `signs_in_at()` or the host of the login.
- Send a filter only when the call gives it. A filter from the
  configuration of this machine is for a tree of this machine.
- Refuse a filter that the server cannot apply. A server ignores an
  argument it does not know. Check a newer argument with
  `RemoteClient.require()` before the call that sends it. Check a newer
  tool the same way, through `NEWER_TOOLS` of the chunk source.
- A line without the word `remote` reads no server. `--remote URL` with
  `--ask` or `--brief` is one exception, and it warns. The other is a
  person who chooses the server in the picker or the chat. It comes from
  `remote` of the user, never from a file in a tree.
- `ish remote mcp` offers every tool that reads the server, with the
  schemas of the local tools: `search_code`, `ask`, `chat`, `list_chunks`,
  `list`, `index_status`, `complete_filter`, and `grep`. It adds `open_source`,
  which writes a private copy of one result through `RemoteIsh.open_at()`
  and `copies.opening()`. `refresh_index` changes the
  server, so it does not travel, and `ChunkSource.read` refuses it.
  `ish mcp` takes no option that names a server: it reads those that
  `remote` and `remotes` name.
- A tool of `RemoteTools` ignores a `path`, and the note of its reply says
  so. `_ignoring_path()` of `mcp/remote.py` alone takes the path away and
  adds the note. The note never says whether the path exists. `open_source`,
  and `chats` with an `action`, refuse a `path`, and so does `read_file`
  over HTTP.
- In `ish mcp`, a tool of `ROUTED` gives that note or that refusal only to
  a call that names a server in `source`. `_routed()` of `mcp/server.py`
  drops the `path` of each other call that reads a server, and the reply
  says nothing. An editor gives the path of its tree with each call.
- The schema of `path` says that a call to another server ignores it, in each
  tool on stdio that can read one. A tool over HTTP uses its `path`, so
  `_with_plain_path()` gives it a schema with no such sentence.
- `ish remote login` asks for the password with no echo, only after
  `password_problem()` allows it, and keeps no password. A command of
  `ish remote` sends the token of the environment, or else the login token
  of the URL.
- A client of a server reads each reply through `read_within()` and
  `decoded()` of `adapters/_http.py`, with a bound in bytes and an end in
  time for the body. `open_without_redirects()` gives the head of the
  reply an end in time too. A tool whose largest reply grows needs room in
  `MAX_REPLY_BYTES`. Keep `REPLY_SECONDS` of the client longer than
  `SOCKET_SECONDS` of the server, so a slow link ends on one side only.
- A server with a sign-in method listens on a loopback address only.
  `server.main` refuses another before it serves, unless
  `trusted_proxy` names the networks of the proxy. The transport then
  answers 403 to every request from another address, before it reads
  the token or the body. Such a connection takes a slot of
  `MAX_REFUSALS`, never one of `MAX_CONNECTIONS`.
- A client has `REQUEST_SECONDS` to send a whole request. A timeout of a
  socket limits one read alone, so it does not replace this limit. The
  limit never covers the work of a tool or the reply.
- A tool over HTTP that takes a count passes it through `_limit()`, with
  a bound of its own. `BOUNDED_TEXTS` names each argument whose length
  sets the time of a call. A caller on stdio has no such bound.
- A client shows the text of a refusal to a person. Name what the person
  typed or set, and the most the server takes, never an argument of a
  tool. Take the bound of a query from `MAX_QUERY_CHARS` of the port, so
  a client that joins two texts stays within it.
- Do not cap the connections of one address. Behind a reverse proxy,
  every user has the address of the proxy.
- A login token admits its user only while `auth` names the method that
  gave it.
- A POST of `/login` needs `Content-Type: application/json`. A browser
  sends that type to another site only after that site agrees, and the
  server never agrees.
- `/auth` answers 204 or 401 for the bearer token of a GET, through the
  same `admit` as `/mcp`, and runs nothing.
- Each tool call over HTTP writes one line to the `ish.audit` logger: the
  user and the tool, never the arguments. `ish mcp --http` shows it at
  every verbosity.
- `grep` finds a literal text, never a pattern, because `re` can take
  minutes for one and holds every other user. `Ish.grep()` reads the
  `indexed_paths()` of an index that a search reads, so also a file with no
  chunk, and the files that `Scan.is_grepable()` takes by the settings of
  their index. It tells nothing of any other file. Each path passes the
  gate, and each read of the disk goes through `Ish.files`.
- An index that ish cannot read still owns the files of its tree. Give it to
  `candidates()` as a `Part` with no grepable file, so the walk of a tree
  around it shows no file that its own config leaves out.
- `Common` of `application/grep.py` holds what greps keep: the files of
  servers, the listings, the `Files` that read a source, and the turns.
  `IshTools` makes one and gives it to each session, so no directory of a call
  keeps a copy. Only its owner clears it, on the idle release and on close.
  With `ask_warm`, a server over HTTP fills it through `Ish.warm_grep()` at its
  start, and the idle release keeps it. Hold no turn between two parts of it, and
  let no parse wait for it.
- A grepable file is in no index, so a listing gives its version. Take the
  listing through the second `Files` of `Common.files()`, because a listing
  holds each later read of its source object at one commit. List a whole tree,
  because each session shares the listing.
- `SECONDS` bounds a grep whatever a server does. So only a thread of its own
  asks a source, at most one for each source, and the call waits for it until
  the time ends. Ask no source that `under` does not reach.
- `Kept` is the one store of the files of servers. So once it took or refused
  each file of a request, the source drops its own copy, the `Caching` port.
- `grep` says in its last line what it did not read. It says "No file that ish
  reads holds" only when it read every file in its reach. It never says that of
  the tree, because ish knows of no file with a suffix that it does not index,
  and of no file that came after the last refresh. `grep_tool()` says so.
  Count a directory that the walk for grepable files cannot list.
- A reply over HTTP to a `grep` gives no pattern of `grepable`, no `holds`
  text, no filter value of the config, and no error of a source. On stdio,
  offer the tool only when a server is set.
- A local search and a local `ish mcp` import no chunk source and no
  `remote` module. `tests/unit/interfaces/cli/test_run.py` checks it in a
  fresh interpreter.
- An answer from a server reads excerpts beside the results of each search:
  the lines around a name of the query. `RemoteIsh` asks for them in the one
  call of a search that names no type of its own, and once for each name of
  an answer, because each grep takes seconds. `names_of()` of `application/excerpts.py` is the one rule of
  what a name is, for the client and the server. `Ish.around_names()` runs
  through `_grepping()`, as `grep()` does, so the gate of what a server
  serves holds for both. An excerpt has no score, and its symbol is the
  name. An answer never waits for a turn longer than `SECONDS`, and goes
  on without excerpts when none comes. `asking.ask()` adds the excerpts after
  a chat merges and cuts its searches, so they take no place of a result. Only
  the title that a rerank model reads says which source holds the name. The
  title for the answer stays the same between turns, because `claude-cli`
  starts its session again when the title of a source differs.

## Neovim

- The picker never waits on the main loop. Return a function to fzf-lua, not
  a table.
- `open_local()` of `ish_link.lua` alone opens a file for the list and for
  a link. For a result of a server, it gets the path that `open_source`
  returned, never a path or a name that the server sent. The client asks
  for one result at a time, when a person previews or opens it.
- An answer that arrives late changes nothing: the preview drops it when
  another row is selected, and an open drops it when the person went on.
- Both editor clients choose the source the same way: `auto` reads the
  local index when `index_exists` finds one, the server when `ish remote
  mcp` starts, and both when both do. A question runs `ish ask`, and offers
  `ish remote ask` when the local answer is not covered.
- An editor asks once a tree before it builds an index, and keeps the
  answer for the session. A save refreshes only a tree chosen here.
- `index_exists` starts no index and no refresh, and creates no index
  file. `Ish.stored()` reads the catalog alone. An index that exists is
  opened to count it, as a search opens it.
