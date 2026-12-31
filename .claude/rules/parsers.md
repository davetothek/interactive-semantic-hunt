---
paths:
  - "src/ish/adapters/parser/**"
---

# Parsers

## Adding a language

1. Write the parser in `<language>.py` in this package. A language that
   needs a second file is a subpackage, `<language>/`. The layout follows
   `architecture.md`. The parser declares `language`, `suffixes` with the leading dot, and
   `parse(path, source) -> Sequence[Chunk]`. That is the whole `Parser` port.
   A parser of a file that is not text also sets `binary = True` and
   defines `parse_bytes(path, data)`, the `BinaryParser` port. A parser
   whose parse of one file can take many seconds sets `slow = True`.
   `SizeLimited` and `CountLimited` pass both on.
2. Add one `PARSERS` entry in `__init__.py`. The entry carries the aliases a
   reader may type and the category the language holds: `code`, `doc`, or
   `config`.

Nothing else changes. Not `Scan`, not the port, not `bootstrap`, not an
interface. `tests/unit/adapters/parser/test_registry.py` checks the entry.
The `add-language` skill walks through it.

## Rules

- A change to a parser carries a `/chunk-diff` in its commit body: `identical`
  for a move, or the chunks the change names. A changed chunk raises
  `CHUNKING_VERSION`.

- Stamp `language` onto every chunk the parser emits.
- Two parsers claiming one suffix is a hard error. Resolve it with the
  `languages` option, not by editing the other parser.
- Do not cap chunk size inside a parser. `SizeLimited` wraps every parser in
  `build_parsers()`, so a plugin gets the cap without asking. `CountLimited`
  wraps outside it and reads a file of more than `max_chunks` chunks as one.
  A `table` chunk does not count. `INCLUDED_TIMES` bounds those apart.
- `MAX_CHUNK_CHARS` is a constant, not a setting. It describes what the
  embedding model reads at the default window. `chars_for()` scales it to
  the `context_tokens` setting, and `build_parsers()` hands the result to
  the wrappers. A parser that divides by size itself exposes `limit`, which
  `build_parsers()` sets the same way.
- Raise `PastBound` when a text costs its parser more than a bound allows.
  `CountLimited` then indexes a text file as one `file` chunk with the name
  of the file, and warns with the cause. A file of Office or PDF stays a
  `ParseError`. Raise a plain `ParseError` for a text that is broken.
- `CountLimited` hands no text of more than `MAX_SOURCE_CHARS` to a parser.
  A parser whose library takes more than about 100 bytes for a character
  counts what it reads first, as `python.py` does with `MAX_TOKENS`.
- Join the name of a chunk through one `Names` a file. A name holds the
  names above it, so `Names` cuts each at `LONGEST_NAME` and stops the
  file at `MAX_NAME_CHARS`. Give a definition the joined name above it,
  with `Names.under()`, and never a new list of the names above. Pass a
  title that a place holds through `short_name()`. `SizeLimited` cuts the
  name that a plugin gives.
- Take the text of a definition from one `Lines` a file. A definition
  repeats the text of each one inside it, so `Lines` stops the file at
  `MAX_REPEATS` times its size, and never below `MAX_TEXT_CHARS`.
- The definitions on one line share the text of that line. `SizeLimited`
  divides a text once and gives each definition the same pieces. It stops
  a file at `MAX_PIECES`, before it makes them, because `CountLimited`
  counts a piece only once it exists.
  `CountLimited` reads a file whose own chunks have more than
  `MAX_SHARED_CHARS` together as one chunk, because an index run reads the
  shared text again for each name.
- Each piece of a long table repeats its head. `Rendering` stops a file
  of Office or PDF whose chunks hold more than `MAX_TEXT_CHARS` together.
  An AsciiDoc table repeats only a head of at most a quarter of `limit`.
- Two threads can parse with one parser at once. Keep no state of one parse
  on `self`: a budget, a count, a name, or a parser of a library. What a
  parser keeps for the next file is a whole entry that one step sets.
- Import a grammar or a library inside the method that needs it. Listing the
  registry must cost nothing.
- Raise `ParseError` when nothing parses. A parser that recognizes part of a
  broken file returns what it recognized.
- A file that yields no chunks is not an error. Return an empty sequence.
- Report a value no rule can divide once per file, with a count and the
  largest by name. A generated document holds thousands of them.
- Only a language module carries a plain name in this package. Machinery is
  prefixed with an underscore: `_limits.py`, `_plugins.py`, `_sections.py`.

## What each parser owns

- `_structured.py` reads YAML and JSON for `yaml.py` and `json.py`. Split a
  document at the first list of things it holds. Do not split an entry's own
  fields.
  It converts no number, date, or flag, because only a text names a
  document. It counts what the aliases repeat before anything follows
  them, and stops at `MAX_REPEATED` values. The first reading of a
  document stops at `MAX_TOKENS`, so it runs before any other.
- `_sections.py` holds the section walk that `markdown.py` and `asciidoc/`
  share. A section runs to the next heading. The symbol is the heading path. Skip
  fenced blocks. Each language passes its own fence: in Markdown only
  backticks and tildes, because a line of hyphens or equal signs is a
  thematic break or a heading underline there. A file with no heading is one chunk named after the file
  when it holds a line of prose, and nothing when it holds only machinery.
- `asciidoc/` overrides three hooks of the walk: `_expand`, `_blocks`, and
  `_pieces`. It resolves includes through `asciidoc/_includes.py`: attributes,
  attribute paths, and tagged regions, read relative to the including file.
  It reads an included file through the `FileReader` that `build_parsers()`
  sets, and reads no file without one. `bootstrap` passes a `Confined`, so
  a file outside the tree and the sources stays as its directive line.
  Sections still divide at the headings of the file, so line numbers stay
  true, and the parser divides a long section itself, between lines of the
  file, under the `limit` that `build_parsers()` sets. `asciidoc/_tables.py`
  finds the tables in the expanded text. A table that fits is
  kept whole. A longer one divides between rows, and each piece repeats its
  head and closes it. A figure reads as `Figure: alt text`. An include
  that brings in more than `INLINE_CHARS` is a `table` chunk of its own,
  its table with it, and the section keeps its prose, with the directive
  left in place, as another.
- What `asciidoc/_includes.py` keeps of an included file is a fact of one
  version of that file, for the values it reads. Never keep what a file
  changed in one document, because another document gets it.
- A pattern that reads a line reads it in one pass, because a line can
  hold a megabyte. Two parts that match the same character, such as
  `\s+(.*?)\s*$`, and a search that can start inside a long name, take a
  time that grows with the square of the line.
- Test a number in a file with `isdecimal()`, and limit its digits.
  `isdigit()` accepts a superscript, which `int()` refuses. `int()` also
  refuses more than 4,300 digits.
- An expansion of includes spends a budget, and spends it before the
  work. The cost depends on the text alone, never on what the expander
  keeps, because an answer expands the file again and finds a chunk by
  its lines. Past the budget the rest of the file stays as written, with
  one warning, because the document can be good and its include bad. Keep
  each bound of the budget at four times or more what the largest real
  document spends, a private tree included, because a real document past it
  loses text. The steps of a file of definitions have a bound of their own.
  What one expansion keeps has a bound too, above what the largest real
  document keeps. A drop follows from the text alone.
- Judge the text of an included file against the budget before you split
  it into lines.
- The work for a section grows with the section, not with the file. Do not
  copy or search the lines, the tables, or the headings of the whole file
  for each one.
- Walk a tree with a loop and a list of the open nodes. A long sum nests
  one level for each term, and the call stack holds about 1,000. In a
  Tree-sitter tree only look down: `parent` and `prev_sibling` search
  from the root.
- Parse with Tree-sitter only through `_Allowance` of `_tree_sitter.py`.
  It makes a parser of the library for each parse. It bounds the steps and
  the processor time of a file, one bound for all grammars that read the
  file, and it holds the signals back. Never let an exception leave a
  callback of Tree-sitter.
- `ask` reads a chunk through `build_reader()`, which parses the file again,
  so a model reads the text the index embedded, includes resolved. It keeps
  the parsers and the parsed files of one `Within` apart from each other.
- `_tree_sitter.py` walks a Tree-sitter grammar. `cpp.py` configures it for C
  and C++ as one parser, `cpp`, which owns `.h`. A `.c` file the C++ grammar
  leaves an error in is read again with the C grammar, which reads a K&R
  definition. The second reading wins only with fewer errors and no chunk
  lost, so a clean file is parsed once. A
  type is a definition only when it has a body. A declaration is a chunk only
  when it declares a function, and is dropped when the same file defines it.
  A file with no definition that holds a macro with a body, or a constant
  with a first value, gives `file` chunks, named after the file. The macro
  of an include guard, a variable that can change, and an `extern`
  declaration with no first value are no value.
  `systemc()` writes `SC_MODULE`, `SC_CTOR`, and `SC_HAS_PROCESS` as the
  C++ they stand for before the grammar reads a file. A rewrite passed to
  the walk keeps every line break, because the walk takes the lines of a
  chunk from the tree and its text from the file.
- `_blocks()` in `_tree_sitter.py` divides such a file for each language. A
  block is a run of lines with a value and no blank line, with the comment
  right above it. A block of fewer than `BLOCK_CHARS` goes on to the next
  one, unless the lines between make it longer than that. A file that short
  stays whole. Keep each other run with no value, such as a license, out of
  the blocks. A block adds to the pieces that `SizeLimited` makes, and a
  file past `max_chunks` keeps its head alone. So `MOST_BLOCKS` makes the
  blocks of a large file longer, and a file past `MOST_DIVIDED` stays whole.
- `systemverilog.py` configures the walk for Verilog and SystemVerilog as
  one parser, `systemverilog`, with the SystemVerilog grammar alone. It
  passes a namer, because the grammar keeps a name in a header or a block
  label. It passes the wrappers whose siblings hold the comments of a
  definition. A procedural block is named by its label, or by its keyword.
  A file of parameters and macros and no definition gives `file` chunks,
  named after the file, one for each block.
- `_ooxml.py` reads an Office package for `docx.py`, `pptx.py`, and
  `xlsx.py`, with the standard library. `Package` finds a part in one
  lookup, and counts the bytes of every part it reads, up to `MAX_RATIO`
  times the file and never below `MAX_PACKAGE_BYTES`. The name of a
  lookup counts too, found or not. Read each part once for a file. Ask
  `Package.is_new()` before you read a part whose second name adds
  nothing, and keep a text by its `Package.entry()`. Read XML with
  `parse_part()` or `iter_part()`. A new reader of XML goes through
  `_xml()` and `_Tree` as they do, because these hold every bound of a
  part: its size, its encoding, a document type, the address of a
  namespace, and its nodes and names. A chunk of an Office file sets
  `place`. `Rendering` gives it the next lines of the text its parser
  writes, so its lines are unique in the file and match its text.
- `docx.py` divides at each heading, by the outline level of the style or
  of the paragraph, and numbers each section by its place in the outline.
  It walks runs, controls, boxes, and the chain of the styles with a loop,
  so a file of any depth is read. It reads a text box once and leaves out
  deleted text. A table larger
  than `TABLE_CHARS` is a `table` chunk of its own, and each piece of it
  repeats the first row.
- `pptx.py` makes one chunk for each slide: the title, the shapes, the
  tables, the SmartArt, then the notes. It leaves out the slide number,
  the date, and the footer. It walks the shapes with `descend()` of
  `_ooxml.py`, which reads any depth, and reads each text once. A second
  slide on one part gives nothing. It reads notes and a diagram that
  slides share once, and gives each slide their text.
- `xlsx.py` divides each sheet into blocks of rows under `limit`, each
  under the name of the sheet and its first row. A second sheet on one
  part gives nothing. It shows the value Excel
  stored. A workbook may show no more text than one part may hold. A
  row writes a cell for each column between the first and the last in use,
  so a column past `XFD` fails the file, and `Rendering.need()` counts the
  cells of a sheet before the parser writes one.
- `pdf/` reads a PDF as `pdf_parser` says: `text` through pypdfium2,
  `docling` through the document docling made. Both take the sections
  from the outline. Without one, `text` makes a `page` chunk a page, and
  `docling` keeps the numbered headings alone. A docling table is a
  `table` chunk in Markdown, and a long one repeats its head. A long
  section divides between blocks, so each piece names its pages.
- Read a PDF only in the child process of `pdf/_convert.py`, within its
  limits, with either reader. The parent imports neither pypdfium2 nor
  docling, and reads what the child writes as plain JSON.
- The limits of the child do not hold in the parent. Work there that grows
  with the entries and with the length of a page has a bound of its own,
  as `MAX_SEARCHED` is for the titles of an outline.
- The phase of a failure in the child says whose it is. A failure while
  the child reads the document, or makes the JSON of it, is a
  `DocumentFailed`, a `ParseError` logged at WARNING with the file, and
  `PastLimit` when the memory or the time ran out. A failure in the
  setup, an import or a model that
  did not load, and a missing extra, are a `ParserUnavailable`. The
  child writes `READING` when its setup ends, so a signal or a timeout
  before that line is the setup's. The scan leaves such a file for a later refresh.
  `OUTAGES` in `pdf/parser.py` warns once a process, and after a failed
  child a reader rests for `BACKOFF_SECONDS` and starts no child.
- A parser that answers a question never runs docling. `build_reader()`
  builds it with `answering=True`, and a chunk with no kept document
  reads the text of its pages through `read_place()`. It takes a kept
  document through `load()`, which locks and records nothing. Only an index
  run calls `claim()`.
- `pdf/_kept.py` keeps each docling document by the SHA-256 of the PDF.
  A keep and a prune hold the write lock of its database, and a keep
  records the path before the file is renamed into place. `bootstrap`
  gives the store to the parser and a prune to `Index` as
  `after_refresh`, which with `text` drops every document of the tree.
- `_plugins.py` loads a parser from two places alone: a package that the
  `extensions` option names, and `~/.config/ish/parsers/`. A parser is code,
  and code in a checkout was not chosen. For one language, a package
  replaces the built-in parser, and the directory replaces both. Check a
  parser of either place in `_built()` and `_described()`.
- `chunking_stamp()` names the version of each package that gives a parser,
  and a digest of the `*.py` files of the parsers directory with the names of
  those that fail to load. The next refresh then reads every file again when
  one of them comes, goes, changes, or starts to load.
- Take the stamp before you load the parsers, and load the source of a module
  of the directory, never old bytecode. A stamp older than the code costs one
  more pass. A newer one keeps the old chunks for ever.
- Load and forget a module of the directory under `_LOADING`, because a server
  refreshes each tree on a thread of its own. When one file of the directory
  changes, forget every module of it, because a helper can import another.
