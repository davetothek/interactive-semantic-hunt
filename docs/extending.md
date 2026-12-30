# Extend

Two things are made to be added: a language and an embedding backend.
Each has one folder, one table, and a recipe at the top of the folder's
`__init__.py`. A parser and a file source can also come from
[a package of its own](#a-package-of-its-own).

**A language** is a class with a `language`, a set of `suffixes`, and a
`parse(path, source)` that returns chunks. Put it in a module named after
the language under `src/ish/adapters/parser/`, and add one line to `PARSERS`
in that package's `__init__.py`:

```python
PARSERS = {
    ...
    "toml": Language(_parser("toml:TomlParser"), frozenset({"tml"}), CONFIG),
}
```

That line is the whole registration. It names the module and the class of the
parser, and ish imports the module when it builds the parser. It says what else
a reader may call the language, and whether it holds code, prose, or
configuration. File discovery, the `--languages` and `--lang` choices, the
chunk size cap and the registry tests all follow from it. Nothing else needs
editing.

A parser of a file that is not text, such as an Office file, sets
`binary = True` and defines `parse_bytes(path, data)`. The scan then gives it
the bytes of the file. Its chunks set `place` to the location a reader
knows, such as a slide, and the line ranges only tell the chunks apart.

A parser whose parse of one file can take many seconds sets `slow = True`.
An index run then writes the files it parsed before each parse of that
parser. A parser that does not set `slow` is not slow.

A parser that belongs to one project rather than to ish goes in
`~/.config/ish/parsers/` as a module with a `parser()` function. It joins the
same table at run time, may declare `aliases` and a `category` of its own, and
may replace a built-in language.

When a `.py` file of that directory comes, goes, or changes, the next refresh
of each tree reads every file again. A refresh of a folder reads the files of
the folder. The next refresh that reaches the other files reads them. A file
whose name starts with an underscore counts too, because a parser can read it.
ish skips a file whose name starts with a dot. A chunk that stays the same
keeps its vector, so only new text is embedded. A parser that failed to load
and now loads counts as a change, such as after you install a library that it
imports. ish does not see another change of code that a parser imports from
another place. Run `ish index --reindex` after such a change.

`ish daemon` uses the new parser from its next refresh, for each program that asks
it. Every other program that you keep open keeps the parsers it started with to
read the text of an answer: the picker, a chat, the window, `ish mcp`, and a
Python session. Start such a program again after you change a parser.

Give the same parsers to every program that refreshes one tree. Otherwise each
refresh reads again every file that it reaches, in turn. This happens when one
program runs with `--no-plugins`, or cannot import a library that a parser
needs. It also happens when an `ish daemon` or an `ish mcp` from before an
update still runs.

**A backend** subclasses `PrefixingEmbedder`, implements `_embed(texts)` and
a `from_option(model)` classmethod, and takes one line in `EMBEDDERS` in
`src/ish/adapters/embedder/__init__.py`. The `--embedder` choices derive from
the keys. A backend that needs a package the default install does not carry
is an extra in `pyproject.toml`, and a model trained with task prefixes gets
a row in `_prefixes.py`.

## A package of its own

A package that you keep in another repository can give ish a parser, a file
source, or both. A file source reads the files of a tree on a server, as
ish does for git, Subversion, and Confluence. The package names each one in an entry
point. This is the `pyproject.toml` of a package `ish-wiki`, which reads
the pages of a wiki:

```toml
[project]
name = "ish-wiki"
version = "1.0"

[project.entry-points."ish.parsers"]
wikitext = "ish_wiki.parser:WikitextParser"

[project.entry-points."ish.file_sources"]
wiki = "ish_wiki.source:WikiSource"
```

Install the package in the environment of ish, and name it in the user
config file, `~/.config/ish/config.toml`:

```sh
uv tool install interactive-semantic-hunt --with ish-wiki
pipx inject interactive-semantic-hunt ish-wiki
```

```toml
extensions = ["ish-wiki"]

[[sources]]
name = "handbook"
url = "wiki+https://wiki.example.com/handbook"
link = "https://wiki.example.com/handbook/{path}"
```

An extension is code, so ish loads only the packages that you name. A
config file in a tree cannot name one. `ish doctor` lists what each
package gives, or why it did not load. Start a resident program, such as
`ish mcp` or `ish daemon`, again after you install or update a package.
The next refresh that reaches a file then reads it again when a package with
a parser came, went, or has another version. When you change a parser and
keep its version, run `ish index --reindex`.

**A parser.** The entry in `ish.parsers` names a callable with no argument
that returns a parser, such as the class itself. The parser is the same as
the one that `parser()` of a module in `~/.config/ish/parsers/` returns: it
has a `language`, `suffixes`, and `parse`, and may have `aliases`, a
`category`, `binary` with `parse_bytes`, and `slow`. ish does not read the
name of the entry.

When two parsers read one language, the parser of a package replaces the
built-in one, and a parser in `~/.config/ish/parsers/` replaces both. Of
two packages, the first in `extensions` wins, with a warning. An entry that
does not load gives one warning and no parser.

When no parser of a package loads, or the package is not installed, ish leaves
each index that holds files of the package as it is. A search still reads it.
Install the package again, or remove its name from `extensions`. The next refresh
then removes the files that only the package reads. When another parser of the
package still loads, a refresh removes the files that only the failed one reads.

A suffix belongs to one parser. When a package brings a new language with a
suffix that a built-in parser reads, such as `.md`, each search stops with
an error. Give the parser the language name of the built-in one to replace
it, or set the `languages` option to enable only one of the two.

**A file source.** The name of the entry in `ish.file_sources` is the kind
of the source. It starts with a lowercase letter, and holds lowercase
letters, digits, `.`, and `-`. The URL of a `sources` entry chooses the
kind by its scheme:

| URL | kind | address the source gets |
|---|---|---|
| `wiki://host/handbook` | `wiki` | `wiki://host/handbook` |
| `wiki+https://host/handbook` | `wiki` | `https://host/handbook` |

`svn`, `git`, `confluence`, `http`, and `https` name the sources of ish, and no
package replaces them. The entry names a callable that takes the address and the
revision of the entry, or `""` for no revision, and returns the source. The
address never has a password, because ish refuses a `sources` entry with
one. It can have a user name. A source that signs in reads the login from
another place, such as a credential helper, and its documentation says
where:

```python
from collections.abc import Mapping

from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp


class WikiSource:
    def __init__(self, url: str, revision: str) -> None:
        self.url = url

    def listing(self) -> Mapping[str, FileStamp]: ...

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes: ...

    def prepare(self, paths, stamps=None) -> None: ...

    def prefetch(self, paths, stamps=None) -> None: ...
```

- `listing()` gives each file by its path in the tree, such as
  `pages/start.wiki`, with a `FileStamp`. A stamp changes when the file
  changes. Its two numbers are whole numbers from 0, and its `version` holds
  no `+`.
- `listing()` gives the whole tree or raises `FileSourceError`. ish removes
  a file that the listing leaves out from the index. ish refuses a listing
  with a path or a stamp that it cannot use.
- `read()` gives the bytes of a file, at the version of `stamp` when ish
  gives one. It raises `FileNotFoundError` for a file that the tree does not
  hold, and `FileSourceError` when the server fails.
- ish shows the text of an error in a terminal, a log, and the reply of a
  tool. It takes the user and the query out of each URL in the text. Put no
  other secret in the text.
- A server that does not answer in time raises `TimeoutError`. ish then
  fails each later call at once, for 5 minutes or until the next refresh.
  So give each request a timeout.
- `prepare()` and `prefetch()` say which files ish reads next. A source that
  reads one file a request does nothing in them.
- ish turns any other error into a `FileSourceError`. The refresh then skips
  that tree with a warning, and its index stays as it is.
- Several threads can call one source at the same time.
- A source can have one more member, `credit`: a text or a property that
  names whom the texts come from and the license, such as
  `credit = "Example Wiki, CC BY 4.0, https://example.com/license"`. ish shows
  it once [wherever it shows a text of the
  source](configuration.md#the-credit-of-a-source). Leave it out when no text
  asks for one. ish reads it once in a process, so send no request for it.
  A credit that fails counts as none, and the texts still show.
- A source can also have the method `labels()`. It gives the
  [labels](configuration.md#labels) of each file that has one, by the path that
  `listing()` gives. A person then narrows a search with `label:brakes`, and
  writes no rule for the files:

  ```python
  from collections.abc import Mapping, Sequence


  def labels(self) -> Mapping[str, Sequence[str]]:
      return {
          "chassis/pads.wiki": ["brakes"],
          "archive/drums.wiki": ["brakes", "old"],
      }
  ```

  - The labels join the ones that the user gives in `labels` and `path_labels`.
  - A label is one word of at most 64 letters, digits, `.`, `_`, and `-`, that
    starts with a letter, a digit, or `_`. ish leaves out any other label, with
    one warning that counts them.
  - ish takes the first 1,000 different labels of a source. It takes no label
    from an answer with more than 2,000,000 files and labels together.
  - ish calls `labels()` for each search with a label and for each list of
    labels, maybe for each key that a person types. So answer from this machine,
    such as from a file that `listing()` wrote, and send no request.
  - Give the labels as they are now. Another process can refresh the tree while
    a window stays open.
  - A list or a completion names a label only when the index holds a text of a
    file that has it. So a file that `exclude` leaves out shows no label.
  - A search with no label never calls `labels()`. Labels that fail count as
    none, with one warning, and ish asks again after a minute.
- A source can also have the member `web_original`: `True` when each file is
  the text of a web page, such as a page of a wiki. The page is then the
  original. Each interface opens it in the browser, and a preview shows the text
  that ish read. The address of a page comes from the `link` of the `sources`
  entry. Without one, a file opens as a copy of its text. Leave the member out
  when the file is the original, such as source code. ish reads it once in a
  process, and a member that fails counts as `False`.
- When the address of a page holds a number and not the path, end the name of
  the file with that number in round brackets, such as
  `pages/Start page (12345).md`. The `link` then takes `{number}`, such as
  `link = "https://wiki.example.com/pages/viewpage.action?pageId={number}"`.
- ish imports the source when it first lists or reads a tree of that kind, or
  when it lists the sources by name. A search that shows no text imports
  nothing when the `sources` entry has no `link`. With a `link`, the
  `search_code` tool asks for `web_original`, which imports the source once.
- A chunk links to a page only when the `sources` entry has a `link`.
