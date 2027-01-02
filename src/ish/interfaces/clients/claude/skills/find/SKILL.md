---
name: find
description: >-
  Find where something is in a codebase or a specification tree by meaning,
  with the ish tools. Use it when the user asks where something is handled,
  implemented, defined, tested, or documented, when a search for a keyword
  finds nothing or far too much, or when the user names ish. Do not use it
  for a literal string or an exact symbol name, which grep finds faster.
---

# Find where it is

ish ranks the chunks of a tree by how near their meaning is to a query. A
chunk is a function, a class, a method, or a section of a document. A
result is a pointer: a path, a line range, and a name. It is not evidence
of what the source says.

## Steps

1. When the tools take a `source`, the server reads two places: the tree
   on this machine, `here`, and a server, `server`. Call `about` first
   when you do not know which holds the subject. It says what each
   place holds, with the sentence of its owner and its counts. Name the
   `source` of each call when you know it, and ask the user when both
   could hold it.
2. Call `index_exists` for the tree. When it holds no chunks, tell the
   user. The first search builds an index, which embeds about one chunk a
   second, so ask before you search a large tree.
3. Call `search_code` with the subject in the words a comment or a
   document uses. Search for the subject, not for your conclusion. A query
   that states a conclusion finds text that looks like it.
4. Narrow a mixed list with a filter: `type` (`code`, `doc`, `test`,
   `config`), `lang`, `under` for a subtree, or `label`. `list` with the
   kind `types` or `labels` gives the values a tree has.
5. Read each chunk before you state what it says. Call `search_code` with
   `format: "text"`, or open the file at the lines. A heading, a symbol
   name, or a short comment does not show what the code does.
6. Before you report that the tree does not hold a thing, search again in
   other words and with a `type` filter. A source outside the top results
   can still be in the tree.
7. When other words found what the first ones missed, offer to add both to
   the wordbook with the `words` tool. The next search then finds it.
8. Report each source as `path:start-end`. Mark a statement that you
   infer, and did not read, as an inference.

## Where grep is the better tool

- An exact string or a symbol name that you know.
- One case of a large `switch`, or one row of a large table. ish holds the
  whole function or table as one chunk, so search the file it names.

## A tree on a server

A call with `source: "server"` reads the tree of the server. It ignores a
path, so narrow it with `under`. Say from which place each claim comes.
