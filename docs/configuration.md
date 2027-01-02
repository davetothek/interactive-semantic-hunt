# Configure

Every command-line option is also a key in the config file, under the same
name. The one exception is `--config` itself: a file cannot name where to
find itself. A file in a tree cannot set every option either. See
[what a file in a tree cannot set](#what-a-file-in-a-tree-cannot-set).
`ish --help-all` lists every option, grouped as the help shows
them. Put project settings in `.ish/config.toml` at the root
of your repository:

```toml
embedder = "ollama"
model = "mxbai-embed-large"
limit = 10
ignore = [".git", ".venv", "build", "node_modules"]

# Regular expressions, searched against the path.
exclude = ["/vendor/", "_pb2\\.py$", "(_test|_spec)\\.py$"]
```

`include` and `exclude` take regular expressions rather than globs, so
alternation works. `exclude` is searched against the path from the top of the
checkout the tree belongs to, written with a leading slash, so `/vendor/`
matches at any depth and `^/vendor/` only at the top. Outside a repository it
is searched against the whole path. `include` is anchored at the folder of
the config file that sets it, so `core/` indexes that directory and not
`artifacts/core/`, and a tree inside that folder reads the same files. An
`include` from a flag or a variable is anchored at the root of the tree. It
counts for an index in memory and a listing of the disk alone. Write
`(?:.*/)?core/` to take the name at any depth. `exclude` wins over `include`.

Both `ignore` and `exclude` judge only what lies inside the checkout, never
the directories above it. A git worktree kept under `.claude/worktrees/` is
indexable with the same configuration that keeps `.claude` out of the main
index.

`--git` is on by default, so anything a `.gitignore` covers stays out of the
index. Set `git = false` to index it all anyway, or name the one ignored tree
that belongs in the index with `unignore`, anchored at the root like
`include`, and let git keep filtering the rest:

```toml
unignore = ["vendor_spec/"]   # a checkout of another system, hidden from git
```

ish lets git fetch nothing, because the config of a repository can name
the program that fetches. A sparse partial clone can lack a `.gitignore`,
and git then cannot apply its rules. A damaged index or a listing that
takes too long has the same effect. ish warns once for the checkout and
also indexes the files that git ignores. If you trust the repository, run
`git status` in it. It shows what is wrong, and it fetches what a partial
clone lacks.

## What a file in a tree cannot set

You may run ish in a tree that you cloned and do not trust. So a config
file in a tree cannot set an option that runs a program, deletes what is
stored, or chooses where a text or a secret of yours goes. An option
that concerns your machine, and not the one tree, is yours too:

| option | what the tree would choose |
|---|---|
| `editor`, `claude_command` | the program that ish starts |
| `forget`, `sweep`, `refresh`, `reindex`, `here` | to delete an index, to embed it again, or to pass by the ish daemon, on a plain query |
| `remote`, `remotes`, `sources`, `source_include`, `source_exclude`, `source_about`, `source_credit` | the server that gets your token or your credentials, what ish reads from it, and what ish says of it |
| `prompt_dir`, `answer_notes`, `rerank_notes` | what the model is told |
| `language_model`, `allowed_language_models`, `answer_model`, `rerank_model`, `check_model`, `claude_fallback_model` | the model that gets the text of the tree |
| `answer_tools` | to let the model read the files of the tree |
| `ollama_host` | the server that gets the text of the tree and each query |
| `cache_dir` | the stored index that a search and an answer read |
| `ask_trace` | the file that gets the text of each prompt |
| `auth`, `login_days`, `trusted_proxy`, each `ldap_*` option | how a server signs its users in |
| `watch_trees` | which folders `ish daemon` reads and keeps an index of. [`ish watch`](indexing.md#keep-the-index-current) changes it |
| `daemon` | whether ish starts [`ish daemon`](indexing.md#when-ish-starts-the-daemon) in the background |
| `ollama_pull`, `check_updates`, `plugins` | whether ish pulls a model, asks PyPI for a newer version, and loads your parsers |
| `extensions` | the installed packages whose code ish runs |

ish ignores such an option, and prints one warning that names the file and
the options. Set them in the user config file, `~/.config/ish/config.toml`,
in a file you name with `--config`, in an `ISH_*` variable, or on the
command line. For `sources`, `source_include`, `source_exclude`, `extensions`,
and `plugins`, use the user config file. They decide
[what a stored index holds](#options-that-decide-what-an-index-holds).

A tree may set `link_base` only to an `http` or `https` address, because
you open the links of an answer. ish ignores any other scheme with a
warning.

A tree can set every other option. These five do more than describe the
tree:

- `keep_chats` decides whether ish keeps your chats about the tree on
  this machine. It can turn on what you turned off.
- `mcp_source` decides whether a tool of `ish mcp` reads the tree or the
  server when a call does not say. The server is the one that you name
  in `remote`, or the only one of `remotes`.
- `about` puts a sentence of the tree in what an agent reads, and in an
  answer about the whole tree, for you and for the answering model.
- `grepable` puts the `holds` texts of the tree in what an agent and the
  answering model read. It also keeps the paths out of the index.
- `pdf_parser` can choose `docling`, which downloads its own models on
  the first conversion. It does so only when you installed the `pdf`
  extra.

The docs of a tree, `<tree>/.ish/about.md` and the files below `<tree>/.ish/about/`,
do what its `about` does. [Say what a tree holds](#say-what-a-tree-holds) gives their limits.

## Keep generated code out

Generated code is the one thing worth excluding by hand. It is large, it is
repetitive, and nobody searches it by meaning. On one firmware tree, generated
headers were **99% of the oversized C and C++ text**: 10.3 MB of 10.4 MB, and
the largest single definition held 2,949,177 characters. A 26 MB generated JSON
register map produced 32,768 chunks and took 76 seconds to parse.

Embedding costs about one chunk per second, so that is hours of work for text
no query wants.

Name the patterns in `exclude`:

```toml
exclude = [
    "/generated/",           # a directory that holds nothing written by hand
    "_pb2\\.py$",             # protobuf
    "\\.g\\.(c|h|cpp)$",       # a generator's own suffix
    "/build/",               # anything a build wrote
    "register_map.*\\.json$", # a generated register map
]
```

Three things to know:

- `exclude` decides what is *in* the index, so
  [a config file sets it](#options-that-decide-what-an-index-holds). Narrowing it
  later does not remove what a wider run already stored; run `--reindex` for
  that.
- A pattern is a regular expression searched against the whole path, so
  `/generated/` matches at any depth and needs no wildcards.
- A pattern that matches a directory, written with its trailing slash, keeps
  the walk out of it. `/build/` never enters `build`, so a tree of 272,364
  generated files costs nothing at all. A pattern that names files, such as
  `_pb2\.py$`, still reads every directory to find them.

Check a pattern before you pay to index it. An empty query lists what the
filter allows, and `--no-cache` keeps the trial out of the stored index:

```sh
ish "" . --no-cache | wc -l                          # everything today
ish "" . --no-cache --exclude '/generated/' | wc -l  # what the pattern leaves
```

If most of a tree is generated, it is usually less work to exclude the
directory than to name each suffix.

## Index a tree on a server

ish can index a tree of a Subversion or a git repository with no
checkout and no clone, and the pages of a [Confluence wiki](#confluence).
Name each tree in `sources`, in the user file `~/.config/ish/config.toml`:

```toml
[[sources]]
name = "specs"
url = "svn+https://svn.example.com/hw/trunk/docs"

[[sources]]
name = "release"
url = "svn://svn.example.com/hw/tags/2.1/docs"
revision = "48211"

[[sources]]
name = "firmware"
url = "https://git.example.com/hw/firmware.git"
revision = "main"

[[sources]]
name = "handbook"
url = "confluence+https://wiki.example.com/spaces/DEMO/pages/12345"
```

- `svn://`, `svn+ssh://`, and `svn+` before another scheme name
  Subversion. ish removes `svn+` before it calls `svn`, but keeps
  `svn+ssh`. `confluence+https://` names a Confluence wiki. Every other
  URL names a git repository over HTTP. ish removes `git+` before it, so
  `git+https://` also names git.
- A package can add a kind of source, such as `wiki` for `wiki://` and
  `wiki+https://`. Name the package in `extensions`, as
  [extend](extending.md#a-package-of-its-own) says. Any other name before
  `+` is an error, which names this option.
- A URL with a password, such as `https://me:PASSWORD@host/`, is an error,
  and so is a `link` with one. See [Logins](#logins).
- With no `revision`, a tree follows the newest commit. With one, it
  stays at that revision. For Subversion, a revision is a number,
  `HEAD`, or a date in braces, as `svn` reads it. For git, it is a
  branch, a tag, a full ref such as `refs/heads/main`, or a commit id of
  40 hex digits. With none, a git tree follows the branch the server
  names as `HEAD`. A wiki takes no revision.
- Every search reads the index of each tree beside its own, and filters
  its results the same way.
- `ish --refresh` and the ish daemon bring each tree up to date after the
  trees of this machine. A server that cannot be reached stops its own
  tree, and the run goes on. A search never asks a server.
- ish reads each file into memory. Nothing of the text is written to
  disk. The index holds where each chunk is, as for any tree. A preview
  and an answer read the file from the server again.
- A refresh lists the tree again, and reads only the files whose last
  revision moved, or, in git, whose content moved.
- `include`, `exclude`, and `ignore` judge a path from the root of the
  tree. git ignores nothing in it. A symbolic link is left out. Its
  target is indexed when it is in the tree. A git submodule is left out.
- A result names a file of a tree by the name of the tree and its path,
  such as `specs/docs/spec.adoc:40-52`, in every interface. Give that
  path to search one place of a tree, as `ish "watchdog" specs/docs`, or
  as the `path` of an MCP tool. A directory on the disk of the same name
  comes first. `under:^/specs/` keeps the results of one tree.
- A search of a place in a tree reads that tree alone.
- The tree has a root beside the indexes, such as
  `~/.local/share/ish/trees/specs`. The directory stays empty.

### A directory on the disk

An entry with `path` in place of `url` names a directory on this
machine. ish indexes it where it is, as any tree on the disk, with the
same git rules and worktrees:

```toml
[[sources]]
name = "hwe/board"
path = "~/work/board"
```

- Write the whole path, from `/` or `~`. An entry with `path` takes no
  `revision` and no `link`.
- Every search reads its index beside its own, as it reads a tree on a
  server. A search of a directory inside it reads only that part.
- `ish --refresh` and the ish daemon bring it up to date, after the trees
  of this machine and before the trees on a server. A directory that is
  gone is left out with a warning.
- The line and text output name a file of it as `hwe/board/src/a.c`.
  The grep output, a selection in the picker, and every MCP reply keep
  the path an editor opens, and a JSON entry adds the `name`.

### What an AsciiDoc file may include

An AsciiDoc file includes a file by its path. ish reads an included file
only from these places:

- the tree of the index
- each directory that `sources` names with `path`
- each tree on a server that `sources` names

ish resolves each `..` and each link first. An include of any other file
stays as its `include::` line, and the run says how many paths it left
out. It counts a path that leads out of the tree to no file too. Run
with `-v` to name them.

A specification can include a directory beside its tree, such as
`include::../shared/registers.adoc[]`. Add that directory to `sources`:

```toml
[[sources]]
name = "shared"
path = "~/work/shared"
```

The next refresh reads each file with such an include again, and no other
file. It does the same when you take a directory out of `sources`.

- The tree of the index decides, not the path of a search. When an index
  of a directory above covers your path, the includes read from that whole
  directory. A directory with an index of its own keeps to itself.
- With an index of a tree and an index of a directory in it, the text
  that ish shows for a file of the directory comes from the outer tree.
  It can hold an include that the chunk of the inner index leaves out.
- With an index of one file, the includes read from the directory of that
  file. A server over HTTP that serves one file reads none of them.
- A server over HTTP reads an include only from what it serves. See
  [What the server refuses](clients.md#what-the-server-refuses).

### Folders of sources

A `/` in a name puts the source in a folder. Use a folder to sort
sources into groups, as directories such as `hwe/`, `swe/`, and `sys/` sort a
checkout. A folder can hold sources of both kinds:

```toml
[[sources]]
name = "hwe/fw-specs"
url = "https://git.example.com/hw/fw-specs.git"

[[sources]]
name = "hwe/board"
path = "~/work/board"

[[sources]]
name = "sys/specs"
url = "https://git.example.com/sys/specs.git"
```

- A result names the file with the folder, such as
  `hwe/fw-specs/docs/timer.adoc:40-52`.
- `ish "watchdog" hwe/fw-specs` searches one source, and
  `ish "watchdog" hwe/` searches every source in the folder, on the
  disk and on a server alike. `ish --refresh hwe/` refreshes them.
- `under:` names a file of a source by the path a result shows, with
  a `/` before it. `under:/hwe/fw-specs/` keeps one source,
  `under:/hwe/` keeps one folder, and `under:/hwe/,/sys/` keeps two.
  The root of a tree on this machine matches nothing. A file of the
  tree that you search matches by its path from the top of that tree,
  and any other file by its whole path.
- A source cannot sit inside another source, so `hwe` and
  `hwe/fw-specs` cannot both name a source. A directory inside another
  named directory gives its files its own name.

### The credit of a source

Some texts come under a license that asks for a credit wherever a person
sees the text, such as Creative Commons BY. Give the credit as one line of
text:

```toml
[[sources]]
name = "handbook"
url = "https://git.example.com/wiki/handbook.git"
credit = "Example Wiki, CC BY 4.0, https://example.com/license"
```

`credit` works for a source with a `url` and for one with a `path`. On a
command line, write `--source-credit "handbook=Example Wiki, CC BY 4.0"`. In
`ISH_SOURCE_CREDIT` and in the Settings view of the window, write one entry on
a line.

ish shows the line `Credit: Example Wiki, ...` once for the texts of that
source:

- below the results of `--format text`, and below the sources of an answer
  and of a reply of a chat, so a copy and an export of them hold it too
- below the preview of the picker, of the chat, and of the window
- at the end of its line in `ish list sources`
- in the replies of the MCP tools, as a line and as the field `credit`, and
  so in the VS Code extension and the Neovim client

A line of a result with no text shows no credit, so a script that reads such
lines sees no change. A brief answer, a file that opens in your editor, and
a terminal preview of one row show none.

- The credit is a text for a person. ish does not index it, does not search
  it, and does not send it to a language model.
- ish takes the user and the password out of each URL in it, and keeps each
  other word. It cuts the credit at 500 characters.
- Write no password in a credit, because ish misses one that holds a space or
  `://`, or that starts with digits and a `/`, `?`, `#`, or `,`.
- A package of `extensions` can give the credit of its sources. Your `credit`
  replaces it.
- A server gives the credit of its sources to `ish remote`. A server of an
  older release gives none.

### Labels

A label sorts sources across folders. Give an entry a list of
`labels`, and a search keeps the sources with a label through `label:`:

```toml
[[sources]]
name = "hwe/fw-specs"
url = "https://git.example.com/hw/fw-specs.git"
labels = ["hwe", "specs"]

[[sources]]
name = "sys/specs"
url = "https://git.example.com/sys/specs.git"
labels = ["sys", "specs"]
```

- `label:specs watchdog` keeps both sources. `label:hwe,sys` keeps a
  source with either label, and `label:hwe label:specs` keeps a source
  with both. `--label` on the line and `ISH_LABEL` in the environment
  work the same way. A `label:` in the query adds to them:
  `--label hwe` with `label:specs` keeps a source with both.
- A `-` before a label leaves out each source with that label.
  `label:-old watchdog` searches everything except the sources with the label
  `old`, and `label:-old,-draft` leaves out both labels. `label:specs,-old` keeps
  each source with the label `specs` that is not `old`. The form is the same in
  every place:

  | where | form |
  |---|---|
  | a query | `label:-old` |
  | the line | `--label=-old` |
  | the environment | `ISH_LABEL=-old` |
  | a config file | `label = ["-old"]` |
  | a chat | `/label -old` |
  | the `label` of an MCP tool or of the Python API | `["-old"]` |

  On the line, write the `=`. After a space, ish reads `-old` as an option,
  and the error says so. Beside another label, `--label specs,-old` works too.
  Each `--label` adds to the ones before it, so `--label=-old --label=-draft`
  leaves out both labels.

  Write the label exactly as its source or its rule names it. `label:-OLD` leaves
  out no source with the label `old`. When no source or rule names a label that
  you leave out, the results say `No label has the name OLD.`

  A `label` in your own config file filters every tree. So `label = ["-old"]` there
  gives no such line in a tree that has no label `old`.

  A server of ish 0.34.0 or before cannot leave out a label. A client then
  refuses the filter and says to update ish on the server.
- A label narrows the results of a search and nothing else. It does
  not decide what ish indexes, so a change of a label needs no new
  index.
- A label of an entry applies to the whole source. A directory inside a
  named directory has the labels of both entries, and the name of the
  inner one.
- A source of a package of `extensions` can bring labels of its own for each
  file, which join yours.
- A directory with no entry has no label. So `label:specs` leaves it out, and
  `label:-old` keeps it.
- A label is one word of letters, digits, `.`, `_`, and `-`, that starts
  with a letter, a digit, or `_`. In the string form of the option,
  write the labels after the name and a colon: `--sources hwe/board:hwe,disk=~/work/board`.

### The paths of a source

A `[[sources]]` entry can say which of its paths ish indexes, and give
labels and types to some of them. Each rule is a glob, written from the
root of the source:

```toml
[[sources]]
name = "acme/specs"
url = "https://git.example.com/hw/specs.git"
labels = ["board"]
include = ["docs/**", "regs/**"]
exclude = ["**/old/**"]

[[sources.paths]]
match = "regs/**"
labels = ["registers"]

[[sources.paths]]
match = "regs/**/*.yaml"
type = "regmap"
```

- `include` replaces the `include` option for this source. ish indexes
  only the paths that a glob of the list matches.
- `exclude` adds to the `exclude` option. ish never indexes a path that
  a glob of either matches.
- A `[[sources.paths]]` table gives the paths that `match` names its
  `labels`, its `type`, or both. A path keeps the labels of its source
  too, so `label:board label:registers` finds the register files.
- A type can be a new word, such as `regmap`. A chunk still has exactly
  one type, and `type:regmap` finds it. `ish list types` names each type.
- `*` matches in one directory, `**` matches across directories, and
  `?` matches one character. A glob that names a directory also names
  each file in it.
- `include` and `exclude` decide what ish indexes, so a change makes the
  next refresh read the source again. Labels and types apply only when
  ish searches, so a change needs no new index.

The rules of a table are options of their own, which the command line
and the environment also take: `--source-include NAME=GLOB`,
`--source-exclude NAME=GLOB`, `--path-labels LABEL,LABEL=GLOB`, and
`--path-types TYPE=GLOB`. A refresh of a stored index reads the first two
from the user file alone. A rule of `path_labels` or `path_types` that
you write yourself names the source first, as `acme/specs/regs/**`. It
matches the end of a path, so `**/fixtures` names that directory in any
tree on the disk too. A file in a tree can set `path_labels` and
`path_types`, as it can set `type_patterns`.

### Hidden types

A type of many similar chunks, such as register maps, can fill the top
of a search. `hidden_types` keeps those chunks out of a search, the
picker, and `ish list chunks`:

```toml
hidden_types = ["regmap"]
```

- A type filter that names a hidden type shows it: `type:regmap`, or
  `--type regmap`.
- A search for an exact name, such as `PUMP_MAX`, still shows the table with
  the row that defines it. ish finds such a row in a table of AsciiDoc or
  Markdown. The other chunks of the hidden type stay out.
- `ish list types` still counts the chunks of a hidden type.
- An answer still reads the best chunks of each hidden type. With a
  rerank model, each hidden type gets a share of the candidates, as doc,
  test, and code do. Without one, the answer reads the best 2 chunks of
  each hidden type beside the best chunks overall.
- For `ish remote`, the server hides the types of its own
  configuration. An answer on this machine asks the server for the best
  chunks of each type that `hidden_types` of this machine names, so set
  it on both machines.
- A hidden type applies only when ish searches, so a change needs no new
  index.

### Links to a file of a tree

A link in an answer, or the `url` of an MCP result, opens the web page of
the file. ish works out the page for these hosts:

| URL | page |
|---|---|
| Subversion over `http://` or `https://` | the file at its own URL, at the `revision` when it is a number |
| a host with `github` in its name | `/blob/REV/PATH#L40-L52` |
| a host with `gitlab` in its name | `/-/blob/REV/PATH#L40-52` |
| `bitbucket.org` | `/src/REV/PATH#lines-40:52` |
| a host with `bitbucket` in its name and `/scm/` in its path | `/projects/P/repos/R/browse/PATH#40-52` |
| a host with `gerrit` in its name, or `googlesource.com` | Gitiles: `/+/REV/PATH#40` |
| a host with `gitea` or `forgejo` in its name, or `codeberg.org` | `/src/branch/REV/PATH#L40-L52`, only with a `revision` |
| `confluence+https://` | `/pages/viewpage.action?pageId=NUMBER` on the wiki |

REV is the `revision`, or `HEAD` without one. Give any other host a
`link`, a template with `{path}` or `{number}`, `{start}`, and `{end}`:

```toml
[[sources]]
name = "firmware"
url = "https://git.example.com/hw/firmware.git"
link = "https://git.example.com/hw/firmware/view/main/{path}#L{start}"
```

`{number}` is the number in round brackets at the end of the name of a file,
such as `12345` for `Start page (12345).md`. It serves a source whose pages have
a number in their address, such as
`https://wiki.example.com/pages/viewpage.action?pageId={number}`. With such a
template, a file with no number in its name has no link.

A tree on a host ish does not know, and with no `link`, has no link. Its
results show the path alone. A file that has no lines, such as a slide,
links to the page with no line in it.

### Logins

ish refuses an entry of `sources` with a password in its `url` or its
`link`. The config file keeps the entry as plain text. `svn` gets the URL
on its command line, where other users of the machine can read it. Each
reader of a result sees the link. ish keeps no login. `svn` and `git`
keep it, and ish asks them. git keeps
[the token of a wiki](#the-token-of-a-wiki) too.

For Subversion, run `svn info` once in a terminal, with the URL that `svn`
reads, so with no `svn+` before `https://`:

```sh
svn info https://svn.example.com/hw/trunk/docs
```

`svn` asks for the password and keeps it. On a machine with no key store,
`svn` then asks whether to keep the password unencrypted on the disk. It
keeps the password only when you answer `yes`.

For `svn+ssh://`, sign in with an SSH key. `ssh` asks for a password at
each call, and `svn` does not keep it.

For git, set a credential helper, such as `store` or the one of your
system. Then run `git ls-remote` once in a terminal:

```sh
git ls-remote https://git.example.com/hw/firmware.git
```

`git` asks for the user name and the password, and the helper keeps them.
`git credential approve` gives the login to the helper too. With no helper,
`git` keeps nothing and shows no error. `store` writes the password as
plain text to `~/.git-credentials`.

- A user name alone is no error. In `svn+ssh://me@host/` and
  `https://me@host/`, it chooses the login. With none, `git` gives the
  login that the helper keeps for the host.
- Some hosts take a token as the user name. ish cannot tell a token from a
  name, so it does not refuse one. Save a token in the credential helper
  too, and never in the URL.
- Write `/` after the host or the port when the URL ends there and the
  revision or the link holds an `@`, such as `https://host:8443/=pkg@1.2`.
  Without it, the text before the `@` can read as a password.

### Subversion

ish lists the tree with `svn list` and reads each file with `svn cat`.
It runs `svn` with `--non-interactive`, so a login that `svn` does not
keep is an error at once. See [Logins](#logins).

- One read of a file gets 5 minutes, and one listing 30 minutes.
- One file and one listing hold at most 512 MB each, so a server cannot
  fill the memory. A larger file fails alone, and the index keeps what
  it has of it. A listing of 2 million files fits, and takes about 1 GB
  of memory.
- The `ssh` of an `svn+ssh://` URL has no terminal, so it cannot ask for
  a password. Add its key to an agent first.

### git

ish speaks version 2 of the git protocol over HTTP, as `git` does. It
asks for the trees of one commit with no file in them, and then for
each file it reads. That is the partial clone of git, done in memory.
So it serves GitHub, GitLab, Bitbucket, Gerrit, and any other host
that allows a partial clone, with no knowledge of the host. A server
that does not allow one gives an error that says so.

- Write the URL that `git clone` takes over HTTP, such as
  `https://github.com/asciidoctor/asciidoctor.git`. ish does not speak
  SSH to a git server.
- When the server asks for a sign-in, ish asks `git credential fill`
  for the credential git keeps for the URL. A credential helper, a
  store, or a keychain that `git` already uses serves ish too. ish runs
  it with no prompt, so a missing credential fails at once. Save one
  first, as [Logins](#logins) says. git then reads the config of the user
  and of the system, and never the config of the repository that ish runs
  in.
- ish reads a file that the repository keeps in Git LFS through the LFS
  batch API of the server, with the same credential. It does not read
  an object larger than 512 MB, the size of the cache of fetched files.
  When the server cannot send objects, ish logs one warning for each
  reason in one fetch, with the count of files. The reason for an
  object that is too large names its size, so each such file gets a
  warning of its own. The read of each such file fails with a message
  that names the file, Git LFS, and the reason.
- ish limits what it reads from a git server, so a server cannot fill
  the memory. One fetch holds at most 1 GB, as the server sends it and
  as its files expand, and one file at most 512 MB. A fetch at that limit
  takes about 2 GB of memory for a short time. One listing holds at
  most 2,000,000 files and folders, whose paths take at most 256 MB, with
  at most 2,048 folders one inside another. Such a listing takes less
  than 1 GB of memory. The status line and the headers of one answer get
  10 minutes to arrive. Its body then gets 30 minutes, which is 1 GB at
  5 Mbit/s. The deltas of one fetch hold at most 10,000,000 instructions,
  so a small answer cannot keep ish busy for minutes. The error names the
  limit that stopped the read. A listing past a limit fails, and the
  index keeps what it has.

### Confluence

ish reads the pages of a Confluence wiki through its REST API. The URL names a
page and each page below it, or a whole space:

| URL | what ish reads |
|---|---|
| `confluence+https://wiki.example.com/spaces/DEMO/pages/12345` | page 12345 and each page below it |
| `confluence+https://wiki.example.com/spaces/DEMO` | each page of the space `DEMO` |

```toml
[[sources]]
name = "handbook"
url = "confluence+https://wiki.example.com/spaces/DEMO/pages/12345"
labels = ["wiki"]

[[sources.paths]]
match = "Install guide/**"
labels = ["install"]
type = "guide"
```

- Copy the address of the page from the browser, and write `confluence+` before
  it. A title after the number does no harm. ish refuses another form, such as
  `/display/DEMO/Handbook`, and the error shows the two forms. The address of the page
  information holds the number of the page.
- A part of the address before `/spaces/` stays in the URL, such as
  `https://example.com/wiki/spaces/DEMO`.
- ish refuses a `revision`, because it reads the newest version of each page. It
  refuses `http://` too, because that sends the token in plain text.
- ish reads each page as a Markdown file. The title of the page is the first
  heading. Headings, lists, tables, links, and code keep their form.
- A page has the type `doc`, as each Markdown file. A `[[sources.paths]]` table can
  give another one, as `type:guide` above.
- A result opens the page on the wiki, in the browser, in every interface. A link in an
  answer leads there too. A preview and an answer show the text that ish read. A `link`
  of the entry gives another address.
- ish only reads the wiki, and changes nothing on it.

#### The paths of a wiki

The path of a page holds its title, its number, and the title of each page above it:

```text
handbook/Handbook (12345).md
handbook/Install guide (12346).md
handbook/Install guide/Flash the board (12347).md
```

- A page with pages below it is a file and a folder. The name of the folder is the
  title alone.
- The page that the URL names is no folder, because the name of the source stands for
  it. With the URL of a space, each path starts with a page at the top of the space, such as
  the home page.
- Each `/`, `\`, and `:` in a title becomes a `-`, and several side by side become one.
  So `CI/CD: first steps` is `CI-CD- first steps` in a path. A path holds at most
  150 characters of a title. The first heading of the file holds the title as it is.
- A new title changes the path of the page and of each page below it. So does a move.
  ish reads these pages again, and embeds only a text that it does not know.
- Put a path with a space in quotes: `ish "watchdog" "handbook/Install guide"`.
  `--under "handbook/Install guide"` and the `under` of an MCP tool take one too.
- `under:` in a query ends at the first space, so it cannot name such a folder. No
  form of `under` takes a title with `*`, `?`, `|`, or a comma. Search in the path of the
  folder then.
- The `ignore` option names folders, and here a folder is a title. With
  `ignore = ["build"]`, ish leaves out each page below a page with the title `build`. That
  page itself stays. The `exclude` option of your user file judges these paths too.

#### The token of a wiki

ish signs in with a personal access token. Make one on the wiki: open the settings of
your profile, go to the personal access tokens, and create a token. Copy it at once,
because the wiki shows it only one time.

git keeps the token, and ish asks git for it. So write it in no config file of ish. In
git, the token belongs to the user `confluence` and to the host of the wiki with
`.invalid` at the end, such as `wiki.example.com.invalid`. No server has such a name, so
git gives the token to no git server. A port comes last, as in
`wiki.example.com.invalid:8443`.

There are two ways to give git the token. Write the host of your wiki in each command.

!!! warning "The settings of git then hold the address of your wiki"
    `git config --global` writes the host of the wiki to the settings file of git. Some users
    share this file, for example in a public repository of dotfiles. To keep the host out of it,
    put these settings in a file that you do not share. First, tell git to read that file:

    ```sh
    mkdir -p ~/.config/git
    git config --global --add include.path '~/.config/git/private.conf'
    ```

    Then write `git config --file ~/.config/git/private.conf` in place of
    `git config --global` in each command below.

**Save the token one time.** For this, git needs a helper that keeps it. This command sets
the helper `store` for this host alone:

```sh
git config --global credential.https://wiki.example.com.invalid.helper store
```

`store` keeps the token as plain text in `~/.git-credentials`, a file that only you can
read. To keep it in the key store of your system, write the helper of that system in place of
`store`, such as `osxkeychain` on macOS. The helper `cache` forgets the token after
15 minutes, so it does not serve here. When `git config --get-all credential.helper` shows
another helper, git already has one for each host, and you can leave this step out. With no
helper, git saves nothing and shows no error.

Then run this command in bash or zsh. Paste the token after `Token:`, and press Enter. The
token does not show, and it does not enter the history of the shell:

```sh
printf 'Token: '; read -rs TOKEN; printf 'protocol=https\nhost=wiki.example.com.invalid\nusername=confluence\npassword=%s\n\n' "$TOKEN" | git credential approve; unset TOKEN
```

When git has no token, the error of a refresh shows this command with the host of your wiki.

**Let git read a file that holds the token.** Use this way when a file of yours already
sets the token as a variable. An example is `export WIKI_TOKEN="..."` in
`~/.config/wiki-token.sh`. The token then stays in one place.

When you saved the token the first way before, delete that copy first:

```sh
printf 'protocol=https\nhost=wiki.example.com.invalid\nusername=confluence\n\n' | git credential reject
```

Then run these two commands, with the name of your file and of your variable:

```sh
git config --global --replace-all credential.https://wiki.example.com.invalid.helper ''
git config --global --add credential.https://wiki.example.com.invalid.helper '!f() { if test "$1" = get; then . "$HOME/.config/wiki-token.sh"; printf "username=confluence\npassword=%s\n" "$WIKI_TOKEN"; fi; }; f'
```

- The first command sets the helpers of all hosts aside for this host. Each other host
  keeps them.
- `sh` runs the file each time that ish asks for the token. So name a file that only sets
  variables, and not a file such as `~/.zshrc`.
- Let nobody else read the file: `chmod 600 ~/.config/wiki-token.sh`.
- git now saves no token for this host. The command with `git credential approve` then
  does nothing, and shows no error.

**Test the token.** This command prints `1` when git has a token for the wiki, and `0`
when it has none. It does not show the token:

```sh
printf 'protocol=https\nhost=wiki.example.com.invalid\nusername=confluence\n\n' | GIT_TERMINAL_PROMPT=0 GIT_ASKPASS= git credential fill | grep -c '^password=.'
```

Then run `ish index handbook`, with the name of your source. It reads the wiki, and says how
many chunks the index holds.

**Replace a token that expired.** ish says that the wiki refused the token, and keeps the
index as it is. Make a new token on the wiki. Then run the command with
`git credential approve` again, or write the new token in your file. The next refresh uses
it. A program that runs needs no new start.

#### Who sees the pages of a wiki

!!! warning "ish reads the wiki with the rights of the token"
    The index holds each page of the tree that the token may read. That can be a page
    that the wiki shows to a few persons alone, or the personal space of somebody. ish
    does not know who may read a page. So each user of an ish server with such a source
    sees all of these pages. On a server, use the token of an account with general rights,
    which reads only what each user may read.

`exclude` leaves a part of the tree out of the index. Write it in the `[[sources]]` table
of the wiki, above its `[[sources.paths]]`:

```toml
exclude = ["Private notes*", "**/Drafts*", "**/*(12350).md"]
```

- `Private notes*` names the page `Private notes` at the top of the tree, and each page
  below it. It also names each other title there that starts with these words.
  `Private notes/**` names only the pages below it, so the page itself stays.
- `**/Drafts*` names such pages at each depth. With the URL of a space, start with `**/`,
  because the pages at the top of the space come first in a path.
- `**/*(12350).md` names one page by its number. The pages below it stay.
- Write a title as the path shows it, so with a `-` for a `/` or a `:`.
- The next refresh takes the pages out of the index.
- `exclude` does not keep a secret. A page with a new title no longer matches the
  glob, and the next refresh puts it in the index. Only the rights of the token keep a page
  out for sure.

#### How fresh the pages are

The [ish daemon](indexing.md#keep-the-index-current) refreshes the source as each other
tree. The whole list of a large wiki takes long, so ish keeps the last one and asks the
wiki only for the changes:

| change on the wiki | when a refresh finds it |
|---|---|
| a new page, or an edit | within about 2 minutes |
| a page that is gone, or that the token may no longer read | within about 15 minutes |
| a page that moved in the tree | within 6 hours |

- `ish index` and `--refresh` keep to these times too.
- When more than 24 pages change in 2 minutes, a refresh finds the rest within about
  15 minutes.
- When one page goes while another one comes, the page that is gone can stay for 6 hours.
- ish finds changes through the search of the wiki, which can be late itself.
- ish reads only the pages with a new version, 25 in one request.
- The list holds the title of each page, also of one that `exclude` leaves out. It holds no
  text and no token. It is in the folder `listings` beside the indexes, which only you can
  open.

#### What ish leaves out of a wiki

- The text of attachments, pictures, and drawings. The file of the page names them, such as
  `[file: plan.pdf]` and `[diagram: Clock tree]`.
- Comments, blog posts, and the labels of the wiki.
- What the wiki makes from other pages or from Jira. The file says what stands there, such
  as `[children: only on the wiki page]`, `[included page: "Safety"]`, or `Jira DEMO-1`.
- The names of persons. A mention of one is `@user`.
- Confluence Cloud, which takes another kind of token.

These limits hold, so a wiki cannot fill the memory:

- One answer holds at most 64 MB, and its body gets 2 minutes to arrive.
- One list holds at most 2,000,000 pages, each below at most 100 others, and gets 2 hours. A
  list past a limit fails, and the index keeps what it has.
- A page of more than 16,777,216 characters keeps its title and a note that says why. A page
  that is no valid XML keeps its words with no form, below such a note. So does one with a
  table of more than 1,000 columns.
- When the wiki lists a page and gives no text of it for 15 minutes, a note stands in the
  place of its text. A page that the wiki refuses leaves the index then. ish asks again
  each hour, and when the page has a new version.

### A server that stops

When the server of a source does not answer in time, ish asks it
no more for the other files of that tree. Each read of them fails at
once, until the next refresh or for 5 minutes. The index keeps what it
has of those files, the refresh goes on with the other trees, and one
warning names the source. In a tree of git or Subversion, a file that
always takes longer than its limit stops the files after it in the same
way.

A wiki also stops this way when it refuses the token, and when it lists its
pages and gives the text of none. When the text of one page comes too late, ish
goes on with the other pages. The third such page in one refresh stops the
rest.

A file in a tree cannot set `sources`, because a tree that names a server
chooses where the credentials of the user go. Name trees in the user
file. A file named with `--config`, `ISH_SOURCES`, and `--sources` name a tree
for an index in memory and a listing of the disk alone, as `NAME=URL`,
`NAME=URL=REVISION`, `NAME=URL=REVISION=LINK`, or `NAME=PATH`. See
[what decides an index](#options-that-decide-what-an-index-holds).

## Say what a tree holds

A tree can hold a doc that says what it is for and where to look. `/about` in a chat
[shows it](usage.md#read-what-the-owner-says-of-a-tree), and the `about` tool gives it
to an agent. Each file is optional, in Markdown, beside the config file of the tree:

```text
.ish/config.toml
.ish/about.md              the whole tree
.ish/about/docs.md         the source or the folder docs
.ish/about/board.md        the group of the sources board/SYS and board/HW
.ish/about/board/SYS.md    the source board/SYS
```

A group is no setting. It is each source whose name starts with `board/`.

The first paragraph below the title is the summary. The table of the parts shows it,
and so does an answer about the whole tree. So write there what the part holds in one
or two sentences. ish cuts a summary at 400 characters. A doc whose first paragraph
stands below a second heading has no summary.

ish takes the first of these for a part:

1. its file in the tree that you opened, then in a tree above it
2. `<part>/.ish/about.md`, for a folder and for a source with a `path`
3. its `about` in the `[[sources]]` table, or `about` in the config file for the tree

A README is no doc here. ish reads no doc from the repository of a source with a
`url`. Describe such a source in the tree that names it. A source that you open by
itself does not show the doc of the tree that names it.

When a source and a folder of the tree have the same name, the first and the third are
those of the source. Describe the folder in `<folder>/.ish/about.md`.

ish treats a doc as text that a stranger can have written:

- It reads at most 16,000 characters of a file, and says when a doc is longer.
- It follows no link out of the tree. A server over HTTP reads only a file that it
  serves.
- It leaves out control characters. It shows a link as words with their address, and an
  HTML tag or a picture as text. A square bracket outside of code shows as a round one,
  so no text of a doc looks like a citation.
- A model gets the summary alone, in the table above its answer. An agent gets the doc
  from the `about` tool, whose description says that it is data.

No search finds these files, because ish makes no chunk of them.

## Say which words mean the same

A person often searches with another word than the documents use. A wordbook says which
words mean the same, one group on each line:

```text
# .ish/words.txt
leak = seal failure
RPM = pump speed = shaft speed
```

A search for one also looks for the others. So "why does it leak" searches for "why does
it leak (seal failure)". A search with no word of the book stays as it is. Below the
results, ish says what it added: `Also searched: seal failure.`

ish reads these files, and a change counts in the next search, with no new index:

| file | for |
|---|---|
| `.ish/words.txt` of the tree, and of each folder above it | that tree |
| `words.txt` beside [your config file](#where-ish-keeps-its-files) | each tree and each server |

Edit a file, or use the command:

```sh
ish words                               # show each line
ish words add leak "seal failure"       # a new group, or one more word of a group
ish words add --user leak drip          # your own book
ish words find seal                     # the lines that hold a word
ish words remove leak
ish words suggest                       # abbreviations that the documents spell out
```

`add` writes to the nearest book of the tree. A tree with no `.ish` folder gets none, so
the group goes to your own book. An agent does the same with the `words` tool. ish reads
the book itself, so a long book costs an agent no token.

- Add a word when a search misses a text that uses another one. A group that is wrong
  moves good results down, so read `Also searched` and remove such a word.
- `suggest` adds nothing. An abbreviation can mean two things in one tree, so choose.
- A word in capitals, such as `RPM`, matches capitals alone. Any other word matches in
  each case. ish takes whole words, so `leak` does not match `leaking`.
- A group holds at most 8 words, and a search uses at most 4 groups. A query of more than
  1,000 characters is a pasted text, and ish adds nothing to it.
- ish follows no link to the book of a tree, because another person can have written the
  tree. Your own book can be a link.

A server over HTTP reads the book of its own tree for each client. It reads no book of a
folder above the tree, and not the one of the person who runs it, because each client can
see the words. No client can change the book. The words of your own book that a query
names travel with the query. The book of a tree on your machine never does. A server of
0.37.0 or before does not read your words, and ish says so once.

## Leave tables out, and let the model grep them

Some generated files hold facts that a question needs, such as one table
for each item with its fields and values. Embedded, they crowd the top
results of a question about the design. Excluded, a search never returns
them, and a model does not know that they exist.

Name such files in `grepable`, with what they hold:

```toml
[[grepable]]
path = '(?:^|/)gen/tables(?:/|$)'
holds = "one table per item: fields, bits, access, reset value"
```

- The index leaves the files out, as `exclude` does. `path` is judged the
  way an `exclude` pattern is.
- An answer that can read the tree gets the list after its instruction to
  read, so the model can grep the files. An answer with no tools does not.
- The MCP server lists the entries in the `instructions` of its handshake,
  so an agent knows them. A server over HTTP does not, because a config
  above the tree that it serves can name paths outside of that tree.
- The `grep` tool of a server over HTTP reads the files, whatever their
  suffix. So each user of the server can read each line of them. The other
  rules still hold: a file that `ignore`, `exclude`, `include`, or git
  leaves out stays unread. [Serve over HTTP](clients.md#serve-over-http) describes
  the tool.
- `ish remote ask` and a chat with that server read the lines around a name of
  the question from these files, whatever model writes the answer.
- `index_status` and the `status()` of the Python API list the entries.
- Do not also put the path in `ignore` or `exclude`. The grepable entry
  keeps the files out of the index by itself. A walk that meets an ignored
  name or an exclude pattern at a grepable directory warns once for each
  entry.

On the command line and in `ISH_GREPABLE`, write an entry as one string,
`REGEX=WHAT THE FILES HOLD`. The first `=` ends the path, so a path in that
form cannot hold one. The environment takes one entry on each line.

The `holds` text reaches the model as a description, not as an
instruction. Write what the files hold, not what the model must do.

A file that slips past every pattern is caught by its size in chunks. A file
that yields more than `max_chunks` of them, 1000 by default, is indexed as
one chunk under its own name, and the run says so once. A file that large is
generated: the largest hand-written file measured split into 374 pieces, the
register map into 32,768. Raise the limit for a tree that is different.
The long definitions of one file divide into at most 1,000,000 chunks,
however high you set it.
The tables of a document, and the parts that its includes bring in, do not
count toward the limit. A file may have ten times `max_chunks` of them.

ish parses no text file of more than 64 MB, and no Office or PDF file of
more than 256 MB. A larger text file is one chunk under its own name, with
the start of its text. A larger Office or PDF file is left out. The run
names the file and its size.

An index on disk holds no file whose name is not valid UTF-8. Each run
warns with the count of such files until you rename or exclude them.

ish reads a source file as UTF-8. A file that starts with a UTF-16 or
UTF-32 byte order mark is read in that encoding. A file of another
encoding is skipped, and the run says so, until `encodings` names it.
ish tries each name in order and uses the first that reads the whole file:

```toml
encodings = ["shift_jis", "cp1252"]
```

Put the more strict encoding first. cp1252 reads nearly every byte, so
with cp1252 first a Shift_JIS file reads as wrong characters. `shift_jis`
refuses a line such as `# café`, but reads `# Øl og æbler` as half-width
katakana, so a tree that holds both is safest with a config file for each
subtree. An encoding such as `latin-1` reads every byte, so ish never
tries a name after it.

`--lang` and `--under` narrow what a search *returns*. They never change what is
indexed, so a narrowed query cannot shrink the index:

```sh
ish "how is ranking done" --lang python
ish "installation steps" --lang markdown asciidoc
ish "parse a header" --under include/
ish "parse a header" --under include/,src/core/
```

`--under` takes a directory path from the top of the tree, or several
joined by commas, and keeps each result at or under one of them. It
takes no regular expression and no glob, and refuses each of
`* ? | \`. A filter such as `^/specs/$` still works, because ish reads
a leading `^`, a trailing `$`, and a trailing `/` as no part of the
path. Write `(a|b)/` as `a/,b/`. Each other character is part of a
name, so `--under 'lib/c++/'` names that directory.

User-level defaults go in `~/.config/ish/config.toml`, or in
`%APPDATA%\ish\config.toml` on Windows. Later sources win:

```
defaults
  < ~/.config/ish/config.toml
  < .ish/config.toml            (every one from the target path upward,
                                 or the one file --config names)
  < ISH_* environment
  < command line
```

### Where ish keeps its files

| | Linux and macOS | Windows |
|---|---|---|
| config, user parsers, login tokens | `$XDG_CONFIG_HOME/ish`, else `~/.config/ish` | `%APPDATA%\ish` |
| indexes, lists of the pages of a wiki, logins of a server | `$XDG_DATA_HOME/ish`, else `~/.local/share/ish` | `%LOCALAPPDATA%\ish` |
| what a program remembers, the log of `ish daemon --detached` | `$XDG_STATE_HOME/ish`, else `~/.local/state/ish` | `%LOCALAPPDATA%\ish\state` |
| the socket of the ish daemon, run-time files | `$XDG_RUNTIME_DIR/ish`, else a directory of the user under the temporary directory | `%LOCALAPPDATA%\ish\run` |

- An XDG variable that you set wins on every system, Windows too.
- macOS uses the XDG paths, as uv, gh, and git do.
- On Windows, ish reads `~/.config/ish` and `~/.local/share/ish` while
  the new directory does not exist. An earlier release kept its files
  there, so you lose no config and no index. Move the folder to start
  using the new place.
- `cache_dir` moves the indexes and the lists, and never the logins. A config file in
  a tree cannot set it.
- On Linux and macOS, only you can read an index. ish makes its files
  with mode 0600, and a new directory with mode 0700. The next run that
  writes to an index of an earlier release sets the mode of its files.
  ish never changes the mode of a directory that is there, with two exceptions.
  `ish daemon` closes its run-time directory to other users, and with
  `--detached` the state directory too.
- On Windows, ish cannot check who may read the file of login tokens.
  It sits in your profile, which only you can read.

A flat `ish.toml` is still read, beside `.ish/config.toml` and in the user
directory alike, so a file written before this keeps working. Prefer
`.ish/config.toml`: it keeps a tree's settings beside anything else the tool
leaves there.

**Every** config file from the target path upward applies, outermost first, and
each settles only the keys it names. So a file beside a subtree adds to the one
above it rather than replacing it — a subtree can set `limit = 5` for itself
and still inherit the `type_patterns` the repository above it set. A folder
inside an indexed tree is an exception for the options that
[decide what an index holds](#options-that-decide-what-an-index-holds).

ish looks for a config file in each folder above the tree, up to the root of the
disk. A file there that ish cannot read, or a `.ish` folder that does not open, stops
ish for each tree below it. The error names the path. Let your user read it, or
remove it. `--config` does not pass over it.

Set any option from the environment with the `ISH_` prefix, for example
`ISH_LIMIT=20` or `ISH_TYPE=code,doc`.

### Options that decide what an index holds

Several programs read and refresh one stored index: a shell, an editor, an
agent, and `ish daemon`. When they divide the files in different ways, each
reads every file again after the other. So the config files of one tree decide
these options for each read and each refresh of a stored index:

| options | what they decide |
|---|---|
| `embedder`, `model`, `context_tokens`, `doc_windows` | the vectors of a chunk. `context_tokens` decides its size too |
| `ignore`, `include`, `exclude`, `git`, `unignore`, `grepable` | which files are in the index |
| `languages`, `plugins`, `extensions`, `encodings`, `pdf_parser`, `max_chunks` | how a file becomes chunks |
| `sources`, `source_include`, `source_exclude` | which trees and files come from a source |

That tree is the owner of the index: the tree that the index describes. ish
reads the options from the user file and from each file at or above the owner.
A flag, an `ISH_*` variable, and a file that `--config` or `ISH_CONFIG` names do
not change them. ish says so once for each option, and names the file to use:

```
ISH_MAX_CHUNKS does not change a stored index. Set max_chunks in /src/fw/.ish/config.toml.
```

- A folder inside an indexed tree has no index of its own, also when it has a
  config file. The index of the tree above holds its files, so the options come
  from the files of that tree. `ish index FOLDER` refreshes the whole index above
  it and names that tree. An option of the search, such as `limit` or `type`,
  still comes from the file of the folder.
- To index a folder that git ignores, name it in `unignore` of the tree above
  it. `git = false` in the folder does not add it to that index. When the index
  holds nothing of the folder, a search of the folder, a question, and
  `ish index` say so. They give the line to write when git can be the cause.
- A repository inside a plain folder follows the index of the folder. The git
  rules of the repository then hide no file from that index.
- A repository inside another one, such as a git submodule or a clone, is a part of
  the outer tree when the options of the outer tree take it as a whole:
  - With `git = true`, the default, name the submodule in `unignore`. git lists no
    file of it. `unignore = ["specs"]` takes the submodule `specs`. A pattern for a
    part of it, such as `specs/deep/`, does not take it as a whole.
  - With `git = false`, it is a part of the tree. When you set `include`, a pattern
    there must also take the whole submodule.
  - An `ignore` name, an `exclude` pattern, or a `grepable` pattern that matches the
    folder of the submodule leaves it out. A pattern that matches only a part of the
    submodule leaves out that part, and the submodule stays a part of the tree.

  A search and a refresh take a submodule that is a part of the tree as each other
  folder of it, also before the index holds its files. Any other submodule is a tree
  of its own, and `ish index` there makes its index. A git worktree inside its own
  repository is always a tree of its own.
- A folder with no index of its own can have indexes both above and below it. A
  search of the folder reads the ones below, unless `federate = false`. `ish
  index` there refreshes the indexes below, and says so. With `federate = false`, it
  also builds an index of the folder.
- A folder that has an index of its own from an earlier release keeps it. Its own
  config files decide it, and a refresh of either tree leaves the other as it
  is. A search of the tree above reads each text with the config files of the
  index that holds it. When both indexes hold it, the files of the tree above
  decide. `ish --forget FOLDER` removes it and each index below it.
  A search of the folder then reads the index of the tree above. ish deletes no
  such index itself.
- When an index appears above the folder of an open session, the session takes
  the options of the new owner at its next search.
- An open session, such as the picker or `ish mcp`, reads the config files of its
  own tree at its start, and again when an index appears or goes. After you
  change one of these options there, start the program again.
- Each model has vectors of its own. After a change of `model` or `embedder`,
  the next refresh embeds each chunk once with the new model, and the old
  vectors stay.
- A search embeds its query once, with the model of the owner of its path. In an
  index of another model below it, or in a source of another model, it finds
  only a name that the query writes, such as `parse_config`. To search such a
  tree by meaning, search in the tree itself.
- An index in memory, `--no-cache`, and a listing of the files on the disk,
  `ish list`, take every option from every place. Nobody else reads them.
- A tree on a server can have a file of its own, for a model of its own. Put it
  in the directory of the tree beside the indexes, such as
  `~/.local/share/ish/trees/specs/.ish/config.toml`. Each search and each
  refresh of that tree then uses it.
- ish refreshes no source that the user file does not name, whatever a flag, a
  variable, or a named file says. Its index stays as it is until the user file
  names the source. A search in the directory of the source still reads that
  index. `ish --forget` removes it.
- A config file that ish cannot read, such as one with a syntax error or one in a
  folder that does not open, stops the refresh of its own tree. So does a value
  that ish cannot use, such as a wrong regular expression in `exclude`, and an
  embedding model that is not on the machine. `--refresh` and `ish daemon` name the tree in one warning
  and refresh the other trees.

## Use another embedding model

`model` names the embedding model. Two others put the right place in the first 5
more often than the default `nomic-embed-text`, in two public projects. Each cell
counts the questions, of 40, whose right place is first, in the first 5, and in the
first 10:

| Project | `nomic-embed-text` | `embeddinggemma:300m` | `embeddinggemma-2:270m` |
|---|---|---|---|
| LevelDB, C++ | 21, 26, 30 | 19, 32, 36 | 21, 30, 32 |
| httpx, Python | 21, 31, 35 | 27, 36, 38 | 25, 37, 38 |
| Tokens a second, on one processor | 1,780 | 1,490 | 1,140 |
| Size on the disk | 274 MB | 622 MB | 304 MB |
| License | Apache 2.0 | the Gemma terms | Apache 2.0 |

The two find about as much as each other. Take `embeddinggemma-2:270m` for its
license and its size, or `embeddinggemma:300m` for a faster index run. Both also
read many languages, so a question in English can find a text in another language.

```toml
model = "embeddinggemma-2:270m"
```

A change of `model` embeds every chunk again. Run `ish index` after it. Until
that run ends, a search by meaning misses the files that it has not reached.

`embeddinggemma-2` needs a newer Ollama than 0.32.15. An older one refuses the
download and says so. `embeddinggemma:300m` reads at most 2048 tokens of a text.
Remove `context_tokens` from the config file when it holds a larger number. The
Gemma terms are not an open-source license, so read them before you use that model
at work.

## Read more of each chunk

A chunk is capped at 8,000 characters because Ollama serves an embedding
model a window of 2048 tokens, and a model drops what lies past its window
with no signal. `nomic-embed-text` accepts 8192. Ask for it, and the cap
follows to 32,000 characters, so a chunk carries about four times the
meaning:

```toml
context_tokens = 8192
```

A model given more of a text produces another vector for it, so the change
embeds every chunk again under the new window, and the vectors made under
the old one stay for a return to it. Measure before paying that:
`/benchmark` in this repository reports top-1 and MRR for a query set, and
a wider window is worth its re-index only when the table moves. The
`llama.cpp` backend takes the window the same way. The `st` backend reads
it from the model card, so there only the cap follows.

## Read PDF files

ish reads a PDF in one of two ways. `pdf_parser` chooses, and the
config file of a tree can set it:

| `pdf_parser` | install | speed | tables |
|---|---|---|---|
| `text`, the default | nothing more | about 2 ms a page | the text of each row, with no cells |
| `docling` | the `pdf` extra | 1 to 3 s a page on a CPU | Markdown, one `table` chunk each |

```toml
pdf_parser = "docling"
```

Both take the sections from the outline of the PDF, its bookmarks, when
it has one. A section is a `section` chunk with the pages it covers,
such as `#page=12-14`. A page is the place in the file, which can differ
from the number printed on it. Without an outline, `text` makes one
`page` chunk for each page, and `docling` keeps the headings it finds
that start with a number, such as `4.2 Clocks`, `A.1`, `Annex B`, or
`Appendix C`. About half of the other headings are false: a note label,
a table caption, a running header.

docling needs the `pdf` extra. It brings torch, about 1.6 GB, and about
500 MB of model weights on the first conversion. The default wheels of
torch on Linux bring CUDA as well. Take torch from the CPU index of
PyTorch:

```sh
uv tool install 'interactive-semantic-hunt[pdf]' \
    --index https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
pip install 'interactive-semantic-hunt[pdf]' \
    --extra-index-url https://download.pytorch.org/whl/cpu
```

With `pdf_parser = "docling"` and no extra, an index run warns once
with the command to run, indexes the rest of the tree, and leaves the
PDF files out. It does not fall back to `text`. The next refresh tries
them again.

Each reader runs in a process of its own, within limits, because a PDF
of 1 MB can expand to gigabytes as it is read:

| | `text` | `docling` |
|---|---|---|
| file size | 256 MB | 100 MB |
| pages | any | 1,000 |
| time | 1 minute | one hour, and 10 minutes to start |
| address space, on Linux | 512 MB | 12 GB |

macOS and Windows have no limit of the address space that holds, so
the readers run without one there. A PDF past a limit, or one that is
damaged or encrypted, is left out of the index until it changes, with
a warning that names it. A failure that is no fault of the file, such
as a model that did not download, leaves the file for a later refresh,
and docling rests for an hour before it tries again. Until then, a PDF
indexed before keeps its chunks, so a search still finds it. OCR is off, so a
scanned PDF gives no text.

A conversion takes minutes, and an answer reads a file again to read a
chunk. So ish keeps the document docling made of each PDF, as gzip JSON
in `docling/` beside the indexes, named by the SHA-256 of the file. A
second read of the same file reads that, in milliseconds. An answer
never runs docling: with no kept document, it reads the text of the
pages of the chunk. A refresh deletes a kept document that no indexed
PDF names, and with `pdf_parser = "text"` every kept document of the
tree. A kept document holds the text of its PDF, so only you can read
the folder.

A change of `pdf_parser` reads every file again, as a new chunk division
does, and embeds only the text it has never seen.

## Name the Ollama daemon

ish sends its requests to the Ollama daemon of this machine, on port 11434.
To use another daemon, name it in `~/.config/ish/config.toml`:

```toml
ollama_host = "gpu.example:11434"
```

Give a host and a port, or a URL that starts with `http://` or `https://`.
An address that holds a user, a password, a query, or a fragment gives an
error, and ish sends no request.

The daemon gets the text of each chunk and each query. So a config file in
a tree [cannot set this option](#what-a-file-in-a-tree-cannot-set). As with
each such option, `--ollama-host` and `ISH_OLLAMA_HOST` set it too.

The option wins over `OLLAMA_HOST`, the variable of Ollama. With neither,
ish uses this machine. The `ollama` command reads the variable alone. To
pull a model by hand into another daemon, set `OLLAMA_HOST` for that
command.

The embedder and the `ollama` language model use the same address. The
language model refuses a daemon that is not on this machine. `ish doctor`
shows the address with no user and no query. A program that runs, such as
`ish mcp` or the window, keeps its address until it starts again. `ish daemon`
reads the option again at each refresh.

## Pull a missing embedding model

The Ollama daemon serves only the models that it has pulled. When it does
not have the embedding model, ish pulls it. The first search or index run
waits for the pull, and a model of a few hundred MB can take minutes.
To stop ish and get the command to run instead, write this in
`~/.config/ish/config.toml`:

```toml
ollama_pull = false
```

ish does not pull a model that only a config file in a tree names. The
name of a model can hold the host that it comes from, and you may not
trust the tree. The error then gives the command, so you decide:

```sh
ollama pull NAME
```

To let ish pull that model, set `model` in your user config file. For an
index in memory (`--no-cache`), `ISH_MODEL` and `--model` name it too. `ish
setup` offers a pull only when ish may pull the model.

One name is another model for another backend. So when only a config file
in the tree chooses the backend, with `embedder`, ish also treats a model
that you name as one of the tree. Then set `embedder` in the same way as
`model`. When you name no model, the backend takes its default model.

ish pulls on [the daemon that it uses](#name-the-ollama-daemon), which can
be another machine. The `llama.cpp` and `st` backends download their models
themselves, so the option does not apply to them. They too download no
model that only a config file in a tree names. They load it when it is on
this machine already. If it is not, the error gives the command that
downloads it.

The `st` backend can also load a model from a folder. Loading it can run
code that the folder holds, so ish loads one only when you name it, and
write it as a path: `./NAME`, `../NAME`, `~/NAME`, or a full path. When
the working directory holds a folder with the name of a Hugging Face
model, ish stops with an error, because the folder can come from the tree.

## Find one sentence of a long section

One vector stands for one chunk, and an embedding model averages what the
chunk says. A long section of a specification says many things, so its
vector stands for the topic of the section, not for one of its sentences.
`doc_windows` embeds each window of a few lines of a long document section,
about 400 characters with the heading path in front, as one more vector of
that section. A search gives a section the best score of its own vector and
its windows, and a result and an answer still read the whole section:

```toml
doc_windows = true
```

Measured on 10 questions over three files of a private specification tree:
top-1 for questions in plain words went from 3 of 7 to 5 of 7, and MRR from
0.464 to 0.833. A question that quotes one sentence of a 4,000-character
section found that section first, where it ranked 57th before.

A table gets no windows: a chunk with 70 % or more of its lines in table
cells names values rather than says things, and a window of its rows names a
few values. A tree of generated register tables is better left out of the
index altogether, with `exclude`, when the sections that use them include
their rows. On one specification tree, 290 such files held more than half
of the vectors, and took 156 of 240 places of 24 top 10s with windows.

A search with `--format text` shows the window that matched, so a reader
sees the sentence that answers, not the first lines of the section.

Code keeps one vector a chunk, because a definition says one thing. Windows
stay off by default: on this repository, which is mostly code, they gave
the documents more chances than the code and cost 8 points of top-1. A
section shorter than 800 characters gets no windows. Turning the option on
or off reads every file again, and embeds only the windows.

## Answer questions

`ish ask` and the `ask` MCP tool send the text of the chunks a search
finds to a language model. Nothing is sent until your user config file
names a backend and allows it:

```toml
language_model = "anthropic"
answer_model = "claude-sonnet-5-5"
allowed_language_models = ["anthropic"]
```

`allowed_language_models` is the gate. A backend that it does not name is
never built, even when `language_model` names it. There is no default
backend and no fallback: when the backend fails, the answer fails.

The gate is yours alone. A config file in a tree cannot set
`language_model`, `allowed_language_models`, or an option that names a
model that answers, reranks, or checks. So no tree that you cloned
chooses who gets the text. Set them in `~/.config/ish/config.toml`.

The `anthropic` and `ollama` backends need `answer_model`. The `claude-cli`
backend runs `sonnet` when `answer_model` is empty. claude resolves that
alias to its newest Sonnet, so the model changes when a new one is
released. Set a full ID, such as `claude-sonnet-5-5`, to keep one model.
No call can change these three options either, because they decide where
the text of a document goes.

| Backend | Where the text goes | Citations | Use it for |
|---|---|---|---|
| `anthropic` | The Anthropic Messages API, `api.anthropic.com` only. The key comes from `ANTHROPIC_API_KEY` | Native | A shared machine, or a key of a team |
| `ollama` | A generation model on the local daemon. A host that is not this machine is refused | From a JSON schema | Text that must stay on the machine |
| `claude-cli` | The Claude Code CLI, on the account it is logged in to, with every tool and settings file off | From a JSON schema | One person on their own machine |

An answer reads at most `ask_chunks` chunks, 10 by default, and at most
`ask_chars` characters of them over every turn, 60,000 by default. A
chunk that does not fit is skipped, and the answer counts it. Each
follow-up search adds at most `ask_search_chunks` chunks, 5 by default.

A search ranks the right source too low when other chunks share the
wording of the question, such as test cases of the rule the question
asks about. `rerank_model` lets a model of the same backend look at the
start of each of `rerank_candidates` chunks, 50 by default, and pick the
ten worth reading in full. With `claude-cli` and no `rerank_model`, Haiku
reranks, and `rerank_model = "none"` turns the rerank off. The same model
writes a short title for each kept chat after its first answer.
`chat_titles = false` turns the titles off. The `anthropic`
backend takes no model it was not given, because each call costs on the
key of the person, so name one:

```toml
language_model = "anthropic"
answer_model = "claude-haiku-5-5"
rerank_model = "claude-haiku-5-5"
allowed_language_models = ["anthropic"]
```

Measured on 25 questions over a private specification tree: the expected
source reached the answer for 21 of 21 questions with the rerank, against
16 of 21 without. It costs one more call of about 14,000 input tokens, and
with Haiku 5.5 for both calls an answer costs about a third of a cent at
API prices.

With the `claude-cli` backend, the model reads the files of the tree before
it answers. The sources of the search show it where to start: it reads the
section around a source, follows a reference to another file, and greps for
a name, with the Read, Grep, and Glob tools of `claude` and no other. It can
read no file outside the tree, and one call stops at a cost of one US dollar.
It cites a file it read as `path:first-last`, and ish reads those lines, so
the check of the claims finds each quote in them. `--no-answer-tools` turns
the reading off. The `ask` tool of a local `ish-mcp` on stdio reads the
tree the same way. An answer over HTTP, an answer from `ish remote`, and a
brief answer read no file.

`ask_turns` lets the model ask for follow-up searches before it answers,
up to that many turns, 1 by default. It reads the first sources, and when they fall short
or name a term worth finding, it sends up to three new queries. ish runs
them with the same filters, adds the best chunks it has not read, and asks
again. The model still sees only what ish sends, so this works the same on
a tree of documents with no code at all. `ish ask` lists the follow-up
searches below the sources.

```toml
ask_turns = 2
```

`--ask-turns N` sets it for one question. With `ish remote ask`, the model
of this machine runs the turns, and each follow-up search goes to the
server. The `ask` MCP tool takes from 0 to 5 per question.

Measured on 25 questions with the rerank and Haiku 5.5: 19 were answered in
one turn, so they cost the same. The model searched again for two hard
questions and for all four that the documents do not answer, and it still
refused those four. An answer cost about 0.4 cents against 0.3.

With a candidate of each type, 41 questions answered with Sonnet 5.5 used
no more than two turns. One hard question took a follow-up search, and
it was cited the same with `ask_turns = 1` as with 3, in 41 s against 63.
The four that the documents do not answer were refused in 20 to 25 s
against 22 to 40. Over those five questions, one turn cost a third less.

### Keep the files parsed

An answer reads the text of each chunk from its file, parsed again the
way the index parsed it, so an AsciiDoc section comes with its includes
resolved, from the places that an
[include may read](#what-an-asciidoc-file-may-include). A file with large
includes takes seconds to parse. ish keeps the last `ask_files` files
parsed, 32 by default, so a second question about the same files reads
none again.

A server that serves one tree can keep the whole tree. With
`ask_warm`, `ish-mcp` parses the files of its tree on a thread when it
starts, up to `ask_files`, so the first questions read no file either. The
same pass collects what the acronyms of the tree stand for, which the
Terms section of an answer reads:

```toml
ask_files = 100000
ask_warm = true
```

Measured on a 4-vCPU server with a tree of AsciiDoc specifications:
reading the chunks of one answer took 8 to 20 s before. The text of a
whole tree of a few thousand files fits in tens of megabytes.

With `ask_warm`, a server over HTTP also gets the files that `grep` reads from the
servers of its [sources](#index-a-tree-on-a-server). It
keeps up to 256 MB of them while nobody calls it. The first `grep` then asks no other
server for the files that fit.

### Change what the model is told

The instructions a language model receives are text files that ship with
ish: `answer.md` for an answer, `answer_cited.md` for the `anthropic`
answer with native citations, `step.md` for a turn that may ask for
searches, `select.md` for the rerank, `query.md` for the search query
of a follow-up in a chat, `title.md` for the title of a kept chat,
`check.md` for the check of the claims, and `brief.md`, which
`--brief` adds to the instruction that writes the answer. Copy the ones to change into a
directory, edit them, and point `prompt_dir` at it:

```toml
prompt_dir = "~/.config/ish/prompts"
```

A file in that directory replaces the default of the same name. A file it
does not hold keeps the default. The lines of a paragraph join into one
line, so wrap them as you like, and a blank line starts a new paragraph.
`$max_gaps`, `$searches_a_turn`, and `$not_covered` are filled in by ish,
so an instruction always names the limit the code enforces. `step.md`
starts with `$answer`, the answer instruction. Write `$$` for a dollar
sign. A placeholder ish does not fill stops ish with an error that names
the file.

The JSON a reply must follow stays in code, because the parser reads it.
An instruction can ask for a different layout only within that schema.

To add to the instructions and change none of them, write notes. The
answering model reads `answer_notes` after its instructions, and the
rerank model reads `rerank_notes` after its own, each under a heading
that says the notes change none of the instructions above:

```toml
answer_notes = """
Answer in English, also when the question is in Norwegian.
A name such as REQ-1234 is a requirement id. Cite it as written.
"""
rerank_notes = "The specifications are under docs/spec and docs/system."
```

A note is sent as written, with no `$name` filled in. Prefer notes to
`prompt_dir`: a replaced file must keep every rule of the shipped one,
such as the rule to answer only from the sources, and a note cannot drop
one. Set notes, and `prompt_dir`, in the user config file or in a file
you name with `--config`. A config file in a tree cannot set them.

To compare two sets of instructions, run the evaluation with each:

```sh
uv run python scripts/evaluate_ask.py questions.yaml TREE \
  --language-model claude-cli --answer-model claude-haiku-5-5 \
  --prompt-dir ./prompts-b
```

To score `ish remote ask`, give `--remote URL` in place of the tree. The
server searches, and the model of this machine answers:

```sh
uv run python scripts/evaluate_ask.py questions.yaml \
  --remote https://ish.example.com/mcp \
  --language-model claude-cli --answer-model claude-haiku-5-5
```

A model gives a different answer from run to run. `--repeat 3` asks the
whole set three times and reports the mean and the range of each
measure. A model usage limit stops the run, and the questions after it
count as no miss. Each run appends one line to
`$XDG_DATA_HOME/ish/eval/history.jsonl`, and `--label NAME` names it.
To compare two runs, give two labels or line numbers:

```sh
uv run python scripts/evaluate_ask.py --compare baseline -1
```

A delta is real only when it is larger than the range of the two runs.

### Tune an answer

An answer of `claude-cli` makes several calls: one rerank, one call for
each turn of the answer, and one check for each version of the answer.
Each setting below changes one stage, and none needs a change to the
code. Turn a stage off to see what it costs and what it finds:

| Stage | Setting | Off |
|---|---|---|
| Choose what to read | `rerank_model` | `"none"` |
| Search again | `ask_turns` | `0` |
| Search against the draft | `challenge` | `false` |
| Read the tree | `answer_tools` | `false` |
| Check the claims | `check_claims` | `false` |
| Fix a claim that fails | `repair_turns` | `0` |

With all six off, an answer is one call. `ask_chunks`, `ask_chars`, and
`ask_search_chunks` set how much each call sends. `ask_searches` sets the
searches of one turn, `rerank_preview_chars` how much of each chunk the
rerank reads, and `check_context_chars` how much of the source around a
quote the check reads.

`claude-cli` takes more settings. `answer_effort`, `rerank_effort`, and
`check_effort` set the effort of each kind of call, from `low` to `max`.
Thinking counts as output tokens, so a lower effort costs less. Empty
uses the default of the model. `claude_fallback_model` names a model to
ask when the model of a call is overloaded. `claude_command` names the
command, and a config file in a tree cannot set it. `answer_timeout`
sets the seconds of one call, for every backend.

Each call of `claude` is a new process with a new message. claude keeps
the prompt in its cache, and a later call reads only the part that stays
the same, which is the instructions. `prompt_cache` sets how long the
cache lasts. A write for `5m` costs 1.25 times an uncached token, a
write for `1h` 2 times, and a read a tenth. `off` sends every token
uncached, and a call that reads the tree then pays in full for each
round of reading. `ish chat` and `ish remote chat` use
`chat_prompt_cache`, `1h` by default, since the next question can come
more than 5 minutes later.

claude marks the cache at the end of the instructions and at the end of
the message, and a later call reads only a part that ends at such a
mark. The sources of a turn come first in a message whose end changes
each turn, so a new call writes them again. With `resume_turns`, each
later turn of an answer that reads the tree resumes the session of the
turn before, and sends only the new sources and notes. The turn then
reads the sources, the files the model read, and its draft from the
cache. A chat is one conversation until it ends or `/new` starts another.
Each follow-up still searches, and sends only the chunks the session
does not hold, so the model reads the earlier sources, files, and
answers from the cache. A source keeps its id over the whole chat.
claude summarizes a chat session when it grows past
`chat_autocompact` tokens, 100,000 by default, and `autocompact` sets
the same for an answer, where 0 leaves it to claude. A question asked
again outside a chat always starts fresh. claude keeps each session
as a file under its config directory, and ish deletes it when the
process ends, when a new session takes its place, or past 8
conversations under way.

A cache can outlast a run. A second run within the hour reads what the
first one wrote, such as the rerank of the same question, and costs
less than a cold run. Compare runs made the same way.

Give the evaluation a setting with `--set`, or a file of settings with
`--config`. `--trace DIR` keeps every call of every question:

```sh
uv run python scripts/evaluate_ask.py questions.yaml TREE \
  --config tuning.toml --set challenge=false --trace trace/ --label no-challenge
```

Each call is one JSON file: the instructions, the message, the reply,
the tokens written to the cache and read from it, and the cost. Run one
call again alone, with one part changed:

```sh
uv run python scripts/replay_call.py trace/q07/005-check.json \
  --model claude-haiku-5-5 --repeat 3
```

`link_base` publishes the links of an answer under a base URL. With
`link_base = "https://docs.example.com/tree"`, a chunk at lines 120 to 164
of `spec/a.adoc` under the tree links to
`https://docs.example.com/tree/spec/a.adoc#L120-164`. Without it, a link is
a `file://` URI. In a config file of a tree, the base must start with
`http://` or `https://`. Your user config file takes any scheme.

## Choose the program that opens a source

`editor` is the command that opens a source at its line, in the window, in
the chat, and after an answer of `ish ask`. ish fills in `{file}` and
`{line}`:

```toml
editor = "subl {file}:{line}"
```

On a terminal, `$VISUAL` or `$EDITOR` comes first, and `editor` serves only
when neither is set. The option `--editor` of `ish ask` and `ish chat` wins
over both. The window uses `editor` first, and with no `editor` it opens
a text file in Notepad on Windows, in the default text editor on macOS,
and in the default application on Linux. A PDF, Word, PowerPoint, or Excel
file always opens in the program that the system gives it.

On Windows, ish starts a program that you name with no directory only from
a full directory that `PATH` names, or from the system directory. So it
starts no program of the tree by its name. Set `editor` in the user config
file. A file in a tree cannot set it. See
[open the window](usage.md#open-the-window) for more commands.

## Name one config file

Point ish at a file with `--config PATH`, its short form `-c`, or the
`ISH_CONFIG` variable:

```sh
ish "how is ranking done" --config ~/work/answers.toml
ISH_CONFIG=~/work/answers.toml ish -i core/
```

The named file stands in place of the files above the tree, which ish then
does not look for. Your user file still applies below it, so a machine-wide
preference survives a file chosen for one run. The flag wins over the
variable. A named file that is not there is an error: a mistyped path would
otherwise run on the defaults and say nothing about it.

A refresh of a stored index does not read the named file for an option that
[decides what the index holds](#options-that-decide-what-an-index-holds). It
reads the files above the tree. Put such an option in the
`.ish/config.toml` of the tree:

```toml
# firmware/.ish/config.toml
max_chunks = 500
exclude = ["/generated/"]
```

## Share a file with other tools

A config file may keep the options under a `[tool.ish]` table, where
`[tool.black]` and `[tool.ruff]` also live, so one file can hold sections for
several tools:

```toml
[project]
name = "firmware"

[tool.black]
line-length = 88

[tool.ish]
limit = 10
ignore = [".git", "build"]
```

ish reads that table alone then, and passes over every other section. A file
with no `[tool.ish]` table is a flat list of options, as above, so a file
written before this keeps working.

ish does not look for a `pyproject.toml` on its own. Name one with
`--config` or `ISH_CONFIG` to have its `[tool.ish]` table read.
