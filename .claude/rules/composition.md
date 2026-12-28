---
paths:
  - "src/ish/bootstrap.py"
  - "src/ish/settings.py"
  - "src/ish/interfaces/python/api.py"
---

# Composition and settings

## bootstrap.py

- This is the composition root. It selects from the six registries,
  `PARSERS` in `adapters/parser`, `EMBEDDERS` in `adapters/embedder`,
  `LANGUAGE_MODELS` in `adapters/language_model`, `AUTHENTICATORS` in
  `adapters/authenticator`, `FILE_SOURCES` in `adapters/file_source`, and
  `SERVICE_MANAGERS` in `adapters/service_manager`, and wires adapters into
  use cases. It does not hold a registry itself.
- `build_files()` is the one place that builds a file source. Every
  reader of a file in a session goes through the `Files` it returns.
- Code of a package comes only from the packages that `extensions` names,
  through `adapters/_extensions.py`. Never list every installed package. A
  run that names none does not import `importlib.metadata`.
- `source_credits()` gives the credits of the `source_credit` option to the
  `Files` of `build_files()`. No other code reads that option.
- `named_sources()` reads the `sources` option with the kinds of the
  extensions, and `server_of()` of `application/named_sources.py` alone
  decides the kind and the address of a URL. An extension never replaces
  `svn` or `git`. A source of a package runs inside `GuardedSource`.
- `build_access()` is the one place that reads the values of the
  authentication methods. It imports their registry inside the function,
  so a local search loads no authentication code. `build_login()` and
  `build_chunk_source()` are the only readers of the token file of the
  client, `token_file()`.
- `build_doorway()` and `build_channel()` are the one way to the channel
  between a program and the daemon. They alone choose the socket or, on Windows,
  the pipe. They import their adapter inside the function, so a search loads no
  channel. The key of a pipe is a secret. Only `_enter()` of the daemon writes it,
  into `daemon.json`, and only `build_channel()` reads it. No log, error, status, or
  command line holds it. `daemon_socket()` alone decides the name of the socket file,
  and a program reads the address through `read_daemon()`. The daemon deletes
  its record with `forget_daemon()`, which takes the lock that it holds.
- `daemon_log()` alone names the log file of a daemon that a host started, makes
  its directory private, and gives the lock of its one writer.
- `build_daemon()` is the one way for a program to call the daemon. Give it the
  settings of the program, so it refuses a daemon of another index directory.
  Give it none only to act on the daemon itself. Give it the `starter` of
  `build_starter()` when a call may start a daemon, and none when the program
  only looks. `DaemonStarter` of `application/starting.py` alone decides how a
  daemon starts, and raises the reason when none can. `build_starter()` raises
  `ConfigError` for an unknown word in the option `daemon`, so call it before you
  end a daemon. With a `starter` that is allowed to start, the client also replaces
  an older daemon. `fit_of()` of `application/ports/daemon.py` alone decides what a
  program does with a daemon of another release. Change the rule there, with a row
  in its table of tests.
- Two autouse fixtures keep the tests off the machine. Each test gets the
  `LocalDaemon` of `tests/` and a starter that fails the test. A child process of
  a test has none of these, so `isolated_config` sets `ISH_DAEMON=never` for it.
  Only the tests of `adapters/starter/` and `test_index_by_daemon.py` of
  `tests/integration/` take the real starter and let it start a daemon.
- `daemon_command()` alone makes the command line of the daemon.
  `build_service_manager()` gives it to the manager, and `build_starter()` to
  the detached start. That start takes the Python with a console and hides the
  console. So no adapter names an interface. It imports the registry inside the function, so a search loads
  no service manager.
- `build_watch_list()` gives the adapter the functions that read and write
  `watch_trees`, and the check that a write has an effect. `src/ish/config_file.py` alone writes a config file, and
  only a change imports it, so a search and the daemon load no tomlkit.
- `build_language_model()` builds a backend only when
  `allowed_language_models` names it, and no file in a tree sets that
  option. No default, no fallback. A search
  never calls it: `Ish` builds the model on the first question.
- `build_stores()` returns two things: the index a refresh may write, or
  `None` when a search reads several indexes and may write to none, and the
  reader a search consults. `select_stores.select_stores()` decides which
  indexes it opens. `bootstrap` gives it the catalog and the `Stores`
  over SQLite. It opens the one index that a refresh of the path writes
  through `Stores.open()`, and every other index through `Stores.read()`.
  When this process may not write that one index, it reads it too, and
  `Search.build_index()` raises the `StoreUnwritable`. It
  opens the index of the named tree only when that index exists, unless
  the caller passes `create`. Only `Ish.index()` and `refresh_indexes()`
  pass it.
- A decision about which stored indexes to act on lives in the
  application, not here. `bootstrap` builds the catalog and the stores,
  and passes them in. `application/stored.py` decides which stored
  indexes a search reads, `application/select_stores.py` opens them
  from one listing of the catalog, and `stored.py` forgets
  an index and sweeps the shared store, through `Ish.forget()` and
  `Ish.sweep()`. The catalog adapter lists entries and holds no rule.
- `resolve_host()` of `adapters/_ollama.py` alone decides the address of
  the Ollama daemon: `ollama_host`, then `OLLAMA_HOST`, then this machine.
  `refresh_indexes()` gives each tree the `ollama_host` of its caller, so
  the refreshes and the queries of a program use one daemon. The marker of
  a query names no address, because one address has several spellings.
- `build_vocabulary()` reads aliases and categories off the registry once.
  `Ish` caches the result, because a picker narrows on every keystroke.
- `build_result_filter()` is the one place a query filter is joined to
  `type_patterns` and the language resolver.
- `refresh_indexes()` visits each stored tree in turn with federation off,
  and reads the configuration beside each tree, not beside the parent.
  `application/refresh.py` decides which trees it visits and in what
  order. `bootstrap` gives it the search of each tree.
  It takes each option of index scope from `index_settings()`, for the
  sources and for each tree. It warns for a tree of `kept` too. It visits no
  tree under `tree_base()` that the user file does not name, because the root
  of a source is an empty directory, and a refresh of it as a tree of the disk
  drops every chunk. `plan()` takes such a tree as not stored, so it does not
  decide whether `create` builds an index.
  A `ConfigError`, a value that the search of a tree cannot use, and
  a `ModelUnavailable` stop that tree alone, with one warning through
  `note_left_out()`. A `ModelUnavailable` of the only tree of a refresh is an
  error. Take the sources from the user file alone, so the file of
  the root stops no source.
  `plan_refresh()` gives the trees, and `refresh_index()` refreshes one of
  them. The child of `ish-daemon` calls these two, and `refresh_indexes()`
  shares their parts. `refresh_index()` raises for a tree that is no
  directory, because a refresh of one that is gone would drop each chunk.
  It builds no index and visits no tree without one unless the caller
  passes `create=True`. Only `ish-daemon`, `Ish.index()`, and the MCP watch
  of a tree that `refresh_index` named pass it.
  It visits no tree of `kept`, the trees that `Ish.keepers()` says a
  live server keeps. `build_stores()` takes the same set, and warns only
  of the other trees it reads.

- `build_indexer()` makes the command line of a child that refreshes for
  `ish-daemon`. So the adapter that starts it names no interface.
- `trees_for_the_daemon()` gives the trees that a program names in an `index` call.
  They are those of `refresh_indexes()`. With `federate` off, both take `whole`, so
  the index that a search of the path reads is one of them.

## settings.py

- Every option is a field on the frozen `Settings` dataclass. The CLI flags
  and the TOML keys derive from the fields. Add an option by adding a field.
  Never edit `args.py` for it. The field names its section of the help as
  the first argument of `_opt`, one of `SECTIONS`.
- There is no config-only or CLI-only option. `tests/unit/test_settings.py`
  checks the parity in both directions.
- `CONFIG_OPTION` is the one exemption. A file cannot name where to find
  itself, so the path to a config file is a flag (`--config`, `-c`) and an
  environment variable (`ISH_CONFIG`), and never a field.
  `TestOptionParity` names it, so a second exemption cannot arrive quietly.
- Precedence is resolved only in `load_settings()`:
  `defaults < ~/.config/ish/config.toml < ./.ish/config.toml (searched
  upward) < ISH_* env < CLI flags`.
- A named config file stands in the project file's place. `load_settings()`
  then does not search upward. The user file below it still applies.
- Every field says in `tree` of its metadata whether a config file in a
  tree may set it. Give False to an option that runs a program, deletes
  what is stored, or chooses who gets a text or a secret of the user. A
  field that does not say is refused, and a test fails for it.
- `NOT_FROM_A_TREE` is read from those fields. The loader drops such an
  option of a project file, and names the file and the options in one
  WARNING line, once in each process. A named config file and the user
  file may set each of them.
- A config file beside a subtree adds to the one above it. Each file settles
  only the keys it names.
- An unknown key warns and is skipped. A malformed or unreadable file raises
  `ConfigError` and exits 1. A refresh of several trees, and `ish-daemon`,
  leave out the one tree of such a file. A directory of the config file's name is absent.
- Every field carries a `scope`. Session scope is the default: how a program
  runs or looks. Query scope (`lang`, `under`, `type`, `label`, `limit`,
  `no_hybrid`, `ask_turns`) may be set per call, and no other scope may.
- Give index scope to an option that decides what a stored index holds: which
  files, their chunks, or their vectors. An option that sorts or labels the
  results of a search does not. `TestTheOptionsOfAnIndex` compares the index
  scope with what the scan, the stamp, and the embedder read.
- `index_settings()` alone gives the settings that decide the index of a tree:
  the user file, then the files at and above the tree. No variable, no flag,
  no keyword of `Ish`, and no named config file changes an option of index
  scope there. Two
  programs would otherwise divide one index in turn.
- The owner of an index is the tree that the index describes. `stored.owner()`
  alone gives the owner of a path: the path itself when it has an index, else
  the nearest indexed tree above it, else the path. A path with an index below
  it, and none of its own, owns itself while `federate` is on, because a search
  of it reads the indexes below. `plan()` refreshes owners, so a folder with a
  config file gets no second index of its files.
- The repository of the owner, `stored.recorded_scope()`, decides what git hides
  and where a pattern starts. The repository of the path chooses only which
  stored indexes a search reads.
- Each read and each refresh takes `index_settings()` of the owner. `Ish`
  decides both in `_decision()`, and again when the stamp of the catalog moves.
  `Ish.settings` holds the options of index scope from the owner, and every
  other option from the caller. Read them there, never from `load_settings()`.
- A search of several indexes reads each text with the settings of the index
  that holds it, through `Ish.encodings_of()` and the reader of the session. A
  chunk does not name its index. For an index inside another,
  `stored.rules_trees()` asks the catalog which one holds the chunk, because
  each can leave out what the other holds. It compares `Chunk.identity`, and not
  the lines alone, because two parsers can give two chunks the same lines. The
  outer tree decides a chunk that both hold, because the search refreshes its
  index. The settings of the other trees and
  of the session follow, for an index that is older than its config.
  `stored.text_tree()` keeps the includes in the outer tree. A config that no
  parser takes gives the settings of the session, with one warning. A session
  reads the config of each other tree again when its `config_stamp()` moved
  before a search. It keeps the config of its owner until the stamp of the
  catalog moves. A search embeds the query once, with the model of the owner of
  its path.
- `stored.refreshed_with()` alone gives the repository that decides which server
  keeps an index: the one that the index records. A server refreshes no index
  that records another, such as the index of a plain folder above a repository.
  `Ish.kept_by()` reads the one index of the owner through `IndexCatalog.entry()`,
  because a command calls it outside the listing of its search.
- `Ish.left_out()` alone says that the index above holds nothing of a folder.
  Give it the results of each search or listing of the folder, because a source
  beside the tree can give all of them. It asks `IndexCatalog.holds_below()`,
  which reads no name outside the folder. It names `unignore` only where git
  can hide the folder.
- A run of the CLI with `--refresh` calls `Ish.take_as_current()`, because a
  second walk of the tree finds nothing. A window that opens later on such a
  line refreshes its tree itself. Give its session the settings of
  `opening.after_a_refresh()`.
- `warn_of_unheeded()` alone says that such an option does not count, once in
  a process for each option. It names the source and the file to use, and never
  the value.
- An index in memory and a scan of the disk keep every option.

## Use cases

- No use case receives a `Settings` object. `Scan`, `Index`, and `Search`
  take explicit constructor arguments. `bootstrap` reads the settings and
  passes values.

## Ish

- `Ish` in `src/ish/interfaces/python/api.py` is the Python interface and
  the session every interface shares. Anything every interface must do the
  same way is reached through `Ish`, not written into each interface.
- Put a new decision in `src/ish/application/`, and make `Ish` call it.
  `Ish` holds wiring and no new rule of its own. A rule that `Ish` holds
  now, such as the filter chain below, stays there until it moves.
- `Ish` resolves the filter chain once: a filter typed into the query beats a
  call argument, which beats configuration.
