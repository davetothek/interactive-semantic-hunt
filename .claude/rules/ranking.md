---
paths:
  - "src/ish/application/ranking.py"
  - "src/ish/adapters/vector_store/**"
---

# Ranking

- The ranking policy lives once, in `application/ranking.py`. A store
  supplies two primitives to `rank()`, `_semantic()` and `_lexical()`, and
  one lookup, `rows_of()`. It supplies nothing else about ranking.
- The result filter runs inside the primitives, before the top slice. A
  filter applied after the slice starves a narrow filter.
- A filter that reads the path alone is a `FileFilter`. A store asks its
  `file` test once for each file, and still asks the filter for each chunk
  that it returns. It keeps no answer after a search, because the test can
  hold the gate of a server.
- Keep the `is_code_like` gate. The lexical half runs only for a query that
  names something: an underscore, an all-capital word, or mixed case.
  Fusing a lexical order into a plain description cost 10 points of top-1
  accuracy.
- `reorder()` orders the candidates, in the application, over `CANDIDATES`
  of the store. It moves a candidate by its type, by the words of the query
  in its text, and by a name. A store knows nothing of it.
- `with_rows()` runs after `reorder()`, and puts the chunks with a row of a
  name of the query near the top. A name is a whole word of the query, after
  the marks around it. A file name, a path, or a dotted name only holds one,
  and asks for no row. In a sentence, a word of capitals alone asks for none.
- Ask a store for the rows of all names of a query in one call of
  `rows_of()`. A pasted log holds dozens of names, and each call reads the
  ids of the whole matrix.
- A search over HTTP of the index of a tree above the served place looks up
  no row. That index holds names of files that the server does not serve, and
  the place of a result can tell of them. `build_search()` alone decides,
  where the owner of the index and the gate of the server meet.
- The order of a search is not the order of its scores. A caller that joins
  several searches joins them by place, as `merged()` and `candidates()` do.
- `texts_for_ranking()` alone reads the texts of the candidates. It asks no
  server, and reads through the files that the session reads through, so
  a server over HTTP judges each path again.
- Run `/benchmark` before any change to `SEMANTIC_WEIGHT`, `LEXICAL_WEIGHT`,
  `RRF_K`, the gate, the fusion, or a constant of `reorder()`, on all four
  sets of questions. Never choose a value on the LevelDB set, so that one
  set stays a fair test. Put the tables in the commit body.
- The reported score is the cosine similarity, whether or not the lexical
  half ran.
- A search asks a store for `CANDIDATES`, or for its limit when that is more.
  Past `MAX_FUSION_WIDTH`, no half offers more than the limit. Each chunk of a
  slice is built, once for each index.
- The lexical index holds `symbol` and `terms` only, never the body.
