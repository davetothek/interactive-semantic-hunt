"""The tables of an index and of the shared vector store of a repository."""

from collections.abc import Mapping

# Bump when the tables change. An index of another schema is built again
# from its files, and keeps its vectors while VECTORS_VERSION stays, so
# the rebuild costs parsing and not embedding. No release opens an index of
# a higher schema, or of higher vectors. An index at MIGRATES_FROM
# keeps its rows as well, and moves its vectors into the shared store of
# its repository.
SCHEMA_VERSION = "5"
MIGRATES_FROM = "4"

# Bump when anything changes the meaning of the stored vectors of every
# model, such as the text that the embedder gets. A vector of another
# version is never mixed with one of this version: an index drops them,
# and the shared store of a repository takes a new name. A change for one
# model, such as its task prefixes, needs no bump. ``stored_name()`` of
# the embedders gives its vectors a name of their own.
VECTORS_VERSION = "1"

# Bump when ``terms_of()`` gives other words for a name. A refresh then
# writes the words of each name past ASCII again, and embeds nothing.
# The words of an ASCII name stay the same from one version to the next.
# The version is a row of ``meta``, not a schema, so an older release
# opens the index too. A release leaves the words of a higher version, and
# a file that it reads again gets the words of that release.
WORDS_VERSION = "2"

# The first schema whose index holds vectors of a known version. An index
# of this schema that records no version holds vectors of version 1. An
# older index holds vectors that no version names, and drops them.
VECTORS_NAMED_FROM = "5"

# The shared store of a repository, named in the index directory after a
# digest of the repository's common directory. A store of vectors after
# version 1 carries the version in its name as well.
SHARED_PREFIX = "vectors-"


def higher(stored: str | None, own: str) -> bool:
    """Return True when the version *stored* in an index is higher than *own*.

    A version that is no number has no order, so it is not higher.
    """
    if stored is None or not (stored.isdecimal() and own.isdecimal()):
        return False
    return int(stored) > int(own)


def too_new(meta: Mapping[str, str]) -> bool:
    """Return True when a newer ish wrote the index that holds *meta*.

    Its tables can have another form, or its vectors another meaning. A
    store that opened it would drop the first and mix the second.
    """
    return higher(meta.get("schema_version"), SCHEMA_VERSION) or higher(
        meta.get("vectors_version"), VECTORS_VERSION
    )


def shared_name(digest: str, version: str = "") -> str:
    """Return the file name of the shared store of the repository *digest* names.

    Name the store of vectors of *version*, or of VECTORS_VERSION.
    """
    version = version or VECTORS_VERSION
    if version == "1":
        return f"{SHARED_PREFIX}{digest}.db"
    return f"{SHARED_PREFIX}v{version}-{digest}.db"


# How the lexical index divides a name into words and stems each word. A
# search reads its query with the same tokenizer. This text is part of
# SCHEMA, so a change of it is a change of the tables.
TOKENIZER = "porter unicode61"

SCHEMA = f"""
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE files (
    path     TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size     INTEGER NOT NULL,
    version  TEXT
);

CREATE TABLE chunks (
    id           INTEGER PRIMARY KEY,
    path         TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
    content_hash TEXT NOT NULL,
    kind         TEXT NOT NULL,
    language     TEXT NOT NULL,
    symbol       TEXT,
    terms        TEXT NOT NULL,
    start_line   INTEGER NOT NULL,
    end_line     INTEGER NOT NULL,
    place        TEXT
);

CREATE INDEX chunks_by_path ON chunks(path);
CREATE INDEX chunks_by_hash ON chunks(content_hash);

-- Lexical half of the search. Keep the content in chunks and mirror it
-- here, so an exact identifier is findable when a vector misses it.
-- porter stems prose; unicode61 splits on the underscore, so a snake
-- case name matches both whole and in parts.
-- Lexical matching over the names only. The body is not stored, and
-- the lexical half runs only for a query that names something, which
-- matches on these columns anyway.
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    symbol, terms,
    content='chunks',
    content_rowid='id',
    tokenize='{TOKENIZER}'
);

CREATE TRIGGER chunks_fts_insert AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, symbol, terms)
    VALUES (new.id, new.symbol, new.terms);
END;

CREATE TRIGGER chunks_fts_delete AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, symbol, terms)
    VALUES ('delete', old.id, old.symbol, old.terms);
END;

"""

# Where a chunk of a file with no lines sits, such as a slide, as JSON.
# NULL for a file that is read in lines. An index made before the column
# existed gets it when it opens. It held no such chunk, so NULL is right
# for every row it has.
PLACES_SCHEMA = "ALTER TABLE main.chunks ADD COLUMN place TEXT"

# The name a server reads the version of a file by, such as a git blob
# id, with the mark a scan puts on it. NULL for a file on the disk with
# no mark. An index made before the column existed gets it when it
# opens, and fills it as a refresh reads each such file again.
FILE_VERSIONS_SCHEMA = "ALTER TABLE main.files ADD COLUMN version TEXT"

# The windows of a chunk: more vectors of it, one for each few lines of a
# long section of a document. An index made before the table existed
# gets it when it opens, and holds no window until its files are read
# again.
WINDOWS_SCHEMA = """
CREATE TABLE IF NOT EXISTS main.windows (
    chunk_id     INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS main.windows_by_chunk ON windows(chunk_id);
CREATE INDEX IF NOT EXISTS main.windows_by_hash ON windows(content_hash);
"""

# The rows of the tables that a chunk holds: a key for the name that each row
# defines, and no text. ``row_key()`` makes the key. The names are apart from
# ``chunks_fts``, so they change the BM25 score of no other query. An index made
# before the table existed gets it when it opens for a write, and holds no row
# until its files are read again. A reader of such an index finds no row. The
# primary key finds the chunks of a name, and the index the rows of a chunk that
# goes, also when an older ish deletes the chunk.
ROWS_SCHEMA = """
CREATE TABLE IF NOT EXISTS main.row_names (
    name     INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    PRIMARY KEY (name, chunk_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS main.row_names_by_chunk ON row_names(chunk_id);
"""

# Name each part that an index of this schema gets later, when a writer
# opens it, and that a reader needs. SQLite refuses the statement for an index
# that lacks one. ``row_names`` is not here, because ``rows_of()`` looks for that
# table itself, and a reader of an index with none finds no row.
EVERY_PART = """
SELECT place, version, chunk_id FROM main.chunks, main.files, main.windows LIMIT 0
"""

# The vectors, keyed by the text they stand for and the model that made
# them. The table lives in the shared store of the repository, or in the
# index itself for a tree outside any repository.
VECTORS_SCHEMA = """
CREATE TABLE IF NOT EXISTS {schema}.vectors (
    content_hash TEXT NOT NULL,
    model_id     TEXT NOT NULL,
    dim          INTEGER NOT NULL,
    data         BLOB NOT NULL,
    PRIMARY KEY (content_hash, model_id)
);
"""

# Read each vector of *source*.
VECTORS_OF = "SELECT content_hash, model_id, dim, data FROM {source}"

# Copy each vector that *target* does not have. A second copy changes nothing.
COPY_VECTORS = f"""
INSERT OR IGNORE INTO {{target}} (content_hash, model_id, dim, data)
{VECTORS_OF}
"""

# Read from a shared store each vector that the index ``tree`` holds too.
SHARED_VECTORS = """
SELECT kept.data FROM tree.vectors AS own
CROSS JOIN main.vectors AS kept USING (content_hash, model_id)
"""

# What a shared store says about itself, so a reader of the directory
# can tell it from an index.
SHARED_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS shared.meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO shared.meta (key, value) VALUES ('kind', 'vectors');
"""
