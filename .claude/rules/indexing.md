---
paths:
  - "src/ish/adapters/vector_store/**"
  - "src/ish/application/index.py"
  - "src/ish/application/scan.py"
  - "src/ish/adapters/vcs/**"
---

# Indexing

## What enters the index

- Every rule about what to index lives in `Scan.accepts()` and nowhere else.
  Discovery and pruning both ask that one predicate.
- `include` and `exclude` are regular expressions over the POSIX path.
  `exclude` is searched against the path from the top of the checkout,
  written with a leading slash, and against the whole path outside a
  repository. `include` is matched from the start of the path written from
  the tree root, so it names a place and not a segment. `exclude` beats
  `include`. A malformed pattern names its option and stops the run.
- `ignore` names and `exclude` patterns judge only what lies inside the
  checkout, never a directory above it. A worktree under
  `.claude/worktrees/` must be indexable with the configuration that keeps
  `.claude` out of the main index. The checkout reaches the scan as
  `anchor`, from `bootstrap`, which asks git once per search.
- The walk tests `exclude` against each directory it meets, written with a
  trailing slash, and never enters one that matches. `ignore` prunes by
  name, `exclude` by path. Both prune.
- The walk enters no link to a directory. `is_link()` of
  `application/files.py` decides, for the walk and for the gate of a
  server over HTTP alike, and a junction of Windows is a link.
- The includes of a file stay in the tree of the index that a run writes,
  the places of `sources`, and the trees on a server. `includes_within()`
  of `application/files.py` decides, on the real path. The index alone
  decides, never the path a run was asked for. Otherwise two runs give one
  file two texts, and each embeds it again. `Scan` warns once in a run,
  with a count.
- A file whose include leads out of the tree gets the mark of its
  `Within` in the version of its stamp, through `Scan.parsed_stamp()`.
  Another set of sources gives another mark, so `Scan.fresh()` finds that
  file stale, and no other. Take the mark away with `unmarked()` before a
  source on a server reads by the version. Never put `sources` in the
  chunking stamp, which reads every file again.
- A session that reads a text again confines it to the outermost tree
  that it searches and that holds the file, through `text_tree()` of
  `application/stored.py`. Over HTTP, the gate decides.
- Ask git what it ignores through the `vcs` adapter. Do not reimplement
  ignore rules. Outside a repository, or without git, ignore nothing.
  Read a name that git prints with the encoding of file names of Python.
  So a name that is not UTF-8 stops no run.
  `unignore` lets a path git ignores in anyway, anchored like `include`.
  `exclude` still beats it.
- A query-scope filter (`lang`, `under`, `type`) never reaches
  `Scan.accepts()`. It would make the next run prune what it excluded.

## What leaves the index

- Prune on a positive test only. A file leaves when it is gone from disk, or
  when `Scan.accepts()` rejects it. Absence from a walk is not evidence.
- A permission error means "cannot tell" and keeps the entry. Only
  `FileNotFoundError` means gone.
- Prune orphans within the scanned tree only.
- Prune after the new rows are written, never before. A moved file keeps
  its old place until its new place is written, and a refresh that stops
  leaves a stale entry, not a hole.
- `remove_files` and `clear` keep vectors. `prune_vectors` sweeps them on
  demand.

## Staleness and stamps

- Compare `(mtime_ns, size)` first. Read and hash only what differs. Never
  hash every file on every query.
- The stamp of a link on the disk also stands for the path that the link
  leads to, as a hash in `version`. A file that replaces the link then has
  another stamp, also with the same time and size. A link that stays
  keeps its stamp.
- An index run reads each file through `Files.read_stamped()`, and stores
  the stamp of the file that it opened, never the stamp that the walk
  found. The read follows a link at the name of the file, as the walk
  does. It enters no link to a directory, because a link can replace a
  directory after the walk.
- Read no file of more than `MAX_FILE_BYTES`. `read_all()` asks the open
  file for its size and reads at most one byte past the bound, because a
  file can grow. `Files` judges a file of a source by its stamp, or by its
  bytes when the stamp holds no size. `FileTooLarge` is an `OSError`, but
  the size answers for the file, so a scan stamps it. A text file is then
  one chunk with the head of its text, through `one_chunk()`.
- A scan reads no text file of more than `MAX_TEXT_BYTES`. A larger file
  holds more than `MAX_SOURCE_CHARS` characters of UTF-8, so refuse
  it before it is decoded. Keep the two at four bytes for each character.
- A file that yields no chunks is stamped. A file nobody could read is not.
  `parse_file()` returns an empty sequence for the first and `None` for the
  second.
- Any error of a parser is one file that does not parse, a RecursionError
  included. `parse_file()` counts it, names it at INFO with the type of the
  error, and stamps it, because the same bytes give the same error. An
  `OSError` or a `MemoryError` of a parser says nothing about the file, so
  the file counts as one that nobody could read. It keeps its chunks, gets
  no stamp, and the next refresh asks again. A parser that knows that the
  text caused a `MemoryError` raises `PastBound` instead. An error of the
  store or of the embedder still stops the run, and so does an interrupt.
- A parser can end the whole process. The caller of a run gives it the parses to
  leave, as `Attempts` of `application/attempts.py`. The run treats such a file
  as one that nobody could read, so it holds no chunking stamp back. An
  `Attempt` is one version of the file under one chunking stamp, so a changed
  file and other parsers get a new try. Only `Keeping` decides which parses to
  leave, and it keeps them for the life of the daemon.
- An index run reports a `READ` step before it reads the first file, and again
  before a file once `SIGN_SECONDS` have passed. So at most one slow parse is
  between two steps. The limits of `application/ports/indexer.py` count on it.
- `parse_file()` passes the text and the symbol of each chunk through
  `storable()` of `domain/text.py`, because a parser can give half of a
  character, which UTF-8 cannot hold.
- The path is the key of a file in an index on disk. An index run skips a
  file whose name UTF-8 cannot hold, names it at INFO, and warns with the
  count. A scan and an index in memory hold any name, so they read the
  file.
- The walk of a tree is a loop, not a call for each level. It lists a
  directory with `os.scandir()`, closes the listing at once, and takes the
  type of an entry from it. A directory that nobody may search has no
  entry, because a stat of its entries fails. It builds a `Path` only for
  a directory it may enter and for a file that a parser may claim.
- The walk skips a directory that git shows no file in, through the
  `empty_dir` function of `Scan`. It never does so with `unignore` or
  `grepable` set, because the first needs the ignored files and the
  second needs each directory that an ignored name could hide.
- Vectors are keyed by `(content_hash, model_id)`, not by path.
- A file is stale too when a chunk or a window of it has no vector of the
  model of the run. The model is in no stamp, so each refresh asks the store
  through `paths_without_vectors()`. The vectors of another model stay, so
  two programs with two models do not read a file again in turn.
- The store records the chunking stamp its files were read under.
  `bootstrap.chunking_stamp()` composes it from `CHUNKING_VERSION` and the
  caps. A refresh that finds another stamp reads every file again and
  keeps the vectors. Raise `CHUNKING_VERSION` when a parser changes where
  a file divides. Never lower it.
- `row_names()` of `domain/rows.py` alone says which names the rows of a chunk
  define. A store keeps `row_key()` of each name, a hash of 64 bits, and no
  text. Raise `CHUNKING_VERSION` when a change gives other names.
- `row_names()` takes all the chunks of one file, in their order, because a
  table goes on from one piece to the next. `MOST_ROW_STEPS` bounds the lines,
  the cells, and the names of the file, not of one chunk. A file can include
  one part thousands of times.
- Call `row_names()` before the transaction of `set_file()` starts. A hostile
  file takes seconds, and another program cannot write in that time.
- `EVERY_PART` does not name the table `row_names`. A reader of an index with
  no such table finds no row, and still answers.
- `reason_to_leave()` of `application/division.py` alone decides whether a
  run may divide the files of an index again. A stored chunking version
  above ours, or a package of `extensions` that the stored stamp names and
  ours does not, leaves the index. Nothing else in a stamp has an order.
  `Index.refresh()` asks under the lock, before its first write, and
  `Search.build_index()` raises `IndexLeft`. Only `--reindex` takes the
  index of a newer ish, and nothing takes one that needs a package.
- An index that a refresh or a search leaves warns once in a process, through
  `note_not_ours()` of `application/refresh.py`. The key is the tree of the
  index, which `IndexLeft` and `StoreUnreadable` carry, and never the folder that
  was refreshed. A search still reads an index that `IndexLeft` names.
- A pass that reads every file again, for a new stamp or `--reindex`,
  never clears the store. Each file keeps its rows until `set_file`
  replaces them. Record the new stamp when the pass reaches its end,
  so a pass that stops through an exception runs again. Until then the
  store holds an `unfinished` mark with the new stamp, which matches no
  settings, so the old settings also read every file again. Record the
  stamp only while the store holds the mark of this pass, and compare and
  write in one step, through *expected* of `set_chunking()`.
- The stamp stands for the whole index, and a refresh of a folder writes
  the index of the tree above it. Before a pass records a new stamp, it
  marks each stored file that its walk did not find as stale, with
  `forget_stamps()`. The walk does not reach a file outside the folder, or
  one in a directory that nobody can read. A rebuild under the same stamp
  marks none. Record the stamp after a pass over a folder too. Otherwise
  each refresh of the folder reads the whole folder again, until a refresh of
  the tree.
- Compare the stamp of the store with the division of the run in the
  transaction of each `set_file`, and store the file as stale when they
  differ. Another process can change the division meanwhile, and a run can
  stop between two writes.
- A file with no parse result in a full pass does not hold the stamp back.
  Nobody could read or decode it, or its parser cannot run now. Such a file
  whose stored stamp passes `Scan.fresh()` would stay fresh, so
  `forget_stamps()` stores `STALE` as its stamp and keeps its chunks. It
  then stays stale on its own and a search still finds it. A waiting file
  that changed is stale already, so it keeps its stamp and its version. A
  `STALE` file of a tree on a server holds no version, so a session
  reads its newest.

## One writer at a time

- A writer holds the lock of an index for its whole work: `Index.refresh()`
  from the first read of the stamps to the last write, and a forget. A
  reader takes no lock.
- A sweep takes the lock of the shared vectors store, then lists the
  indexes, and then takes the lock of each one. It holds them all to the end
  of the prune. An index outside a repository shares no store, so its sweep
  takes the lock of that index alone.
- An index that is new in its repository records `joined` in `meta`. Its
  first writer takes the lock of the shared store and frees it at once, and
  then takes the lock of the index. A sweep that did not list the index has
  then ended, and each later sweep lists it. Never hold the lock of the
  shared store during a refresh. A first refresh embeds for hours.
- Only a sweep holds two locks at a time. Keep it so, and no two programs
  wait for each other.
- Take the lock through `VectorStore.writing()`, or through
  `IndexCatalog.writing()` for an index that is not open. Both reach
  `sqlite/_lock.py`, the one place that locks. The store in memory locks
  nothing.
- A held lock raises `StoreBusy`. Only a caller that passes `wait` waits:
  `Ish.index()`, `Ish.forget()`, and `Ish.sweep()`.
  The window calls `Ish.index(wait=False)`, which raises it. Every other
  refresh leaves the index out, and a read answers from what is stored. It is no
  failed refresh.
- A refresh that passed an index by is still owed, because the other program
  read the tree before the last edits. The daemon says so with a problem of the
  kind `LOCK`. `Ish.refresh_waits` says that the last answer had one, and
  `Refresher` asks again until it is False. `ish daemon` looks
  again after `next_look()`. No question waits for that.
- `refresh_trees()` reports one step with `left_out` for each tree that it
  did not refresh: `HELD` for an index that another program writes, `LEFT`
  for one that this ish must not write, with its tree and the reason, and
  `FAILED` for every other reason. A program that keeps what it read of an
  index compares its mark, `Ish.marks()`, because a round that left one index
  out changed the others. A round with no `HELD` runs again on the interval, and one of
  `ish daemon` that failed or left the index waits as `WAITS` of
  `application/watching.py` says.
- A writer looks under the lock whether its open file still has its name, and
  raises `StoreReplaced` when a forget came first. Open the index through
  `again_when_replaced()`, which decides again what to open. Where two looks
  in a row give two inodes, warn once and go on. Never open the file to
  compare descriptors, because to close one drops the locks of SQLite.
- Go on with no lock only for an error of `NO_LOCKS`, which a file system
  with no locks gives. Every other error raises `LockFailed`. A writer that
  a person started stops with it, and a read warns and reads what is stored.
- Never delete the lock file, in a forget or anywhere else. Add no name of
  it to a list of files that go with an index.
- Use `flock` on POSIX, never `lockf`. `lockf` locks for the process, so two
  threads of one process both get it.

## The SQLite store

- Opening an index writes nothing to it. Read the stored root first and write
  only a different one.
- Persist vectors every 64 chunks, and write the rows of every file whose
  vectors are all stored right after. A reader sees the run as it goes.
- Embed and write the files a run parsed after each `PARSE_SECONDS` of
  parsing, when they hold `BATCH_CHARS` characters, and before each parse
  by a parser that `is_slow()` names. Never parse every stale file before
  the first vector.
- A run holds the text of one batch, each text once. Render the text of a
  vector when it is embedded. Keep no chunk after its file is written.
- A change to the tables bumps `SCHEMA_VERSION`. The rebuild keeps the
  vectors while `VECTORS_VERSION` stays, and vacuums. Dropping a table
  without a vacuum leaves its pages readable on disk.
- A store raises `StoreTooNew` for a higher `SCHEMA_VERSION` or
  `VECTORS_VERSION`, before its first statement that writes, and again
  under the lock of `writing()`. A newer ish can make its tables in a file
  that an older one holds open. So each public read of the store carries
  `@_readable`, which looks at the version when `PRAGMA data_version` moved,
  and again after an error. `Ish` then opens the indexes again. Each version
  is a whole number, and only goes up. `--reindex` does not take such an
  index. `renew_words()` leaves the words of a higher `WORDS_VERSION`.
- Make, change, and drop a table inside `_alone()`. It locks the index, reads
  the version again, and commits once. Vacuum after it. It locks no shared
  store, because a sibling can write there for long.
- SQLite commits two files of one transaction one after the other. So never
  delete from one file what the same transaction writes to the other. Vectors
  that move to the shared store go through `_share_vectors()`, which commits
  the copy on a connection of its own before the index drops its table. It then
  reads each vector of the index back, because the copy passes over a key that
  the store has. A copy or a read that fails stops the move. Only a table that nobody can read loses its
  vectors. `_unreadable_vectors()` asks that before the copy, on a connection
  of its own, because SQLite writes nothing in a transaction that met damage.
- Damage that stops the change of the tables raises `StoreDamaged`, with the
  file and what a person can do. Never delete a damaged file on your own.
- `StoreUnreadable` is the base of `StoreTooNew`, `StoreTooOld`, and
  `StoreDamaged`: an index that this ish cannot read. Catch the base. Only
  three places name a subclass. A refresh leaves a damaged tree out as
  `FAILED`, because no client can refresh it either. `ish doctor` names
  `ish update` for `StoreTooNew` alone. `together()` names the trees of each
  version in one sentence.
- `SqliteReader` makes, converts, and drops no table, and writes no matrix
  file. A new query goes into `_queries.py`, which the reader and the writer
  share. Never give the reader a statement that writes. It raises
  `StoreTooOld` for older tables, because only an open to write converts them. A
  command then asks the daemon for a round, and says so with `converted_now()`. It
  raises `StoreUnreadable` for a file with no tables yet, because another program
  can be making it, and for a file that SQLite cannot open here. Never raise `StoreBusy` there. A session looks again only at
  the mark of an index with a `StoreUnreadable`.
- `_open.py` alone opens a file to read it, and decides for each file alone.
  Try `mode=ro` first. Use `immutable=1` only where SQLite cannot make the WAL
  files and no `-wal` file is there. An immutable file shows no write of
  another program, so `SqliteReader` looks at it before and after each read,
  and opens and reads again when it changed.
- An open to write raises `StoreUnwritable`, a `LockFailed`, when this process
  may not write the files. Each caller of a refresh handles it as a lock that
  fails. SQLite can open an index file of mode 444 in a directory that takes new
  files. The first write of a refresh then fails with an error of SQLite.
- The traceback of an error holds the readers of a search, and the files then
  stay open. So `Search` keeps the text of a refused open, never the error.
  `select_stores()` gives `on_unread` each error with no traceback, no cause, and
  no context.
- `select_stores()` leaves such an index out of a search, and raises when no
  other index answers. `Ish.reach()` names it in `unread`. Only an open finds a
  damaged one, so read first, or call `Ish.unread()`.
- A session does not hold open an index that it leaves out, so a new file can get
  the inode of the old one. `IndexCatalog.stamp()` then stays. So `Ish` compares
  `IndexEntry.mark` of each such index too, in `_outdated()` and in
  `index_stamp()`. The mark stays while a newer ish writes to its index, so no
  such write opens the indexes again.
- A program makes the file of an index before it names the tree in it. So `Ish`
  compares the mark of each file of `IndexCatalog.unnamed()` too. A search
  that only reads takes the stamp and the listing before it opens the indexes.
- A session drops a search through `Ish._drop()`. The search closes once no
  thread holds it, or with the session. Keep no list that holds it, because a
  long session then runs out of descriptors.
- A change to what the vectors of every model mean bumps `VECTORS_VERSION`.
  An index then drops its vectors, and the shared store takes a new name
  through `shared_name()`. Never mix vectors of two versions. A change for
  one model goes through `stored_name()`, as `embedders.md` says.
- The index stores where a chunk is, never what it says: vectors, paths,
  line ranges, kinds, symbols. A preview reads the file.
- Read the lines of a chunk from the text of its file with `lines_of()`.
  Never split the whole text for them.
- Open with `check_same_thread=False` and guard every statement with one
  lock. The TUI reaches the store from worker threads. `TestThreadSafety`
  exists for this.
- The scored matrix is built again when this store writes, and when
  `PRAGMA data_version` shows another connection committed. Bring the
  kept matrix up to date from the rows that changed only while `_proof()`
  stays: the schema cookie and the prune count of the database that holds
  the vectors. Otherwise read every blob.
- The rows of a matrix are the chunks in the order of their ids, then the
  windows in the order of their table. Name that order in SQL.
- `add_vectors` never replaces a stored vector. Only a prune deletes one,
  and `prune_vectors` counts each prune in the `meta` of that database.
  The proof holds for writers of this version and later. A prune by an
  older release is not counted.
- Every write transaction goes through `_mark_written()`, which bumps the
  `generation` row in `meta`. The matrix file beside the index is stamped
  with that generation and the chunk count. A search reads past a file whose
  stamp differs, and only a writer writes it again. An index that another program
  built again can reach the same stamp. So a store writes no matrix file as it
  closes when its index file no longer has its name.
- A matrix can lack the row of a chunk or a window with no vector yet. Another
  index of the repository can store that vector, and the generation then
  stays. Look at the commits to the store of vectors before you trust such a
  matrix, and never save it. `map()` takes no file with fewer rows than the
  index has.
- The matrix file is a cache. SQLite stays the source of truth, and the
  file holds ids, vectors, and the content hash of each row. Write it
  under a temporary name and rename it into place, and never on a miss
  within `SETTLE_SECONDS` of a write by this store. No search writes it, because a
  search only reads. Until the next refresh that changes the index, each new
  process then reads the vectors from the rows. A matrix brought up
  to date waits for close to reach the file.
- `SqliteVectorStore` replaces the matrix file of another model as it closes,
  even when it wrote nothing. It does so only when each row has its vector. A
  return to an earlier model changes nothing in the index, so nothing else
  replaces that file.
- Each format of the matrix file has a name of its own, in
  `MATRIX_SUFFIXES`. A save removes the file of format 1 when its stamp
  is not the stamp of the index, and leaves a current one. Remove and
  list every name of `MATRIX_SUFFIXES` with the files of an index.
- `Index.refresh()` alone records a check, through `record_check()`, at the
  end of a pass over the whole tree of the index. A pass that stops, one of
  a folder alone, and one that leaves the index record none. Nor does a pass
  that cannot list the root, or that does not get a changed file from a
  server. `Scan.answered` decides both. It does not count a file or a folder
  of the disk that nobody can read, because its tree would never get a time.
  The time is in a file beside the index, so a pass with no change writes no
  row and bumps no `generation`. `IndexCatalog.checked()` reads it. None means
  that nobody knows, or that the index is gone. Never show such an index as
  fresh.
- The user alone reads a file of an index: mode 0600, and 0700 for a
  directory that ish makes. The first write of a store sets the mode of
  an index that is there. Opening one changes no mode.
- Every interface calls `Search.close()`.

## Federation

- A search of a parent reads the indexes below it, and the daemon refreshes each.
  `refresh_indexes()` visits each tree.
- Asking inside an indexed tree reads that tree's index and narrows the
  answers to the path asked for.
- A search reads the indexes of its own checkout. `indexes_for()` applies
  the rule for the search, the refresh, and the status alike, and leaves
  out an index whose tree is gone.
- `describes()` of `application/stored.py` alone decides whether the index of a
  tree describes a path in another checkout inside it. It never describes a
  worktree of the same repository. It describes a submodule or a clone when the
  options of the tree take the top of it as a whole, through `Scan.takes()`. What
  the index holds decides nothing. Options that nobody can read or use take
  nothing.
- The list of the daemon does not follow `describes()`. The daemon still drops a
  watched path inside another watched one, unless it is a worktree. So it builds no
  index for a watched submodule inside a watched tree.
- `Scan.takes()` asks the patterns that `Scan.accepts()` asks. Change the two
  together, with a row in `TestTheRuleIsWhatTheWalkDoes`.
- `OuterTrees` of `bootstrap` gives that answer to the application as `takes`.
  Give `takes` no default, so a caller that forgets it fails. Keep one
  `OuterTrees` for a session, because it reads the config of a tree once for each
  stamp. Ask it about another repository only.
- A place of `sources` in another repository has an index of its own. A search of
  another tree reads a place only from the index of exactly that place.

## Repositories and checkouts

- An index records `root`, `repository`, and `checkout` in `meta`. The
  composition root asks git through the vcs adapter and passes paths. The
  application never learns what git is.
- The vectors of a repository live in one shared store, named by the
  catalog after the common directory. An index names the store it uses in
  `meta`, so it reaches it without git. Chunk rows and file stamps stay
  per tree.
- `prune_vectors()` on a shared store asks every sibling index before it
  deletes, siblings whose tree is gone included. A sibling that cannot be
  read keeps everything.

## Trees on a server

- The tree of a source of the `sources` option has a root beside the indexes,
  `index_dir/trees/NAME`. The directory stays empty. Never write the text
  of a file of the tree to disk. A docling document in
  `index_dir/docling/` is the one exception, readable by the user alone.
- Read every file through `Files`. A path under the root of a tree reads
  from its `FileSource`. Every other path reads from the disk.
- A session reads a file of a tree at the version its index holds,
  through `build_files(settings, indexed=True)`, so a chunk and its text
  agree until the next refresh. A refresh never reads that way. A server
  that lost the version gives the newest text, with a warning.
- A stamp of a file of a server names what reads that version again:
  the revision that last changed it for svn, the blob id in `version`
  for git.
- A source that asks for a credit has a `credit`, the `Credited` port. The
  member is optional, so `FileSource` does not name it. No store holds a
  credit, and nothing embeds or ranks it. A credit that fails starts no
  silence of its source, so each text still reads.
- A listing is complete or it raises `FileSourceError`. Only then is a
  file it leaves out gone. A source error is an `OSError` and keeps the
  file. A missing `svn` or `git` is a source error, never
  `FileNotFoundError`.
- A source turns each failure to read a reply into `FileSourceError`. Test
  a new reader of a reply with `mutations()` of
  `tests/unit/adapters/file_source/mutations.py`. A message shows the
  words of a server through `words_of()`, and its address through
  `shown_url()`.
- Give each connection to a server to `set_up()` of `adapters/_http.py`,
  and read each body through `read_within()`, so every byte of an answer
  has a deadline.
- Limit what one reply of a server can make ish hold: each answer, each
  file, each listing, and the output of each command. The limit of a
  listing holds 2 million files. The error names the limit. Stop every
  process that a source starts, after an error and at the exit of ish.
- Run each request of a source inside `guard()` of a `Silence`. Raise
  `SourceTimeout` for no answer in time, a timeout to connect too, and
  `FileSourceError` for every other failure. End the silence in
  `prepare()`. Log one warning for each silence, with `warn()`.
- Every search reads the index of each source beside its own, through
  `sources_beside()`, except a named directory that holds the path the
  search asked about. A search never asks a server. `refresh_indexes()`
  visits the named directories next and the trees on a server last. A
  tree whose server fails, or a directory that is gone, stops alone.
- A folder of names, such as `hwe`, is a directory under the trees base
  that holds no index of its own. A search of it reads each source and
  named directory whose name starts with it.
- A file in a tree cannot set `sources`, because the option chooses where
  the credentials of the user go.
- ish keeps no credential of a server. Ask `svn` or `git credential
  fill` for the one the user saved, and never prompt.
- A listing fetches no file content. A git source asks for the trees of
  one commit with `filter blob:none`, and a file only when a scan reads it.

