---
paths:
  - "src/ish/bootstrap.py"
  - "src/ish/settings.py"
  - "src/ish/interfaces/python/api.py"
---

# Composition and settings

## bootstrap.py

- This is the composition root. It selects from the five registries,
  `PARSERS` in `adapters/parser`, `EMBEDDERS` in `adapters/embedder`,
  `LANGUAGE_MODELS` in `adapters/language_model`, `AUTHENTICATORS` in
  `adapters/authenticator`, and `FILE_SOURCES` in `adapters/file_source`,
  and wires adapters into use cases. It does not hold a registry itself.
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
  between a program and the daemon. They raise `Unreachable` on Windows.
  They import their adapter inside the function, so a search loads no
  channel. `daemon_socket()` alone decides the name of the socket file,
  and a program reads the address through `read_daemon()`.
- `build_language_model()` builds a backend only when
  `allowed_language_models` names it, and no file in a tree sets that
  option. No default, no fallback. A search
  never calls it: `Ish` builds the model on the first question.
- `build_stores()` returns two things: the index a refresh may write, or
  `None` when a search reads several indexes and may write to none, and the
  reader a search consults. `select_stores.select_stores()` decides which
  indexes it opens. `bootstrap` gives it the catalog and the `Stores`
  over SQLite. A federated reader never sees a write. It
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
- `build_vocabulary()` reads aliases and categories off the registry once.
  `Ish` caches the result, because a picker narrows on every keystroke.
- `build_result_filter()` is the one place a query filter is joined to
  `type_patterns` and the language resolver.
- `refresh_indexes()` visits each stored tree in turn with federation off,
  and reads the configuration beside each tree, not beside the parent.
  `application/refresh.py` decides which trees it visits and in what
  order. `bootstrap` gives it the search of each tree.
  It builds no index and visits no tree without one unless the caller
  passes `create=True`. Only `ish-serve`, `--refresh`,
  `Ish.refresh_all()`, and the MCP watch of a tree that `refresh_index`
  named pass it.
  It visits no tree of `kept`, the trees that `Ish.keepers()` says a
  live server keeps. `build_stores()` takes the same set, and warns only
  of the other trees it reads.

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
  `ConfigError` and exits 1. A directory of the config file's name is absent.
- Every field carries a `scope`. Query scope (`lang`, `under`, `type`,
  `label`, `limit`, `no_hybrid`, `ask_turns`) may be set per call. Index scope may not. A per-call
  index option would make the next refresh prune what that call excluded.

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
