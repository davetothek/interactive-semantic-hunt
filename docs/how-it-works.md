# How ish works

This page describes the machinery under `ish`: how a file becomes chunks, how
a chunk becomes a vector, and how a query becomes a ranked list. Each design
choice has a measurement behind it. The numbers on this page come from those
measurements.

## The pipeline

```mermaid
flowchart LR
    A[Files on disk] -->|scan| B[Parser]
    B -->|chunks| C[Embedder]
    C -->|vectors| D[(SQLite index)]
    D -->|mapped file| E[Vector matrix]
    D -->|FTS5| F[Lexical index]
    Q[Query] --> G{Names something?}
    G -->|no| E
    G -->|yes| E & F
    E --> R[Ranking]
    F --> R
    R --> O[Results]
```

1. **Scan.** Walk the tree. Skip what git ignores and what the configuration
   excludes.
2. **Parse.** Divide each file into *chunks*: one function, one class, one
   Markdown section, one YAML test case.
3. **Embed.** Send each chunk to an embedding model. Store the vector.
4. **Search.** Embed the query. Score every stored vector. Optionally fuse a
   keyword ranking. Return the best matches.

## Chunks

A chunk is one named region of a file: a path, a line range, a kind, and a
symbol. The index stores where a chunk is, never what it says. A preview
reads the file again. For a chunk with a table, the index also stores one number for
the name of each row. [The name of a row](#the-name-of-a-row) says which names.

An Office file and a PDF have no lines. Their chunk also holds a place: a
page range such as `#page=4-6`, a section such as
`#section=2.3`, a slide such as `#slide=4`, or cells such as
`#'Budget'!A2:F40`. A result and a link show the place. A preview parses the
file again to show the text.

| Language | Parser | One chunk is |
|---|---|---|
| Python | `ast` | a function, a class, a method |
| C, C++ | tree-sitter | a function, a struct, a declaration, a SystemC module, or a whole file of macros and constants |
| Verilog, SystemVerilog | tree-sitter | a module, a class, a function, a task, an `always` block, a typedef, or a whole header of parameters |
| Markdown, AsciiDoc | heading scan | a section |
| YAML, JSON | document walk | one item of the first list in the document |
| Word | `zipfile`, XML | a section, or the rows of a large table |
| PowerPoint | `zipfile`, XML | a slide, with its tables, SmartArt, and notes |
| Excel | `zipfile`, XML | a block of rows of a sheet, under its head |
| PDF | pypdfium2, or docling | a section of the outline, a page, or a table |

!!! note "Why the YAML split matters"
    One chunk per test case instead of one per file moved top-1 retrieval
    from 30 % to 90 % on 110 real specifications. One vector that stands for
    ten unrelated purposes matches none of them well.

Every chunk is capped at 8,000 characters. An embedding model reads a fixed
number of tokens and drops the rest without a signal. A larger chunk splits
into pieces.

## Embedding

The default backend is Ollama with `nomic-embed-text`. `ish` reaches it with
the standard library, because importing the client package cost 176 ms per
query.

**Task prefixes.** Some models expect a label that says whether a text is a
document or a query. `ish` adds `search_document:` to each chunk and
`search_query:` to each query for `nomic-embed-text`. On this repository this
moved top-1 accuracy from 62 % to 75 %. `mxbai-embed-large`,
`embeddinggemma`, and `embeddinggemma-2` get the labels of their own.

**Vectors are keyed by content.** A vector is stored under the hash of its
text, not under a path. A renamed file embeds nothing.
All worktrees of one repository share one vector store, so a new worktree
starts with every vector it needs.

**Searches go first.** Ollama serves one embedding request at a time. While
an index run embeds, a query leaves a marker, and the run waits between
requests. A keystroke beside a busy index run costs about 23 ms instead of
about 600 ms.

## Storage

Each tree has one SQLite file under `$XDG_DATA_HOME/ish/`, in WAL mode. A
reader never waits for a writer.

Beside each index, a `-matrix-v2` file holds every vector as one float32 array,
with the content hash of each row. An older release keeps a `-matrix` file of
its own beside it.
A search maps that file into memory with numpy. The mapped file loads in
18 ms. Reading the same vectors out of SQLite cost 310 to 460 ms. The file is
a cache: SQLite stays the source of truth, and a `generation` counter tells
when the file is out of date. ish writes the file only when each chunk has a
vector, so it hides no chunk that gets its vector later.

The matrix file is not a lookup table. It holds only chunk ids and vectors,
so a search can score every chunk in one step. After the scoring, SQLite
gives the path, lines, and symbol of the best chunks only.

## Vector search

Every vector is normalized to unit length when it is stored. Cosine
similarity is then one dot product. `ish` scores the whole index as one
matrix multiplication:

```text
scores = matrix @ query_vector     # 1.3 ms for 7,834 chunks
```

It then reads only the winners out of SQLite.

## Lexical search

A vector is good at meaning and bad at exact names. A query such as
`parse_query` or `IshApp` names one thing. The closest vector can be a
different function that does something similar. The lexical half recovers the
exact match.

### What is indexed

An SQLite FTS5 table holds two columns per chunk. It does not hold the body.

| Column | Example |
|---|---|
| `symbol` | `PythonParser.parse` |
| `terms` | `Python Parser parse` plus the heading path |

`split_identifier()` builds `terms`. It cuts an identifier at case changes,
dots, and underscores, so a query word matches a part of a name. The
tokenizer is `porter unicode61`: it stems English words and splits on the
underscore.

A letter of any script is a letter, and an upper-case letter of any script
starts a word: `måleRåde` gives `måle Råde`. A name and a query are read in
Unicode form NFC. The tokenizer ignores case, and it ignores the accent of a
Latin letter, so `male` also finds `måle`. These limits apply:

- The tokenizer takes a run of Chinese or Japanese as one word. A query for
  a part of the run finds nothing in the lexical half.
- The tokenizer splits a word at a vowel sign, as in Hindi. A query in such a
  script can also find other names that share its consonants.
- `ß` and `ss` are not one letter, so `STRASSE` does not find `Straße`.
- The stemmer knows English alone.
- The in-memory store of `--no-cache` keeps each accent, so `male` does not
  find `måle` there.

An index that an earlier release wrote holds other words for a name with a
letter past ASCII. The first refresh writes them again and embeds nothing. An
index that ish cannot write keeps its words.

A query becomes a safe FTS5 expression. Each word is quoted, and the words
are joined with `OR`:

```text
parse_query filters   →   "parse_query" OR "filters"
```

A word counts at most 8 times in one query. Spellings that differ only in
case or in the number of underscores are one word. Each repeat raises the
weight of its word, and a pasted log can repeat one name hundreds of times.

FTS5 orders the hits by BM25. A hit in `symbol` weighs twice as much as a
hit in `terms`. The score of a chunk is the sum of the scores of the words
that it holds. For a query of more than 64 names, ish asks FTS5 for one word
stem at a time and adds the scores in the order of the query. This count
takes each name at most 8 times, and `parse_query` is one name. Most long
queries of many names take less time that way.

The scores are the same as with one expression, apart from rounding. The
compiler of SQLite can fuse the multiplication and the addition of a score,
which leaves out one rounding. On such a build, two chunks with nearly
equal scores can trade places. On any other build, the scores are the same
to the last bit.

### The gate

The lexical half runs only when the query names something.
`is_code_like()` says yes when a word has:

- an underscore: `parse_query`
- three or more capital letters: `HTTP`, `RRF_K`
- mixed case: `IshApp`, `HTTPServer`

`how is the config loaded` is prose and runs the vector half only.

!!! warning "The gate is not optional"
    Measured on 20 queries. Fusing the lexical order into every query cost
    10 points of top-1 on descriptive queries. With the gate, descriptive
    queries keep 90 % and identifier queries gain MRR .910 → .950.

### Fusion

When both halves run, each offers four times the limit, at least 20
candidates and at most 400, or the limit when that is more.
Reciprocal Rank Fusion merges the two lists:

```text
score(chunk) = Σ over each list:  weight / (60 + rank of chunk in that list)
```

| Constant | Value | Why |
|---|---|---|
| `RRF_K` | 60 | No list wins on its top hit alone |
| `SEMANTIC_WEIGHT` | 3.0 | The vector order is the stronger signal |
| `LEXICAL_WEIGHT` | 1.0 | Equal weights cost 10 points of top-1 |

A chunk that both halves rank well beats a chunk that only one half likes.
The score `ish` shows is always the cosine similarity, so the number means
the same thing whether or not fusion ran.

### Worked example

Query `parse_query`, limit 2:

| Chunk | Vector rank | Lexical rank | Fused score |
|---|---|---|---|
| `filters.parse_query` | 3 | 1 | 3/63 + 1/61 = **0.0640** |
| `filters.Filters` | 1 | — | 3/61 = 0.0492 |
| `completion.complete` | 2 | — | 3/62 = 0.0484 |

The exact match moves from third place to first, so it is among the
candidates of the next step however small the limit is.

### The order of the results

A vector ranks a test above the code that it tests, because the test repeats
the words of that code. A guide does the same with the code that it
describes. So the search asks the store for 200 candidates in the order
above, and then moves each one:

| What | Moves the similarity by |
|---|---|
| A test | −0.05, +0.05 when the query asks for a test, or 0 when it only says "to test", as in "trigger a fault to test the alarm" |
| A document | −0.03 |
| The words of the query in the text of the chunk | 0 to +0.08 |
| The exact name, when the query is that one name | +1, so it comes first |
| A name that holds every word of that one name | +0.15 |
| The exact name, in a longer query | +0.08 |

The index holds no text, so the search reads the 200 candidates from
their files, at most 2,000 characters each. BM25 scores the words among those
candidates. Words such as `how` and `the` do not count, and only the first
64 other words of a query do. A query that is one name reads no file. The search
does not read a tree on a server, a PDF or an Office file, or a file over 1 MiB. Such
a candidate keeps the words of its name alone.

`Class.method` and `ns::name` count as exact names when they are the last
parts of a symbol. A heading gains nothing from its name.

The share of questions whose first result is the right one, before and after
this step:

| Questions | Before | After |
|---|---|---|
| 90 over ish | 40 % | 60 % |
| 40 over httpx | 45 % | 52 % |
| 40 over LevelDB | 30 % | 52 % |

The score that `ish` shows is still the similarity, so the scores of a list
can be out of order. Questions that a guide answers lose a little. `type:doc` finds the guide.
`--no-hybrid` gives the order of the vectors alone, and reads no file.

### The name of a row

A reference table has a row for each setting, and one chunk can hold dozens of
rows. The vector of such a chunk cannot tell its names apart, and its symbol names
none of them. So the index keeps the names of the rows in a table of its own, and
the search looks up each name that the query gives:

```text
|PUMP_SPEED_MAX        ->  PUMP_SPEED_MAX finds this chunk
|u8.0
|The highest speed of the pump
```

| Query | Where the chunks with that row stand |
|---|---|
| The name alone | First, at most 10 of them, below code whose symbol is that name |
| The name in a longer query | At places 2, 4, and 6, or higher where the search already has them |
| A word of capitals alone in a longer query, such as `PID` | Where the search has them |
| No name of a row | The order stays as it is |

A row gives a name when its first cell is one identifier: a word with an underscore,
of three or more capitals, or in mixed case. Marks such as backquotes around it do not
count. The head of the table, a first cell with other text, and every other cell give no name.
In rare cases a head gives a name, when the table divides at its head, or when two included
files with such a head stand on lines right below each other.
The names come from the tables of Markdown, AsciiDoc, Word, Excel, PowerPoint, and PDF
files, and of wiki pages.

A query gives a name when a whole word of it is one identifier, after marks such as
`"`, `(`, and `?` around it. The name of the row must be the same, but for its case. A
word that only holds a name asks for something else. So a file name, a path, a dotted
name such as `Pump.pump_speed`, and `PUMP_SPEED=3` look up no row.

The index stores no text of a row. It stores a 64-bit hash of each name, which takes
about 40 bytes with its place in the table. A person who knows a name can ask whether the
index has it. So a server over HTTP that serves a folder below the tree of its index
looks up no name, because that index can hold names from outside the folder.
[What the server refuses](clients.md#what-the-server-refuses) says more.

A name of more than 200 characters gives none, and one chunk gives at most 2,000. ish
reads at most 500,000 lines and cells of one file. The chunks of that file past
the bound give no name, and a search finds them by their vector alone.

The first refresh after an update to this release reads each file again for the names. It
embeds again only the AsciiDoc chunks with a cell such as `.4+|` at the start of a line.
`--no-hybrid` looks up no name.

## Filters

`lang:`, `type:`, `label:`, and `under:` filter inside both halves, before the top
slice. A filter applied after the slice starved a narrow filter: `--type
code` once returned nothing at a limit of 20.

## Federation

A search of a directory reads every index below it as one. Each index keeps
its own matrix, and the scores merge. Index the parts of a large tree
separately and search from the root. See [Index](indexing.md).

## Latency budget

A CLI query against a 7,834-chunk index, three federated indexes:

| Step | Cost |
|---|---|
| Interpreter start | 60–80 ms |
| numpy import | 54 ms |
| Build embedder, open indexes | 33 ms |
| Embed the query | 54 ms |
| Score every vector | 48 ms |
| **Whole query** | **~380 ms** |

The MCP server and the TUI keep the process and the index open, so a query
there costs about 58 ms.
