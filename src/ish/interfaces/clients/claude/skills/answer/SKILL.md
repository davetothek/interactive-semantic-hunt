---
name: answer
description: >-
  Answer a question about a specification or a codebase from its own text,
  with a citation for each claim, through the ish ask tool. Use it when the
  user asks what a specification says, how something is specified or
  configured, or wants an answer with its sources. Do not use it to find a
  place in the code, which the find skill does.
---

# Answer from the tree

The `ask` tool searches the tree, reads the chunks it finds, and writes an
answer in which each claim cites a chunk. The language model of the user's
ish configuration writes it.

## Steps

1. Call `ask` with the question as the user wrote it. Add a `type` or a
   `label` only when the user names one. Set `brief` for a short answer.
   When the tools take a `source`, call `about` first if you do not know
   whether the tree or the server holds the subject, and name it.
2. When the tool reports that no language model is allowed, do not stop.
   Use the find skill, read the chunks, and write the answer yourself,
   with a citation for each claim.
3. Read what the reply says the documents leave open. Say that the tree
   does not cover a point. Do not fill it from what you know.
4. Give the answer with its `[n]` markers, then the sources by number, each
   as `path:start-end`.
5. Give the meaning of an acronym only when a source spells it out.

## What an answer is not

- It is not a search. For "where is X", use the find skill.
- It is not proof beyond its sources. A claim with no citation is yours,
  so mark it as an inference or leave it out.
