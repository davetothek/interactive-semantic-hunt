# Use

`ish --help` names every command, and `ish COMMAND --help`, such as `ish
chat --help` or `ish remote list --help`, shows the options that command
reads. Each command takes every option, and `ish --help-all` shows them
all.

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

A result line tells where a chunk is, not what it says. `--format text`
prints the text of each chunk under its line, at most 12 lines, and marks a
cut. The text is the one the index read: an AsciiDoc section shows the rows
its includes bring, not the `include::` lines. An include of a file outside
the tree and the `sources` stays as its line. With `doc_windows`, a long
section shows the window that matched the query, under a line that says so:

```
[0.80] src/ish/application/scan.py:186-209  method  Scan.parse_file
        def parse_file(self, path: Path) -> Sequence[Chunk] | None:
            """Read and parse one discovered file.

            Return no chunks when the file was read but holds nothing this
            parser can use, and None when the file could not be read at
            all. The two answers differ for the index: a file that yields
            nothing is described by that answer and is stamped, while a
            file nobody could read is unknown and is asked about again.
            Report the reason for either, and continue.
            """
            log.debug("Parsing %s", path)
            try:
    (more text follows)
```

Run the interactive picker and open the selection in your editor. Type to
search, `up`/`down` or `ctrl+p`/`ctrl+n` to move, `enter` to choose, `ctrl+t`
to change the theme, `escape` to quit. The picker lists what the index held
last time before it looks for changes, and answers from that while the
refresh runs, with the progress in the status line at the top. Narrow
without leaving the query line:

```text
state machine transitions              every language
lang:cpp state machine transitions     the implementation
lang:yaml under:/system/ state      the tests that cover it
type:doc how do I configure this       the prose, not the code
type:test,doc retry backoff            the tests and what they document
label:hwe,sys watchdog                 the sources with either label
label:-old watchdog                    everything except the sources with this label
```

Press Tab to finish a filter word, in the picker and in Neovim alike. `ty`
becomes `type:`, `lang:cp` becomes `lang:cpp`, and `under:/s` becomes
`under:/src/`; a word with several answers grows as far as they agree and
names the rest. `ish-complete` does the work from the command line, and
`complete_filter` does it over MCP, so any picker can call whichever it has.
After `label:-`, Tab offers each label to leave out, such as `-old`, and after a
comma it finishes the next label. When no label has the name after the `-`, the
results say so: the picker beside the count, and `ish search` on stderr.

The shell finishes the same words on the command line. `ish install
completion` sets it up for zsh or bash, and `ish lang:cp<Tab>` becomes
`ish lang:cpp`. The shell also offers the commands, the names that a
command takes, and the flags that the help of the command shows: `ish
remote <Tab>` names the commands of `ish remote`, and `ish install <Tab>`
names the targets. Both shells call `ish-complete`, so the shell learns
nothing about the languages or the commands. See [set up what works beside ish](#set-up-what-works-beside-ish).

`lang:`, `under:`, `type:`, and `label:` work in the query line of every interface —
the command line, the picker, Neovim, and MCP. The words are taken out
before the query is embedded, so the model sees the question rather than
how it was narrowed.

`under:` takes a directory path, or several joined by commas, and keeps
each result at or under one of them: `under:src/ish/,docs/`. The path
starts at the top of the tree that you search, so `under:/src/`,
`under:src`, and `under:./src/` are the same filter. `under:src/ish`
keeps the files below `src/ish/` and drops those below a sibling
directory such as src/ishmael, because the test compares whole
directory names. ish also reads a leading `^`, a trailing `$`, and a
trailing `/**` as no part of the path. `under:` takes no pattern, and
refuses each of `* ? | \`. It also refuses a `..` step, because no
result of a search is above its tree. Each other character is part of
a name, so `under:lib/c++/` and `under:(old)/` name those directories.

A language may be named however it comes to mind. `c`, `c++`, `cxx`, `h`, and
`hpp` all mean `cpp`, because one parser reads them all. `verilog`, `v`, `vh`,
`sv`, and `svh` all mean `systemverilog` for the same reason. `adoc` means
`asciidoc`, `md` means `markdown`, `py` means `python`, and `yml` means `yaml`.
`word`, `powerpoint`, and `excel` mean `docx`, `pptx`, and `xlsx`. A PDF
is `pdf`.

`type:` sorts every chunk into exactly one kind. A path decides before a
language does, so a YAML fixture counts as a test rather than as config:

| kind | what it holds |
|---|---|
| `code` | Python, C, C++, and anything a plugin parser adds |
| `doc` | Markdown, AsciiDoc, Word, PowerPoint, and PDF |
| `test` | anything under `tests/`, `spec/`, `fixtures/`, plus `test_*` and `conftest.py` |
| `config` | YAML, JSON, TOML, and Excel outside a test path |

A repository that names its trees its own way can say so, in
`.ish/config.toml`:

```toml
type_patterns = [
  "test:/[0-9_]*(Tests|Verification)/",
  "doc:/[0-9.]*Specification/",
]
```

The first match wins; anything unmatched keeps the reading above.

A rule can name a type of its own, such as `bench:/benchmarks/`. A glob
also works, and wins over a regular expression:

```toml
path_types = ["regmap=regs/**/*.yaml"]
path_labels = ["registers=regs"]
```

`type:regmap` and `label:registers` then find those files. See
[the paths of a source](configuration.md#the-paths-of-a-source) for how
a glob matches.

A config beside a subtree adds to the one above it, so a tree settles only
what it names and inherits the rest. Searching inside an already-indexed tree
reads that tree's index and narrows the answers to the path, rather than
starting a second index of the same files. The config files of the indexed tree
then decide [what the index holds](configuration.md#options-that-decide-what-an-index-holds).

```sh
nvim $(ish -i src/)
```

In a pipe such as this, enter ends the picker and prints the selection.
On a terminal, enter opens the result in that terminal instead.

### A tree with no index

A search, a question, and a chat read an index, and build none. Run
`ish index PATH` to build the index of a tree. To keep it current, see
[Keep the index current](indexing.md#keep-the-index-current). A search of a
tree with no index says so, names the command, and exits with 1. When a source or place of `sources` beside
the tree has an index, the search answers from it, says that the tree
itself has no index, and exits with 3.

| exit | search, `ish ask`, and `ish chat` |
|---|---|
| 0 | a full answer from the index of the tree |
| 1 | the tree has no index, and no source beside it has one, or the run failed |
| 2 | `ish ask` alone: the documents do not cover the question |
| 3 | a partial answer from the sources beside a tree with no index |
| 130 | `ish ask`, `ish chat`, `ish remote ask`, and `ish remote chat`: ended with Ctrl-C. It wins over 3 when a chat with a partial answer ends with Ctrl-C |

## List what a tree holds

`ish list` names what a filter can find:

```sh
ish list                # each chunk, as `ish` with no query does
ish list types          # each type, with how many chunks it holds
ish list labels         # each label of a source or of a glob
ish list sources        # each source: where it is, and its labels
ish list labels --type doc
```

A type or a label of the configuration shows with 0 when no chunk has
it, so a rule that matches nothing is easy to see. The filters narrow
each count. Over MCP the `list` tool gives the same listings as JSON,
and `ish remote list` reads them from a server. A server leaves out
where each of its sources is.

`ish list` exits as a search does, with the codes of
[A tree with no index](#a-tree-with-no-index). It exits with 1 for a
tree with no index, and with 3 when it lists only the sources beside
that tree. The `list` tool then gives the text of the partial answer
in `note`.

## Ask a question

`ish ask` answers a question from the chunks a search finds:

```sh
ish ask "how does the release branch get its version" docs/
```

ish prints Markdown a person reads from the top down: a short answer, a
section for each part of the question, numbered steps for a procedure, a
table for registers, addresses, or values, and one block for what the
documents leave open. Each claim carries a numbered citation, and each
source is a link that opens the file at its lines:

```markdown
# how do I trigger a software reset

**Short answer:** write 0x01 to CTRL_CMD, then 0x1 to CTRL_GO.[1][2]

### Procedure

1. Set CTRL_CMD to 0x01, the software reset command.[1]
2. Set CTRL_GO to 0x1 to trigger it.[1][2]

> **Not in the documents**
>
> - The register addresses are in an appendix the sources do not hold.[1]

## Sources

1. [startup.adoc:329-364](file:///srv/docs/spec/startup.adoc#L329-364)
   doc · Function Description > Reset By Communication
   spec/
2. [reset.yaml:21-61](file:///srv/docs/tests/reset.yaml#L21-61)
   test · Verify Reset By Communication
   tests/
```

### Ask what a tree holds

A question about the tree as a whole, such as "what does this tree do" or
"give me an overview of this repository", gets a table first. ish writes
it from the counts of the index, and no model does:

```markdown
# What does this tree do?

What the team knows of the board.

| Part        | What it holds                    | Chunks |
|-------------|----------------------------------|--------|
| `ish-wiki`  | The pages of the team.           | 1,204  |
| `docs`      | The specifications of the board. | 8,310  |
| `firmware`  | The code that runs on the board. | 20,117 |
| other files |                                  | 12     |

`ish-wiki` explains how the team works. [^1]

`docs` specifies each block of the board. [^2]
```

A part is a named source, or a folder at the top of the tree. The table names at most 40 sources and the 12 largest folders, and one row
counts the others of each. A source that has no index yet shows 0. A source
that a search of the path leaves out has no row.

A server of 0.32.0 or older does not say which folders its own tree has. The
table then names the sources, and "other files" counts the chunks of that tree.
With no named source, it shows the types.

The sentence above the table is the first paragraph of
[the doc of the tree](configuration.md#say-what-a-tree-holds), or `about` in the
config file of the tree when it has no doc. The sentence of a source is the one of
its own doc, or `about` in its `[[sources]]` table. When you ask about a source
alone, its folders are the parts, and the sentence above them is the one of the
source. ish shows these sentences as plain words: a link, a
citation, or a block of code in them loses its marks, and a `code` span stays.

Below the table, a model says what a part is for, only from the front page
of that part. A front page is at the top of the part, in Markdown or
AsciiDoc: a README, an index page, or the Home page of a wiki. A part with no
such page keeps its row, and the model says nothing about it. In the example,
`firmware` has none. To say what such a part is for, give it a README, a doc, or
an `about`.

The answer has a short answer only when the whole tree has a front page. A
brief answer has one place for its text, so it names the parts there too.
The model reads the pages of at most 12 parts and what you pinned, and it runs
no follow-up search. A claim that it takes from another file is no part of the
answer, and a full answer shows it among the unconfirmed claims. When no part
has a front page, the table is the answer, and ish asks no model.

With a filter, such as `type:doc` or `under:docs/`, the table shows only
the parts that hold a match, under the heading "Chunks that match". ish
knows such a question by its English words. A question about one thing in
the tree gets an ordinary answer. In a chat, "this server" or "this project"
can mean what the last answer described. So after the first question, name the
tree, the repository, or the codebase.

### Read what the owner says of a tree

`/about` in a chat shows the doc that the owner of the tree wrote, and the table of
its parts. It asks no model. In this tree, `firmware` has the label `board`:

```markdown
# The board

What the team knows of the board: how to work, how it is specified, and the code.

## Where to look

- a rule of the board: `docs`

| Part       | What it holds                                  | Chunks |
|------------|------------------------------------------------|--------|
| `ish-wiki` | The pages of the team.                         | 2      |
| `docs`     | The specifications of each block of the board. | 3      |
| `firmware` | The code that runs on the board.               | 2      |

The index was checked 3 min ago.
```

The last line says when ish last compared the index with the files. A check that finds
no change counts too. Of several indexes, the one checked longest ago gives the age.
With a filter or a name, only the indexes that hold the chunks of that part count.

The filters of the next question decide what it shows: those of the chat, of the
settings, and of the command line. With a filter, ish shows only the parts with a
chunk that passes, and of the doc of the tree only the first paragraph:

- When one part passes, its doc shows in full. After `/label board`, `/about` shows
  the doc of `firmware`, and nothing of `docs`.
- When each part that passes is in one group of sources, such as `board/`, the doc of
  the group shows in full.

`/about NAME` shows the doc of one source, folder, or group in full, and the parts
below it. A part with no part below it shows its types, such as `code` and `doc`. When
a source and a folder of the tree have the same name, `/about docs` is the source and
`/about docs/` the folder. An unknown name gets the names that there are. A filter word
after `/about`, such as `/about type:code`, counts for that call alone.

`/about` is no turn of the chat. So `/more`, `/why`, `/pin N`, and `/open N` still
mean the last answer. [Say what a tree holds](configuration.md#say-what-a-tree-holds)
describes the files.

### Check each claim

Each claim of an answer carries the words of a source it rests on. With
`--check-claims`, ish checks each claim in two steps:

1. ish looks for the quoted words in the source the claim cites. Markup,
   punctuation, and line breaks do not count, but each word and its order
   do. A quote has at least four words, or two when it holds a name or a
   value, such as a register or a number.
2. A model reads each claim beside its quoted words and the text of the
   source around them, and says whether the words state the claim, only
   imply it, or do not support it.

A claim that a source implies and does not state starts with
"Inference:". A step or a point that opens with a block of code shows
its citations on the line of its number or bullet, above the block.
When it cites nothing, that line says "Code:", so the list stays one
list in every reader. A claim that fails either step leaves the answer. The model
gets one turn to fix it: to quote the right words, to search again when
`--ask-turns` allows it, or to leave the claim out. What still fails
shows in a block of its own, with the reason and the source it cited, so
you see what the model wrote and why it is no fact:

```markdown
> **Unconfirmed: no quoted source states these, so they are no part of the answer**
>
> - The DMA driver reads the global queue on each interrupt. (the quoted
>   words do not state it.) Cites dma.h:36-45.
```

The check is off by default. On 41 questions with a known answer, the
check set apart correct facts, and 20 of 37 answers were correct with
it against 37 of 37 without it. It costs one more call to the model, and
the timing table shows it as `check`. `--check-model rerank`
gives it to the cheaper rerank model, and `--repair-turns N` sets the
turns to fix a claim, 1 by default. A brief answer cites no source, so
it is not checked.

With `--ask-turns 2` or more, the model also searches against its own
draft. It writes the draft, asks for up to three searches that could
find a source that disagrees with it, then answers from all the sources
and puts each disagreement under what the documents leave open. The
challenge takes two turns: one to ask for the searches, and one to answer
after they run. `--no-challenge` turns it off.

On a terminal, an answer with no check shows as the model writes it: the
question, then each part of the answer once it is whole, then the terms
and the sources. A checked answer shows when the check ends, because a
part on the screen before the check could hold a claim that fails it.
A pipe gets the whole answer at its end, as does `--brief`. The
`claude-cli` backend streams. The `anthropic` and `ollama` backends show
the answer when it is whole.

It reads well in a terminal, and an editor shows it as a document:

```sh
ish ask "how does the release branch get its version" docs/ | nvim -c 'set ft=markdown' -
```

In Neovim, `gx` on a link opens the source. With `link_base` set, the
links point at the published tree instead of the files on disk.

A language model writes the answer, and it reads only the chunks the search
returned. When they do not answer the question, ish says so, lists the
closest sources, and exits 2. It does not answer from anything else. The
filter words work in a question as in a query: `--ask "type:doc how is X
done"`.

An answer that uses acronyms names them in a Terms section before the
sources, each with what it stands for and a citation of the text that
spells it out. ish never takes a meaning from the model's own knowledge.
A meaning comes from a source the answer read, or from another chunk of
the tree that defines it, such as a glossary, and a term no text spells
out is left out. A server parses its whole tree when it starts, so its
glossary covers the tree. A local answer knows the acronyms that the
chunks it read define.

The answer is Markdown. A terminal shows it rendered, in 80 columns or
less, also on a wider terminal: a table with its columns in line, lists,
and quotes. The question shows after `❯`, and each heading has a thin
rule to the edge. Each citation is the number of its source, in the
accent of the theme, and a click on it opens that source:

```text
❯ how do I trigger a software reset

Short answer: write 0x01 to CTRL_CMD, then 0x1 to CTRL_GO. [1] [2]

Procedure ──────────────────────────────────────────────────────────────────────
 1 Set CTRL_CMD to 0x01, the software reset command. [1]
 2 Set CTRL_GO to 0x1 to trigger it. [1] [3]

Sources · 3 cited from 2 files: 2 doc, 1 test ──────────────────────────────────
[1,3] spec/startup.adoc:329  Reset By Communication · Reset Values           doc
[2]   tests/reset.yaml:21  Verify Reset By Communication                    test
```

The sources show one line for each file: the numbers of its sources, the
file at the first line of its first source, the symbols, and the type. A
click on the file opens it. When the symbols do not fit, the line counts
them, such as `3 tests`, or leaves them out. A path too long for the
line loses its middle, and keeps its file name and line. The heading of
the sources counts the sources, their files, and their types.
`--source-list full`, or `source_list = "full"` in the configuration,
shows each source on lines of its own, with its type, its heading, and
its directory.

A pipe or a file always gets the Markdown, and `--brief` stays
plain text. `--no-render` shows the Markdown on a terminal too, so text
copied from the terminal is the text of the answer. Set `render = false`
in the configuration to show the Markdown every time, and `--render`
turns rendering on for one question. With `--color never`, or
`NO_COLOR=1`, a rendered answer keeps its layout and takes no style. A
citation is its number alone, a line of the sources names its file, and
a full list of sources prints each URL beside its label.

`render_theme`, in the config file or as `--render-theme NAME`, sets the
styles of a rendered answer:

| theme | look |
|---|---|
| `quiet` | Bold headings, dim lines and bullets, code in cyan. The default |
| `accent` | As `quiet`, with headings, bullets, and table headers in blue, and code in yellow |
| `glow` | Fixed colors on a dark ground, and code blocks in `github-dark`. For a dark terminal only |
| `rich` | The styles of Rich itself |

```toml
render_theme = "accent"
```

`quiet`, `accent`, and `rich` use the colors of the terminal, so they read
on a light terminal and on a dark one. ish reports a name that no theme
answers to, and uses `quiet`.

After a blank line under a rendered answer, stderr shows two grey lines.
The first gives the time, the model, the chunks the answer read, and the
cost. A narrow terminal shows it without the tip about `--timing`. The
second gives the command that goes on with the answer as a chat, when
`keep_chats` is on:

```text
34.6 s · claude-sonnet-5-5 · read 9 chunks · $0.036  --timing for the table
Follow up: ish chat --continue
```

`--timing`, or `timing = true` in the configuration, shows a table in
its place. The table tells where the time and the tokens went, stage by
stage, and ends with the version of ish. A pipe, `--no-render`, and
`--brief` always get the table:

```text
stage    time  model                  in    out
search  0.9 s
read   19.8 s
rerank  5.1 s  claude-haiku-5-5    9,448     60
answer  8.8 s  claude-sonnet-5-5  24,422  1,642
total  34.6 s

ish 0.9.3
```

`read` is the time spent reading the chunks from their files, for the
rerank and for the answer. An AsciiDoc file is read with its includes
resolved, so a tree of large attribute files reads slowly the first time.
stdout holds the answer alone, so the table never reaches a pipe.

For the fact alone, ask with `--brief`. The model writes a sentence or two
and nothing else, and ish prints it as plain text with no citations, which
suits a script or a shell prompt:

```sh
ish ask --brief "how long is the watchdog period while streaming" docs/
```

Ask again without `--brief` for the sources. A brief answer costs about a
third of the output tokens and half the time. The table of
[a whole tree](#ask-what-a-tree-holds) stays above a brief answer.

### Act on an answer

`--copy` puts the Markdown of the answer on the clipboard, the same text
that a pipe gets. The copy goes to the terminal as an OSC 52 escape
sequence. The terminal sets its own clipboard, so a copy works over SSH
too. When stdout is a pipe, the sequence goes to the terminal of the
process, and the pipe gets the Markdown alone. With no terminal, ish says
so in one line on stderr and exits as usual. ish copies at most 100 KB
of the sequence, about 75 KB of Markdown, because a terminal drops a
longer one with no word. A longer answer gets one line that says so, and
no copy.

Most terminals accept OSC 52. In tmux, set `set-clipboard on`. GNU
screen does not pass the sequence on to the terminal, so a copy in
screen does not reach the clipboard. On Windows, Windows Terminal
accepts it, and the older console window does not.

```sh
ish ask --copy "how is the watchdog configured" docs/
```

With `ask_actions = true`, or `--ask-actions`, a terminal waits for one
key after the answer:

```text
↵ done · c chat · o N open source N · y copy
```

- `c` goes on with the answer in `ish chat --continue`. With
  `keep_chats` off, no chat can go on, and `c` says so in one line.
- `o` and the number of a source opens that source. With fewer than 10
  sources, one digit is enough. With more, Enter ends the number.
- `y` copies the answer, as `--copy` does.
- Enter, or any other key, ends the wait. Ctrl-Z ends it too, as any
  other key does. Ctrl-C ends it with exit 130.

A source opens by one rule in each interface of ish: the chat, `o N`,
`/open N`, the window, and the picker and the links of an answer in Neovim. A text
file, such as source code, opens whole in the editor, at the line of the
source. On a terminal, `$VISUAL` or `$EDITOR` opens it first, in that
terminal, and ish waits until it ends. The `editor` setting serves on a
terminal when neither is set. The option `--editor` of `ish ask` and
`ish chat` wins over both. The window uses the `editor` setting first. A document that
is not text, such as a PDF, Word, PowerPoint, or Excel file, opens in
the program that the system gives it, in every interface: `xdg-open` on
Linux, `open` on macOS. The language of the source decides, so a large
document that ish reads as one chunk opens there too. On a terminal with
no editor, ish names what to set, and shows the link of the
source after an answer. The window has no terminal for `$EDITOR`, so set
`editor` for it, such as `code -g {file}:{line}`. With no `editor`
setting, the window opens a text file with Notepad on Windows, `open -t`
on macOS, and `xdg-open` on Linux. See [the window](#open-the-window).

A program that ends with an error in its first 1.5 seconds is a failed
start. The window, the chat, and `o N` then show the reason, the last
lines of what the program wrote to its standard error, and name the
`editor` setting. A default program that needs a terminal can fail this
way where no terminal opens. Set `editor` to a command that opens one,
such as `foot nvim +{line} {file}`. After a program starts, the window
says "Opened NAME with PROGRAM." An editor that stays open is not a
failure, and ish does not wait for it.

The original of a source can be a web page. So it is for a page of a
[Confluence wiki](configuration.md#confluence), and for a source of a
[package](extending.md) that says so. Such a source opens its page in the
browser of the desktop, in every interface, and no `editor` setting changes
that. The preview shows the text that ish read. On a machine with no
desktop, such as over ssh, ish shows the address of the page, so that you
can open it yourself.

A file of a tree of a git or Subversion repository, or of the tree of
an ish server, has no file on this machine. It opens whole from a
private copy, at the line of the source. Only you can read the copy,
which sits under the run-time directory. ish reads a file of git or
Subversion at the version that the index holds, so the lines of the
source are where the answer read them. A server gives the file through
its `read_file` tool. A file on the disk of the server comes as it is
now. The window and the chat of the terminal read the file on a thread,
say so, and keep working while it reads. The copy holds the lines of
the source alone, and ish says why in one line, in these cases:

- The file holds more than 4 MiB.
- The file cannot be read, or it is not text.
- The server runs an older ish, which has no `read_file` tool.
- The index of the server holds no chunk of the file, or the file is a
  link out of the trees that the server reads.

A PDF, Word, PowerPoint, or Excel file of such a tree opens as the text
of the source, in a `.txt` copy.

After `o` and `y`, the line waits again. The line of the keys stands for
the `Follow up:` line, because `c` goes on at once. When the wait ends
with no chat, the `Follow up:` line shows then. The option is off by
default, because a command that waits for a key surprises a script or a
habit. ish never waits when stdin, stdout, or stderr is not a terminal,
with `--brief`, or when the answer fails. `ish remote ask` takes the same
`--copy` and `ask_actions`, and `c` goes on in `ish remote chat
--continue`.

### Chat about the files

`ish chat` is a conversation about a tree. Each question gets a reply
from the chunks a search finds, as `ish ask` does, with a citation for
each claim.

The chat starts at once on what the index holds, as the picker does. The
[ish daemon](indexing.md#keep-the-index-current) refreshes the index behind it. On
a terminal, the status line
shows each step of the refresh. The line mode writes the step on
stderr while no reply runs, unless you type the questions at a
terminal. A piped chat starts at once too, and answers from the stored
index. A reply to a question asked before the refresh ends says that it
reads the index as it was before the refresh. When the refresh read or
embedded a file, the chat says "The index is up to date." at its end.
When the refresh fails, each reply says why, and how old the index is. The
daemon tries again later. A model that does not load says
"Could not load the model" apart. When the index is not current after the refresh,
the chat [says how old it is](indexing.md#how-old-an-index-is). To leave the chat
does not end the refresh. A chat of a tree with no index says so, as a search
does. See [A tree with no index](#a-tree-with-no-index).

On a terminal, the chat fills the screen. It fits a terminal of 80
columns. From the top, it shows:

- A status line: the open tree, the first question of the chat, the step
  of the refresh of the index while it runs, the place the chat reads
  (this machine, or the host of the server), and the model.
- The Chat box: each question after `you`, and each reply after `ish`.
  Each citation `[n]` of a reply shows in the accent color. Below a reply,
  one line says what it took. A click on `copy answer` copies that reply.
  `copy answer` stands at the end of the line, or below it when both do not
  fit.
- The Sources box: the sources of each reply under its question, each with
  its number, its name, its path and lines, and what it holds, such as
  `code` or `doc`. The short list takes a fifth of the rows of the
  terminal, and at least three. A new reply marks its first source.
  `ctrl+s` makes the list taller and shows the text of the marked source
  below it. `ctrl+s` again makes it short. A kept chat lists the
  sources each answer cited, and shows their lines read again, as the
  Chat view of the window does.
- The Ask box: the question field. Its border names the filters of the
  chat. A small field shows one line of the question, and its border names
  that line when there are more. `ctrl+g` makes the field large. It then
  takes about 40 % of the window and wraps its lines. A short window keeps
  the field small, so the answer has room. While the list of the commands
  shows, the field gives rows to it. The size stays until you change it, or
  until the chat ends.
- A key bar. In a narrow window, it leaves out the least important keys.
  While the list of sources has the focus, it says `↵ open`, because Enter
  opens the marked source there.

At 120 columns and more, the sources stand beside the chat, at half the
width. The list starts tall, and the text of the marked source always
shows below it.

Click a key in the key bar, or a key on the border of a box, to run it. The
question keeps the focus. The box that has the focus has a colored border.

Click a source to show its text, and double click it to open it. Click a
citation `[n]` of a reply to go to that source of that reply. The mouse
wheel scrolls each box. To resize the boxes, drag the border between two
of them, or use alt and an arrow. A size that you set stays when you go to
another tree or to the server with `ctrl+r`.

While an answer runs, the box of the question says `esc stop`, and Esc or
ctrl+c stops the answer. The model ends at once, so it costs nothing more.
The part of the answer that shows stays on the screen, above the text
`Stopped. /retry asks it again.`. The stopped answer is no part of the chat:
no later question reads it, and the kept chat does not hold it. When
`/retry`, `/edit`, or `/more` is stopped, the last answer stays. A question
or a command sent while an answer runs stays in the field.

When an answer comes, its question goes to the top of the chat, so you read
the answer from its first line. A short answer shows whole. The chat keeps
its place when you scroll up, and follows the end again when you go there.

A reply lists no sources of its own, at any width. The Sources box lists
them, for a new reply and for a reply of a kept chat. When the documents do
not answer the question, the box lists what the model read under
`Closest sources`. They have no number, because the reply cites none of
them, and they open as any other source does.

An empty chat names what it reads, and how to find the commands and the
keys. In a tree with no index, it shows the text of
[A tree with no index](#a-tree-with-no-index).

An answer that failed shows the reason in the color of an error. The line
`/retry asks it again.` stands below it. Below a `/more` that failed, the line
is `/more asks for the full answer again.`. With no language model set, the
reply names the settings that choose one, and no command.

| key | what it does |
|---|---|
| Enter | ask the question of the field, or run `/more`, a command of [Steer a question](#steer-a-question), `/new`, `/chats`, `/resume N`, or `/quit` (also `:q`) |
| Esc | cancel `/edit`, and keep the last question, or stop the answer that runs. Esc never ends the chat. With nothing to cancel or stop, a notice names the key that quits: `q` in the normal mode of the keymap `vim`, and ctrl+q otherwise |
| ctrl+g | make the question field large, or small again. Enter sends the question in both sizes |
| `\` then Enter, alt+Enter, Shift+Enter | a new line in the question. The backslash works in every terminal, at the end of a line. For Shift+Enter in tmux, see below |
| up, down | move between the lines of the question. While the list of the commands shows, move in that list |
| PageUp, PageDown | scroll the chat a page. In a question of several lines, go to its first or last line first. In a large question field, move in the question |
| Tab | go to the replies, then to the list of sources, then back to the question. While the filters show, they come before the sources |
| a letter | on the replies, the sources, or the filters: go back to the question, and type the letter there. Space ticks a filter. The normal mode of the keymap `vim` keeps its keys |
| Enter on the list of sources | open the marked source, as ctrl+o does |
| ctrl+j, ctrl+k | mark the next or the previous source |
| ctrl+y | copy `path:line` of the marked source, in every keymap. `/copy` copies the last answer, and so does `yy` of the normal mode |
| ctrl+o | open the marked source as `/open N` does: `$VISUAL` or `$EDITOR`, or else the `editor` setting, at its first line, in this terminal. A PDF, Word, PowerPoint, or Excel file opens in its own program |
| ctrl+s | make the list of sources taller and show the marked source, or short again |
| ctrl+f | show the Type and Label filters, or hide them |
| ctrl+l | list the chats kept of this tree, the pinned ones first. In the list, Enter opens the marked chat, `p` pins a chat or unpins it, and `d` deletes it after `y` confirms. The arrows, or `j` and `k`, mark a chat, and Esc closes the list. With no chat kept, the chat says so, as `/chats` does |
| ctrl+r | list the trees and the server, to open another one. See [Go to another tree or the server](#go-to-another-tree-or-the-server) |
| ctrl+p | go to the search. See [Go from the chat to the search and back](#go-from-the-chat-to-the-search-and-back) |
| alt+left, alt+right | give the sources less or more room, beside the chat or below it |
| alt+up, alt+down | make the list of sources shorter or taller |
| drag a border | resize the boxes on each side of it |
| click, double click | show a source of the list, or open it. A click on `[n]` in a reply shows that source |
| ctrl+n | start the chat again |
| ctrl+t | the next theme, as in the picker |
| alt+j, alt+k, wheel | move the view of the marked source down or up |
| drag, ctrl+c | select a part of the marked source with the mouse, and copy it. See [Copy a part of the preview](#copy-a-part-of-the-preview) |
| F1, ctrl+/ | list the keys under headings, over the window. F1, Esc, `q`, any other key, and a click outside the list close it. A list that is longer than the terminal scrolls with the arrows |
| F2 | the settings, as in the picker. See [Change the settings of the picker and the chat](#change-the-settings-of-the-picker-and-the-chat) |
| ctrl+c | stop the answer that runs. With none, end the chat |
| ctrl+q | end the chat |

Esc on the list of sources or the filters gives the focus back to the
question. With the keymap `vim` the chat has a normal mode too. See
[Use the keys of Vim](#use-the-keys-of-vim).

To write a question of several lines, type a backslash at the end of the
line and press Enter. The backslash becomes a new line. alt+Enter writes
a new line too, unless the terminal or the desktop keeps that key for
itself. Shift+Enter writes one only in a terminal that has the kitty
keyboard protocol. Another terminal sends it as Enter, which sends the
question. A paste keeps the line breaks inside it, and drops the ones at
its end.

tmux sends Shift+Enter as Enter too, until its configuration holds these
lines. Put the `TERM` of your terminal outside tmux in the place of
`xterm-ghostty`. Load the configuration, then detach from tmux and attach
again.

```
set -s escape-time 10
set -s extended-keys always
set -sq extended-keys-format csi-u
set -as terminal-features ',xterm-ghostty:extkeys'
```

With `always`, a program that does not know the key can show some odd
characters for Shift+Enter, such as the prompt of a shell. tmux before 3.5
has no `extended-keys-format`, and `-q` lets it skip that line.

A terminal sends alt+Enter as Escape and Enter, so Escape and a quick Enter
read as alt+Enter. tmux holds Escape for 500 ms by default and then sends
both at once. With `escape-time 10` only an Enter within a tenth of a
second counts. This matters most with the keymap `vim`, where Escape goes to
the normal mode.

On macOS the alt keys need "Option as Meta" in the terminal: "Use
Option as Meta key" in Terminal, or "Esc+" for the Option key in iTerm2.
Without it, the terminal types a character such as `∆` for alt+j.

A reply is the full answer, as `/more` gives it. The Type and Label
filters offer what the tree holds. A `--type` or `--label` of the line
starts ticked, and the heading of the filters names what is ticked.
Untick it, and the next question asks without it.

When the input or the output is not a terminal, the chat reads one
question a line, and writes each reply with its sources:

```text
$ ish chat docs/
ish> how is the watchdog configured
The watchdog period is set in WDT_CTRL. [1]

 1 spec/watchdog.adoc:40-62

ish> and its reset value?
```

A reply is short, with its `[n]` markers and one numbered line for each
source. `ish chat --full` replies with the full answer. A reply is
Markdown. A terminal shows it rendered, and a pipe gets the Markdown.
`--no-render`, or `render = false`, shows the Markdown on a terminal too.
A full reply shows on a terminal as the model writes it, as an answer
of `ish ask` does.
With color, a question turns grey once it is sent, and so do the
sources. Each marker and each source is a link that opens the file at
its lines, in a terminal that follows links. In the line mode:

| command | what it does |
|---|---|
| `/more` | the full answer of the last question, from the chunks it read, with no new search |
| `/about`, `/about NAME` | [what the owner says of the tree](#read-what-the-owner-says-of-a-tree), or of one part of it, with the chunks that pass the filters. The chat on a terminal and the window take it too |
| `/sources` | the chunks the last answer read |
| `/open N` | open source N of the last reply as `o N` after an answer of `ish ask` does: `$VISUAL` or `$EDITOR`, or else the `editor` setting, at its first line, or else show its link. A source of a server, or of a tree of a git or Subversion repository, opens as a copy of its whole file, in a file only you can read under the run-time directory |
| `/copy` | copy the last answer, as `ish ask --copy` does. The chat of the terminal takes it too |
| `/new` | forget the chat so far, and keep the model and the filters |
| `/chats` | the chats kept of this tree, the pinned ones first, then the one updated last first, each under its title. A pinned chat says `pinned` before its title |
| `/resume N` | show chat N of `/chats` again, and go on with it |
| `/tree` | the trees of this machine and the server, one a line |
| `/tree PATH`, `/server` | open the tree at `PATH`, or read the server. `/server NAME` reads the server `NAME`. See [Go to another tree or the server](#go-to-another-tree-or-the-server) |
| `/search` | go to the search, in the chat of a terminal alone. The line mode says how to start one. See [Go from the chat to the search and back](#go-from-the-chat-to-the-search-and-back) |
| `/quit` | end the chat, as Ctrl-D does |

On a terminal, Tab finishes a command, and the arrow keys reach the
questions asked before.

In the chat on a terminal, and in the Chat view of `ish gui`, a `/` at
the start of the question lists the commands, each with what it takes
and what it does. Typing narrows the list. The arrow keys move in it.
Tab takes the marked command into the field. Enter on a part of a
name, or on a `/` alone, finishes the name and runs nothing, because a
command can cost a model call. Enter runs a command when you wrote its
whole name, or when you chose it with the arrow keys and it needs
nothing more. Esc closes the list. After
`/model`, `/type`, or `/label` and a space, the list offers the models
you may choose, or the types or labels the tree holds. No value is
marked at first, so Enter runs `/model` alone, which names the
choices. Under the keymap `vim`, Esc closes the list first, and the
field stays in the insert mode. The normal mode shows no list.

#### Go from the chat to the search and back

`ctrl+p` or `/search` in the chat of the terminal opens the search, on the
tree or the server of the chat. When the chat began in the picker, the
picker shows its query, its list, and the marked result again at once. A
chat of `ish chat` or `ish remote chat` opens the search with an empty
query. The index stays open and refreshes once, for both windows. The theme
and each option that you change with F2 go along. The filters of
`ish remote chat`, such as `--type code`, start the query of its search as
`type:code`, so you can change them there. A folder with a space in its name
stays behind, because a query cannot hold it.

With no words in the query, `ctrl+l` or `alt+enter` goes back to the chat
that you left, with its replies and its draft. It asks no model. The key bar
of the search says `^l chat` then.

A question from the search is a new subject, so with words in the query
`ctrl+l` starts a new chat. The new chat keeps the model and the filters of
the last one, as `/new` does. A pin does not come back. The chat before it is
in the kept chats. `ctrl+l` in the chat lists them, and Enter goes on with
one. A question that you wrote and did not send is in
the field of the next chat. A command, and a question under `/edit`, stay
behind.

While an answer runs, the first `ctrl+p` or `/search` says so and stops
nothing. Read the notice, then press again within 5 seconds to stop the
answer and go to the search. A press that comes less than a second after the
last one does nothing, so a held key or a double click stops no answer. With `keep_chats = false`, no chat is kept, so ish asks once before it
leaves a chat that holds an answer.

The end of the chat ends the program, also when the chat began in the picker.
A few terminals keep `ctrl+p` for a command of their own. `/search`
works in each of them.

#### Go to another tree or the server

`ctrl+r` in the chat of the terminal and in the picker opens a list of
the places you can read. The open one is marked:

```text
app               This machine · ~/src · open
old-tree          This machine · ~/tmp · Folder is gone
ish.example.com   Team server · signed in as sam until 2026-05-01 09:00
```

The list holds the open tree, the 8 trees you opened last with this
list, with `/tree`, or in `ish gui`, and the trees of `watch_trees`. The
server comes last, when `remote` in your user config file or `ISH_REMOTE`
names one. With [several
servers](#give-each-server-a-name), each one has a row with its name.

| key | in the list |
|---|---|
| up, down, `j`, `k`, `ctrl+j`, `ctrl+k` | mark a place |
| Enter | open the marked place |
| `ctrl+r` | go to the other side at once: from a tree to the server, or back to the tree |
| Esc, `q` | close the list |

In a chat, `/tree PATH` opens the tree at `PATH`, `/tree` alone shows
the list, and `/server` reads the server. With several servers,
`/server NAME` reads one of them, and `ctrl+r` in the list goes back to
the one you read last. The line mode has the three commands too.

ish opens the new place while the old one stays on the screen, and the
status line says `opening NAME…` or `connecting to HOST…`. Esc stops the
wait, and so does a question that you send in the chat. When a place does
not open, a notice says why, and the old place stays as it is. A place
opens with the settings of its own config files, and the options of the
command line go over them. A tree with no index opens and says so. ish
builds no index for it.

The text you typed, the theme, and the sizes of the boxes go with you.
Each place keeps its own chat, its Type and Label filters, its `/under`,
and its `/model` until you quit. A pin does not come back. A chat that
is not kept ends when you leave its place, so the chat asks first. That
is so with `keep_chats = false`, and when ish could not write the chat to
the disk. During a reply, the chat stays where it is. Wait for the reply
to finish.

On the server, the host shows in another color, and so does the border
of the field. The picker searches the server and asks nothing before you
type a word. A server that needs a sign-in gets no request without one.
The notice names `ish remote login`. Run it in another terminal, and then
choose the server again.

#### Steer a question

These commands work the same in the line mode, in the chat on a
terminal, and in the Chat view of `ish gui`:

| command | what it does |
|---|---|
| `/retry` | ask the last question again, with a new search. The new turn takes the place of the last turn |
| `/edit` | put the last question in the field to change it. Enter asks it in place of the last turn. Esc or an empty line cancels, and the last turn stays |
| `/model NAME` | answer the next questions with model `NAME`. `/model` alone names the model in use and the choices |
| `/type KIND` | search only chunks of `KIND`, such as `code`, `doc`, or `test`. `/type` alone clears it |
| `/label NAME` | search only files with label `NAME`. `/label -NAME` leaves those files out. `/label` alone clears it |
| `/under PATH` | search only at or under the directory `PATH`, or several joined by commas. `/under` alone clears it |

#### Keep and reuse a chat

These commands work the same in the line mode, in the chat on a
terminal, and in the Chat view of `ish gui`:

| command | what it does |
|---|---|
| `/pin N` | each next answer reads source `N` of the last answer, whatever the search finds. `/pin` alone names the pins |
| `/unpin` | the search alone chooses what each answer reads again |
| `/why` | why the last answer read each source: its number, the score of its search, the slot that offered it, and the rerank model that chose it |
| `/fork N` | go on with a new chat that keeps turns 1 to `N` of this one. `/fork` alone keeps every turn |
| `/export [md\|json] [PATH]` | write the chat to a file, Markdown by default |

Source `N` is the source that the last reply marks `[N]`, as for
`/open N`. A chat pins at most 3 sources. A pin is a place in a file,
not its text: each answer reads the text again, and a pin reads first,
inside the budget of the answer. When a pin does not fit the budget, or
its text cannot be read, the line below the reply says so, such as
`1 pinned not read`. The prompt of the line mode, the heading of the
filters, and the line below the filters of the window count the pins,
such as `ish type:doc 1 pinned>`. The pins last while the chat runs, as
the filters do, and a kept chat keeps no pin.

`/pin` and `/why` need an answer of the chat itself. After `/fork` or
`/resume`, the kept turns keep where their sources are, not the
sources, so ask a question first, and the chat says so.

The slot of `/why` says what offered a source to the answer: `doc`,
`test`, or `code` for the best of that type, `overall` for the best of
every type, `pinned`, `cited before` for a source of the last answer
that no search found now, `follow-up search`, `read before` for a
source that `/more` read again, `looked up` for lines the model
read in a file by their path, `front page` for the README of a part of
[a whole tree](#ask-what-a-tree-holds), or `exact name` for the lines around
a name of the question, which [a server](#ask-a-server) found. `chosen by` names the rerank model only
for a source it chose. A source it passed over, which a follow-up
search found again, shows the slot and the score of that search. A
rerank model gives no reason for its choice, so `/why` says so, and
shows the score and the slot. `/why` asks no model.

`/fork N` keeps the new chat among the kept chats, with the title of
the chat and `(fork)` after it, once. The chat goes on with the new
chat, as `/resume` does, and the chat it came from stays as it was.

`/export` writes what a kept chat holds: each question, its answer, and
the path and lines of each source. It writes no text of a source. With
no path, it writes a file named ish-chat and the date and the time in
the `exports` folder of the data directory of the user, out of the
tree, and says where. A relative path starts at the working directory.
A folder gets a file named by the time. The first word is the form
only when it is `md` or `json`, so `/export my notes.md` writes the
file `my notes.md`. With no form word, a path that ends in `.json` gets
JSON, a path with no suffix or `.md` gets Markdown, and another suffix
is refused. Only you can read the file. `/export` never writes over a
file that is there: it says so, and you name another path.

The choices of `/model` are the models the settings name for the
backend: `answer_model`, and `rerank_model` when it is set or the
backend has a default, such as `sonnet` and `haiku` for `claude-cli`. A
name that is not a choice is refused in one line. `/model` never
changes the backend, so a text goes to no place that the settings do
not send it already. Each reply shows what it took below it in one
line, as `ish ask` shows it: the time, the model, the chunks read, and
the cost. `--timing`, or `timing = true`, shows the table instead.

The filter words read as in a query. `/type code test` searches for
either type, and `/label hwe sys` for files with both labels.
`/label hwe -old` searches the files with the label `hwe` that are not `old`. A filter
word in a question still wins over the filter of the chat. The prompt
of the line mode shows the filters, such as `ish type:doc>`. The chat
on a terminal ticks a type or a label in its Type and Label lists and
names each filter on the heading. The Label list also shows a label that is
left out, such as `-old`, and you can untick it there. A value that names a filter, such as
`/type lang:cpp`, is refused: give the value alone.

A `--type`, `--label`, or `--under` of the line, or a `type`, `label`,
or `under` of a config file, starts as a filter of the chat. So the
command alone clears it, and the prompt or the heading names it.

In the Chat view of `ish gui`, `/type` and `/label` set the Type and
Label filters of the window. The Search view shares them, and the
window keeps them for its next start. `/under` and `/model` last while
the chat runs, as in the other chats. The line below the filters names
each filter of the chat.

Except for the Type and Label of the window, the model and the filters
last while the chat runs. A kept chat keeps neither, so a chat that
goes on with it starts with the model of the settings. `/resume N` in
a chat that runs keeps the model and the filters of that chat. After
`/retry` or `/edit`, the kept chat holds the new turn in place of the
last one. Both need an answer of the chat itself, so in a chat that
goes on with a kept one, ask a question first. Each `/retry` and
`/edit` starts a new session of the model, so it pays the cache write
of a first question.

When the answer to a question fails, `/retry` asks that question again
as a new turn, and `/edit` puts that question in the field. The turn
before it stays. When the answer to a question that you changed with `/edit`
fails, the last answer stays. `/retry` then asks the changed question in place
of the last turn.

To go on with the last chat of the tree, start the chat with
`--continue`. The chat shows the kept answer again and asks no model.
The kept answer shows its sources as paths and lines, with no links.
The next question reads the kept turns as history, as `/resume N` does.
`/more` needs an answer of the chat itself, so ask a question first.
An answer of `ish ask` is a kept chat too, so a follow-up question can
come after it:

```sh
ish ask "how is the watchdog configured" docs/
ish chat --continue docs/
```

`ish remote chat --continue` goes on with the last chat of the server,
an answer of `ish remote ask` too. When no chat is kept, or when
`keep_chats` is off, the chat says so in one line and starts empty.

When you leave a chat that kept a question, on a terminal, the chat
writes the command that goes on with it later, for example
`Continue later: ish chat --continue docs/`. The command names the
path, the `--url` of the server, and the `-c` config file of the line
that started the chat.

### Kept chats

ish keeps each chat on this machine, so you can read it again and go on
with it: the chat of the terminal, the line chat, the Chat view of the
window, and the Chat view of VS Code. ish also keeps each answer of
`ish ask` and `ish remote ask` as a chat of one question. This includes
a question from Neovim or VS Code, because the editors run `ish ask`.
Such an answer counts against the limit below, and `--continue` can go
on with it. On a terminal, `ish ask` shows the command that goes on
with it, for example `Follow up: ish chat --continue`. The command names
the path, the `--url` of the server, and the `-c` config file of the
line that asked. A chat holds each question, its
answer, and the path and lines of each source it cited. It holds no text
of a source. A chat of a server is kept on this machine too, never on
the server.

A kept chat has a short title. After the first answer of a chat, the
rerank model writes it in one more call, with the instruction
`title.md`, which `prompt_dir` can replace. The rerank model is
`rerank_model`, or the default of the backend when it has one, such as
`haiku` for `claude-cli`. The call runs on a thread of its own, so the
reply never waits for it, and the title joins the kept chat when it
comes, with each turn that the chat kept meanwhile. The chat on a
terminal and the window show it at once. When ish ends with a title on
its way, it says so on stderr and waits up to 10 seconds for it, so
the model stops and leaves nothing behind. Ctrl-C ends the wait.
`chat_titles = false` turns the titles off, and
so does
`rerank_model = "none"`. With no title, or when the call fails, the
first question names the chat. `/chats`, the list of `ctrl+l`, the
kept chats of the window, the history of VS Code, and the `chats` tool
show the title. A chat that an earlier release kept has no title, and
its first question names it. An earlier release reads a chat that this
release kept, and ignores its title.

ish keeps the last 200 chats, for 90 days, in the data directory of the
user, as `chats/` beside the indexes. Only you can read the files. A
chat goes on with the history it had: the next question reads it as the
chat read it when it ran, and it keeps the turns from before with the
new ones. Turn it off with `keep_chats = false`.

In the window, the Chat view lists the kept chats at its left.
In VS Code, the history command of the Chat view lists the chats ish
kept of the tree, also those of an earlier window. An agent reads them
through the `chats` tool of `ish mcp`, and goes on with one by its id.

Pin a chat to keep it. A pinned chat lists first, and ish never drops
it for its age or its count, so it does not count against the 200.
Delete a chat to remove its file from this machine. Each front end asks
before it deletes, because nothing brings the chat back. When you
delete the chat that is open, a new chat starts in its place. In the
chat of the terminal, `ctrl+l` lists the chats, and `p` and `d` pin and
delete one. In the window, the menu of a kept chat does it. In VS Code,
the buttons of a row of the history do it. An agent does it through the
`action` of the `chats` tool. To pin a chat is not `/pin N`, which pins a
source of an answer. A chat that an earlier release kept is not pinned.
An earlier release reads a pinned chat, and ignores the pin.

When you unpin a chat, it counts as updated at that time. It lists first
of the chats that are not pinned, ish keeps it for 90 days more, so an
unpin never removes an old chat at once, and `--continue` goes on with
it until a new question updates another chat.

A delete does not reach a chat that another running front end holds
open, such as a second window or an `ish mcp` of an editor. That front
end writes the chat back with its next turn.

ish 0.21.0 and earlier drop a pinned chat past the 200 newest or past
90 days, and a turn or a title of such a release clears the pin. An
`ish mcp` of an editor can run for days. After you update ish, restart
every ish that runs on the machine, `ish mcp` too, so no earlier release
writes a chat.

The chat keeps what was asked and answered while it runs, so a follow-up
can say "it" and "that register". The model reads that history as context
for the question, under a heading that says it is no source: a claim still
needs a chunk. For a follow-up, the rerank model writes one search query
from the history, such as "LDAP sign-in on the server" for "cool, what
about ldap?", and the chat names it on a line of its own. Without a
rerank model the model of the answer writes it. When no model can write
it, the follow-up is searched alone and together with the question before
it. The chunks the last answer cited are offered again beside the
results. Past about 4,000 tokens, the history keeps the recent turns
whole and only the questions of the older ones. No model summarizes it, so
the history holds nothing that no answer said.

The history holds only the parts of each answer that cite a source, so
the model never reads back a claim that no chunk made. It stays in memory,
and the chat writes none of it to disk. In the line chat, Ctrl-C during
a reply stops that reply, and the chat goes on. Ctrl-C at the prompt ends
the chat with the exit code 130. In the chat window, Ctrl-C copies the
selected text when text is selected. With no text selected, Ctrl-C stops
the answer that runs, and with no answer it ends the chat with 130. Ctrl-Q or `/quit` ends it with 0. `ish remote chat`
chats about the tree of a server the same way: the server returns chunks, and the answers and the model stay on
this machine. The server gets the searches, so it sees each query the
model wrote, as it sees any query, and never an answer.

`ish remote chat --label specs` sends the label with every question,
and `--lang`, `--under`, and `--type` work the same way. A follow-up
searches for a query the model writes, which holds no filter word, so a
filter of the line is how a chat stays in one place. A filter word in a
question still wins over it.

### Ask a server

`ish remote` reads an `ish mcp --http` server, not a tree on this machine.
Name the server with `--url`, with `ISH_REMOTE`, or with `remote` in your
user config file, in that order, and put its token in `ISH_MCP_TOKEN`:

```sh
export ISH_REMOTE="https://docs.example.com/mcp"
export ISH_MCP_TOKEN="<the token of the server>"
ish remote search "watchdog period"
ish remote ask "how is the watchdog configured"
ish remote ask --brief "how long is the watchdog period"
ish remote list labels
```

A config file in a tree does not name a server. ish ignores its `remote`,
and `ish remote` prints a warning that names the file, because a tree you
cloned would choose where your token goes. A file you name with `--config` may name
one.

#### Give each server a name

When you use more than one server, give each one a name in your user
config file, `~/.config/ish/config.toml`:

```toml
[remotes]
lab = "https://lab.example.com/mcp"
docs = "https://docs.example.com/mcp"
```

The name goes first on the line, or in the place of a URL:

```sh
ish remote lab login
ish remote lab search "watchdog period"
ish remote search "watchdog period" --url docs
```

- With one server, no line needs a name. `ish remote search` reads it.
- With several, a line with no name reads no server. It names the ones you
  can choose.
- `remote = "lab"` in the user config file, or `ISH_REMOTE=lab`, chooses the
  server of a line with no name.
- A search reads one server at a time.

Each named server has a login of its own. A token of the environment goes in
`ISH_MCP_TOKEN_LAB` for the server `lab`, and in `ISH_MCP_TOKEN_MY_LAB` for
`my-lab`. ish never sends `ISH_MCP_TOKEN` to a server with a name, so no
server gets the token of another.

A name holds letters, digits, `_`, `.`, and `-`. It cannot be a command of
`ish remote`, or one of `auto`, `here`, `server`, `local`, and `remote`.

#### The token

The token is the one secret, and it goes in the environment. ish refuses
a URL that holds a user name or a password, because the URL names the
server in each error and on stderr.

#### Sign in

A server that offers a sign-in gives a login token in place of a shared
one:

```sh
export ISH_REMOTE="https://docs.example.com/mcp"
ish remote login
ish remote search "watchdog period"
ish remote logout
```

`ish remote login` asks for your user name and your password. The
password does not show as you type. `--user NAME` gives the name, and
`--method NAME` picks a method when the server offers more than one. The
password goes to the server in the body of one request, and ish keeps it
nowhere. ish sends no password over plain http to another machine.

The server sends back a login token that lasts 30 days, or what its
operator sets. ish keeps it in `~/.config/ish/logins.json`, one token for
each server URL, in a file only you can read. ish refuses the file when
other users can read it, and names the file. Every command of `ish
remote` sends the login token when `ISH_MCP_TOKEN` is not set. When the
token expires, or the operator ends it, ish says to run `ish remote login`
again. `ish remote logout` deletes the token of the server.

`ish remote search` prints the result lines of the server. `--limit` and
`--format` travel with the query. A server older than `--format text`
prints plain lines for it.

For `ish remote ask`, the server searches its own tree and returns the
chunks with their text. The language model of this machine picks the chunks
and writes the answer, so this machine needs no index and the server runs
no model. Choose the model on this machine, as for a local answer. With
`--ask-turns N`, the model can search the server again before it answers.

A question can name a register, a macro, or a function, such as `PUMP_MAX`. The
server then also looks for that name as its [`grep` tool](clients.md#serve-over-http)
does, and sends the lines around it beside the chunks. So an answer can read a
generated table that the server keeps out of its index with
[`grepable`](configuration.md#leave-tables-out-and-let-the-model-grep-them). ish does
this for at most three names of a question, and for each new name that the model
searches for. A chat with the server does the same. A name has an underscore, as
`PUMP_MAX`, a capital inside the word, as `setSpeed`, or capitals and a digit, as
`RAW12`. An abbreviation such as `HTTP` is no name here, because too many files hold
one. The server reads files for about 5 seconds at most. When it runs out of time, the
answer goes on with what it found. A server of 0.35.0 or before sends no such lines.

The filter words in the query travel to the server, and so do the `--lang`,
`--under`, `--type`, and `--label` flags of the line. A filter from the environment or
from a config file of this machine stays here, and so does a path: the
server searches its own tree, and `ish remote` takes no path. The exit
codes are the same as for a local answer.

The table on stderr shows the stages of this machine. The last line names
the version of ish here, the version of the server, and its host:

```text
ish 0.9.4 · server 0.9.4 at docs.example.com
```

The links in the answer are the ones the server makes. Set `link_base` on
the server, so they point at a published tree rather than at its disk. When
that tree is behind the same token, the [Neovim link
opener](clients.md#use-from-neovim) sends `ISH_MCP_TOKEN` with each fetch.
Set `ISH_REMOTE` to the URL, rather than `--url` or a name, so the opener
knows the server.

For an agent or an editor, `ish remote mcp` serves the same search and
answer on stdio, with the other tools that read the server. See [Give an agent the tree of a
server](clients.md#give-an-agent-the-tree-of-a-server).

Every line without the word `remote` reads the tree on this machine, with
`ISH_REMOTE` set or not. One exception stays for one release: `--remote URL`
with `--ask` or `--brief`, on a line with no command, asks that server and
prints a warning that names `ish remote ask`.

Answers are off until you choose a model. See
[Answer questions](configuration.md#answer-questions). A plain search never
builds a language model and sends no text anywhere.

## Options

A flag that decides what an index holds, such as `--exclude` or `--model`,
changes no stored index. It counts with `--no-cache` and for `ish list`. For a
stored index, set the option in
[a config file](configuration.md#options-that-decide-what-an-index-holds).

| Flag | Purpose |
|---|---|
| `-i`, `--interactive` | Run the TUI picker |
| `-c`, `--config PATH` | Read the options from this file, not from the search upward |
| `--embedder {llama.cpp,ollama,st}` | Select the embedding backend (default: ollama) |
| `-v`, `-vv` | Increase log detail |
| `--color WHEN` | Color the logs, the timing table, and a rendered answer: `auto` (a terminal, unless `NO_COLOR` is set), `always`, or `never` |
| `--render`, `--no-render` | Render an answer of `ish ask` or `ish chat` on a terminal (default: on). A pipe always gets the Markdown |
| `--render-theme NAME` | Theme of a rendered answer: `quiet`, `accent`, `glow`, or `rich` (default: `quiet`) |
| `--source-list {compact,full}` | Sources of a rendered answer of `ish ask`: one line for each file, or each source on lines of its own (default: `compact`) |
| `--timing`, `--no-timing` | Show the table of time and tokens, and the version, under a rendered answer of `ish ask`. A pipe of `ish ask` always gets the table. Each reply of `ish chat` shows a one-line summary, on a pipe too, and the table with this option (default: off) |
| `--limit N` | Maximum search results |
| `--ignore DIR ...` | Directory names to skip (default `.git .venv venv __pycache__`) |
| `--include REGEX ...` | Index only paths matching these patterns, anchored at the tree root |
| `--exclude REGEX ...` | Never index paths matching these patterns |
| `--git`, `--no-git` | Skip files git ignores (default: on) |
| `--unignore REGEX ...` | Index these paths although git ignores them, anchored at the tree root |
| `--sources NAME[:LABELS]=URL[=REV[=LINK]]\|NAME[:LABELS]=PATH ...` | Name the places every search reads: a tree on a Subversion or git server, with no checkout or clone, the pages of a Confluence wiki, or a directory here |
| `--grepable REGEX=HOLDS ...` | Keep these paths out of the index, and tell the answering model and an agent what they hold, so each can grep them |
| `--lang LANG ...` | Show results only from these languages |
| `--under REGEX` | Show results only from matching paths |
| `--type TYPE ...` | Show results only of these kinds: `code`, `doc`, `test`, `config` |
| `--label LABEL[,LABEL] ...` | Show results only from sources with these labels. `A,B` takes either, two values take both. `--label=-A` leaves out the sources with label `A`. A second `--label` adds to the first |
| `--type-patterns TYPE:REGEX ...` | Say what a path holds, overriding the built-in reading |
| `--encodings ENCODING ...` | Encodings to try, in order, for a source file that is not UTF-8, such as `cp1252 shift_jis` |
| `--max-chunks N` | Index a file that yields more chunks than this as one chunk (default 1000) |
| `--context-tokens N` | How many tokens the model reads of each chunk (default 2048) |
| `--model NAME` | Override the backend model |
| `--ollama-pull`, `--no-ollama-pull` | Pull the embedding model when the Ollama daemon does not have it (default: on) |
| `--refresh` | Do the work of `ish index` first. When the index stays as it is, warn and go on with what is stored. A line that only lists files then exits with 1. With no daemon, stop |
| `--here` | With `ish index` and `--refresh`, refresh in this process, and not in the [ish daemon](indexing.md#who-does-the-work). ish refuses it while a daemon answers that writes the same indexes |
| `--reindex` | Read every file again. A search finds the stored index until then. It also takes an index whose files a newer ish divided |
| `--forget` | Remove the stored index of every tree at or under the path, and stop. The vectors stay. ish refuses it for a path of `ish watch` |
| `--sweep` | Delete the vectors no index of the path's repository references, and stop |
| `--no-cache` | Index in memory only, leaving nothing on disk |
| `--tui-theme NAME` | Theme for the picker and the chat: `ish-paper`, `ish-ink`, or a theme of Textual (default: `ish-paper` or `ish-ink`, after the background of the terminal. See [Theme the picker](#theme-the-picker)) |
| `--tui-kind-style text\|nerd\|none` | How the picker shows the kind of a result (default `text`) |
| `--tui-kinds KIND=TAG ...` | The tag of a kind in the picker, such as `function=λ` |
| `--keymap standard\|vim` | Keys of the picker and the chat. `vim` adds a normal mode on Esc (default `standard`) |
| `--tui-keymap standard\|vim` | Keys of the picker and the chat alone, over `--keymap` (default: as `--keymap`) |
| `--tui-preview`, `--no-tui-preview` | Show the preview of the picker at the start (default: on) |
| `--tui-group auto\|grouped\|flat` | List the results of the picker grouped by file or flat at the start. `auto` groups them at 120 columns and more (default `auto`) |
| `--brief` | With `ish ask`, answer in a sentence or two, with no sources |
| `--copy` | With `ish ask` and `ish remote ask`, put the Markdown of the answer on the clipboard through OSC 52 |
| `--ask-actions`, `--no-ask-actions` | After an answer of `ish ask` on a terminal, wait for one key: chat, open a source, or copy (default: off) |
| `--ask`, `--brief` with no command | The spelling of `ish ask` and `ish ask --brief` before the commands. They work for one release and print a warning |
| `--language-model NAME` | Language model backend that writes answers: `anthropic`, `ollama`, `claude-cli` |
| `--answer-model MODEL` | Model that backend runs. Required, there is no default |
| `--allowed-language-models NAME ...` | Backends that may receive text. Empty allows none |
| `--rerank-model MODEL` | Model of the same backend that picks the chunks an answer reads |
| `--rerank-candidates N` | Chunks the rerank model chooses from (default 50) |
| `--ask-turns N` | Follow-up searches the model may ask for before it answers (default 0) |
| `--ask-chunks N` | Chunks an answer reads in full (default 10) |
| `--ask-chars N` | Characters of chunk text an answer may send, over every turn (default 60000) |
| `--ask-search-chunks N` | Chunks each follow-up search adds (default 5) |
| `--prompt-cache 5m\|1h\|off` | How long `claude-cli` keeps a prompt in its cache (default `5m`) |
| `--ask-read-usd USD` | What one call of `claude-cli` that reads the tree may cost (default 1.0) |
| `--ask-trace DIR` | Write one JSON file for each call of `claude-cli` there |
| `--ask-searches N` | Searches the model may ask for in one turn (default 3) |
| `--rerank-preview-chars N` | Characters of each chunk the rerank model reads (default 300) |
| `--check-context-chars N` | Characters of the source on each side of a quote that the check reads (default 400) |
| `--no-resume-turns` | Send every source on each turn of a `claude-cli` answer, and resume no session |
| `--autocompact N` | Tokens at which claude summarizes a session that ish resumes (default: claude's) |
| `--chat-autocompact N` | `--autocompact` of a chat, which keeps one session until it ends (default 100000) |
| `--chat-prompt-cache 5m\|1h\|off` | `--prompt-cache` of `ish chat` and `ish remote chat` (default `1h`) |
| `--chat-history-tokens N` | Tokens of the history of a chat that each answer reads (default 4000) |
| `--chat-query-tokens N` | Tokens of the history that the search of a follow-up reads (default 1000) |
| `--answer-effort LEVEL` | Effort of `claude-cli` for each turn of an answer: `low` to `max` (default: the model's) |
| `--rerank-effort LEVEL` | Effort of `claude-cli` for the rerank and the search of a follow-up |
| `--check-effort LEVEL` | Effort of `claude-cli` for the check of the claims |
| `--claude-fallback-model MODEL` | Model `claude-cli` asks when the model of a call is overloaded |
| `--claude-command PATH` | The command that runs Claude Code (default `claude`) |
| `--answer-timeout S` | Seconds one call of a language model may take (default: the backend's) |
| `--check-claims` | Check that a quote of a source states each claim (default: off) |
| `--check-model answer\|rerank` | Model that checks the claims (default `answer`) |
| `--repair-turns N` | Turns the model gets to fix the claims that fail the check (default 1) |
| `--no-challenge` | With `--ask-turns`, do not search against the first draft |
| `--prompt-dir DIR` | Instruction files that replace the shipped ones, file by file |
| `--link-base URL` | Base URL where the tree is published, for the links of an answer |
| `--mcp-idle-seconds S` | Close the indexes of `ish mcp` after S seconds with no tool call, and open them again on the next call. `0` keeps them open (default 600) |
| `--remote URL` | Server that `--ask` and `--brief` read on a line with no command, for one release. Use `ish remote` with `--url URL` |

Logs go to stderr, so you can pipe stdout safely. A file that cannot be read
or parsed is counted in one line; `-v` names them.

## Lay out the picker

The picker fits a terminal of 80 columns. From the top, it shows:

- A status line: the tree, the state of its index, and the place it
  reads: this machine, or the host of the server.
- The query box, with the filters of the query at its right, and the
  count and time of the search on its border, such as `28 results · 2 ms`.
- The results, one line each: the kind, the name, the path and the first
  line, and a bar of five cells for the score. A part that does not fit
  ends in `…`.
- The preview: the result in its file, a few lines on each side. Each
  line of the result has a bold number. The number has the accent color
  when the line holds a word of the query. No line gets a background, in
  any theme. The preview of the chat, the preview of Search in the
  window, and the source view of the window draw the same two marks.
  A long line of a document wraps beside its number, at 100 characters at
  most. A long line of code ends in `…`.
- A key bar. A click on a key runs it, and so does a click on the key of a
  border. In a narrow window, the bar leaves out the least important keys.

With nothing to list, the box of the results says why, and below it what
helps:

- No result: the words and the filters that found nothing, or the filter
  value that names no language, type, or label. The line below names only
  filters of the query, because a filter of the settings stays. On a server, the box does
  not judge a name, because this machine does not know the names there.
- No index: the text of [A tree with no index](#a-tree-with-no-index).
  `ctrl+y` copies the command that it names. The picker builds no index. The
  preview stays empty. In a window too small for both, the box takes its place, and
  the key bar leaves out `alt+p`. When the window cuts the text even then, a notice
  names the key that copies the command.
- A search that failed: the reason, in the color of an error, in place of
  the results of the query before. An embedder that does not answer is one.

The results stay while you write a filter word, such as `type:co`. They
answer the words before it. The picker searches again when the word is
complete, or after a space. A folder needs no slash at its end, so
`under:/src` is complete.

Below 120 columns the results stand above the preview, and the list is
flat. At 120 columns and more the two stand side by side, and the list
groups the results by file. A resize lays the picker out again.

| key | does |
|---|---|
| `up`, `down`, `ctrl+n`, `ctrl+p`, `ctrl+j`, `ctrl+k` | move the highlight |
| `enter` | open the highlighted result in this terminal: `$VISUAL` or `$EDITOR`, or else the `editor` setting, at its line. A PDF, Word, PowerPoint, or Excel file opens in its own program. The picker comes back with its query and its list. When output is not a terminal, enter ends the picker and prints `path:line`. For a result of the server, it prints the path of a copy of the file on this machine |
| click, double click | mark a result and show its preview, or open it. The query keeps the focus |
| `tab` | finish a filter word |
| `ctrl+y` | copy `path:line` of the highlighted result, in every keymap. In a tree with no index, copy the command that makes one |
| `ctrl+l`, `alt+enter` | go to the chat and ask about the query. `ctrl+p` in the chat comes back to this list. See [Go from the chat to the search and back](#go-from-the-chat-to-the-search-and-back). `ctrl+l` works in every terminal. `alt+enter` works too, unless the terminal or the desktop keeps that key for itself. The chat of the terminal opens in the same process and sends the query, with its filters, as its first question. The chat shows the question from its first frame. It waits for the refresh of the index, with a note that names the step. Text you type meanwhile stays in the field. A question that starts with a slash is asked as a question. With no language model set, or with no index, the picker says so and stays. A query of filters alone, such as `type:code`, asks nothing. When output is not a terminal, the picker says so and stays |
| `ctrl+r` | list the trees and the server, to search another one. See [Go to another tree or the server](#go-to-another-tree-or-the-server) |
| `ctrl+g` | group the results by file, or list them flat |
| `alt+p` | hide the preview, so that the list gets every row, or show it again |
| `ctrl+t` | step to the next theme |
| `alt+left`, `alt+right` | give the preview less or more room |
| `alt+up`, `alt+down` | make the list shorter or taller, below 120 columns |
| drag the border | resize the list and the preview |
| `alt+j`, `alt+k`, wheel | move the view of the preview down or up |
| drag, `ctrl+c` | select a part of the preview with the mouse, and copy it. See [Copy a part of the preview](#copy-a-part-of-the-preview) |
| `F1`, `ctrl+/` | list the keys under headings, over the window. `F1`, `esc`, `q`, any other key, and a click outside the list close it. `ctrl+/` works where the terminal keeps F1, such as GNOME Terminal and the terminal of VS Code |
| `F2` | the settings. See [Change the settings of the picker and the chat](#change-the-settings-of-the-picker-and-the-chat) |
| `esc`, `ctrl+q`, `ctrl+c` | quit. With text selected, `ctrl+c` copies it. While another tree or the server opens, `esc` stops that wait and quits nothing |

`ctrl+k` moves up, so it no longer deletes to the end of the query
field. Every other key of the field works as before.
A terminal sends `ctrl+j` as a line feed and Enter as a carriage return,
so `ctrl+j` does not open a result.

`tui_preview = false` starts the picker with the preview hidden.
`tui_group` starts the list `grouped` by file or `flat`. `auto`, the
default, groups it at 120 columns and more.

`alt+p` is the preview key of ish. `ctrl+v` stays with the query field,
which cuts and pastes with it. On macOS, set "Option as Meta" in the
terminal, or press Esc and then p, else the terminal types π.

A path that does not fit is cut from the left, so the name of the file
and the line stay: `…/sqlite/store.py:104`. A tree outside the working
directory names its files from the root of the tree.

`tui_kind_style` sets how the kind of a result shows:

| value | shows |
|---|---|
| `text` (default) | a short tag: `fn`, `mth`, `cls`, `enm`, `mod`, `prg`, `prp`, `dcl`, `sec`, `tbl`, `sld`, `doc`, or the first three letters of another kind |
| `nerd` | the symbol icon of editors, from a Nerd Font. Set it only when the terminal draws with a Nerd Font |
| `none` | no kind column |

`tui_kinds` sets the tag of one kind. The kind column is three cells wide
in every style, so a longer tag is cut:

```toml
tui_kind_style = "text"
tui_kinds = ["function=λ", "class=C"]
```

A file also takes one table of kind and tag:

```toml
[tui_kinds]
function = "λ"
class = "C"
```

Or a table for each kind:

```toml
[[tui_kinds]]
kind = "method"
tag = "m"
```

On the command line: `--tui-kind-style nerd --tui-kinds function=λ`.

### Copy a part of the preview

Drag with the mouse over the source in the preview of the picker or of
the chat, then press `ctrl+c`. The copy is the text of the file, without
the line numbers, and a tab stays a tab. A line of a document that wraps
is one line in the copy. When the selection reaches the `…` of a cut line,
the copy holds the rest of that line. A double click
selects the whole text of the preview, and a click ends the selection.
The selection stays on its text while `alt+j`, `alt+k`, and the mouse
wheel move the view, and while a resize wraps the lines again.

The copy goes to the terminal as an OSC 52 sequence. See
[Act on an answer](#act-on-an-answer) for the terminals that accept it.
To use the selection of the terminal itself, hold Shift while you drag,
or Option in iTerm2.

## Theme the picker

Two themes are ish's own: `ish-paper`, light, and `ish-ink`, dark. They
take the colors of the GUI scheme `ish`, Paper and Ink, from the one
palette both read. They paint their own background, so they
look the same in every terminal.

The picker and the chat of `ish chat` ask the terminal for its background
before they draw. They start in `ish-paper` on a light one and in
`ish-ink` on a dark one.

In three cases they start in `ansi-light` or `ansi-dark`, which paint with
the colors of the terminal, so each text reads there:

- The terminal does not answer in 0.1 seconds. Then light or dark is a
  guess: ish reads `COLORFGBG`, and else takes a dark terminal. A slow
  connection and the console of Windows give no answer. An answer that comes
  later changes nothing, and none of it comes into the field.
- The terminal shows fewer than 256 colors, as `TERM` and `COLORTERM` say.
- `NO_COLOR` is set. Then the picker draws in monochrome.

To go back to the colors of the terminal, press `ctrl+t` until the picker
names `ansi-dark` or `ansi-light`, or choose one on F2. The next picker and
chat then start in it. `tui_theme = "ansi-dark"` in your config file does
the same.

Each theme keeps the highlighted row of a list readable: the result list
of the picker, the sources and the commands of the chat, the settings on
F2, and the kept chats on ctrl+l. Each part of the row reaches a contrast
of 4.5:1 against the highlight, or takes the text color of the highlight.
Some themes of Textual pair their highlight with a text color below
4.5:1. There a part keeps the color that reads better. The kind, the
place, and the score show in a muted color in place of the dim of the
terminal. An ANSI theme takes its colors from the terminal, and ish
cannot measure them. Under such a theme the whole highlighted row takes
the text color of the highlight.

`ctrl+t` steps to the next theme, in the picker and in the chat, and names
the one it lands on. When the picker or the chat ends, it writes the theme
it ended in as `tui_theme` to your config file, once, and only when the
theme changed. The next picker and chat then start in it.

A source above your config file wins over it: the variable
`ISH_TUI_THEME`, the file that `--config` or `ISH_CONFIG` names, or else
the config file of the tree. When one of them sets `tui_theme`, the first
`ctrl+t` names it, and nothing is written. The Settings view of the GUI
names such a source by the same rule. Name a theme yourself with
`tui_theme`, in the config file or as `--tui-theme NAME`:

```toml
tui_theme = "ish-ink"
```

The preview follows the theme. It reads the source in the colors of
`ish-paper` or `ish-ink` under those themes. Under another theme it reads
the source in `gruvbox-light` under a light theme and in `gruvbox-dark`
under a dark one. A name no theme answers to is
reported in the picker, which then keeps the default.

`NO_COLOR` still wins over all of it. Set it and the picker draws in
monochrome, the preview included, whatever theme is chosen.

## Use the keys of Vim

One setting turns the keys of Vim on in the picker, the chat of the
terminal, the Chat view of `ish gui`, and the views of the VS Code
extension:

```toml
keymap = "vim"
```

`standard`, the default, keeps the query or the question field ready for
typing at all times. `vim` adds a normal mode.

`tui_keymap` and `gui_keymap` override `keymap` for one interface.
`tui_keymap` covers the picker and the chat of the terminal, and
`gui_keymap` the window. Empty, the default, takes `keymap`. The VS
Code extension follows `keymap` too, and its `ish.keymap` setting
overrides it, as
[its README](https://github.com/davetothek/interactive-semantic-hunt/tree/main/contrib/vscode#the-keys-of-vim)
says. For Vim
everywhere but in the window:

```toml
keymap = "vim"
gui_keymap = "standard"
```

`ish gui` takes no keymap flag. It reads `keymap` and `gui_keymap` from
the config files and from `ISH_KEYMAP` and `ISH_GUI_KEYMAP`.

The window differs in some keys. See
[The keys of Vim in the window](#the-keys-of-vim-in-the-window).

Under `vim`, the field is the insert mode. Esc goes to the normal mode,
where a letter is a command and types nothing. The prompt changes from
`❯` to `❮`, and the status line shows `-- NORMAL --` or `-- INSERT --`.
The cursor is a beam in the insert mode and a block in the normal mode.
Esc of the insert mode never quits. In the chat, Esc of the normal mode
stops the answer that runs, and never quits either. A notice names `q`, the key that quits, so a second
Esc from habit does not lose the chat. In the picker, Esc of the normal
mode quits, as in fzf. Esc on a list or the filters goes to the normal
mode in the field. Esc after the first keys of a command, such as `g` or
`d2`, cancels them. Up, down, Enter, Tab, a function key,
and the keys of the window with ctrl or alt do what they do in
`standard`. A key that is no command does nothing, so the normal mode
never types a character.

The normal mode edits the query or the question. As in Vim, Esc moves
the cursor one character back, and the cursor stands on a character.

| key | what it does |
|---|---|
| `h`, `l` | a character back or on |
| `w`, `b`, `e`, `ge` | the next word, the word before, the end of the word, the end of the word before |
| `W`, `B`, `E`, `gE` | the same, for words that only blanks divide |
| `0`, `^`, `$` | the start of the line, its first word, its end |
| `f`, `F`, `t`, `T` and a character | on to the character, or back to it. `t` and `T` stop beside it |
| `;`, `,` | the last of these again, or the other way |
| `d`, `c`, `y` and a motion | delete, change, or yank up to there, such as `dw`, `c$`, `y2e`, or `dt.` |
| `dj`, `dk` | the same for whole lines |
| `dd`, `cc`, `S`, `Y` | delete, change, or yank the line. `S` is `cc` |
| `D`, `C` | delete or change to the end of the line |
| `x`, `X`, `s` | delete the character, delete the one before, or change the character |
| `r` and a character, `~` | write over the character, or swap its case |
| `p`, `P` | put the text of the last delete, change, or yank after the cursor or before it |
| `.` | the last change again, with the text that you typed in it |
| `i`, `a`, `I`, `A` | type at the cursor, after it, at the first word, at the end |
| `u` | undo one change. All that one insert mode types is one change |

A text object after `d`, `c`, or `y` names the text around the cursor:

| object | the text |
|---|---|
| `iw`, `iW` | the word, or the blanks between two words |
| `i"`, `i'`, `` i` `` | the text in quotes, on one line |
| `i(`, `i[`, `i{`, `i<` | the text in brackets, over lines too. The closing bracket names the same |
| `ib`, `iB` | the same as `i(` and `i{`, for a keyboard that needs AltGr for a bracket |
| `aw`, `a"`, `a(`, and the rest | the same with the blanks, the quotes, or the brackets |

A count goes before a key, an operator, or a motion: `3w`, `2dd`, `d2w`.
`2d3w` deletes six words, and `3.` repeats the last change with a count of
3. A count is 9999 at most. `5j` goes on in the list or the chat when the
text has fewer lines.

The register holds one text. It stays in the field, and never goes to
the clipboard. In a field of one line, such as the query of the picker,
`p` of a whole line puts it at the end of the text.

There is no visual mode, named register, mark, macro, or redo. A sent
question starts the undo again, and so does a text that the program
writes: a command you take from the list, `/edit`, a quote of an answer,
or a new chat. The register stays. A click, a lost focus, or a cursor
that moves ends the keys of a command that waits for more, such as `d2`.

These keys follow Vim with its default options, over blank lines too: an
empty line is a word to `w` and `b`. The main differences are these:

- `yy` copies the result or the reply, and `Y` yanks the line. `gg` and `G`
  move in the window, so `dG` and `dgg` do nothing.
- A text object with fewer words than its count leaves the cursor. `diw`
  and `daw` on an empty last line change nothing.
- `u` after a change of whole lines, such as `dd` or `S`, goes back to the
  column of the cursor. `u` passes a `~` that changed nothing.
- A delete or a change that takes no text keeps the register.
- `.` and a count before `i` repeat the text that you added, and no key
  that moved the cursor or deleted while you typed.
- A character and its combining marks are one character, but an emoji of
  several parts is several. The words of Chinese, Japanese, and emoji
  text are not those of Vim.

A click or Tab that gives the focus to a list, to the replies, or to
the filters starts the normal mode, as Vim leaves the insert mode when
you leave the text. A look at another window of the desktop keeps the
mode. The keys of the normal mode that act on the window
act there too. A key that edits the text acts in the field alone. `i`,
`a`, `I`, `A`, and `/` give the focus back to the field, in the insert
mode. On a list, a key that is no command goes on to the list. Space,
for example, ticks a filter.

| key | the picker | the chat |
|---|---|---|
| `j`, `k` | move the highlight | move a line of the question, and scroll the chat from its first or last line |
| `gg`, `G` | the first or the last result | the start or the end of the chat |
| `ctrl+d`, `ctrl+u` | move half a page | scroll half a page |
| `J`, `K` | move the preview half its height | mark the next or the previous source |
| `]f`, `[f` | the first result of the next or the previous file | the sources of the next or the previous reply |
| `o` | open the highlighted result | open the marked source |
| `yy` | copy `path:line` of the highlighted result, as `ctrl+y` does | copy the last reply, new or kept, as Markdown, as `--copy` gives it: the answer, each citation as `[^n]`, and below it the list of its sources |
| `i`, `a`, `I`, `A`, `/` | back to the query | back to the question |
| `q` | quit | quit |
| Esc | quit | stop the answer that runs, or show a notice that names `q` |
| `?` | list the keys | list the keys |

`yy` copies through the terminal, with OSC 52. A terminal that does not
read OSC 52 copies nothing.

## Change the settings of the picker and the chat

F2 shows the settings of the picker and the chat: the theme, the
keymap of every interface, the keymap of the terminal, the kind column, whether the preview shows at the start, and
whether the results group at the start.

| key | what it does |
|---|---|
| up, down, `j`, `k`, `ctrl+j`, `ctrl+k` | mark an option |
| Enter, right, space, `l` | give the marked option its next value |
| left, `h` | give the marked option its previous value |
| Esc, F2, `q` | close the settings |
| ctrl+c, ctrl+q | end the picker or the chat, as they do without the settings. The list of keys of F1 takes them too |

Each change takes effect at once and goes to your config file, as
`ctrl+t` writes the theme. A write keeps the comments of the file. The
two options of the start take effect at the next start. The keymap of
the terminal offers "as Keymap says", which removes the override.

A source above your config file wins over it: a variable such as
`ISH_TUI_KEYMAP`, the file that `--config` or `ISH_CONFIG` names, or else
the config file of the tree. When one of them sets an option, the
settings name that source beside the option, and a change of it writes
nothing. A flag on the command line, such as `--tui-keymap vim`, wins
for that run, and the settings do not name it. A change in the settings
then goes to the file, and the next start without the flag reads it.

## Open the window

`ish gui` opens a desktop window of a tree. Install the `gui` extra first:

```sh
pipx install 'interactive-semantic-hunt[gui]'
ish gui ~/src/firmware
```

When the extra is missing, `ish gui` on a terminal offers to install it.

The rail on the left holds three places:

- **Search** shows the results and a preview as you type. See
  [Search in the window](#search-in-the-window). A search reads the
  stored index. When the window opens a tree with an index, the ish daemon
  refreshes the index, and the status line and the pill show each
  step. No search and no question waits for that refresh. Refresh says
  so while it runs, and tries again after a refresh that failed. When
  the window opens another tree or closes, the daemon goes on with the
  refresh of the tree that it leaves. A
  second switch waits for the first, and the window opens the tree
  asked for last. Only Build the index in Trees builds the index of a tree with
  none.
- **Chat** answers a question from the tree. It is the one place of
  the window that asks. See [Chat in the window](#chat-in-the-window).
- **Trees** shows what ish keeps searchable on this machine, and how
  fresh it is. Three cards sit at the top:
  - **Daemon** says whether the ish daemon runs, its version, its age, and
    who started it. It names the install when that is another one than the
    install of the window, and the last problem of an index. Start, Stop,
    and Restart do what `ish daemon` does. A stop is no switch: the next
    search or Refresh starts the daemon again. Start at login installs the
    [service](indexing.md#run-it-as-a-service), or removes it. Manage lists
    the trees that ish watches, and adds or removes one.
  - **Embedder** says whether the embedding backend answers. Change
    opens the setup, where the Search step chooses the model.
  - **Health** counts what the checks of `ish doctor` found to fix, and
    offers the fix of the worst finding. All checks lists every check.

  Below the cards, each tree of this machine has a row: the trees opened
  last, and the trees that `watch_trees` names. A pill says how fresh the
  index is, from what the ish daemon says of it:

  - Up to date, with the age of the last check.
  - Waiting, with the trees that the daemon refreshes first.
  - A refresh, with its count and a bar.
  - Index failed, with the reason. After a first build that failed, the row
    still offers Build the index.
  - Indexed, for an index that nobody checked for a while. The text gives its
    age. The Daemon card says why no daemon refreshes it.
  - No index, with Build the index.
  - Left as it is, Cannot read, or Folder is gone.

  ish leaves an index as it is when [a
  newer ish](indexing.md#two-releases-of-ish-and-one-index) divided its
  files. ish cannot read an index whose tables a newer ish wrote, or
  whose tables it cannot change because the file is damaged. The pill says
  so also when a search still answers from a source. The window looks
  again when that file changes. The window asks the daemon every two seconds. It
  then also finds a refresh by another program, such as `ish index --here`.
  A window that is open and does nothing causes no refresh.

  The switch Watch adds the tree to `watch_trees`, or removes it, as `ish
  watch` does. A daemon that runs reads the list again within 30 seconds. When
  no daemon runs, a tree that you add starts one. A row of a tree
  that is not open shows an Open button. The menu of a row opens the tree, refreshes
  its index, or removes the tree from the list. The tree that is open
  stays in the
  list, marked open, until another tree opens. A tree with an index of
  its own also offers Delete the index. It asks first, and names the tree
  and the chunks of that index. It removes the index of that tree alone,
  never an index below it. It refuses while ish watches the tree, and while
  another program writes the index, as `ish --forget` does. The window remembers a
  tree only when it has an index of its own, or when you open or build it
  in the window. A folder that only holds indexed trees, such as a home
  directory, shows while it is open and is not remembered. Add a tree
  opens another tree of this machine: type its path, or choose it in the
  folder picker of the system. A last row signs this machine in to the
  server that `remote` names, or out of it.

The gear at the foot of the rail opens **Settings**. Settings changes an
option and writes it to the config file of the user. A write keeps the
comments of the file. The options of the window come first. Run the
setup again opens the setup.

The setup shows on its own, with no rail. It takes the steps of `ish
setup`, then lists what `ish install` sets up: the start at login, a launcher,
the completion of the shell, the Neovim client, the VS Code extension,
and the Claude Code plugin. Install, update, or remove each one there.
See [set up what works beside ish](#set-up-what-works-beside-ish). Done
goes back to the view it opened from.

The Type and Label fields of Chat narrow the chat and the search alike.
They offer the types and the labels the tree holds, and fetch them
again each time one opens. Search shows them as chips in its query.

The status bar shows a pill of how fresh the index of the open tree is.
A click on the pill opens Trees. The status bar then names the tree the
views read. Click the name for the folder picker, the trees opened last,
or a path to type.

`ctrl+k` opens the command palette from every view, also from a text
field. On macOS, `cmd+k` opens it, and `ctrl+k` keeps its own work in
a text field. See [the command palette](#the-command-palette).

With no `editor` setting, the window opens a text file at no line: in
Notepad on Windows, in the default text editor on macOS, and in the
default application on Linux. On Windows and macOS, a script such as a
`.py` or `.bat` file then opens as text and does not run. Set `editor` in
the user config file to open a text file with a command of your own. A
config file in a tree cannot set it. ish fills in `{file}` and
`{line}`. The chat, `/open N`, `o N` after an answer, and the picker
use the same setting only when `$VISUAL` and `$EDITOR` are empty. They
run its command in the terminal:

```toml
editor = "code -g {file}:{line}"        # VS Code
editor = "subl {file}:{line}"           # Sublime Text
editor = "kitty nvim +{line} {file}"    # Neovim in a new terminal
editor = "~/bin/edit {file} {line}"     # a script of your own
```

The command starts in the folder of the tree. A script of your own can
do more than one command can, such as send the file to a Neovim that
already runs.

A source of a server has no file on this machine. The window opens
its whole file from a copy that only you can read, at the line of the
source, as [the other interfaces](#act-on-an-answer) do.

The button above the gear changes the theme from system to dark to
light. `gui_theme` keeps the choice. `gui_scheme` chooses the colors:
`ish` (the default: Paper when light, Ink when dark), `gruvbox`,
`solarized`, `nord`, or `catppuccin`. `gui_code_style` names a
Pygments style for the code, such as `monokai`. Empty takes the code
colors of the scheme. Settings changes all three at once.
`gui_chat_list` and `gui_chat_sources` show or hide the two side panels
of Chat. `gui_chat_list_width` and `gui_chat_sources_width` keep their
widths in pixels, from 180 to 520 and from 240 to 720. ish cuts a value
outside that range to it.

The switch "This machine | server" beside the query of Search changes
between this machine and the server that `remote` names. With [several
servers](#give-each-server-a-name), choose one in the menu of the place in
the status line, on the Team server card of Trees, or with `ctrl+k`. The
window keeps the choice, and the filters of one server do not go to the
next. The button at
the left of the status line does the same from every view. The side read
shows in its accent: orange for this machine, teal for the server, in the
`ish` scheme. Some texts in an accent sit on a highlight. These are the
selected command of the `/` list, the command under the mouse, and a
citation. The pill of the side and the label of a focused field are two
more. Such a text keeps
the accent only where it reaches a contrast of 4.5:1. Else it takes the
text color of the scheme, as the highlighted row of the TUI does. Sign
in first with `ish remote login`. On the server,
search and chat read its tree, and the status bar names the server. The
window opens on the side it closed on.

The window remembers the view, the rail, the side, the filters and the
queries searched last of each side, and the trees opened last in
`~/.local/state/ish/gui.json`, not in the config file. `gui_view` opens a
fixed view instead of the last one: `search`, `chat`, `trees`, or
`settings`. A view of an older ish opens where it went: `service` and
`health` open Trees.

On Linux, pywebview draws the window through Qt or GTK, and neither comes
with `[gui]`: Qt takes about 540 MB. The first `ish gui` on a terminal
asks which one, and installs it the way ish was installed: `uv tool
install` again with the extra, `pipx inject`, or pip into the environment
of ish. Then it starts the window. Install one yourself with its extra:

```sh
pipx install 'interactive-semantic-hunt[gui-qt]'   # pip installs all of it
pipx install 'interactive-semantic-hunt[gui-gtk]'  # needs libgirepository and cairo
```

Without them, and from a launcher with no terminal to ask in, the window
opens in a tab of the web browser, and `--browser` asks for that tab. See
[The window in a browser](#the-window-in-a-browser).

The system mode of the theme reads the dark preference of the desktop from
`GTK_THEME`, gsettings, or the GTK settings file, so it follows the desktop
under a window manager such as sway too.

The window answers only at its own address on this machine, as
`127.0.0.1` or as `localhost`. It refuses the page of any other site, and
a click on a link to the window in such a page. Type or paste the address
of the window.

Copy and Copy path in the desktop window put the text on the clipboard
through a command of the system, not through the page:

| Desktop | The command |
|---|---|
| Linux on Wayland, such as sway | `wl-copy`, from the `wl-clipboard` package |
| Linux on X11 | `xclip` or `xsel` |
| macOS | `pbcopy`, which the system has |
| Windows | `clip`, which the system has |

Without the command, the window says "Could not copy" and names the
command to install. A GTK window on X11 copies through its page then. A
tab of the web browser always copies through its page, so it needs no
command.

`ish install launcher --tree PATH` puts a launcher of the tree in the
application menu, and `ish uninstall launcher --tree PATH` removes it. A
package cannot add one as it installs, so the window asks once, and
Settings has an "Add to the menu" button:

| System | The launcher |
|---|---|
| Linux | a desktop entry in `~/.local/share/applications` |
| macOS | an application in `~/Applications`, which Launchpad and Spotlight find |
| Windows | a shortcut in the Start menu, which runs the window with `pythonw` and opens no console |

On Linux and macOS the launcher keeps the `PATH` of the shell that made
it, so the window finds a command such as `claude` that a tool manager
puts on it.

### The window in a browser

`ish gui --browser` writes the address of the window on stderr once the
window answers. `ish gui` does so too on a machine that cannot draw a
desktop window. A desktop window writes nothing.

```
The window is at http://127.0.0.1:8000. Press ctrl+c to stop it.
```

ish takes the first free port from 8000. `--port N` chooses the port. On a
machine that can draw a desktop window, `--port` needs `--browser`. When
another program holds that port, ish says so and stops.

To use the window of another machine over SSH, choose a port there:

```sh
ish gui --browser --port 8000 ~/src/firmware
```

Then open a tunnel on your own machine, and open `http://127.0.0.1:8000` in
its browser:

```sh
ssh -L 8000:127.0.0.1:8000 HOST
```

Give both ends of the tunnel the same port. The window compares the port
in the address of each request with its own, and refuses another one.

### The keys of the window

The window has the keys of the picker, and names them in the same words. The
status line of Search and of Chat ends with a bar of the first keys. Each
entry of the bar is a button: a click does what its key does, and a double
click counts as one click. `open` and `copy` show only while a result is
marked or a source is open, and `stop` only while an answer runs. The bar
keeps the room of `stop`, so no other entry moves when it comes. A narrow
window drops whole entries from the end and keeps `f1`.

A notice, such as the one of a copy, shows above the status line and covers
no key. In Chat it shows below the title. A click on a notice goes to what lies under it. A notice of an error
or a warning takes the click, so you can mark its text.

`F1` shows every key of the view on a card: those of Search or of Chat first,
then the keys that work everywhere. It works in Search, Chat, Trees, and
Settings, and in a text field too. `?` does the same while no text field has
the focus. `F1`, `?`, Esc, and a click outside close the card.

`ctrl+y` copies the place of the source that shows, as `path:line`: the
marked result of Search, the file of the source view, or the open source of
Chat. The browser keeps `ctrl+y` for its redo while no source shows, and
while a text field has a selection.

An icon says on hover what it does, and names its key when it has one. Send
and Stop beside the question show their name alone.

### Search in the window

The results group by file, as the picker groups them. A file shows once,
at the rank of its best result: its folder in grey, then its name. Each
result of the file has one row: its kind, its name, its lines, and a
short bar of its score. The preview names the path of the marked result,
its name, its kind, and its lines. Each line of the result has a bold
number. The number has the accent color when the line holds a word of
the query. Open in editor (`o`) opens the result, and Copy path
(`ctrl+y`, or `y` outside a text field) copies it as `path:line`.

One click marks a result and shows it in the preview. A double click opens
it, as Enter does. The arrow keys move the mark after a click too.

A click on the marked result, the Read file button, and `v` open
the source view over the window. It shows the whole file in the code
colors, with line numbers, and starts at the first line of the result.
The lines of the result keep their bold numbers, and the hits keep the
accent color. Select a part of the text with the mouse, and the view
copies it and says so. The copy holds no line number. A file of a tree
on a server shows the text that the server gives, as Open in editor reads
it. A file of more than 2,000 lines shows 2,000 lines around the result,
and the view says so. A document that is not text, such as a PDF,
shows the text of the result, and the button Open the document opens it in
its own program. A file that does not read shows the lines of the result
and the reason. The view starts three lines above the first marked line,
when the file has them. Copy lines copies the text of the marked lines,
with no line numbers. Open in editor is a button of the view. Esc closes the
view, and the keys of Search work again.

A filter word turns into a chip when you type a space after it, such as
`type:doc` or `lang:python`. The × of a chip removes its filter, and
Backspace in an empty query removes the last chip. Tab in the query
finishes a filter word whose key you wrote, such as `lang:py`. The types and labels chosen in Chat show as
chips too.

The types of the results on the page show above the list as facets,
each with its count: All, Code, Tests, Docs. A facet shows the results
of its type on the page alone. A second click on the facet, or Search
all, adds its type as a chip and searches the whole tree again.

An empty query shows the queries searched last and the trees of this
machine: the trees opened last, and the trees that `watch_trees` names.
The server side shows its own queries, and no tree. A click on a query
searches it again, with its chips. The window keeps a query when you
open, copy, or mark one of its results.

When a search finds nothing, the list says why, and what helps below it: the
filter to remove, or the value that names no language, type, or label. While you
write a filter word such as `type:co`, the list keeps the results of the words
before it. A search that failed shows its reason there, with the button Try again.

In a tree with no index, the list shows the text of
[A tree with no index](#a-tree-with-no-index) and the button Index this tree. The
button builds the index, as Build the index in Trees does. The step and the bar
of the run take its place. The view of a server has no such button.

The query has the focus when Search opens. A letter goes to the query while
it has the focus. `F1` shows these keys:

| Key | What it does |
|---|---|
| `/` | Go to the query. |
| `j`, `k`, `↓`, `↑` | Move the mark. |
| `ctrl+n`, `ctrl+p` | Move the mark, also in the query. |
| Enter, `o` | Open the marked result in the editor. Enter does it in the query too. |
| `v` | Read the whole file of the marked result in the window. |
| `ctrl+y`, `y` | Copy the path and line of the marked result. `ctrl+y` does it in the query too. |
| `alt+Enter` | Ask about the query. Chat opens and sends the query, with its filters, as the first question. An empty query asks nothing. |
| `alt+p` | Show or hide the preview, as in the picker. |
| `ctrl+k` | Open the [command palette](#the-command-palette). On macOS, `cmd+k`. |
| Tab, Shift+Tab | Go to the next or the last control. In the query, Tab finishes a filter word whose key you wrote, such as `type:co`, when there is something to finish. |
| Esc | Leave the query. |
| `F1`, `?` | Show or hide the keys. A key moves nothing while a dialog is open. |

### Chat in the window

Chat has three columns. The kept chats of the tree or the server list
at the left, the pinned ones under Pinned, then the others under Today
and Earlier. A pin marks a pinned chat. A click goes on with one. A click
on the chat that shows keeps it as it is and moves the focus to the
question. New chat, or `ctrl+n`, starts a chat again.

Each kept chat has a menu with Pin chat, or Unpin chat, and Delete chat.
A right click on the chat opens it, and so do the context-menu key and
`shift+F10` on the focused chat, and the `⋯` button that shows on hover
and on focus. Delete chat asks in a dialog first, and Cancel has the
focus. When you delete the chat that shows, a new chat starts.

An empty chat names what it reads, and offers three questions. A click on one
puts it in the question field, and Enter sends it. In a tree with no index, the
chat shows the same text and the same button as Search.

An answer that failed shows its reason in the color of an error, and the button
Try again does what `/retry` does. With no language model set, the button Choose a
model opens that step of the [setup](#set-up-ish) in its place. The model that you
choose there answers from the next question on, and Try again takes the place of
the button.

The middle holds the chat. Its head names the chat, the side it reads,
and the model. A question asked while the window refreshes the tree
reads the index as it was before the refresh, and the answer says so.
After a refresh that failed, the answer says why, and that the index
can be out of date. Enter sends the question, and Shift+Enter writes a new
line. The commands of the chat of the terminal work here too: `/retry`,
`/edit`, `/model`, `/type`, `/label`, `/under`, `/pin`, `/unpin`,
`/why`, `/about`, `/fork`, `/export`, and `/new`. `/new` does what `ctrl+n` does:
it starts a new chat, and keeps the model, the filters, and the pins. An
answer that is on its way then ends in the chat that asked for it, which
the list of the kept chats shows. `/type` and `/label` set the Type and
Label fields below the question, which Search shows as chips. `/why`
shows its lines in the chat, and `/fork` opens the new chat as a click
on a kept chat does.

While an answer runs, the Send button is a Stop button. The button or Esc
stops the answer, and the model ends at once. The part that shows stays,
above the text `Stopped. /retry asks it again.`, and the chat does not hold
it. A double click on Send sends the question once and stops nothing. A
question, `/retry`, and `/edit` wait while an answer runs, and stay in the
field. Each other command works at once. A filter, a model, or a pin that you
set then counts from the next answer. When an answer comes, its question goes
to the top, as in the chat of the terminal.

`ctrl+g`, or the button beside Send, makes the question field large, and
small again. The large field takes about 40 % of the height of the window,
and less in a low window, so the chat keeps room. The small field grows
with its text up to about 8 lines, and never above the large field. A
longer text scrolls inside the field in both sizes. While the list of the
commands shows, the large field gives it room. Enter sends the question in
both sizes. A change of size keeps the text, the cursor, and the mode of
Vim. The size stays until you change it or close the window. No config
file holds it.

Each citation of an answer is a small chip with its number. Hover, or
the keyboard focus, shows its source in a tip that stays in the column
of the chat. A click selects the source in the panel at the right. Below each answer, Open the cited in the editor
opens each cited file once, Copy copies the answer as Markdown, and a
line says how long the answer took, the model, the chunks it read, and
what it cost. Select a part of an answer, and Ask about this puts it in
the question field, in quotes. Copy gives an answer, new or of a kept
chat, by one rule, as `yy` of the chat of the terminal does. It gives
the answer and the list of its sources, as `ish ask --copy` does. The
number of a citation is the number of its source. The panel shows the
sources, so the text of the answer on screen holds no list. When the documents do
not answer the question, the panel lists what the model read under Closest
sources, with no number.

#### The keys of Vim in the window

With `keymap = "vim"`, or `gui_keymap = "vim"`, the question of Chat has
the two modes of [Use the keys of Vim](#use-the-keys-of-vim). Settings
shows both options, and a change takes effect at once. "as keymap says"
removes an override.

The question starts in the insert mode. Esc goes to the normal mode.
While the list of the commands is open, Esc closes the list first. Esc of
the normal mode stops the answer that runs. The
prompt changes from `❯` to `❮`, `-- NORMAL --` shows above the question,
and the cursor is a block. Enter asks in both modes, and Shift+Enter
writes a new line in the insert mode alone. The normal mode changes no
text by a paste, a drop, a dead key, or an input method. ctrl+x, or cmd+x
on macOS, cuts a selection that you made. ctrl+z, or cmd+z, undoes as `u`
does. A shortcut with ctrl, alt, or cmd keeps its meaning, apart from
these, `ctrl+d`, and `ctrl+u`. It ends the keys of a command that waits
for more. A character that Option types on macOS, such as `[` on a Nordic
keyboard, is a key like the others. An empty line between two lines shows no
cursor in the normal mode.

The keys that edit the text are those of the picker and the chat of the
terminal. The arrows, Home, and End move as `h`, `j`, `k`, `l`, `0`, and
`$` do. `^`, `~`, and `` ` `` act at once where they are dead keys on a
Nordic keyboard. The other keys act on the window:

| key | what it does |
|---|---|
| `j`, `k` | move a line of the question, and scroll the chat from its first or last line |
| `gg`, `G` | the start or the end of the chat |
| `ctrl+d`, `ctrl+u` | scroll half a page |
| `J`, `K` | select the next or the previous source of the answer |
| `]f`, `[f` | the sources of the next or the previous answer |
| `o` | open the selected source |
| `yy` | copy the last answer |
| `i`, `a`, `I`, `A` | type again |
| `?` | list the keys |

`q` closes nothing in the window.

The panel at the right lists the sources of one answer: the cited ones
first, with their numbers, then the ones the model read and did not
cite. A source that no earlier answer of the chat read is marked new.
A click on a source shows its text, Read file shows the whole file in the
source view, and Open in editor opens it. A link in an answer shows as
text, so no click leads the window away.

The buttons at the two ends of the head of the chat hide or show the
kept chats and the sources, so the chat alone can take the width.
`ctrl+b` does it for the kept chats and `ctrl+alt+b` for the sources, in
the question field too, or `cmd+b` and `cmd+alt+b` on macOS. The
command palette offers both. `gui_chat_list` and `gui_chat_sources` keep
the choice in the config file, and Settings changes them too. A click on
a citation chip shows the sources while they are hidden.

Each side panel has a separator on its inner edge. Drag it to change the
width of the panel. Focus it with the Tab key, and press the left or right
arrow key to move it by 16 pixels, Shift with an arrow key to move it by
64, Home for the least width, and End for the most. A double click sets
the default width. The chat in the middle keeps at least 280 pixels. In a
window too narrow for that, each panel shrinks below its least width, and
its separator reports the width it has. A hidden panel keeps its width.
ish writes `gui_chat_list_width` or `gui_chat_sources_width` once, at the
end of a drag.

The question has the focus when Chat opens, in a new chat, and when you open
a kept chat. `F1` shows the keys of Chat, and so does `?` outside a text
field. `commands` of the key bar writes `/` in an empty question, which lists
the commands. While the list shows, `ask` of the bar takes the marked
command, as Enter does. `ctrl+y` copies the place of the open source as `path:line`,
also while the question has the focus and holds no selection.

A kept chat keeps where each source is, not its text. When you open a
kept chat, ish reads the lines of its sources again in the background,
the newest answer first and one at a time: from the file for a tree of
this machine, and from the server for a tree of a server. A click on a
source that is not read yet reads it first. When the server does not
answer, the reads stop, and a click tries again. A
line above the text says so. When the file changed after the chat
began, the line says that the text may have changed since the answer.
A fork began when the chat it comes from began. A tree on a server
gives no time of a change, so its lines carry no such mark. When the
file is gone, the card says so. A path outside the trees that the chat
reads is not read, and the card says so and offers no Open. Open opens
the file for a tree of this machine. For a tree of a server, it opens a
private copy of the whole file at the lines that the card shows, or of
those lines alone when the whole file does not open. `ctrl+o` in the
chat of the terminal does the same.

### The command palette

`ctrl+k`, or `cmd+k` on macOS, opens one field for every action of the
window. The palette lists three groups:

- **Open a tree**: the trees opened last, the open tree first, then the
  trees that `watch_trees` names, as Trees lists them, then the server
  that `remote` names. A tree of this machine opens as a click in Trees
  opens it. The open tree reads this machine again when the window
  reads the server. The server reads the server, as the switch does.
  The side the window reads already changes nothing, so a chat goes on.
- **Commands**: search the server or this machine, refresh this tree,
  add a tree, show the status of each tree, hide or show the kept chats
  and the sources of Chat, make the question field large or small, start a
  new chat, pin or unpin the chat that Chat shows, delete it after the
  dialog asks, and use the theme of the system, the dark theme, or the
  light theme. Each command does what its button or key does. On the
  server, the command reads the status of the server again, because the
  index of a server is the server's to refresh. New chat shows Chat, as
  `ctrl+n` in Chat does.
- **Recent searches**: the queries searched last of the side the window
  reads. A query searches again in Search, with its chips.

Type to narrow the list. A word finds an action when it starts a word
of its name, of the line below the name, or of its group. A run of
letters and a run of digits are words of their own. So `tree` finds
each tree and each command that names a tree, `sem` finds
`interactive-semantic-hunt`, and `1.2` finds `v1.2.3`. Case and accents
do not count: `cafe` finds `café`, and `strasse` finds `Straße`. In a
group, an action whose name holds each word comes before one that holds
a word in the line below its name, such as its folder. The part of a
name that a word finds shows in bold. Two prefixes keep one group:

| Prefix | What the palette shows |
|---|---|
| `>` | The commands alone, such as `>refresh`. |
| `@` | The trees alone, such as `@docs`. |

| Key | What it does |
|---|---|
| `↓`, `↑`, `ctrl+n`, `ctrl+p` | Move the mark. |
| Enter | Run the marked action. A click runs an action too. |
| Tab, Shift+Tab | Go to the next or the last control of the palette. |
| Esc | Close the palette, and give the focus back. |

A key of the view behind does nothing while the palette shows. The
palette does not open over another dialog, or in the setup.

## Set up ish

`ish setup` takes three steps, each with its recommended choice, and
asks nothing:

| step | what it checks | what it does when it is not done |
|---|---|---|
| Search | the embedding model answers a query | pulls the model into Ollama, about 270 MB |
| Answers | a language model is set and allowed | sets `claude-cli` when `claude` is on the path, or `anthropic` when `ANTHROPIC_API_KEY` is set |
| Server | a server is set, and this machine is signed in | nothing, unless you give `--url` |

```sh
ish setup                                    # the recommended choice of each step
ish setup --url https://ish.example.com/mcp  # also set the server, and sign in
ish setup --ask                              # ask each step that is not done
ish setup answers                            # ask one step
ish setup --status                           # say how each step stands
ish setup --status --json                    # the same, for a program
```

Each choice goes to the config file of the user. The Answers step says
where an answer sends the text it reads. `--url` asks for the password
of the server, as `ish remote login` does, and for nothing else.

The setup of `ish gui` shows the same steps. A first window opens on
it when the window has kept no state and the user has no config file.
Settings opens it again. `ish remote` with no server, and a question
with no language model, offer the step that fixes it, on a terminal.

## Set up what works beside ish

A package cannot write outside its own folder as it installs. `ish
install` sets up the rest, and `ish uninstall` removes it:

```sh
ish install                       # each target, and whether it is installed
ish install completion nvim       # install these
ish install --dry-run nvim        # say what an install writes, and write nothing
ish uninstall nvim                # remove it
```

| Target | What it sets up |
|---|---|
| `service` | `ish daemon` as a service of the user, as [run it as a service](indexing.md#run-it-as-a-service) says |
| `launcher` | a launcher of the window of a tree in the application menu. `--tree PATH` names the tree |
| `completion` | the shell finishes a filter word. `--shell zsh` or `--shell bash` names a shell other than yours |
| `nvim` | the Neovim client, as [use from Neovim](clients.md#use-from-neovim) says |
| `vscode` | the VS Code extension, from the Marketplace, through the `code` command of VS Code |
| `claude` | the Claude Code plugin, as [use from an agent](clients.md#use-from-an-agent) says |

Each target writes below your home directory alone, and needs no rights
of an administrator. A second install changes nothing. The completion
and the Neovim client are copies of files that ish ships. An update of
ish leaves a copy as it was, so `ish install` and `ish doctor` say when
a copy is not current, and a new install writes it again. The Setup
view of `ish gui` lists the same targets, with a button for each step.

For zsh, the completion goes to `~/.local/share/zsh/site-functions`.
zsh has no folder of its own for the completions of a user, so it reads
that folder only when your config names it. `ish install completion`
asks an interactive zsh, and prints the line for `~/.zshrc` when zsh
does not read the folder. `ish install`, the setup of `ish gui`,
and `ish doctor` say so too. For bash, the completion goes to the
folder that bash-completion reads.

## Check the setup

`ish doctor` checks what ish needs on this machine and says how to fix
what is wrong:

```sh
ish doctor ~/src/firmware
```

```text
  ok  Config: ~/.config/ish/config.toml reads.
  ok  Embedder: nomic-embed-text at http://localhost:11434 answers a query in 310 ms.
  ok  Language model: claude-cli: sonnet
  ok  Index: ~/src/firmware: 7508 chunks in 335 files.
  ok  Daemon: ish daemon 0.30.0 runs, process 40112, started 3 h ago by another program, from ~/.local/share/uv/tools/interactive-semantic-hunt. Its log is ~/.local/state/ish/daemon.log
  ok  Tree: ~/src/firmware  up to date, last check 12 s ago
  --  Service: ish daemon does not run as a service.
      Run: ish watch PATH, then ish install service
  ok  ish-mcp: ish-mcp 41213 of claude, 3 d old, 88 MB, 5.0 s of CPU, in ~/src/firmware
warn  ish-mcp: ish-mcp 39870 of systemd, 16 d old, 240 MB, 19.0 s of CPU, in ~/src/firmware. Its host is gone.
      Run: kill 39870
  ok  Daemon: ish daemon 40112, 3 h old, 32 MB, 4.1 s of CPU
  ok  Remote: docs.example.com answers, ish 0.17.0.
```

It reads each config file and names a key that no option has. It then
checks these:

- **Daemon** says which `ish daemon` runs: its release, its process, who
  started it, its install, and its log. It names a daemon of another release
  or of another install, because its packages decide what an index holds. With
  no daemon that answers, it says why. No daemon at all is no warning, because
  a program that uses an index starts one. It is a warning when nobody can write
  in the data directory, because no daemon can start then.
- **Tree** says how the index of each path of `watch_trees` is: when its last
  check was, and why its last refresh failed. For a path with several indexes
  below it, the line names the worst one after the path. An old check, or a path
  with no index, is a warning when no daemon answers and the next program starts
  none. Any other index has a line only when its last refresh in the daemon failed.
  A daemon that a program starts does not get the variable `ISH_WATCH_TREES`, so it
  does not keep a path that only this variable names.
- **Service** says whether the daemon runs as a service, how many paths it
  keeps, and whether the service starts an older ish.
- **Environment** names each variable that sets an option about the content of an
  index, such as `ISH_EXCLUDE`, with the config file to set the option in. Such a
  variable does not change a stored index. The check also names a proxy variable or
  an `OLLAMA_HOST` with a user or a password, which a program does not give to the
  daemon.
- **Sources** says when a URL of `sources` holds a password.

The Environment lines show no value, and the Sources lines show no password. A line
about a config file that is not valid, such as a Config or a Tree line, can show the
value. So read the report before you share it.

It lists each `ish-mcp` of the user: the host that started it, its age, its
memory, its CPU time, and the tree it reads. It warns of a server whose host is
gone. It lists the daemon and its indexer, the process that reads the
trees, beside them. Linux shows all of it, macOS shows no tree, and Windows
lists no process.

The report starts no daemon and refreshes nothing. A watched path on a disk that
does not answer gets a line that says so after 10 seconds, and any other check
that hangs fails after 60. To find the index of a tree, ish looks at each tree that
has an index. When the disk of one of them does not answer, the report ends after
20 seconds with one line that says so. It asks
the embedding backend one query, and pulls no model. It builds the
language model and asks it nothing. It lists what each package of
`extensions` gives, or why it did not load. It exits with 1 when a check fails,
so a script can run it. The Health card in Trees of `ish gui` shows
the same checks. When one command of ish fixes a finding with no prompt,
Health shows a button that runs it, and then checks again: `ish
update`, `ish index PATH`, `ish setup embedding`, `ish daemon restart`,
`ish install service`, or `ish install CLIENT`. A fix that needs a
password or a choice, such as a sign-in or an answer model, stays a
line of text.

## Update ish

ish asks PyPI once a day whether a newer version is out. The window
shows a button with the new version, the picker shows a notice, and
`ish doctor` and `ish --version` name it. A search and a tool call of
an agent never wait for the answer. A network with no way to PyPI gives
no notice and no error. Turn the question off with
`check_updates = false` in `~/.config/ish/config.toml`.

`ish update` asks PyPI at once, and installs the newest ish with the
tool that installed this one. It shows the command before it runs it:

| installed with | `ish update` runs |
|---|---|
| `uv tool install` | `uv tool upgrade interactive-semantic-hunt` |
| `pipx install` | `pipx upgrade interactive-semantic-hunt` |
| mise, with the pipx backend | `mise upgrade pipx:interactive-semantic-hunt` |

For pip, a virtual environment, asdf, or a tool installed from a folder,
ish runs nothing. It says what is out, and you update it the way you
installed it. A wrong tool would break the install. `ish update
--check` says what is out and installs nothing. The Update button of
the window runs the same command, and only when you click it. Nothing
updates by itself.

A window that runs keeps the old version until it starts again. `ish update` and the
Update button do the same with the daemon. An update ends
the `ish daemon` that runs, and lets no program start one until the update ends.
Then it starts the service when one is installed. Without a service, it starts a
daemon in the background when one ran before. It does so also when the update fails
or you stop it with ctrl+c. When ish cannot end the daemon, it says so and updates
all the same. With `daemon = "never"` and no service, ish cannot start the next
daemon, so it leaves the one that runs alone. After an update that works, that
daemon ends within about 30 seconds. Then start it again yourself.

SIGTERM does not end `ish update` in the middle. When the terminal closes, the tool
ends. ish then does the same as after each update that fails, so run `ish update`
again. When the tool was replacing files at that moment, the install can be broken,
and then no daemon starts. Install ish again in that case. After SIGKILL, the
daemon can stay stopped. The next program that needs it starts one, and so does
`ish daemon restart`.

After any other update, such as with `uv tool upgrade`, a
daemon that runs ends within about 30 seconds, and says so. A service on Linux and
macOS then starts the new version. In a terminal and on Windows,
[start it again](indexing.md#when-the-daemon-ends-by-itself).
