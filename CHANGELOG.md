# Changelog

Everything a reader of the tool would want to know about a release, written
when the change is made rather than scraped from it afterwards.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the version numbers follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- A wordbook says which words mean the same, such as `leak = seal failure`. A search for
  one also looks for the others, in each interface and for `ish ask`. Write it in
  `.ish/words.txt` of a tree, or in `words.txt` beside your config file. `ish words` shows,
  finds, adds, and removes the words, and suggests abbreviations that the documents spell
  out. An agent does the same with the new `words` tool. ish says below the results which
  words it added. A server reads its own book for each client, and takes the words of
  yours that a query names.
  [`docs/configuration.md`](docs/configuration.md#say-which-words-mean-the-same) has the
  rules.

### Fixed

- A search for an exact name, such as `PUMP_MAX`, now finds the table that defines it
  when `hidden_types` keeps the type of the table out of a search. The rest of the type
  stays out, and a filter of the search still holds.
- `ish list chunks` with `--under` or `--label`, and the `list_chunks` tool, parse only the
  files that the filter takes. Before, a list of the chunks of one file parsed the whole
  tree.

## 0.37.0 - 2027-01-02

### Changed

- With `ask_warm`, a server over HTTP gets the files that `grep` reads from other servers
  when it starts, and keeps them while nobody calls it. The first `grep` after a start or
  a break of `mcp_idle_seconds` ended at its limit of 20 seconds, with files left.

### Fixed

- On a large tree, a `grep` of a server and the search for a name in `ish remote ask` take
  about half of the time. Before, `ish remote ask` could use all of the
  time for the names of a question before it read a file, and then it missed them.

## 0.36.0 - 2027-01-01

### Added

- A server over HTTP offers `grep`, which finds an exact text in the files that it
  serves: a macro, an error code, or a number. An agent calls it through `ish remote mcp`,
  and through `ish mcp` with the source `server`. It reads the files of the index and also
  those that `grepable` keeps out of the index, so an agent can now reach a generated
  table on a server. The reply has the shape of grep. Its last line says how many files
  were read and what was not, so an agent can tell "no file that ish reads holds it" from
  "not found so far". `docs/clients.md` gives the options and the bounds. A server of
  0.35.0 or before has no such tool, and the call says to update ish on the server.
- `ish remote ask` and a chat with a server now find an exact name of the question, such
  as a register or a macro. The server sends the lines around the name beside the results
  of the search, also from files that `grepable` keeps out of its index. This works with
  each language model. `/why` of a chat shows such a source as `exact name`. Both the
  server and the machine that asks need this release.

### Fixed

- A `path` that named one file which git ignores gave the text of that file, in
  `list_chunks` of a server over HTTP too. ish now asks git about the directory of the
  file, so such a file stays out of each reply.

## 0.35.0 - 2026-12-31

### Added

- A `-` before a label leaves out the files with that label. `label:-old` searches
  everything except the label `old`, and `label:board,-old` searches the files of `board`
  that are not `old`. The form is the same in a query, in `/label -old` of a chat, in
  `ISH_LABEL`, in the `label` option of a config file, and in the `label` argument of the
  MCP tools and of the Python API. On the line, write `--label=-old`. Tab offers each
  label to leave out after `label:-`. When no label has the name after the `-`, the
  results and the answers say so. A server of 0.34.0 or before cannot leave out a
  label, so a client refuses the filter and says to update ish on the server.
- A source of a package can give each of its files labels of its own, through the method
  `labels()`. `label:brakes` then narrows a search to one subject of a manual, with no rule
  in the config file. The lists of labels, the completion of `label:`, and the tools of the
  MCP server know these labels too. `docs/extending.md` says how to write the method.
- The picker, the chat, and the window show the labels that the tree has now. A label that
  came with a refresh of another process needs no restart.

### Changed

- The exact name of a row finds its table. A query of one name, such as `PUMP_SPEED_MAX`,
  gives each chunk with a row of that name first, and a longer query with the name gives
  them near the top. A file name, a path, or a dotted name, such as `pump_speed.py`, asks
  for no row. The names come from the first cell of each row, in every kind of document.
  The first refresh reads each file again. The names themselves need no embedding.
- A cell over several rows of an AsciiDoc table, such as `.4+|`, keeps its dot in the text
  of its chunk. ish took a line that starts with such a cell for the title of a block, and
  the text said that the cell covers four columns. The first refresh embeds the chunks with
  such a line again.
- A call of an MCP tool that names a server in `source` ignores a `path`, and its note
  says so. The tools of `ish remote mcp` do the same. The call failed before.
  `open_source`, `read_file`, and `chats` with an `action` still refuse a `path`.
- A second `--label` on the line adds to the first one, so `--label hwe --label specs`
  keeps the files with both labels, as `--label hwe specs` does. The last `--label`
  replaced the ones before it.

### Fixed

- A search inside a git submodule reads the index of the tree around it, when the options
  of that tree take the submodule as a whole. It said that the submodule has no index yet.
- A search finds a C or C++ file that only defines values, such as a header with the stack
  size of each task. Such a file gave no chunk. It now gives a chunk with the name of the
  file when it holds a constant or a macro with a body. A file of more than 400 characters
  divides at its blank lines, so a search finds one value among hundreds. A file
  that only declares variables still gives no chunk. A Verilog or SystemVerilog header of
  parameters divides in the same way. A large generated header, such as a
  register map, now gives chunks too. Leave it out with `exclude` or `grepable`. The next
  refresh reads every file again, and embeds only the new text.
- A search above a git submodule shows each place once. When the submodule and the
  repository around it each had an index with its files, each result of the submodule
  came twice, so a page of results held as few as half of the places that it can.

## 0.34.0 - 2026-12-30

### Added

- ish reads the pages of a Confluence wiki as a source. A `[[sources]]` entry with the URL
  `confluence+https://wiki.example.com/spaces/DEMO/pages/12345` names a page and each page
  below it, and one that ends with `/spaces/DEMO` names a whole space. A result opens the
  page on the wiki. git keeps the token for the wiki, and a refresh with no token shows the
  command that saves it. Each user of an ish server sees each page of the source that this
  token may read. `docs/configuration.md` says how to choose the token, and how to leave
  pages out. `confluence` is now a kind of ish, so no package of `extensions` can give it.
- A source of a package of `extensions` can say that the original of its files is a web
  page, with the member `web_original`. Each interface then opens the page in the
  browser: the CLI, the terminal apps, the window, VS Code, and Neovim. A preview still
  shows the text that ish read. On a machine with no desktop, ish shows the address of
  the page. The replies of the MCP tools give the address as `page`. The server and the
  client both need this release.
- The `link` of a `[[sources]]` entry takes `{number}`, the number in round brackets at the
  end of the name of a file, such as `12345` for `Start page (12345).md`.

### Fixed

- A search beside a source of another model is faster. ish looked for a vector of each
  passage of that source, though it has none for the model of the search. For a source
  of 30,812 passages, that took 22 ms of each search, and takes 3 ms now.
- A search is fast again after a return to a model that you used before. ish keeps the
  vectors of both models, so nothing in the index changed, and the file that makes a
  search fast stayed the one of the other model. Each search of a large tree then took
  2.1 s in place of 0.4 s until a file of the tree changed.
- The first search after a pause no longer waits for the embedding model. The daemon keeps
  the model of each tree loaded, but it sent one request for a model and then no more when
  all trees had the same settings. Ollama unloads a model after 5 minutes. The daemon now
  sends one small request for each model every 2 minutes.
- Trees with different settings no longer slow down an index run. Each one woke the
  embedding model every 30 seconds, and each request took a turn from the run.
- A source on a git server opens no window that asks for a password. git started the
  program of `GIT_ASKPASS`, `SSH_ASKPASS`, or `core.askPass`, and ish sent what a person
  typed. ish now asks the credential helpers of git alone, and says at once when none of
  them has a login.
- A source of a kept chat is read again with no list of its tree. ish listed the whole
  tree of a git or svn server first. When the server does not answer, or a file cannot
  be opened, ish now says so. It said that the file has no such lines.
- A file of a git or svn server that moved stays in the index when the server does not
  give its text at the new place. ish dropped the old place at once, so no search found the
  file until a later refresh got the text. The old place now stays until then. In a svn
  tree, this holds for the files of a folder that moved.
- On Windows, the Neovim client gives a link to a program that is no shell. Neovim itself
  uses `cmd.exe`, which can run the text after a `&` in a link of a server as a command.

## 0.33.0 - 2026-12-29

### Added

- The embedding models `embeddinggemma` and `embeddinggemma-2` get the task labels that
  they were trained with. The next refresh of an index that uses one of them embeds its
  chunks again. Run `ish index` on such a tree after the update. Until then, a search by
  meaning finds nothing in it. `docs/configuration.md` compares both with the default.
- A tree can say what it holds in `.ish/about.md`, and what a source, a folder, or a group
  of sources holds in `.ish/about/NAME.md`. `/about` in each chat shows the doc and a
  table of the parts, and `/about NAME` shows one part. It asks no model. With a filter
  set, such as `/label board`, it shows the doc of the part that passes, and nothing of the
  others. An answer about the whole tree starts with the first paragraph of the doc.
- `/about` ends with how long ago the index was checked. With a filter or a name, it is the
  age of the indexes that hold the chunks of that part. Of several, the one checked longest
  ago counts. The `about` tool gives it as `checked`.
- The `about` tool gives the doc as `doc`, and the largest folders as `folders`. `query`
  names one part.
- The `about` tool takes `lang`, `under`, `type`, and `label`, as `list` does. Its counts
  then hold only the chunks that pass, and only the sources with one.

### Changed

- A search looks for the words of the query in the text of 200 candidates, not
  only of the first 100. So it finds a right place that stood further down.
- The `about` tool is about three times as fast on a large index, because it lists the
  chunks once. A question about a whole server with a filter needs one count, not three.
- A question about a whole tree, such as "What does this tree do?", now starts with a
  table of the parts of the tree or the server. ish counts them in the index: up to 40
  named sources, and the 12 largest top folders. One row counts the others. A server of
  0.32.0 or older does not name the folders of its own tree, so their chunks show as "other
  files". A model then says what a part is for, only from the README at the top of
  that part. A part with no README keeps its row. Before, the answer described the one
  part that the search found first.

### Fixed

- A question such as "how do I trigger a fault to test the alarm" no longer
  lifts tests above the code. A question about a test still does.
- In the window, a reply that comes at once shows from its question. It could stay below
  the part that shows, because the window took its own scroll for one of the person.
- In the window, a block of code in an answer shows as it is written. A block of plain text
  lost the bars of a table and the numbers of a list, a `<` in code could show as `&lt;`,
  and a line that starts with `- ` in a block below an item of a list became an item.

## 0.32.0 - 2026-12-29

### Added

- The reply of `search_code` tells an editor client why a search found nothing and what
  helps, as `nothing` of `_meta`. `typing` says that a filter word is half typed. The
  text for an agent is the same.
- In Neovim, an empty list of results says why it is empty and what helps, such as
  `No type has the name cod.` The rows stay while a filter word is half typed, and an
  empty prompt says what a query can hold.
- In Neovim, `ctrl+c` in the window of an answer stops an answer that you wait for. `q`
  closes the window.
- `:checkhealth ish` in Neovim checks the version of Neovim, `ish` and `ish-mcp` on
  PATH, fzf-lua, and fzf. `ish install nvim` installs it.
- `ish-mcp --version` shows the version and exits.
- In Neovim, a second `:Ish ask` in a tab uses the window of the answer again. The
  earlier answer stays a buffer, and `ctrl+^` shows it.
- In Neovim, `F1` in the list of results shows the keys of ish in a window. `F1`, `q`,
  and `Esc` close it and give the list back.
- In Neovim, `:Ish resume` opens the last list again, with its query. Map
  `<Plug>(ish-resume)` to a key.
- In Neovim, `ctrl-l` in the list asks about the query, as `alt-enter` does.
- Esc or ctrl+c stops an answer in the chat of the terminal, and the box of the
  question says so while an answer runs. In the window, Send becomes a Stop button
  then, and Esc stops too. The model ends at once, also while it thinks. The part that
  shows stays on the screen, `/retry` asks the question again, and the chat does not
  keep the stopped answer. Under the keymap `vim`, Esc goes to the normal mode first.
- In the chat of the terminal, PageUp and PageDown scroll the chat while the small
  question field has the focus.
- In the window, the status line of Chat shows its keys, as the one of Search does. Each
  entry of both bars is a button that does what the key does. `open`, `copy`, and `stop`
  show only while they can act. A narrow window drops whole entries and keeps `f1`.
- In the window, `F1` shows the keys of the view on a card in Search, Chat, Trees, and
  Settings, and so does `?` outside a text field. The keys stand in groups, and the
  same keys, Esc, and a click outside close the card.
- In the window, `ctrl+y` copies the place of the marked result, of the file in the
  source view, or of the open source of Chat, as `path:line`. It works in the query and
  in the question too. A text field with a selection keeps its `ctrl+y`.
- In the window, a double click on a result opens it, as Enter does.
- In the window, each icon has a tooltip with what it does, and a name for a screen
  reader. The tooltip names the key too when the icon has one. Send and Stop beside the
  question show their name alone.
- In the picker and the chat of the terminal, a click on a key runs it: in the key bar,
  on the border of a box, and on the border of a screen such as F1 or F2. The field
  keeps the focus.
- `/copy` copies the last answer in the chat of the terminal and in the line chat. In
  the chat of the terminal, `copy answer` below each reply copies that reply.
- `ctrl+p` or `/search` in the chat of the terminal goes back to the search. The picker
  shows its query, its list, and the marked result again at once, and refreshes nothing
  twice. A chat of `ish chat` or `ish remote chat` opens the search of its tree or its
  server. While an answer runs, the first press says so, and a second one stops it.
  A held key or a double click stops nothing. `ctrl+l` in the search goes back to that
  chat while the query has no words, with its replies and its draft.
- Enter on the list of sources in the chat of the terminal opens the marked source. The
  key bar says `↵ open` while the list has the focus.
- In the window, Search and an empty Chat of a tree with no index have the button Index
  this tree. It builds the index and shows the progress in its place.
- In the window, an empty chat names what it reads, and offers three questions that a
  click puts in the field.
- In the window, a search and an answer that failed have the button Try again. With no
  language model set, Choose a model opens the step of the setup that sets one. That
  model answers from the next question on, with no new start of the window.
- In the picker, `ctrl+y` copies the command that builds the index of a tree that has
  none.

### Changed

- In a tree with no index, the picker of the terminal says so in the box of the results
  alone, and the preview stays empty. In a small window, the box takes the place of the
  preview too. When the window still cuts the text, a notice names the key that copies the
  command.
- In the picker, the box of the results says why it is empty, and what helps: the filter
  to remove, or the value that names no language, type, or label. The preview said
  "No results found.".
- In the picker, the results stay while you write a filter word such as `type:co`.
- In the picker, each count has a noun, such as `28 results · 2 ms`.
- An empty chat of the terminal names what it reads, and how to find the commands and
  the keys. In a tree with no index, it says so there.
- In the chat of the terminal, an answer that failed has the color of an error, and
  `/retry asks it again.` stands below it, or the line that names `/more`. The hint that
  names `language_model` shows only when no model is set.
- When the documents do not answer a question, the chat of the terminal lists what the
  model read under `Closest sources`, with no number.
- In the window, the list of an empty search says why it is empty and what helps, and the
  results stay while you write a filter word. A tree with no index says so there after
  each query, and no longer "No results.".
- In the window, an answer that failed has the color of an error, and names the settings
  of the language model only when none is set. When the documents do not answer a
  question, the panel says `Closest sources`, and no longer "Read, not cited".
- In the window, one result is `1 result`.
- An embedder that does not answer no longer ends the picker. The box of the results
  shows the reason, and the next key searches again.
- The command that a tree with no index names quotes a path with a space, so a shell
  reads it as one path.
- A question from the picker always starts a new chat, also after you come back from one.
  The chat before it is in the kept chats, and the new one keeps its model and its
  filters. In 80 columns, the key bar of the chat leaves out `↵ ask`, which the box of
  the question shows too.
- In the window, each copy says what it copied, such as `Copied chat.py:303`, for 2
  seconds. An arrow key in the list of results moves the mark and no longer scrolls the
  list away from it.
- In the window, a notice shows above the status line and covers no key. In Chat it
  shows below the title, so Send and Stop stay in view. A click on it goes to what lies
  under it, unless it says an error or a warning.
- In the window, Copy path of the preview shows `ctrl+y`, as the bar of the keys does. `y`
  still works outside a text field.
- In Neovim, the list of results looks like the picker of the terminal. A row shows the
  kind, the name, `path:line`, and a score bar. The header names the state of the index,
  its chunks, the side, and the keys. The prompt is `ish❯`.
- In Neovim, this machine is orange and a server is teal, as in each front end of ish,
  on a light and on a dark background. The number of a line that holds a word of the
  query has that color. Your own `IshLocal`, `IshServer`, and `IshHitNumber` win.
- In Neovim, `ctrl-y` copies the place of a result and keeps the list open.
- In Neovim, each option that you set for fzf-lua wins over the one of ish: a key, a
  color, the prompt, and the preview. Before, the keys and the prompt of ish won.
- The window draws the dark mode of the scheme `gruvbox` in its hard background
  everywhere: the page, the chat, the preview, and each card. A line divides them. The
  open chat in the list, the fields, and a block of code in an answer are one step
  lighter.
- `ish` starts faster. `ish --version` takes less than half the time, and a search
  or `ish list` about 40 ms less. A command loads a parser, a language model, or the
  picker only when it uses one.
- The picker and the chat of the terminal start in the colors of ish: `ish-ink` on a
  dark terminal and `ish-paper` on a light one. They keep `ansi-dark` or `ansi-light`,
  the colors of the terminal, when the terminal does not name its background, when it
  shows fewer than 256 colors, and when `NO_COLOR` is set. A theme that you set, or kept
  with `ctrl+t`, stays. To go back to the colors of the terminal, press `ctrl+t` until
  the picker names `ansi-dark` or `ansi-light`, or choose one on F2.
- A search finds the right code first more often: 60 % of 90 questions about ish against
  40 %, and 45 % of 40 about LevelDB against 30 %. A test no longer stands above the code
  that it tests, unless the query asks for a test. The words of the query count in the
  text of a result, and a query that is one name finds the chunk of that name first. A
  question that a guide answers can find code first. Add `type:doc` to find the guide.
  `--no-hybrid` gives the order of the vectors alone.
- When an answer comes in the chat of the terminal or of the window, its question goes
  to the top, and the answer shows from its first line. A short answer shows whole. A
  person who scrolled up keeps the place, and one at the end follows the answer.
- ctrl+c in the chat of the terminal ends the chat only when no answer runs.
- The window keeps a question, `/retry`, or `/edit` that you send while an answer runs
  in the field, and says why. Before, it waited for its turn. The other commands work
  during an answer. A filter, a model, or a pin that you set then counts from the next
  answer.
- The key bar of the chat of the terminal names the commands, the filters, and the key
  that quits. A narrow bar leaves out the least important keys first, so `^l chats` and
  `^n new` show in 80 columns. In the normal mode of `vim` they need more columns.
- F1 in the terminal lists the keys under headings, each action once. A click outside
  the list closes it.
- In the picker, one click marks a result and shows its preview. A double click opens
  the result.
- In the terminal, the box that has the focus has the border in the color of the side. A
  letter typed on the replies, the sources, or the filters goes to the question.

### Fixed

- With the Python 3.12.3 of Ubuntu 24.04, a path after an option works, such as
  `ish "reset cause" -i src`. ish said that it did not know the argument.
- When the answer to a question that you changed with `/edit` fails, `/retry` asks the
  changed question. It asked the question before the change, and replaced its answer.
- In the picker and the chat of the terminal, no text such as `]11;rgb:1d1d/2020/2121`
  comes into the field over a slow connection. It is the answer of the terminal to the
  question about its background, and it could come after the window opened.
- A key that you press while the picker or the chat of the terminal starts comes into
  the field. Before, the window dropped it. Text that you type while one of the two
  follows the other comes into the field of the next one.
- In the window, the steps of a question no longer show over its answer.
  An answer that came in one piece could stay hidden behind them.
- In the terminal, alt+Enter works in every terminal that sends it as Escape and
  Enter, and in tmux. In the chat it writes a new line, and in the picker it asks
  about the query. Before, it read as Enter there, so the chat sent a question that
  was not ready. The guide names the settings of tmux for Shift+Enter.
- In Neovim, a result that you open, and a source that `gf` opens from an answer, shows
  from its first line, a few lines below the top of the window. The first line stood at
  the bottom of the window, with the rest of the result below it.
- In Neovim, an answer that you close stops its `ish ask`, and so does the end of Neovim.
  The command ran on, and its model with it.
- In Neovim, a search and a question say why they do nothing after you said no to an
  index: `ish: this tree has no index. :Ish index builds one.`
- In Neovim, a search with no result says `No results for QUERY` in the list. A search
  whose process ended says that it got no answer.
- In Neovim, `:Ish search`, `:Ish ask`, and `:Ish ask!` work again after the `ish-mcp`
  process hung or ended. The client starts it again after 10 seconds with no answer, and
  says so when that does not help. A process that ended while the client asked about the
  index no longer leads to the offer to build one. When the process names its fault, such
  as a config file that does not parse, the client shows it.
- In Neovim, `:Ish search` and `:Ish ask` say that they look for an index when that takes
  a moment. A second press while you wait opens no second window and asks no second
  question of the model.
- In Neovim, the bar of a refresh leaves the statusline when the refresh ends. A late
  answer about the index could put it back until the next refresh.
- In Neovim, you can mark several results in the list, with `shift-Tab` or `alt-a`, and
  `Enter` sends them to the quickfix list. The list took no mark.
- In the picker and the chat of the terminal, the window shows dimmed behind the keys on
  F1, the settings on F2, and each list. Before, the terminal went blank behind them.
  Under `ansi-dark` and `ansi-light`, the text of the window goes dim, and its borders
  and its marked row keep their colors.
- `ish gui --browser` ends with one line when you press `ctrl+c` twice. The second press
  wrote a traceback of the web server.
- In the window, a search that fails clears the results of the query before, and says
  why it failed in their place. A half-typed `under:` still keeps the results, now also
  on the side of the server.
- In the window and in the picker, a search says so when the index holds vectors of
  another width than the model gives. Before, nothing showed. The picker ends with the
  error, as for each other failure of a search on this machine.
- In the picker, a half-typed `under:` shows no error of the server.
- In the window, no empty strip stands above the views, and the status line no longer
  covers the end of a view.
- In view Trees of the window, a long message in the Daemon card wraps inside the card. It
  ran into the card beside it.
- In the window, the question field has the focus after a click on Chat, also while Chat
  shows, after a click on a kept chat or on New chat, after `ctrl+n`, and after
  `alt+Enter` in Search.
- In the window, Read file shows a file of up to 2,000 lines whole, and scrolls to the
  result. It left out each line more than 200 lines above the result.
- A chat that you open from the picker of the terminal keeps the theme of the picker, also
  one that you chose with `ctrl+t` a moment before.
- When the chat of the terminal or the window ends, the model that still answers ends
  too.

## 0.31.0 - 2026-12-28

### Added

- In the chat of the terminal, `ctrl+g` makes the question field large, and small
  again. A large field takes about 40 % of the window, wraps its lines, and leaves the
  answer its room, also while the list of the commands shows. The size stays after a
  question, and for as long as the chat is open.
- The question field of the chat of the terminal holds several lines in both sizes. A
  backslash at the end of the line and Enter write a new line. Shift+Enter and alt+Enter
  do too, in a terminal that sends them. Enter sends the question. A paste keeps the line
  breaks inside it, and drops the ones at its end. A small field names the line that it
  shows. In the normal mode of Vim, `j` and `k` move between the lines of the question,
  and scroll the chat from the first or the last one.
- In the Chat view of the window, `ctrl+g` or a button makes the question field large,
  about 40 % of the height of the window, and small again. The small field grows
  with its text up to about 8 lines. A longer text scrolls inside the field in both
  sizes.
- The Chat view of the window offers `/new` in the list of the commands. It starts a
  new chat, as `ctrl+n` does.
- In Neovim, `:Ish ask!` opens a floating window for a question of several
  lines. `require('utils.ish_ask').ask(nil, { large = true })` does the same
  from a mapping. `ctrl+s` sends the question. The client chooses this tree or
  the server before the window opens, so no written question is lost.

### Changed

- In the window, a long line of a document wraps beside its number, in the preview of
  Search, in a source card of Chat, and in the view of Read file. Each line keeps its
  number. A line of code still scrolls sideways. In all three places, a copy of a
  selection holds no line number.
- In the terminal, a long line of a document wraps beside its number, in the preview of
  the picker and of the chat, at 100 characters at most. A copy of a selection gives the
  text of the file, with no line break where a line wraps. The preview opens with the
  lines above the result in a quarter of its rows at most. A line of code still ends in
  `…`.
- Neovim asks its questions of yes or no as `[Y]es, [N]o`. A typed `y` or
  `yes`, in capitals or small letters, is a yes. Before, the dialog ended at
  the first letter, and the other letters of `yes` ran as commands. The
  question about an index is one short line, after a notice of what a build
  costs.

### Fixed

- In the view of Read file, a long heading takes two rows at most and no longer covers
  Open in editor and Copy lines. The pointer over the heading shows all of it.
- In the window, a line number reads in every code style. A dark style such as
  `github-dark` in a light window drew the numbers of a result black on black, and a
  light style in a dark window drew them, and the plain text, white on white.
- In the window, a block of code in an answer that names its language takes the
  background of the code style. Before, the colors of a dark style showed on the light
  page.
- A color of a code style that is too faint for its background is drawn stronger, such
  as the comments of `nord` and `vim`.
- In the preview of the terminal, the number of a line that holds a word of the query
  reads in every theme that names its colors, and the number of a line outside the
  result stands back.
- With the keymap `vim`, alt+Backspace in the normal mode edits neither the query of the
  picker nor the question of the chat.
- In the Chat view of the window, a new chat ends a `/edit` that waits. The next
  question then asks as a new question.
- In the Chat view of the window, a new chat that you start while an answer is on its
  way gets no part of that answer. The answer ends in the chat that asked for it, and
  the list of the kept chats shows it there. If you go back to that chat, the answer
  shows when it comes.
- A chat that you delete while an answer for it is on its way stays deleted.
- In a low window, the list of the commands of the Chat view no longer pushes the
  question field under the status line. The list shrinks, and scrolls.
- The `complete_filter` tool completes a filter word after a line break or a tab, as it
  does after a space. The Chat view of VS Code uses it for a question of several lines.
- In Neovim, the answer window still showed "Waiting for the answer" when the
  client offered to ask the server. It now shows the closest sources of this
  tree before the offer.

## 0.30.1 - 2026-12-28

### Fixed

- `search_code`, `ask`, and `chat` give the `lines` of a page, a slide, a section, or a
  block of cells beside its place, as `sources` does. An editor client opens such a
  source of a server by them.
- In the Chat view of the window, a second click on a source of the list closes it.
- `ish install service`, and the switch of the window, end the `ish daemon` that a
  program or a person started, and the service takes over. Before, the new service
  ended at once and said nothing, and it started at the next login.

## 0.30.0 - 2026-12-28

### Update from 0.29.0

1. Run `ish uninstall service` before the update when `ish service` is installed. The
   server of the old release then ends, and no longer holds an index.
2. Update ish. The daemon reads the config files alone. So rename `serve_trees` to
   `watch_trees` in `~/.config/ish/config.toml`, or run `ish watch PATH` for each
   folder. Move each `ISH_*` variable about the content of an index, such as
   `ISH_EXCLUDE`, to a config file. `ish doctor` names these variables.
3. Run `ish install service` to start the daemon at each login. Without it, the first
   program that needs the daemon starts one.
4. Start each program that runs `ish mcp` again once, such as an editor or an agent.

### Added

- `ish gui --browser` prints the address of the window on stderr once the
  window answers, and so does `ish gui` where no desktop window can open.
  `--port N` chooses the port of such a tab, so an SSH tunnel can stay the
  same.
- `ollama_host` names the Ollama daemon for the embedder and the language
  model. It wins over the variable `OLLAMA_HOST`. A config file in a tree
  cannot set it, because the daemon gets the text of the tree and each query.
- `ish doctor` shows the address of the Ollama daemon.
- `ish doctor` says whether an `ish daemon` runs, which release and install it is,
  who started it, and why none answers. It gives a line for each path of
  `watch_trees`, with its last check and why its last refresh failed.
- `ish doctor` names each `ISH_*` variable that sets an option about the content of an
  index, because it does not change a stored index. It gives the config file to set the
  option in. It names a proxy variable or an `OLLAMA_HOST`
  that the daemon does not get, because the value holds more than an address. It
  says when a URL of `sources` holds a password. These lines show no password.
- The error for an entry of `remotes` with no usable name gives its number, and quotes
  no text that is not a URL. Before, it could show a password.
- `ish watch PATH` adds folders to the list of `ish daemon`, `ish unwatch PATH`
  removes them, and `ish watch` shows each one with what the daemon does with it.
  A daemon that runs takes a change within 30 seconds. The switch Watch of the window does the same.
  Before, a change started the service again, which ended a refresh.
- `ish daemon status` shows the daemon that runs and the state of each index. It
  says when the service starts an older ish than this one, and how to change that.
  `ish daemon stop` ends the daemon, also one of another version or one that does not
  answer. `ish daemon restart` ends it and starts another one in the background,
  through the service when it is installed. They work for each daemon, whoever
  started it. On Windows, ish ends no daemon that does not answer, and says how you
  can.
- `daemon = "never"` lets ish start no daemon in the background. ish still uses
  one that runs, and `ish daemon restart` still starts an installed service. A config
  file in a tree cannot set it. ish starts none either for a value that it does not
  know, such as `false`, and says so.
- A program of yours can call `ish daemon` over a private socket on Linux and
  macOS, and over a named pipe with a key on Windows. A call asks for a refresh
  with its progress, for the state of an index, or for the end of the daemon. When
  the socket or the pipe does not open, the
  log of the daemon says so once, and the daemon goes on.
- `ish daemon` ends by itself after an update of ish, and when the config names
  another `cache_dir`. The exit code is 75, so systemd and launchd start it again.
  In a terminal and on Windows, the next program that needs it starts one. One line
  says why it ended.
- `ish update` ends the daemon first, lets no program start one during the update,
  and then starts the service, or a daemon in the background when one ran before.
  It does so after an update that fails too. SIGTERM does not end the update in the
  middle. With
  `daemon = "never"` and no service, it leaves the daemon alone. That daemon ends by
  itself after an update that works, and you start the next one.
- `ish daemon --detached` writes the log to `daemon.log` in the state directory,
  for a program that starts the daemon and leaves. For an error that ish did not
  raise, the file shows the type, the place, and the reason of the system.
- ish records when the last complete check of an index ended, in a `.checked`
  file beside the index. `index_status` of `ish-mcp` gives the age in the line
  `checked`. An index with no such time shows `not on record`. `Ish.checks()`
  gives the times to a Python program.
- `ish QUERY`, `ish ask`, and `ish list` say on stderr how old the index is, when it
  is not current: when its last check was, that a refresh runs and how far it is,
  why no daemon can refresh it, or why the last refresh failed. The picker, the
  chats, and the window say so too. `Ish.reach()` gives the text to a Python program.
  When the index of the tree is current, or the tree has none, they say it of a
  source beside the tree.
- The Daemon card in Trees of `ish gui` says whether the daemon runs, which version
  and install, who started it, and its last problem. It starts, stops, and restarts
  the daemon. The switch Start at login installs the service, or removes it.
- `ish index --here` and `Ish.index(here=True)` refresh the index in their own
  process. ish refuses that while a daemon answers that writes the same indexes.

### Changed

- Trees of `ish gui` shows what the daemon says of each tree: the trees before one
  that waits, the count of a refresh, why a refresh failed, or how old the index
  is. The Daemon card stands where the Service card stood, and the switch Watch where
  Keep current stood. Trees lists the trees opened last and the watched trees alone.
- Delete the index in the window refuses a watched tree and an index that another
  program writes, with the text of `ish --forget`.
- The Update button of the window ends the daemon and lets no program start one
  during the update, as `ish update` does.
- The window opens another tree while Refresh or Build the index runs. The daemon goes
  on with the refresh.
- `ish doctor` lists the `ish daemon` and its indexer beside each `ish-mcp`, and no
  longer says that an `ish-mcp` refreshes the index. An installed service that is
  stopped is no warning while `watch_trees` names no path. A check that gives no
  answer ends: the check of a watched path after 10 seconds, another one after 60.
  When the disk of a tree with an index does not answer, the report ends after 20
  seconds and says so. A config file that does not parse gets a line, and no
  traceback.
- A search only reads. `ish QUERY`, `ish ask`, `ish list`, the picker, the chats, the
  window, and the questions of `Ish` answer at once from the stored index and write
  nothing to it. Behind the answer, the `ish daemon` refreshes each index that they
  read, and they start a daemon when none runs. An edit since the last refresh shows
  in the next search. To find it in the first one, run `ish --refresh QUERY`. Before,
  a search read the tree for changes and embedded them before it answered. A Python
  program tells the daemon as it closes its `Ish`, so use `with`.
- `ish mcp` only reads a stored index, on stdio and over HTTP. Each answer comes at
  once from what is stored. Behind it, the `ish daemon` refreshes each index that
  the call read, and starts when none runs. The `note` of a reply says how old the
  index is, when it is not current. Over HTTP, it gives the age alone. Before,
  `ish mcp` refreshed each tree itself on a thread, and the tree of the first
  question before it answered. An edit since the last refresh now shows in a later
  call.
- `refresh_index` of `ish mcp` asks the daemon and returns at once. When no daemon
  can start, the call fails with the reason, and `ish index --here` does the work.
  Over HTTP, the log of the server has the reason.
- `index_status` of `ish mcp` has no line `kept by`. The line `problem` says why the
  last refresh failed, also for a source beside the tree. Over HTTP, no reply gives
  that line.
- `sources` of `ish mcp --http` gives `complete`, because a `note` can now give the
  age alone. `ish remote ask` ends with exit code 0 for such an answer. An older
  `ish remote ask` ends with 3 for each note, so update each client.
- After an update, a call of `ish mcp` on an index with the tables of an older ish
  fails, and asks the daemon to convert the index. Call it again a moment later. When
  another index answers, such as that of a source, the reply names the one left out.
- A search in a folder of an indexed tree, or in a parent of several, gets each of
  these indexes refreshed as a whole. Before, a search of a parent refreshed none.
- To quit the picker or a chat, or to open another tree there, leaves the refresh to
  the daemon, which goes on with it.
- `Ish.refresh()` of a stored index goes through the daemon too. It raises nothing
  when no daemon can refresh the index, and `Ish.reach()` says why. The methods of
  `Ish` that read take no `stored` any more, because each read takes what is stored.
- `ish index`, `ish --refresh`, and Refresh and Build in the window run in the
  `ish daemon`, and start one when none runs. They show its progress. Ctrl+c ends
  the command alone, and the daemon goes on. When no daemon can start, they name
  `ish index --here`. In a script or a container that wants no daemon, run
  `ish index --here`.
- `ish index PATH` does what `ish --refresh PATH` does: it refreshes each index at or
  below the path, and each place and tree of `sources`. It waits for the refresh of a
  tree that a daemon keeps, and gives the count after it. Before, it asked the
  daemon and gave the old count. With `--no-federate`, both also build the index of a
  folder that has indexes below it.
- `ish index` and `--refresh` give the reason of an index that stays as it is. The
  exit code is 1 when that is the index of the path, or when no index got a
  refresh. When the daemon cannot use the model, or cannot read a tree on a server,
  they also name `ish daemon restart`, because the daemon keeps the environment that
  it started with. `--refresh` before a search warns, and the search goes on.
- The log of the daemon has the warnings of a run about files, such as one that no
  parser can read. `ish index --here` shows them on the terminal.
- `--ollama-host`, `--ollama-pull`, and their variables do not reach the daemon.
  `ish index` and `--refresh` say so, and name the config file of the user.
- `ish --forget`, and the delete of an index in the window, refuse a path that
  `ish watch` lists, and name `ish unwatch`. For any other index they end its use in
  the daemon first.
- `Ish.index()` replaces `Ish.refresh_all()`, and returns the number of chunks. It
  raises `NotRefreshed` when the index of the path stays as it is.
- `watch_trees` replaces `serve_trees`, and `ISH_WATCH_TREES` replaces
  `ISH_SERVE_TREES`. ish warns of the old name as an unknown option and reads no path
  from it. `ish daemon` then refreshes only the indexes that a program uses.
- A path of `watch_trees` means its own trees alone. Before, the server also refreshed
  every other checkout of the repository. A worktree now gets a refresh while a
  program uses it, or when you watch it too. It still shares the vectors of the
  repository, so it embeds only the texts that differ.
- `ish daemon` replaces `ish serve`, and `ish-daemon` replaces `ish-serve`. It
  keeps the trees that `watch_trees` names, and takes no tree on its line. What
  to run in place of each old command:
  - `ish serve PATH`: `ish watch PATH` once, then `ish daemon`. A container can
    run `ISH_WATCH_TREES=PATH ish daemon`.
  - `ish serve --once PATH`: `ish index PATH`.
  - the service: `ish install service`, once after the update. The service of
    an earlier release ends with an error until then. The command removes the old
    service and installs the new one, which has the name `ish-daemon`. It also does
    so with no path in `watch_trees`.
- `ish daemon` with no path in `watch_trees` says how to add one, and waits for a
  path or for a program that calls it. It ends an hour after its last use.
  `ish doctor` names such a daemon too.
- `ish daemon` waits 30 s after a failed refresh, then 1, 5, and 30 minutes. A
  client that asks for a refresh ends the wait. Before, it tried again on each
  interval.
- `ish daemon` keeps a tree in its list when its folder is gone, and looks again.
  Before, the server dropped the tree, or did not start.
- One `ish daemon` runs for each data directory of a user, and a second one exits.
  On a disk that has no file locks, a second one warns and runs too.
- `ish daemon` refreshes each index on the `refresh_seconds` of its own tree.
  Before, one interval held for every index below a path of the list.
- `ish daemon` refreshes each index in a child process, which leaves after a
  refresh that changed an index. An idle `ish daemon` holds about 30 MB of
  memory. `ish serve` held 90 after the first index of this repository. ctrl+c
  and `SIGTERM` end the daemon during a refresh, and each file that the refresh
  wrote stays.
- A first index of hours, a network disk that does not answer, or a file that
  ends its parser does not hold the other trees of `ish daemon`. A second refresh
  starts after 10 s. When more work waits, the newer refresh stops after a
  minute, keeps its vectors, and goes on later. The daemon ends a refresh that
  gives no sign for 45 or 90 minutes, and leaves that index for 6 hours. Two
  checkouts of one repository refresh in turn, because they share vectors. After
  two parsers in a row end their process, it leaves the last file until the file
  changes.
- When a refresh of `ish daemon` fails with an error that ish has no text for, the
  log gives the type and the place of the error. It leaves the text out, because
  the text can hold a secret.
- The config files alone decide what a stored index holds, through options such
  as `max_chunks`, `exclude`, `model`, and `sources`. An `ISH_*` variable, a
  flag, a keyword of `Ish`, and a file that `--config` or `ISH_CONFIG` names do
  not change these options there. This holds for each search, `ish index`,
  `--refresh`, `ish daemon`, and `ish mcp`. Before, two programs with different
  variables read every file of one index again in turn. ish warns once for each
  such option and names the file to set it in. Move the option there before you
  update a server that sets one, such as `ISH_SOURCES` in a container. With
  `ISH_MODEL` or `ISH_EMBEDDER` left in place, the next refresh embeds the whole
  index again with the model of the files. An index in memory (`--no-cache`)
  and a listing of the disk still take every option.
- In a folder of an indexed tree, the config files of that tree decide the
  options of the index: its model, its parsers, and its encodings. `ish index`
  there refreshes the whole index of the tree, and names it. A folder with a
  config file of its own gets no second index of the same files. Before, the
  two divided the files in turn, and each refresh read every file of the folder
  again. To index a folder that git ignores, name it in `unignore` of the tree.
  When the index holds nothing of a folder, a search of it, `ish ask`, the
  picker, the window, and `ish index` say so. They give the line to write when
  git can be the cause.
  A folder that has an index of its own already keeps it, and ish deletes
  nothing. `ish --forget FOLDER` removes it, and a search of the folder then
  reads the index of the tree above.
- A model that this machine cannot get stops the refresh of its own tree alone,
  in a refresh of several trees.
- A search with `--refresh` reads what that refresh stored, and refreshes
  nothing itself. A chat that you open from the picker still refreshes the tree.
- ish names an unknown option of a config file once in a process. Before,
  `ish serve` named it in each refresh.
- An address of the Ollama daemon that holds a user or a query gives an error,
  and ish sends no request. Before, a proxy got the user and the password in
  clear text.
- An older ish leaves an index whose files a newer ish divided. It warns once,
  and a search still answers from the index. Before, an old `ish mcp` or
  `ish serve` and a new one read every file of the index again in turn. Update
  the older one, or take the index with `ish index --reindex PATH`. This release is
  the first with the rule. `ish daemon status`, `ish doctor`, and each client say
  why the daemon leaves an index.
- No search makes, changes, or drops a table, or writes a matrix file. An index with
  the tables of an older ish answers no search. The search says so, and the
  `ish daemon` converts the index, so search again a moment later. A search of several
  indexes leaves it out with a warning. Before, the search converted it itself.

### Removed

- `ish service`, which is a search for that word now. What to run in place of each
  old command:
  - `ish service`: `ish watch` for the paths, and `ish install` for the service.
  - `ish service add PATH` and `ish service remove PATH`: `ish watch PATH` and
    `ish unwatch PATH`. To search for one of these two new words, use
    `ish search watch` or `ish -- watch`.
  - `ish service start` and `ish service restart`: `ish daemon restart`.
  - `ish service stop`: `ish daemon stop`.
  - `ish service refresh`: `ish index PATH`.
- The status file of each tree in the run-time directory. The daemon gives its state
  to each program that asks. A file of an older release stays there and does no harm.

### Fixed

- A search finds a file while another program writes its rows again, such as in
  `ish index --reindex`. Before, one search at that moment could miss it.
- `ish daemon` builds the index of a worktree that `watch_trees` names, also when
  another checkout of its repository has an index, and when the worktree is inside
  that checkout.
- `ish install` and the Daemon card of the window go on when
  the service program of the system prints a byte that does not decode. Before,
  such a byte ended the command with a traceback.
- ctrl+c in the walk of a tree always ends `ish index`. Before, the run could go
  on.
- A search, a listing, and a status answer from an index in a directory that
  the user may not write. A search says that the last refresh failed. Before, each
  of them could fail with an error of SQLite. When SQLite cannot open an index at
  all, the error names the tree and the file.
- An open picker, window, or `ish mcp` closes an index that another program
  built again. Before, it kept each old file open until it ended.
- An open session of a parent reads an index that another program was making as
  the session looked. Before, it could leave that index out until it ended.
- A program that closes an index that another program built again leaves the matrix
  file of the new index alone. Before, it could write its old vectors there, and a
  search then ranked with them.
- An answer from a PDF that docling read writes nothing beside the index.
- Ctrl-C ends `ish-gui` with one line and exit 130, as it ends `ish gui`.
  It printed a traceback.
- An error about the Ollama daemon shows no user, no password, and no query of
  its address.
- A refresh after a change of `model` or `embedder` embeds each stored chunk
  with the new model. Before, a search by meaning missed each unchanged file
  until `ish index --reindex`.
- `--refresh` and `ish daemon` do not empty the
  index of a source that the user config file does not name. Before, a refresh
  of a directory that holds the index directory, such as the home directory,
  did so.
- A search finds each chunk after another checkout of the repository embeds its
  text. Before, a search during that work saved a matrix file without the
  chunk, and later searches by meaning missed it.
- ish keeps the files of a package of `extensions` in an index when the package
  is not installed. Before, two installs, one without the package, removed and
  added its files in turn. ish now leaves such an index and names the package.
- An ish that opens the index of a newer one with other tables changes nothing
  and says to update. Before, it deleted every table and built the index again.
  The other indexes of a search still answer.
- When a damaged index stops the change to the tables of a new release, ish names
  the file and the command that deletes it. A search leaves the index out with a
  warning, and `ish daemon` goes on with its other trees. An open picker, window,
  or `ish mcp` reads the index again after the repair.
- `ish index` and a plain search in the directory of a source that the user
  config file does not name no longer empty its index. `ish index` says why it
  changes nothing.
- A search of a repository inside an indexed plain folder no longer drops the
  files that git ignores there from the index of the folder. The next refresh of
  the folder added them again.
- A new file of a repository inside an indexed plain folder joins the results
  after the next search of it. Before, a server on another worktree of that
  repository counted as the one that refreshes the folder, and it never did.
- The errors of the `llama.cpp` and `st` backends name the config file to set
  `embedder` and `model` in. They named flags. The Settings view no longer says
  that a variable wins for an option that only the config files decide.
- A config file that ish cannot read, or with a value that it cannot use, such
  as a wrong regular expression in `exclude`, stops the refresh of its own tree
  alone. Before, `--refresh`, `ish serve`, and `ish mcp` refreshed no tree after
  it, and `ish serve` did not start.
- A config file in a folder that does not open is an error that names the file, on
  each release of Python. On 3.14 ish passed over the file in silence, and took other
  options for the tree. On 3.12 and 3.13 some programs, such as `ish mcp` and
  `ish doctor`, ended with a traceback.
- `ish mcp` and `ish gui` say in one line which config file does not read. They ended
  with a traceback.
- The Settings view and the other places that write an option no longer put a new
  file in place of a link to a config file that ish cannot look at.
- `ish doctor` no longer says that a watched folder is gone, and to run `ish unwatch`,
  when the folder only does not open.

## 0.29.0 - 2026-12-26

### Added

- The option `extensions` names installed packages that give ish a parser
  or a file source, such as `extensions = ["ish-wiki"]`. A `sources` URL
  such as `wiki+https://` then reads a tree through the package. A URL with
  an unknown name before `+` is an error of `sources`. Before, only the
  refresh of that tree failed. `ish doctor` lists what each package gives.
- A `[[sources]]` table takes `credit`, one line that names whom the texts of
  the source come from and their license. ish shows it once wherever it shows
  a text of that source: in the terminal, the window, a copy, an export, the
  replies of the MCP tools, and the editor clients. A package of `extensions`
  can give the credit of its sources, and a server gives it to `ish remote`.
- More keys of Vim with the keymap `vim`, in the picker, the chat of the
  terminal, and the Chat view of the window: text objects such as `ciw`,
  `di"`, and `dib`, `f` `F` `t` `T` with `;` and `,`, counts such as `3w` and
  `d2w`, `W` `B` `E` `ge` `gE`, `r` `s` `S` `X` `~` `Y`, `y` with a motion,
  `p`, `P`, and `.`. The register stays in the field and never reaches the
  clipboard. After `d`, `c`, or `y`, each motion works, `j` and `k` too.
- The list of the keys on F1 in the terminal scrolls with the arrows and
  with page up and page down, when it is longer than the terminal.

### Changed

- When a parser in `~/.config/ish/parsers/` comes, goes, or changes, the next
  refresh reads every file again and keeps the vectors of unchanged chunks.
  A refresh of a folder reads the files of that folder. The next refresh that
  reaches the other files reads them. Before, an unchanged file kept its old
  chunks until `ish index --reindex`. If you already have a parser there, the
  first refresh of each tree after this update reads every file again, once.
  Start every `ish serve` and `ish mcp` that runs again after the update.
  Otherwise the old and the new release read every file again in turn.
- A password in the URL or the `link` of a `sources` entry is an error. Save
  the login with `svn info URL` or in a credential helper of git, or use an
  SSH key for `svn+ssh://`.

### Fixed

- One program writes an index at a time. Before, `ish --sweep` during a
  refresh could delete the vector of a new chunk. No search by meaning then
  found the chunk, and no later refresh repaired it. A search, a server, or a
  window that finds the index in use reads what is stored and does not wait.
  The picker, a chat, the window, and a server refresh when the other program
  ends. The window stays in use while its Refresh waits. `ish index`,
  `--refresh`, `--forget`, `--sweep`, and `ish-serve --once` wait and say so.
  ish keeps a `.lock` file beside each index and beside the vectors that the
  indexes of a repository share, and never deletes it. When that file does
  not open, these commands stop with an error that names it. `ish-serve --once`
  exits with 1 after each refresh that failed or left an index out. Start every
  `ish serve` and `ish mcp` that runs again after the update, because an
  older release ignores the lock.
- An invalid entry of `sources` gives one error line that names the option
  and the entry in `ish search`, `ask`, `chat`, `pick`, `list`, and `index`,
  and in `ish-mcp --http`. The program exits with 1. Before, it ended with a
  Python traceback. The window shows the error for a question in Chat and
  for a kept chat. Before, a click there did nothing. The error of an entry
  such as `fw=~name/dir`, with no such home directory on the machine, now
  names the option too.
- An index no longer keeps chunks that other settings or another parser made.
  This happened when a pass over every file stopped and you then set the old
  settings back. It also happened when a refresh ended after another program
  had read every file with new settings. It also happened when the first
  search with new settings was in a folder of the tree, or when ish could not
  read a folder at that time. The next refresh that reaches these files now
  reads them again. An index that already holds such chunks from an earlier
  release keeps them. Run `ish index --reindex` once at the top of the tree
  to read its files again.
- With the keymap `vim`, the insert mode of the picker and the chat of the
  terminal shows a beam as its cursor. Before, both modes showed a block.
- With the keymap `vim` on macOS, the normal mode of the Chat view of the
  window reads a character that Option types. On a Nordic keyboard, `]f` and
  `[f` did nothing before.
- With the keymap `vim`, the picker and the chat of the terminal keep the
  insert mode when you go to another window and come back. Before, the field
  was in the normal mode, and the next letters were commands.
- Keys that come faster than a screen of the terminal closes, such as the
  list of the keys on F1, no longer end the window with a Python traceback.
  They go to the query or the question, as slower keys do. The same is true
  for the settings on F2, the kept chats, the trees, and the question before
  a delete. A second Enter there no longer opens a chat or a tree twice.
- On SIGTERM, the picker and the chat of the terminal quit and give the
  terminal back, with exit code 130. Before, the full-screen view stayed on.
- `ish --no-cache` finds the chunks of a tree that a live `ish serve` keeps
  current. Before, it found nothing. A session with `no_cache` now refreshes
  its own index in memory, and asks nothing of the server.
- A git URL of `sources` with a user name, such as `https://me@host/fw.git`,
  works, and the name chooses the login. Before, ish could not reach the
  server.
- A low preview in the picker opens with the first line of the result in view.
  Before, the three lines of the file above it could fill the preview.

## 0.28.0 - 2026-12-25

### Added

- The option `keymap = "vim"` turns the keys of Vim on in the picker, the
  chat of the terminal, and the window. `tui_keymap` and `gui_keymap`
  override it for one interface. A config that sets `tui_keymap` acts as
  before. F2 and Settings change these options.
- With the keymap `vim`, the question of Chat in the window has a normal
  mode on Esc. It moves and edits with the keys of Vim, scrolls the chat,
  and selects the sources of an answer.
- `ish-mcp` and `ish remote mcp` on stdio give the value of `keymap` in
  `_meta` of the handshake. The VS Code extension reads it for its own
  text fields.

### Changed

- With the keymap `vim`, the normal mode of the picker and the chat
  edits the query or the question: `h`, `l`, `w`, `b`, `e`, `0`, `^`,
  `$`, `x`, `D`, `C`, `dd`, `cc`, `d` and `c` with a motion, `I`, `A`, and
  `u`. Esc moves the cursor one character back, as in Vim.

### Fixed

- The lexical half of a search reads a letter of any script as a letter.
  Before, `særlige` gave the words `s` and `rlige`, and a name in Cyrillic
  gave no word. A file name in the decomposed form of macOS now matches a
  typed query, `under:`, `label:`, `type:`, the marks of a hit, and the
  completion. An acronym can hold a letter such as `Ø`. The first refresh
  after the upgrade writes the words of the index again and embeds nothing.
- In the window, the pointer is a text cursor over the question of the chat
  and over the query of Search. It was the hand of a button.
- The window lists a kept chat whose title has a line break, a quote, or a
  backslash. A tree or a filter word with such a character no longer
  breaks its label.

## 0.27.0 - 2026-12-25

### Added

- The boxes of the picker and of the chat of the terminal change size with
  the mouse. Drag the border between two boxes. `alt+left` and `alt+right`
  work in the picker too, and below 120 columns in both. `alt+up` and
  `alt+down` make the list of the picker shorter or taller.
- The mouse wheel scrolls the preview of the picker and of the chat.
- In the chat of the terminal, a click on a source shows its text, and a
  double click opens it. A click on a citation `[n]` of a reply goes to that
  source.
- In the window, Read file copies a text as soon as the mouse selects it,
  and a notice says so.
- You can give several servers a name, with `[remotes]` in the user config
  file. `ish remote NAME search QUERY` reads one of them, and so do
  `/server NAME`, the list of `ctrl+r`, the menu of the place in the window,
  and the `source` of an MCP tool. With one server, no line needs a name.
  A named server takes its token from `ISH_MCP_TOKEN_NAME`.

### Changed

- The status line of the window names the server once. It named it three
  times. The count of Search no longer shows in the other views.
- The list of sources in the chat of the terminal starts tall at 120
  columns and more. Below that, the short list takes a fifth of the rows of
  the terminal, and at least three.
- The key bar of the chat names `ctrl+s` as "more sources" or "fewer
  sources", in the normal mode of vim too, and names the keys that resize.
- The button Open of a source in the Chat view of the window says Open in
  editor, as in Search.

### Fixed

- `alt+up` and `alt+down` in the chat of the terminal change the list that
  shows. While the list was short, they changed the size of the tall list
  alone, so nothing moved.

## 0.26.0 - 2026-12-25

### Changed

- The picker, the chat, and `o N` open a source with `$VISUAL` or `$EDITOR`
  on a terminal. The `editor` setting, which the window uses, serves there
  only when neither is set. `--editor` on the line of `ish ask` or
  `ish chat` still wins.
- The mark of a result in its source is its line numbers alone, in the
  window, the terminal, and Neovim. A bold number says that the line is in
  the result. The accent color says that the line holds a word of the
  query. The bar, the sign, and the background color are gone. VS Code
  cannot style a line number, so its mark shows in the overview ruler
  alone.
- In Neovim, `IshHitNumber` colors the number of a line with a hit, and the
  group `IshMatchSign` is gone.
- The `_meta` of a `search_code` reply has `words`, the words of the query
  that mark a hit.

## 0.25.0 - 2026-12-25


### Added

- The list of the Neovim client previews and opens a result of a server.
  A text file opens whole at the lines of the result, and a document opens
  as the text of its result, as in the terminal picker and the window. The
  buffer is read only, and a slow preview blocks neither Neovim nor a search.
- `ish remote mcp`, and `ish mcp` on stdio with `remote` set, have the tool
  `open_source`. It writes a private copy of the source of one result of the
  server and returns its path and its lines. A server over HTTP does not
  offer it.
- The Neovim client has one command, `:Ish`, with subcommands: `search`,
  `here`, `lang`, `type`, `ask`, `index`, `side`, and `clear`. `:Ish` alone
  opens the list. The command line completes the subcommands, the sides,
  and the languages and types. A selection gives the query or the question
  to `:'<,'>Ish search` and `:'<,'>Ish ask`. Each action has a `<Plug>`
  mapping, and the client sets no key. `ish install nvim` writes a plugin
  file, so the command exists at the start of Neovim.
- `ish-complete --values KEY` prints every value of a filter key, such as
  `lang:`, one a line. The Neovim client completes the languages and types
  from it.
- A result that opens in Neovim carries a sign and a line highlight on its
  lines, from the first to the last, until the next result opens or
  `:Ish clear` runs. The groups `IshMatch`, `IshMatchSign`, `IshLocal`, and
  `IshServer` link to groups of your color scheme.
- The list of the Neovim client has `ctrl-y`, which copies `path:line` of
  the row, and `alt-enter`, which takes the query to `:Ish ask`. The header
  names the side and these keys.
- The chat of the terminal and the picker go to another tree or to the
  server with no restart. `ctrl+r` lists the trees and the server, Enter
  opens the marked one, and `ctrl+r` in the list goes to the other side.
  In a chat, `/tree PATH` and `/server` do the same, in the line mode too.
  The old place stays in use until the new one opens, Esc stops the wait,
  and a place that does not open changes nothing. The text you typed goes
  with you, and each place keeps its chat and its filters until you quit.
  The list keeps the 8 trees you opened last. With a mistake in a config
  file, the list shows the other places and says what it could not read.
  A path that names no folder gets a line that says why. The chat asks
  before you leave a chat that ish could not keep.
- The window opens a source of Search or Chat in a view of its own. A second
  click on the marked result of Search, the Read file button, and `v` show
  the whole file with line numbers, at the first line of the result. The
  lines of the result stay marked in the gutter and with a faint background.
  You can select the text, and a copy holds no line number. A file of a
  tree on a server shows the text that the server gives. A long file shows
  2,000 lines around the result and says so. A document that is not text
  shows the text of the result, and a button opens it in its own program.
  The view starts three lines above the first marked line. Copy lines
  copies the marked lines with no line numbers. Esc closes the view. Open in
  editor stays a button of the view. A click on
  the marked result no longer starts the editor, and `o` and Enter still do.
- `ctrl+y` copies `path:line` in the picker and in the chat of the terminal,
  under every keymap. The picker copies the highlighted result, and the chat
  copies the marked source. `yy` of the vim keymap still works. In the
  window, F1 shows the keys of Search and Chat, and `y` still copies the path.
- `ctrl+l` and `alt+enter` ask about what a search found. In the picker,
  they end the picker and open the chat of the terminal, which sends the
  query with its filters as the first question. `ctrl+l` works in every
  terminal. A terminal with no kitty keyboard protocol, tmux among them,
  sends `alt+enter` as Escape and Enter, which the picker reads as Enter.
  The chat shows the question at once, with a note that it waits for the
  index and what the index does. Text that you type meanwhile stays in the
  field. The chat asks the query as a question, so a query that starts with
  a slash is no command. With `--no-cache`, the chat reads the session of
  the picker and embeds nothing again. With no language model set, or no
  index, the picker says so and stays. In Search of the window,
  `alt+Enter` goes to Chat and sends the query. A query of filters alone
  asks nothing.

### Changed

- The list of the Neovim client shows the kind, the path, the name, the
  lines, and the score bar. A narrow list keeps the name whole. It drops the
  score and the lines, and it cuts the path from the left. The client now previews and opens each result itself, from a
  table of places, and fzf-lua only draws the list. A name with a backtick,
  a `$`, a tab, or a `term://` start no program, and a row opens the file that
  it shows. The client needs Neovim 0.10.
- A search after a change to a few files no longer reads every vector of
  the index again. It updates the vectors it holds from the rows that
  changed. After one changed file in an index of 50,000 chunks, the next
  query takes 72 ms against 343 ms, and 72 ms against 470 ms in another
  process that holds the index open. That process writes the matrix file
  when it closes, not on the query. Results with equal scores now come in
  the order of the index. The matrix file is now `-matrix-v2`, so an older
  release that runs beside this one keeps its own `-matrix` file.
- `ish-complete` answers a `type:`, `under:`, or `label:` word, or a filter
  key, in about 58 ms. It took about 103 ms. The output is the same.
- Enter in the picker opens the highlighted result in the same terminal,
  as the chat does. A text file opens in your editor at its line, and the
  picker comes back with its query and list when the editor ends. A PDF or
  an Office file opens in its own program. When output is not a terminal,
  as in `nvim $(ish -i src/)`, enter still ends the picker and prints the
  selection.
- The picker, the chat of the terminal, and the window use the same words
  for the state of an index: "up to date", "refreshing", "no index", and
  "index failed". The window says "No index" where it said "No index yet".
  A tree that a refresh just finished, or that a live `ish serve` keeps,
  is "up to date". A tree that nothing keeps current stays "indexed". The
  chat of the terminal now shows the state of the index in its status line.
  The three also name the side the same way: "this machine", or the host and
  the port of the server, never its user name.
- The key bars and the lists of keys of the picker, the chat of the terminal,
  and Search of the window name the keys that all of them share first, in
  one order: open, copy, ask, and the keys. The picker and Search also name
  Tab, which finishes a filter word. The chat of the terminal has no such
  key. A key bar of the terminal shows as many keys as its width holds. It
  drops the keys of the screen from the last one up, and keeps the shared
  keys and the way out.
- The previews of the picker, the chat of the terminal, and Search of the
  window, and the source view of the window, mark a result the same way. A
  bar in the gutter marks each line of the result. A tint marks each line
  that holds a word of the query, or the whole result when the query has
  none. The source view of the window draws the query of Search too. The
  chat of the terminal and the source cards of the window mark each line of
  a source. A theme with no background colors, such as the default theme of
  the terminal, shows a full block in the gutter for a line that holds a
  word of the query. A message in place of a source gets no mark. The comment
  colors of the `ish` code styles now read on the tint with a contrast of
  4.5.
- A query that finds no change in a tree starts faster. On a tree of 17,440
  files it takes 245 ms in place of 412 ms. On a repository that ignores
  most of its files, it takes 56 ms in place of 194 ms. The walk skips a
  folder that git shows no file in, unless `unignore` or `grepable` is set.

### Fixed

- A link that a server or a model chose could make Neovim start a program
  or read the network. The Neovim client now opens a link only as a regular
  file of this machine, and only a document goes to the system opener. A
  client of an ish server keeps a link that is a web address and drops any
  other.
- Open in the Trees view of the window says why it cannot open a typed path
  such as `~nobody/x`, or a folder with no permission. Before, the click did
  nothing.
- A server that sends a reply in the wrong shape gets a line that says so.
  Before, ish showed an error of Python, such as `'str' object has no
  attribute 'get'`.
- A message that names an ish server shows its URL with no query, because a
  query can hold a token.
- A git server with no Git LFS no longer gets a failing request for each
  fetch. After one batch request that the server answers with 404, 422, or
  501, the source asks no more. It logs one warning for each run that names
  Git LFS and the count of files.
- A repository URL with a port that is not a number now fails with "is not
  a valid address". Before, the message said that the server sent a broken
  answer, but the server sent nothing.
- A file that a git server keeps in Git LFS reads as its object when its
  pointer has CRLF line endings or the older `hawser` spec line. Before,
  such a file read as the text of the pointer.
- The compact `--render` view of `ish ask` keeps two blank lines of code.
  It showed them as one.
- A fenced block inside a quote (`> ```) counts as code in the terminal
  render, the chat window, and the layout of an answer. A `[2]` inside it
  is no citation, and a block of `~~~` in a quote shows as code.
- A `[` or `]` in a file name no longer breaks `--source-list full` on a
  terminal. The source kept its own line and its link, as before.
- The footer and the `Follow up:` line of `ish ask` fit a narrow terminal.
  The footer drops the model name before it loses the cost, and the
  `Follow up:` line stops at the edge. A cost below $0.0005 shows as
  `< $0.001`, not `$0.000`.
- The terms of an answer no longer hold text that crosses a closing
  parenthesis or a comma. A register cell such as `Disabled (OFF), 1d:
  Enabled (ON)` gave the term `ON: OFF), 1d: Enabled`. Now `ON` has no
  meaning, because no text spells it out.

## 0.24.1 - 2026-12-23

### Fixed

- A large AsciiDoc specification keeps the text of all its includes. 0.24.0
  set a limit on what the includes of one document cost. A document that
  sets large files of attributes again in each chapter passed that limit,
  and its last includes stayed as `include::` lines, so a search did not
  find their tables. Files of attributes now have a limit of their own,
  about ten times as high. The next refresh reads each file again, and
  embeds only the text that is new.

## 0.24.0 - 2026-12-23

### Added

- The list of chats and the panel of sources in Chat resize. Drag the
  separator on the inner edge of a panel, press the arrow keys on it, or
  double-click it for the default width. The chat in the middle keeps at
  least 280 pixels, and a panel shrinks below its least width in a window too
  narrow for all three. `gui_chat_list_width` and `gui_chat_sources_width` keep
  the widths in the config file.
- The menu of each row of Trees offers Remove from the list, the open
  tree included. A tree with an index of its own also offers Delete the
  index. The window asks first, names the tree and its chunks, and
  removes the index of that tree alone. It refuses while `ish serve`
  keeps the tree.
- Each row of Trees whose tree is not open shows an Open button, so a
  click opens the tree with no menu. The status line says "Opening NAME..."
  at once, and a failed switch shows the text from before. A row wraps
  at a narrow window width.

### Changed

- Chat reads the sources of a kept chat again in the background when the
  chat opens, the newest answer first and one at a time, so a click on a
  source shows its lines at once. A click on a source that is not read yet
  goes first. A new chat or another chat stops the reads that wait. When
  the server does not answer, the reads stop, and a click tries again.
- A search with a narrow `under:` or `label:` filter answers faster on a
  large index, also when no file passes the filter. The results and their
  order stay the same.
- A search for a long text with many names is faster, on a large index
  many times faster. The results stay the same, and on some processors two
  results with nearly equal scores can trade places.
- A newer Tree-sitter finds other chunks in a few C and C++ files that are
  full of macros. The next refresh reads every file again, and embeds only
  a chunk whose text changed.

### Security

- The config of a git repository can name a program that git starts. ish
  asks git which files a tree ignores, and git then started such a program
  of the tree. ish now asks with these programs turned off. The credential
  of a tree on a server comes from the config of the user, and no longer
  from the config of the repository that ish runs in. git also fetches
  nothing for ish. In a sparse partial clone that lacks a `.gitignore`,
  git then cannot apply its rules. When git cannot apply them, for this or
  another reason, ish also indexes the files that git ignores. One warning
  for each checkout says so. If you trust the repository, run `git status`
  in it. It shows what is wrong, and it fetches what a partial clone lacks.
- A config file in a tree could set `editor`, and so name the program that
  opens a source. It could also set `forget`, `sweep`, `refresh`, or
  `reindex`, so a plain query deleted the index or embedded it again. ish
  now ignores these options in a file of a tree. One warning names the
  file and each option that it may not set. Put them in
  `~/.config/ish/config.toml`.
- A config file in a tree could name the language model that gets the text
  of the tree, and allow it. It could also set the index that a search
  reads. ish now ignores `language_model`, `allowed_language_models`,
  `answer_model`, `rerank_model`, `check_model`, `claude_fallback_model`,
  `answer_tools`, and `cache_dir` in a file of a tree. When a repository
  of yours sets one, move it to `~/.config/ish/config.toml`.
- A config file in a tree could name an embedding model of another host,
  and a plain query then downloaded it into Ollama. ish now pulls a
  model only when it is the default or when you name it: in
  `~/.config/ish/config.toml`, in `ISH_MODEL`, or with `--model`. For a
  model that only the tree names, the error gives the `ollama pull`
  command. `ish setup` pulls no model when `ollama_pull` is off. The same
  holds for the `st` and `llama.cpp` backends, which download from
  Hugging Face: they load a model that only the tree names when it is on
  this machine already. When the tree chooses another backend with
  `embedder`, the model you name for your own backend counts as a model of
  the tree. Name both `embedder` and `model` to download it.
- A config file in a tree could name a folder outside the tree in
  `serve_trees`. `ish serve` then indexed that folder, and `ish service
  add` copied the list to your config file. ish now ignores `serve_trees`,
  `ollama_pull`, `check_updates`, and `plugins` in a file of a tree. When
  a repository of yours sets one, move it to `~/.config/ish/config.toml`.
- A config file in a tree could name a folder of the tree as the model of
  the `st` backend, and loading a model folder can run code that it holds.
  The backend also took a folder of the working directory in place of the
  Hugging Face model of that name, the default model included. ish now
  loads a folder only when you name it and write it as a path, such as
  `./NAME`, `~/NAME`, or a full path. If your own config names a folder as
  `NAME`, write `./NAME`. The `st` extra now asks for sentence-transformers
  6.0 or newer, because an earlier version runs the Python code in a folder.
- A config file in a tree could give the links of an answer any scheme,
  through `link_base`. ish now takes only an `http` or `https` address
  from a file of a tree, and ignores any other with a warning.
- `ish gui` in a tree with a file such as `multiprocessing.py` ran that
  file. So did a repair of the Health card, the Windows shortcut, the
  installer of an extra, and `ish update`. The Python processes that ish
  starts now load no module of the working directory. The installer also
  reads no `uv.toml` of the tree. Run `ish install service` or
  `ish install launcher` again to renew a service or a Windows shortcut
  from an earlier version.
- On Windows, a program such as `git.exe` in the folder that ish runs in
  started in place of the one of `PATH`. ish now starts a program only
  from a full directory that `PATH` names, or from the system directory of
  Windows. The same holds for the program that opens a source: the one of
  `editor`, or Notepad.
- Every user of a machine could read an index, which names the files and
  the symbols of a tree. On Linux and macOS, only you can now read the
  files of an index. The next run that writes to an index you have sets
  the mode of its files.
- An `include::` of an AsciiDoc file could bring the text of any file that
  ish can read into the index, and into the replies of a server over HTTP.
  An include now reads only a file in the tree of the index, in a
  directory that `sources` names, or in a tree of git or Subversion that
  it names. Any other include stays as its `include::` line, and the run
  warns with a count. When a specification includes a directory outside
  its tree, add that directory to `sources`. The next refresh reads the
  files that include it again, and no other file. A server over HTTP
  keeps the includes to what it serves. The first run reads every file
  again. It embeds only a chunk whose text changed.
- A server over HTTP judged the path of a file, then read the file by
  that path. When a link replaced the file, or a directory above it,
  between the two, a reply could hold the text of a file that the server
  does not serve. The server now reads the file that it judged. On
  Windows a short gap remains, which `docs/clients.md` describes.
- A server over HTTP could show the name of a file or a directory that
  it does not serve, or the heading of such a file. A refresh could miss
  that a file replaced a link, so the heading stayed in the index. An
  index run, and a completion of `under:`, followed a link that replaced
  a directory while they ran. A refresh now finds that the link is gone,
  and neither an index run nor a completion follows such a link. A
  refresh with no change still parses no file.
- A text of a file, a file name, or a server could hold control
  characters, and ish wrote them to the terminal. Such a text could
  clear the screen or set the clipboard. The CLI, the picker, the chat,
  `ish remote`, and the log now leave each control character out, except
  a line break and a tab. This includes a warning about a config file,
  which now starts with the time and the level as each other warning
  does. JSON output, a reply of MCP, and
  `--format grep` in a pipe keep the exact text, so a program can open
  the path. A completion of a filter offers no value that holds a control
  character.
- Clients that sent a request a few bytes at a time could hold every
  connection of a server over HTTP, so no user got an answer. A client
  now has 30 s to send a request. A connection from an address outside
  `trusted_proxy` no longer takes the place of a user. The limit does not
  stop a client that opens slow connections again and again. From an
  address in `trusted_proxy`, or from any address with no
  `trusted_proxy`, many of them can still delay requests. A reverse proxy
  in front, with its own limits, prevents that.
- One call to a server over HTTP could hold the index with no end, and
  every other user waited. A search over HTTP now takes a `limit` of at
  most 5000, a `query` of at most 32000 characters, and an `under` of at
  most 4000. The error of a call past a bound says what is too long and
  what the most is, and `ish remote` shows it. A few long queries within
  the bound can still take half a minute or more. A server on stdio has
  none of these bounds.
- A server kept an index open for each directory that a call named, until
  it could open no more files. It now keeps at most 16, and opens a
  closed one again when a call names it.
- A login token of a server worked until it expired, also after the
  operator took its method out of `auth`. The server now admits a login
  only while `auth` names its method.
- `ish remote` read a reply of a server with no bound, so a server could
  fill the memory of the machine that asks. It now reads at most 128 MiB,
  and waits at most 10 minutes for the text of the reply. A reply that
  breaks off, that has more than 100 headers, or that nests too deep to
  read gives an error of one line. The question to PyPI for a newer
  version reads at most 4 MiB.
- A web page of another site could post a sign-in to a server that the
  browser of a user reaches. A POST of `/login` now needs
  `Content-Type: application/json`, which `ish remote login` sends in
  every release. The server answers 415 for any other type.
- With no `editor` setting, the window gave a text source to the default
  application of its suffix. On Windows, that can run a script instead of
  show it. The window now opens a text source with Notepad on Windows and
  with the default text editor on macOS. A PDF or an Office file still
  opens in its own program.
- A git server decided how much memory a refresh takes. A small answer
  could expand to gigabytes, and an answer could be as long as the server
  liked. ish now stops at a limit for each answer, each file, and each
  list of files, and the error names the limit. The start of one answer,
  up to the end of its headers, gets 10 minutes to arrive, and the rest
  gets 30 minutes. The work to unpack it has a limit too. The limits hold
  a repository of 2 million files. A file of more than 512 MB does not
  read, as with Git LFS, and the files that come in one request with it
  still do. A tree of a server that fills the memory stops alone, and the
  refresh goes on with the other trees.
- A Subversion server could fill the memory too, because nothing limited
  what `svn` writes. ish now stops `svn` past 512 MB, for one file and for
  one listing. Such a file fails alone, and the limit holds a tree of
  2 million files. When ish stops `svn`, it also stops the `ssh` that
  `svn` started. That `ssh` can no longer ask for a password on the
  terminal, so add its key to an agent first.
- A git or Subversion server that listed its tree and then stopped held
  a refresh for hours, because each file waited for its whole timeout. ish
  now asks such a server no more after one timeout, until the next refresh
  or for 5 minutes. The index keeps what it has of those files, and one
  warning names the source.
- A server that sent its status line or its headers a byte at a time
  could hold `ish remote` and `ish remote login` with no end. They now
  arrive within the timeout of the request, or the command fails. The
  same holds for each request to an embedder, to a language model, and to
  PyPI.
- A damaged answer of a git or Subversion server stopped the refresh of
  every tree after it. It now stops the tree of that server alone, and the
  other trees come up to date. The warning names the server, and it shows
  no user part and no query of a URL, and no control character that the
  server sent. A file of a git tree also joins the index when its name is
  not UTF-8, or when its mode is one that git does not write.
- A page of another site in the browser could read and use an open window
  of `ish gui`. The window now answers its own address alone, as
  `127.0.0.1` or as `localhost`, and refuses any other page. A link to the
  window in another page does not open it, but the address does. An SSH
  tunnel to the window needs the same port at both ends.
- The list of sources gave the address of each source as the configuration
  has it, with a password that a person wrote in the URL. An agent reads
  that list. It now has no user part and no query. A traceback in a debug
  log also showed that password, or the raw words of a server, and now
  shows neither. The error for an entry of `sources` that ish cannot read
  shows no password either.

### Fixed

- The picker no longer ends with a traceback when the refresh of the index
  lands as you quit. With a query in the field, that refresh started one
  more search, which then drew on a window that was gone.
- The Neovim picker opens a PDF, Word, PowerPoint, or Excel result with
  the system opener, as the links of an answer do. It opened the file in
  a buffer, as text. A text file still opens at its line, and the
  splits, tabs, quickfix, and multi-select of fzf-lua still work.
- One file that ish cannot read or decode no longer makes each refresh
  read and write the whole index again after a release that changes how
  ish divides files. The refresh asks about that file alone.
- Copy in the chat of the window, and `yy` in the chat of the terminal,
  now give the answer with the list of its sources, as `ish ask --copy`
  does. Before, they gave the answer alone, and a citation such as `[1]`
  named nothing. A new reply and a kept reply give the same text. The
  window still shows no list of sources in the answer.
- A source that does not open now says why. When the program that opens
  it ends with an error in its first 1.5 seconds, the window, the chat,
  and `o N` show its last error lines and name the `editor` setting, with
  an example such as `foot nvim +{line} {file}`. Before, the window only
  showed "Reading the source to open it..." and then nothing. The window
  now keeps that line, with a spinner, until the program has started, and
  then says "Opened NAME with PROGRAM."
- An `include::` that names a pipe or a device no longer stops an index
  run. The run waited for it with no end. The include now stays as its
  line, as an include of a file that ish cannot read does.
- On Windows, an index run no longer reads the files behind a junction.
  A junction to a directory is a link, and the run skips it as it skips
  a symbolic link to a directory. An index keeps the files that an
  earlier run read through a junction. To drop them, run
  `ish --forget PATH`, then `ish index PATH`. In a git repository, the
  vectors stay.
- `ish gui` started in a folder with no index of its own, such as a home
  directory that holds indexed trees, no longer writes the folder to the
  state of the window. The row of such a tree says that its chunks come
  from other trees. The window offers no launcher for it.
- Opening another tree from the name, the Open button, or the menu of a
  row of Trees no longer leaves the window at "Opening the index..." with
  a search that finds nothing. A delete of the index of the open tree
  during its refresh ended the same way. A switch that fails puts back
  the text of the status line before it says why.
- The Trees view and `ish --forget` work for a folder whose name holds
  `#`, `?`, or `%`. They failed with "no such table: chunks", and could
  leave an empty file in the index directory.
- One file that breaks its parser, such as a damaged Word file, no longer
  stops an index run, and no longer makes each later search of the tree
  fail. ish now counts such a file among the files that do not parse, and
  an index run warns with the count. `-v` names each file with its error.
  A file that the machine has no memory for now keeps its chunks, and the
  next run reads it again.
- A JSON or YAML file with an emoji written as an escape in a title no
  longer stops an index run. `json.dumps` of Python writes such an escape
  by default. The name of the chunk now shows the emoji. A file whose name
  is not valid UTF-8 no longer stops a run either. The index skips it and
  warns with the count, and `-v` names it.
- A file in a git repository whose name is not valid UTF-8 no longer stops
  each index run and each search of that repository. ish failed as it read
  the list of files that git prints.
- An index run over a tree of large files holds the text of at most a few
  files at a time. A tree of 870 MB took 1.8 GB of memory, and takes
  190 MB. A tree of generated files with one long line each could stop the
  run at 7 MB.
- A text file of more than 64 MB, or an Office or PDF file of more than
  256 MB, no longer stops an index run. ish indexes the start of the text
  file as one chunk, leaves the other file out, and names the file and its
  size.
- A text file of more than 16 million characters, or a Python file of more
  than a million words and signs, no longer takes gigabytes of memory. ish
  indexes the start of it as one chunk, and names the cause.
- A tree with more than about 1,000 nested directories no longer stops an
  index run. On Python 3.12 and 3.13, neither does a directory that lists
  its names and lets nobody enter.
- A YAML or JSON file with a date, a number, or a flag that its type does
  not accept, such as `2024-13-45`, gives its chunks. A YAML file whose
  aliases multiply no longer takes the memory of the machine. ish indexes
  it as one chunk and says why.
- A file with a very long title above many sections, or a very long class
  name above many methods, no longer takes the memory of the machine. ish
  cuts a name after 2,000 characters and marks the cut with `…`.
- A large file of coordinates, such as GeoJSON, or source that nests too
  deep for its parser, is indexed as one chunk with the name of the file.
  ish says why.
- A JSON or YAML file with very many short values no longer takes minutes
  and gigabytes. Past 700,000 values and signs, ish indexes the file as
  one chunk and says why. 4 MB of short lists took 62 s, and takes 4 s.
- A large file of code whose definitions nest very deep no longer takes
  the memory of the machine. ish indexes it as one chunk and says why.
- A file with thousands of definitions that share long lines no longer
  takes the memory of the machine. ish indexes it as one chunk and says so.
- A small Office file whose table has a very long first row no longer takes
  the memory of the machine. ish reports it as a file that does not parse.
- A small Office file whose XML has a very long namespace address, or
  millions of different names, no longer takes the memory of the machine.
  ish reports it as a file that does not parse. So it does with an Office
  file that hides a document type or is not UTF-8 or UTF-16.
- A small Office file that names one sheet, slide, or diagram thousands of
  times no longer takes half a minute. ish reads each part once. A file
  that names a missing part many times stops at a limit. A
  damaged Office file is reported with the part that ish cannot read.
- A small Excel file with a cell far past the last column of Excel no
  longer takes the memory of the machine. ish names the column and reports
  the file as one that does not parse.
- A PowerPoint file whose groups or paragraphs nest very deep is read, each
  text once.
- A Word file whose runs, content controls, or styles nest very deep is
  read. A paragraph inside a paragraph of a table cell is read once.
- An AsciiDoc file gets each attribute that an included file defines. A
  value that the document read before it already had is no longer lost.
  An included file of attributes that gets text shows that text in the
  same session.
- An AsciiDoc line of a megabyte, or an include with a hundred thousand
  line ranges, no longer holds an index run for hours. A line number that
  is no number, such as `²`, selects nothing.
- A small AsciiDoc file can no longer take the memory of the machine
  through attributes that double or includes that fan out, nor hold a run
  for seconds. Past a bound ten times above the largest real document, the
  rest of the file keeps its includes as written, and a warning names the
  file.
- An AsciiDoc file that includes a file of millions of short lines no
  longer takes gigabytes of memory. The include stays as written.
- An AsciiDoc file with thousands of large includes parses in seconds.
- A file whose tables and included parts are more than ten times
  `max_chunks` is indexed as one chunk, and the run says so.
- A C, C++, or SystemVerilog file with a sum of more than about 1,000
  terms gives its chunks, and a long run of comments no longer takes
  minutes.
- A small C, C++, or SystemVerilog file that its grammar can read in very
  many ways no longer takes the memory of the machine. ish indexes it as
  one chunk and says why. It does the same after 20 seconds of processor
  time, for a file with one of these names that holds no code.
- A PDF with thousands of outline entries on one long page parses in less
  than a second.
- A PDF with more text than its reader may hold no longer keeps ish from
  reading the other PDF files for an hour. ish reports that file alone.
- The `text` reader stops at a PDF that takes more than one minute, where
  five minutes was the limit. ish reports that file and reads the others.
- A preview, an answer, and a cited range of a file with millions of
  short lines no longer take gigabytes of memory.
- A search for a long text that repeats one name, such as a pasted log,
  is faster. One name repeated thousands of times held a search for
  minutes. A name now counts at most 8 times, so the results of such a
  search can change. A search that repeats no name more than 8 times
  gives the same results.
- A drag in the source preview of the picker and of `ish chat` selects
  the text under the mouse, and `ctrl+c` copies it without the line
  numbers. Before, the drag marked the same columns on each line, and
  the copy was empty. The selected text now reads in every theme.

## 0.23.0 - 2026-12-22

### Changed

- `under` takes a directory path, or several joined by commas, in
  place of a regular expression: `under:src/ish/,docs/`, `--under`,
  `/under` of a chat, the `under` of an MCP tool, and a config file. A
  result passes when its path is at or under one of them, on a whole
  step, so `src/ish` keeps `src/ish/x.py` and drops `src/ishmael/x.py`.
  The path starts at the top of the tree that you search, and `/NAME/`
  names a source. `/src/` now means the `src` directory at the top of
  the tree that you search. It no longer matches any directory named
  `src`. ish reads a leading `^`, `/`, or `./`, a trailing `$`, a
  trailing `/`, and a trailing `/**` as no part of the path, so
  `^/specs/` and `^/specs/$` still work. Write `(a|b)/` as `a/,b/`. ish
  refuses each of `* ? | \`, which make a value a pattern, and a `..`
  step, because no result of a search is above its tree. Each other
  character is part of a name, so `c++/`, `(old)/`, and `[draft]/`
  name their directories.

### Security

- A client of a server over HTTP can no longer keep the server busy
  with the value of `under`. A regular expression ran on the path of
  each chunk, and some expressions take seconds to minutes a path. The
  test of a directory reads each path once, and the server refuses a
  pattern before it searches.

- `ish-mcp --http` accepts a `path` only inside the trees it serves:
  the tree it runs in, and each place and tree of its `sources` option.
  A reply holds only chunks whose paths are inside them. A link or a
  junction that points out of them gives no chunk, also when the mtime
  of its directory is set back.

### Fixed

- A search of a subtree of an indexed tree keeps to the subtree when a
  call gives a filter, or when `hidden_types` is set.

- Under `tui_keymap = "vim"`, the keys of the normal mode act when a
  click or Tab gives the focus to the replies, the sources, or the
  filters of `ish chat`, or to the list of the picker. Only the field
  read them, so `j`, `k`, `J`, `K`, and `o` did nothing there. `i`,
  `a`, and `/` turned the insert mode on and left the focus on the
  list, so the next letters typed nothing. They now give the focus to
  the field. A key that is no command, such as Space on a filter, goes
  on to the list. A click or Tab out of the field now starts the normal
  mode, as Vim does, so the next letter is a command. Esc on a list
  cancels the first key of a chord, as Esc in the field does, so `g`,
  Esc, `g` no longer runs `gg`.

- The docs state the one rule of where a source opens, in `ish chat`,
  after `ish ask`, in the line chat, and in `ish gui`. A text file,
  such as source code, opens whole in the editor at the line of the
  source: the `editor` setting first, then `$VISUAL` or `$EDITOR` in the
  terminal, while ish waits. A PDF, Word, PowerPoint, or Excel file
  opens in the program that the system gives it. The docs and the help
  of ctrl+o named only Word, PowerPoint, and Excel, so a PDF that
  opened outside the terminal looked like a fault. A source of a server
  opens from a private copy of its text.

- Open of a source of a tree of a git or Subversion repository, or of
  the tree of an ish server, opens the whole file at the line of the
  source, in `ish chat`, after `ish ask`, in the line chat, and in
  `ish gui`. It opened a copy of the lines of the source alone. ish
  reads a file of git or Subversion at the version that the index
  holds. A server over HTTP gives the file through the new `read_file`
  tool, of the tree it serves alone, only for a text file that holds a
  chunk of its index, and only up to 4 MiB. A larger file, a file that
  does not read, and a server of an older release open the lines of the
  source alone, and ish says why in one line. The chat of the terminal
  and `ish gui` read the file on a thread, so they keep working while a
  server answers. The replies of the other tools do not change.

- A document of more chunks than `max_chunks`, such as a PDF of more
  than about 1,000 pages, opens in its own program too. ish reads such
  a file as one chunk with lines and no place, so it opened in the
  editor, and its link named lines. The language of the chunk now
  decides, and the link of such a chunk ends in `#document` in place
  of lines.

- The Neovim client opens a link of an answer by the same rule, for a
  file link and an http or https link alike. A link with lines, such as
  `#L12-27`, or with no fragment, opens in a buffer as before. A link
  of a document, with a place such as `#page=4` of a PDF or `#slide=2`
  of a deck, or with `#document`, goes to `vim.ui.open`: the system
  opener for a file, and the browser for a tree published at
  `link_base`. `:edit` and curl showed the bytes of the file.

- Esc never ends `ish chat` on a terminal. Under `tui_keymap = "vim"`,
  the first Esc goes to the normal mode, and a second Esc, often pressed
  from habit, ended the chat. With nothing to cancel, Esc now shows a
  notice that names the key that quits: `q` in the normal mode, else
  ctrl+q. Esc still closes the list of the commands, a screen of F1,
  F2, or ctrl+l, and the first key of a chord. The picker still ends on
  Esc, as fzf does.

- `yy` in a reopened `ish chat` on a terminal copies the last reply.
  A chat that `--continue`, `/resume`, `/fork`, or the list of ctrl+l
  opened showed its kept replies, but `yy` said "There is no answer
  yet". Only a reply of this run set the text that `yy` copies.
  `yy` and Copy in `ish gui` now copy a reply, new or kept, by one
  rule: no list of sources, each citation as `[n]`, and no whitespace
  at the end. Copy in `ish gui` gave each citation of a kept reply as
  `[^n]`, a footnote with no definition. A kept reply showed two spaces
  before each citation in the terminal, and now shows one. A kept reply
  that the documents do not cover ended on "The closest sources:" with
  no list after it, in both windows. That sentence now goes with the
  list.

## 0.22.1 - 2026-12-20

### Fixed

- Each part of a highlighted row reads on the highlight: the results of
  the picker, the sources and the commands of `ish chat`, the settings
  on F2, and the kept chats on ctrl+l. Under `ansi-dark`, the default on
  a dark terminal, the bar, the number of a source, a command, and the
  value of a setting were green on the white highlight. Under
  `ansi-light` they were magenta on blue. A part that does not reach a
  contrast of 4.5:1 now takes the text color of the highlight, unless
  that color reads less well. The kind, the place, and the score take a
  muted color that ish checks, in place of the dim of the terminal. A
  row that is not highlighted keeps its colors.

- In `ish gui`, a text in an accent on a highlight reaches a contrast
  of 4.5:1 in every scheme. On the server side, the selected command of
  the `/` list, a citation, and the pill of the side read at 3.98:1 to
  4.21:1. That was in solarized dark, nord dark and light, and
  catppuccin light. The command under the mouse read at 4.00:1 to
  4.46:1 in seven modes. The label of a focused field read at 4.26:1 in
  solarized dark. Such a text now keeps the accent only where it reads.
  Else it takes the text color of the scheme, by the rule of the
  highlighted row of the TUI. A line with no highlight keeps its colors.

- A reply of a kept chat in `ish chat` lists no sources of its own, as a
  new reply does, and marks each citation `[n]` in the accent. From 120
  columns it listed the sources a second time beside the panel. Below
  120 columns the list was garbled, and a citation showed as `^1`. The
  panel lists the sources at every width. The line chat, `ish ask`, and
  the window keep their output.

- Open of a source of a kept chat of a server now opens its lines. A
  kept chat keeps no text. So the Chat view of the window and `ctrl+o`
  in the chat of the terminal said "The server sent no text of this
  source". They now open a private copy of the lines read again, from
  the path that was read.

- The code of the preview of Search and of a source card of Chat now
  fills its pane. With `gui_code_style` set, a long line scrolled past
  the end of the background of the code. A short source left the rest
  of the pane in the color of the page. A code style that colors its
  line numbers also painted a box behind each line number. Every marked
  line spans the width of the longest line.

- The window now shows the colors of `gui_code_style` on each page
  load. A reload, a second tab, or a check that the server was ready
  gave a page with no colors of the style, until the window started
  again.

## 0.22.0 - 2026-12-20

### Added

- The listing of the `chats` tool of `ish mcp` and `ish remote mcp`
  has `commands`: each command of a chat, in the order that `ish chat`
  lists them, with its `name`, its `argument`, and its `description`.
  The Chat view of VS Code shows the commands from this list, so it
  shows no command that ish does not know.

- Pin a kept chat to keep it at the top of the list, and delete a kept
  chat you no longer want. A pinned chat lists first, and ish never
  drops it for its age or its count. A delete asks first, because
  nothing brings the chat back, and a delete of the open chat starts a
  new chat. In the chat of the terminal, `p` and `d` act on the list of
  `ctrl+l`, and Enter opens a chat. In the Chat view of the window, each
  kept chat has a menu: a right click, the context-menu key,
  `shift+F10`, or its `⋯` button opens it. The command palette pins and
  deletes the chat that shows. The `chats` tool of `ish mcp` takes an
  `action` of `pin`, `unpin`, or `delete`, and its entries name
  `pinned`. `/chats` marks a pinned chat. An earlier release reads a
  pinned chat, and ignores the pin. An unpin counts as an update, so
  ish keeps the chat for 90 days more. ish 0.21.0 drops a pinned chat
  past its age or its count, and clears a pin as it keeps a turn. After
  the update, restart every ish on the machine, `ish mcp` too.

- `ish gui -v` logs the steps of the window, and `-vv` every detail.
- The Chat view of the window hides and shows the list of the kept chats
  and the panel of the sources, so the chat alone can take the width. A
  button in the head of the chat, `ctrl+b`, and `ctrl+alt+b` do it, or
  `cmd+b` and `cmd+alt+b` on macOS, and so does the command palette.
  `gui_chat_list` and `gui_chat_sources` keep the choice in the config
  file, as `gui_theme` keeps the theme. A citation chip shows the hidden
  sources. `?` outside the question shows the keys of Chat.
- A `/` at the start of the question lists the commands of the chat,
  each with what it takes and what it does, in the chat on a terminal
  and in the Chat view of the window. Typing narrows the list. The
  arrows move in it, Tab or Enter takes a command, and Esc closes it.
  Enter runs a command only when its whole name is written, or when
  the arrows chose it. On a part of a name, it finishes the name.
  After `/model`, `/type`, or `/label` and a space, the list offers the
  models, the types, or the labels. Under the keymap `vim`, Esc closes
  the list first and keeps the insert mode. The window names the list
  to a screen reader as the list of the question field.

### Changed

- `ish chat` starts at once on what the index holds, as the picker
  does, and refreshes the index on a thread. The status line of the
  chat on a terminal shows each step of the refresh. The line chat
  writes it on stderr while no reply runs, unless the questions come
  from a terminal. A reply to a question asked before the refresh ends
  says that it reads the index as it was before the refresh. A piped
  `ish chat` answers from the stored index too. When the refresh read
  or embedded a file, the chat says "The index is up to date." at its
  end. When the refresh fails, no question refreshes on its way: each
  reply says why the refresh failed and that the index can be out of
  date, and a new `ish chat` tries again. A model that does not load
  says "Could not load the model" apart. After an upgrade that reads
  every file again, the chat waited minutes before it showed the
  question field.
- `ish gui` refreshes the index of the tree it opens on a thread, and
  the status line and the pill show each step. The first question of
  Chat no longer refreshes a stale tree before it answers, which took
  minutes after an upgrade. It reads the index as it was, and the
  answer says so, or says why the refresh failed. Refresh says that the
  refresh runs, and starts no second one. After a failed refresh,
  Refresh tries again. When the window opens another tree, it stops the
  refresh of the tree it leaves at its next step, before it closes it,
  and the status line says so meanwhile. A second switch waits for the
  first, and the window opens the tree asked for last.
  The pill of an indexed tree that no server keeps says that the window
  refreshes it when it opens the tree. A tree with no index, and a tree
  that `ish serve` keeps, behave as before in the chat and in the
  window.
- `/help` of the line chat lists `/help` too, and its text comes from
  the one list of the commands that the chat on a terminal and the
  window show.

### Fixed

- A command of the command palette of the window that runs as a task,
  such as Open a tree, ran with no place on the page. A notice or a
  dialog that it showed failed. Each command now runs in the page.
- With `-vv`, the log names each config file once, and again only when its options change. A refresh reads the file beside each tree again, and the log named it on every read.
- Copy below an answer in the Chat view, Copy path (`y`) in Search,
  and the copy of the update command no longer close the desktop window
  of `ish gui`. The window copies through the clipboard command of the
  system: `wl-copy` on Wayland, from the `wl-clipboard` package, `xclip`
  or `xsel` on X11, `pbcopy` on macOS, and `clip` on Windows. Install
  the command of your desktop. A tab of a browser copies through its
  page, as before. When a copy fails, the window shows "Could not copy"
  and the command to install, and stays open.
- The tip of a citation chip in the Chat view of the window stays in
  the column of the chat. A long path wraps, and the tip moves left at
  the right edge and below the chip at the top edge. The chat showed a
  horizontal scroll bar while the tip showed.
- A source of a kept chat shows its lines, read again from the tree or
  the server, in the Chat view of the window and in the chat on a
  terminal. A line above them says so, and marks them when the file
  changed after the chat began. A file that is gone says so. The window
  showed one line, "A kept chat keeps where a source is, not its text",
  and the chat on a terminal listed no source of a kept chat. A kept
  chat still stores no text of a source. A path of a kept chat outside
  the trees the chat reads is not read and does not open.
- A click on the chat that the Chat view shows keeps its answers as they
  are. The view opened it again as a kept chat.

## 0.21.0 - 2026-12-19

### Added

- `ish ask --copy` and `ish remote ask --copy` put the Markdown of the
  answer on the clipboard through OSC 52. A copy works over SSH too. A
  pipe still gets the Markdown alone.
- `ask_actions = true`, or `--ask-actions`, makes a terminal wait for
  one key after an answer. `c` goes on in a chat, `o N` opens source N,
  `y` copies the answer, and Enter ends. It is off by default. A pipe
  never waits.
- `o N` after an answer opens the source with the `editor` setting when
  it is set, and else with `$VISUAL` or `$EDITOR`.
- `ish ask` and `ish remote ask` keep each answer as a chat of one
  question, when `keep_chats` is on. `ish chat --continue` and `ish
  remote chat --continue` go on with the last chat kept of the tree or
  the server, an answer of `ask` too. The chat shows the kept answer
  again with no new model call, and the next question reads it as
  history. On a terminal, `ask` names the command in a grey line on
  stderr: `Follow up: ish chat --continue`. A chat that kept a question
  writes `Continue later: ish chat --continue` when you leave it. Each
  line names the path, the `--url` of the server, and the `-c` config
  file of the line that started it. `/chats` lists a kept answer, and
  `/resume N` goes on with it. An `ish ask` from Neovim or VS Code is
  kept too.
- `--source-list full`, or `source_list = "full"`, lists each source of
  a rendered answer on lines of its own, as before.
- `--timing`, or `timing = true`, shows the table of time and tokens and
  the version of ish under a rendered answer.
- Two themes for the picker and the chat, `ish-paper` and `ish-ink`.
  They read the palettes of the GUI scheme `ish`, so the window and the
  terminal show the same colors. The ANSI themes stay the default.
- `tui_kind_style` sets how the picker shows the kind of a result: a
  short tag, an icon of a Nerd Font, or nothing. `tui_kinds` sets the
  tag of one kind, such as `function=λ`, also as a `[tui_kinds]`
  table.
- A chat takes commands that steer the next question, the same in the
  line mode, the chat on a terminal, and the Chat view of `ish gui`.
  `/retry` asks the last question again with a new search, and `/edit`
  puts it in the field to change. Each answer takes the place of the
  last turn, in the chat and in the kept chat. After a failed answer,
  both ask that question as a new turn. `/model NAME` answers
  with another model that the settings name for the backend, such as
  `haiku`, and `/model` alone names the choices. `/type`, `/label`, and
  `/under` narrow the next searches, and each alone clears its filter.
  The prompt, the heading of the filters, or the line below them shows
  the filters. A type, label, or path of the line or the config file
  starts as a filter of the chat, so its command clears it. Each reply
  shows its time, model, chunks read, and cost in one line. The model
  and the filters last while the chat runs, and a kept chat keeps
  neither. In `ish gui`, `/type` and `/label` set the filters of the
  window, which the Search view shares and the window keeps.
- The reply of `search_code` holds each result as data in `entries` of
  its `_meta`: the path, the location, the kind, the symbol, the type,
  the score, and a summary. The summary is the first line of a
  docstring or a comment of code, or the first line of prose of a
  section. It comes from a file on the disk alone, so a tree on a
  server gets an empty summary and no extra fetch. The results of the
  VS Code extension show it.
- `tui_keymap = "vim"` gives the picker and the chat a normal mode on
  Esc: `j`, `k`, `gg`, `G`, `ctrl+d`, `ctrl+u`, `J`, `K`, `]f`, `[f`,
  `o`, `yy`, `i`, `a`, `/`, `q`, and `?`. The prompt and the status line
  show the mode. The normal mode edits nothing in the field. Under
  `standard`, the default, `ctrl+j` and `ctrl+k` move too. `ctrl+k`
  moves up, so it no longer deletes to the end of the field.
- F2 shows the settings of the picker and the chat: the theme, the
  keymap, the kind column, and whether the preview shows and the results
  group at the start. A change goes to your config file at once. When a
  variable, the `--config` file, or the config file of the tree sets an
  option, the settings name it and write nothing. F1, or `ctrl+/` where
  the terminal keeps F1, lists the keys. `alt+j` and `alt+k` move the
  view of the preview.
- `tui_preview = false` starts the picker with the preview hidden, and
  `tui_group` starts its list `grouped` or `flat`.
- The `chat` tool of `ish mcp` and `ish remote mcp` takes `command`, a
  command of a chat in place of a question: `/retry`, `/edit`, `/more`,
  `/model`, `/type`, `/label`, and `/under`. Each runs as in `ish
  chat`. A command that steers can come with the first question, and
  with no chat it keeps none. Each reply also gives `_meta` for an
  editor client: how the turn stands to the last one, the steps of the
  answer, the line of its time, model, chunks read, and cost, every
  source read with the cited ones first and the start of their text,
  the filters, the model, and the note of a partial answer. The JSON of
  the reply stays as it was.
- `/retry` and `/edit` in a chat that goes on with a kept chat, before
  it answers, ask its last question again as a new turn, in every chat
  front end. They said to ask a question first.
- `ctrl+k` in `ish gui`, or `cmd+k` on macOS, opens a command palette:
  open a tree or the server, change the side, refresh this tree, add a
  tree, show the status of each tree, start a new chat, change the
  theme, or search a recent query again. A word finds an action when it
  starts a word of it, and case and accents do not count. `>` shows the
  commands alone, and `@` the trees alone.
- `ish mcp` closes its indexes after `mcp_idle_seconds` with no tool
  call, 600 by default, and opens them again on the next call. The
  process and its tools stay, and so do the chats of the host. An idle
  server over seven indexes holds 60 to 94 MB in place of 240 MB, and
  its first call after the release takes 43 ms. The call refreshes nothing
  on its way, and the watch brings the tree up to date behind it. A poll
  of `index_status` keeps a server idle. Set `mcp_idle_seconds = 0` to
  keep the indexes open.
- `ish doctor` and the Health card of the GUI list the `ish-mcp`
  processes of the user: the host that started each one, its age, its
  memory, and its CPU time. A server whose host is gone gives a
  warning. A host of another user, which `/proc` does not show, is
  unknown. When two or more servers read one tree and no `ish-serve`
  keeps it, the report suggests the service. Linux and macOS show the
  list, and macOS does not name the tree.
- Five chat commands keep and reuse a chat, in the line chat, the chat
  on a terminal, and the Chat view of `ish gui`. `/pin N` makes each
  next answer read source N of the last answer, whatever the search
  finds, and `/unpin` clears it. A chat pins at most 3 sources, and the
  line below a reply names a pin that did not fit. The prompt and the
  line of the filters count the pins. `/why` shows why the last answer
  read each source: the score of its search, the slot of its type, and
  the rerank model that chose it. It asks no model. `/fork N` goes on
  with a new kept chat that holds turns 1 to N. `/export [md|json]
  [PATH]` writes the chat with the path and lines of its sources, and no
  text of a source, to a new file only you can read. With no path, the
  file goes to `exports/` in the data directory, out of the tree. It
  never writes over a file. The
  `chat` tool of `ish mcp` takes `/pin`, `/unpin`, `/why`, and `/fork`
  as its `command`, and gives the pins in `pinned`. It takes no
  `/export`: the `chats` tool gives a chat in full.
- A kept chat has a short title, which the rerank model writes after
  the first answer in one cheap call, on a thread of its own, so no
  reply waits for it. The rerank model is `rerank_model`, or the
  default of the backend. Its instruction is `title.md`, which
  `prompt_dir` can replace. `/chats`, the list of `ctrl+l`, the kept
  chats of the window, the history of VS Code, and the `chats` tool
  show it. `chat_titles = false`, `--no-chat-titles`, or
  `ISH_CHAT_TITLES=false` turns titles off, and so does
  `rerank_model = "none"`. With no title, the first question names the
  chat. The file of a kept chat holds a new key, `title`. A chat that an
  earlier release kept reads with no title, and an earlier release
  reads a new chat and ignores its title.

### Changed

- The watch of `ish mcp` refreshes a tree on the interval only while
  calls come. An idle server walks no tree, and the next call wakes the
  watch. Over seven indexes, an idle server spent 9.9 s of CPU in 10
  minutes, and spends 0.55 to 0.77 s now, for the one round after the
  last call.
- `ish mcp` starts the OpenBLAS of numpy on 4 threads when the
  environment sets no `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, or
  `MKL_NUM_THREADS`. No child process, such as the reader of a PDF,
  gets that count. A search of 70,000 chunks takes
  16 ms in place of 38 ms, and 0.06 s of CPU in place of 0.86 s.
- `ish-serve`, `ish gui`, and `ish` start the OpenBLAS of numpy on 4
  threads in the same way, when the environment sets no count. This
  holds for an index, a search, an answer, a chat, a listing, and the
  picker. `GOTO_NUM_THREADS` is a count of the user too. A command
  that needs no numpy, such as `ish --version`, still loads none. A
  keystroke of the picker over 70,000 chunks takes 0.05 s of CPU in
  place of 0.32 s, and an index run of `ish-serve` takes 4.0 s of CPU
  in place of 6.2 s.
- Every interface opens a source in the same way. A Word, PowerPoint,
  or Excel file opens in its own program, also from `/open N` of the
  line chat. The `editor` setting comes next, in the chat window and
  in the line chat too. Then `$VISUAL` or `$EDITOR` open it on a
  terminal, and the default application of the system in the window.
- The chat of `ish chat` on a terminal fits 80 columns, as the picker
  does: a status line with the chat, the place, and the model, the
  replies with each `[n]` in the accent color, a list of three sources,
  the question box, and a key bar. `ctrl+s` makes the list of sources
  taller and shows the marked source below it. From 120 columns the
  sources stand beside the replies, at half the width. `ctrl+l` lists the
  kept chats. The mouse no longer drags the edges of the panes. alt and
  an arrow resize them.
- The window of `ish gui` has a rail of three places: Search, Chat, and
  Trees. Settings opens from the gear at the foot of the rail, and the
  theme button sits above it. Trees holds the Service, Embedder, and
  Health cards, and lists each tree of this machine with how fresh its
  index is, a bar while it embeds, and a switch to keep it current. A
  tree whose folder is gone says so, and its menu forgets it. The
  Service and Health views are gone. A `gui_view` of `service` or
  `health` opens Trees.
- Search in `ish gui` groups the results by file, as the picker does.
  A file shows its folder in grey and its name in bold. Each result has
  a row with its kind, name, lines, and a short bar of its score.
- The preview of Search names the path and marks the lines that hold a
  word of the query. Open in editor (`o`) and Copy path (`y`) sit beside
  it.
- A filter word turns into a chip in the query of Search. The types of
  the results show as facets, with the count of each on the page. A
  second click on a facet searches the whole tree for its type.
- The keys of the picker work in Search: `/`, `j` and `k`, `ctrl+n` and
  `ctrl+p`, Enter, `alt+p` for the preview, and `?` for every key. Tab
  moves to the next control. A bar of keys shows in the status line.
- An empty query in Search shows the queries searched last and the trees
  of this machine. It shows no list of every chunk. Each side keeps its
  own queries.
- A switch "This machine | server" beside the query of Search changes the
  side. The side read shows in its accent. A small button in the status
  line changes the side from every view. The Type and Label fields stay
  in Chat, and Search shows them as chips.
- Chat in `ish gui` has three columns: the kept chats at the left with
  New chat and `ctrl+n`, the chat, and the sources of one answer at the
  right. Each citation is a chip that shows its source on hover and
  selects it on a click. The panel lists the cited sources first, then
  the ones read, and marks each new one. Below each answer, Open the
  cited in the editor, Copy, and what the answer read, took, and cost.
  Select a part of an answer, and Ask about this quotes it into the
  question. Enter sends a question, and Shift+Enter writes a new line.
  The history button is gone.
- The setup of `ish gui` shows on its own at the first start, and
  Settings opens it again with Run the setup again.
- The status line of `ish gui` shows a pill of how fresh the open tree
  is, and the pill follows a refresh of `ish serve` in every view. A
  click on it opens Trees.
- The status file of `ish serve` holds the step of a refresh as numbers
  too, so a client shows a bar without reading the text.
- The light mode of nord has a darker accent, and solarized, nord, and
  catppuccin have other tints behind it, so its text reads at 4.5:1.
- The window of `ish gui` has a new default scheme, `ish`: Paper in the
  light mode and Ink in the dark mode. A window with no `gui_scheme` set
  changes from gruvbox to ish. Set `gui_scheme = "gruvbox"` to keep
  gruvbox.
- Buttons, fields, menus, and tabs are flat and rounded in every scheme,
  labels keep their case, and a marked row shows a soft tint. A
  notification sits on the tint of its status. The scheme list in
  Settings shows a swatch of each scheme.
- gruvbox takes an orange accent in place of yellow. solarized, nord,
  catppuccin, and gruvbox change some text and status colors, so that
  each text reads at 4.5:1 or more on its surface.
- An answer of `ish ask` and `ish remote ask` on a terminal is compact.
  It keeps to 80 columns, also on a wider terminal. The question shows
  as one line after `❯`, and each heading has a thin rule. Each citation
  links to its source in the accent of the theme, also while the answer
  streams. The sources show one line for each file. A line gives the
  numbers of its sources, the first line, the symbols, and the type. A
  heading counts them, such as `Sources · 6 cited from 3 files: 2 doc,
  1 code, 3 test`. One grey line of time, model, chunks, and cost takes
  the place of the timing table. An answer that cites six sources of
  three files took 42 lines of a terminal, and takes 22. A pipe,
  `--no-render`, and `--brief` show what they showed before.
- The picker of `ish -i` fits a terminal of 80 columns. A status line
  names the tree and the state of its index. The query box is at the
  top, with the count and time of the search. Each result is one line:
  its kind, its name, its path and first line, and a score bar. A line
  that does not fit ends in `…`. Below 120 columns the results stand
  above the preview, and at 120 and more beside it. The preview shows
  the result in its file and marks its lines. A key bar replaces the
  footer. `ctrl+g` groups the results by file or lists them flat, and
  `alt+p` hides or shows the preview. A long path is cut from the left,
  so the name of the file and the line stay.
- The picker and the chat keep the theme that `ctrl+t` chose, as
  `tui_theme` in your config file, when they end. The variable
  `ISH_TUI_THEME`, a named config file, or the config file of the tree
  wins over that file. When one of them sets the theme, nothing is
  written, and the picker names it. The Settings view of the GUI names
  such a source by the same rule.

### Fixed

- A fenced block of code in an answer keeps its lines and its spaces:
  in `ish ask` and its `--copy`, in `--render`, in the chat on a
  terminal, in the Chat view of the window, and in the `ask` and `chat`
  tools. The answer joined the block into one line of text. A block in
  a step, in a point the sources leave open, or in the short answer
  stays whole too. A step or a point that ends in code has its
  citations on the line below the block. One that opens with code has
  them on the line of its number or bullet, above the block, or the
  word `Code:` when it cites nothing. The Chat
  view now shows the block in the code colors of the scheme, a block
  fenced with `~~~` too. A bracket in code, such as `[2]`, is code and
  no citation. The `claude-cli` and `ollama` models keep it too: they
  dropped each `[n]`, so `return a[2]` read `return a`.
- The chat on a terminal shows a question, a kept question, a title, a
  filter, and a notice as written. It read each as markup, so a
  question such as `why [/] is it` ended the window, and `[bold]` was
  lost.
- `ish mcp` and `ish remote mcp` stopped with SIGTERM stop the model of
  the answer under way, such as `claude`, before they end. They left it
  running, and it spent the quota of the person. On Linux and macOS
  they also end so when the process that started them goes away.
- A number in brackets right after a word, such as `x[2]` of a register,
  no longer shows as a citation in `ish ask --render`, the chat of the
  terminal, and the window. A citation follows a space or starts a line,
  and a bracket in code stays code.
- A chat that goes on with a kept chat keeps its earlier turns:
  `/resume N`, a kept chat of the window, and the `chat` tool with the
  id of a kept chat. Such a chat kept only its new turns, so the next
  resume read no history of the earlier ones.
- `/chats` leaves out a kept chat with no question, such as a file
  written by hand. `/resume N` of such a chat stopped with an error.
- A chunk of a file with a form feed, NEL, or a Unicode line separator
  holds the text of its lines, and its lines are the lines an editor
  shows. The parsers break a line at LF alone. The next refresh reads
  every file again and embeds only the text it has not seen.
- A preview and a cited range count the lines of a file as the
  parsers do. A form feed, NEL, or a Unicode line separator in a file
  moved the marked lines off the chunk by one line or more. They now
  break a line at LF alone.
- On the server, the open tree in the menu of the place of `ish gui`
  reads this machine again. A click on it did nothing.
- A click on the side that `ish gui` reads already, in the switch of
  Search, keeps the chat. It started the chat again.
- A YAML or JSON entry keeps its last line when a file has no final
  newline, and when a JSON entry closes inside its line. The chunk, its
  preview, and its embedding left that line out. Many chunks of a
  pretty-printed JSON file end one line later, so the next refresh reads
  every file again and embeds that text once. On a large tree of
  generated JSON files this can take hours. Search keeps working
  meanwhile.
- A result whose first line is the last line of a file with no final
  newline shows its summary in the results of VS Code. It showed none
  for such a line in a UTF-8 file, and showed it for a UTF-16 file.
- A Python file that starts with a UTF-8 byte order mark gives its
  chunks. It gave none, because the parser rejected the mark. A
  Markdown file with the mark keeps its first heading. The mark is no
  text, as the UTF-16 and UTF-32 marks are not, and no line number
  changes. The next refresh reads every file again and embeds only the
  text it has not seen.

## 0.20.0 - 2026-12-17

### Changed

- Ctrl-C that ends `ish chat` or `ish remote chat` gives the exit code
  130, as `ish ask` does: at the prompt of the line chat, and in the chat
  window. Ctrl-C during a reply of the line chat stops that reply alone,
  and the chat goes on. In the chat window, Ctrl-C with text selected
  copies the text. Ctrl-Q and `/quit` end the chat with 0.
- The reply of `search_code` holds its results as `results` in its
  `_meta`: one entry for each result, in the shape of the call, and an
  empty list when nothing matches. The text stays as it is. The Neovim
  client and the VS Code extension read the results there, so a line of
  prose is never a result, and fall back to the lines of the text
  against an older server. `ish remote mcp` gives an empty `results`
  when the server finds nothing. Both editors also show a warning after
  an answer that `ish ask` or `ish remote ask` gives with exit 3, a
  partial answer.

- A call of `ish mcp` that sends `source` "server" with a `path` now
  fails with the text that `ish remote mcp` gives for a path: "The
  server searches its own tree, so a call takes no path."

- Each front end asks one question about `ish serve`: which trees under
  the path a live server keeps current. A search of a parent of kept
  trees no longer warns that it reads them without a refresh. The
  warning names only the trees that no server keeps. `--refresh`,
  `ish index`, the `refresh_index` tool, and the Refresh button of the
  GUI ask the server of each kept tree to refresh, and refresh only the
  other trees themselves. The MCP watch of a parent skips the kept trees,
  and starts no thread when a server keeps every tree. Before,
  `--refresh` and the watch of a parent walked and embedded a tree
  beside the server that kept it.
- A read builds no index. A search, an answer, a chat, the picker, the
  GUI, `ish doctor`, and each MCP tool that reads write no index file
  for a tree with no index. They say that the tree has no index, and
  that `ish index PATH` makes one. When `ish serve` keeps the tree,
  they say that it builds the index. Only `ish index`, `--refresh`,
  `ish serve`, the Refresh button of the GUI, and the `refresh_index`
  tool build an index. Before, a search of a new tree built its index,
  and a check that only read left an empty index file behind.
- A search, `ish ask`, and `ish chat` of a tree with no index exit
  with 1. When a source or place of `sources` beside the tree has an
  index, they answer from it, say that the tree itself has no index,
  and exit with 3, so a script can tell a partial answer from a full
  one. `ish ask` still exits with 2 when the documents do not cover
  the question.
- `ish doctor`, `index_status`, `about`, `index_exists`, and the tree
  status of the GUI report the index of the tree itself. An indexed
  source beside the tree no longer counts as the index of the tree.
  `index_status` names what such a source holds on a line of its own.
- `search_code` of a partial answer also gives the text in `note` of
  the `_meta` of its result, so an editor client reads it without
  reading the lines. The text stays the last line of the reply.
- The Neovim picker says once in a picker session that the tree has no
  index, beside the results of the sources. When the tree reaches no
  index, the picker shows that text in place of an empty list.
- The Neovim picker keeps a result whose path starts with a drive
  letter, such as `C:\a.py`, or holds a colon. A selection of a line
  that is not a result opens nothing.
- For a tree with no index beside an indexed source, the MCP tools
  `search_code`, `ask`, `chat`, `sources`, and `list` answer from the
  source, as the CLI does, and say that the tree itself has no index:
  in the last line of `search_code`, and in the `note` of the JSON
  reply. For a tree that reaches no index, each of them fails the call
  with that text. `ish list` exits with 1 and 3 as a search does.
- The chat of the GUI and the chat window of `ish chat` show the note
  of a partial answer under each reply. For a tree that reaches no
  index they show the text, and ask no language model.

### Fixed

- `/open` of `ish chat` says on stderr why nothing opens, as the chat
  window and the GUI do, then shows the link or the path of the source.

- The GUI goes back to this machine when it cannot connect to the server
  again after a sign-in. It showed the server, and searched this machine
  with no word. It now says why, with the text of the failure.

- A resident session, such as the picker or `ish mcp`, reads an index
  that is forgotten and built again under the same name. It kept
  reading the forgotten file.

- The warning of a search of stored indexes that no `ish-serve` keeps
  says "1 stored index" for one index, not "1 stored indexes". The
  line that counts the indexes a search reads, at `-v`, says "1 index"
  the same way.

- `/open` of `ish chat` on a tree here with `base_url` set opens the
  file of the source in the editor. It wrote a copy of the parsed text
  and opened the copy.

- A source of a tree on a server that the `sources` option names opens
  from a private copy of its text, in `/open` of `ish chat`, in the chat
  window of the terminal, and in the GUI. These gave the editor a path
  under the empty root of the tree, and the editor showed an empty file.

- `ish remote ask`, `ish remote chat`, and the `ask` and `chat` tools
  of `ish remote mcp` show the text of a partial answer that a server
  sends. A server whose tree has no index answers from the sources
  beside it, and says so. `ish remote ask` then writes that text to
  stderr and exits with 3, as `ish ask` does. A server of an older
  release sends no such text, and the answer stays as it was.

## 0.19.1 - 2026-12-16

### Fixed

- An index run writes the files it parsed after each 30 s of parsing,
  and before each PDF that `pdf_parser = "docling"` reads. A search
  finds them while the run goes on, and a run that stops keeps them.
  Before, the run parsed every file before it wrote any.

## 0.19.0 - 2026-12-16

### Added

- ish reads PDF files. A section of the outline of a PDF is one chunk,
  with the pages it covers, and a PDF with no outline is one chunk a
  page. The PDF files a tree already holds enter its index on the next
  refresh. pypdfium2 is a new dependency of every install.
- `pdf_parser = "docling"` reads the layout of a PDF with docling: each
  table is a chunk of its own, in Markdown. It needs the `pdf` extra.
  ish keeps what docling made of each PDF beside the indexes, so an
  answer reads it again in milliseconds.
- Each PDF is read in a process of its own, with a limit of memory and
  time, so a PDF that expands as it is read cannot fill the memory.

## 0.18.8 - 2026-12-16

### Fixed

- A tree on a git server reads a file in Git LFS when the server
  redirects the download, for example to object storage. Before, each
  such file failed with "answered 302". ish follows up to 5 redirects.
  It sends no credential to another server, and it refuses a redirect
  from https to plain http.
- The first question to a server that reads a tree from a git server
  no longer waits for one fetch for each file and each include. It gets
  the files of its chunks in one fetch, then each level of their
  includes in one more fetch. These fetches bring no file of the
  warm-up order. A search that shows the text of its results, with
  `--format text` or the text format of `search_code`, gets the files
  of its results the same way.

### Changed

- A tree on a git server reads faster. ish keeps the connection to the
  server open across requests, so each request after the first makes no
  new connection and no new TLS handshake. A request through a proxy of
  the environment opens a new connection, as before.

## 0.18.7 - 2026-12-15

### Fixed

- A question to a server with `ask_warm` no longer waits behind the
  warm-up. It waits at most for the one read of the warm-up already
  running. On a tree from a git server, that read can be one fetch of
  several seconds.
- A tree on a git server reads a file that the repository keeps in Git
  LFS as its content, through the LFS batch API of the server. Before,
  ish read the pointer of the file, and each Office file in LFS failed
  as "not an Office Open XML package". When the server cannot send the
  object, the read fails with a message that names Git LFS and the
  reason.
- A server that reads a tree from a git server during the warm-up of
  `ask_warm` gives each question the text of its files. Before, a
  question could fail with "sent no content" when the warm-up fetched
  other files at the same time. Two reads of one file now fetch it once.

## 0.18.6 - 2026-12-13

### Changed

- `ish doctor` and the Health view warn when an ish-serve finished a
  refresh of its tree with no chunk stored. Before, such a tree read as
  `ok`, and every search of it found nothing.

### Fixed

- A tree with a config file of its own gets an index of its own, also
  when it holds the index of a folder inside it. An old index of one
  folder kept a whole repository from being indexed, and its server
  refreshed that one folder alone.
- An `include` pattern is matched from the folder of the config file
  that sets it. A tree inside that folder matched the patterns from its
  own root, found no file, and stayed empty.

## 0.18.5 - 2026-12-13

### Added

- The Health view of the window shows a button for a finding that one
  command of ish fixes, such as `ish update` for a newer ish or `ish
  install nvim` for an old client. The button runs the command, says
  whether it worked, and checks again.

### Changed

- The help shows `--lang`, `--under`, `--type`, `--hidden-types`, and
  `--label` under a section of their own, "filters". `ish list --help`
  and `ish remote list --help` show the filters and no option of a
  search, such as `--limit`.
- `ish list` and `ish remote list` with a filter leave out each source,
  label, or type that holds no chunk under the filter. With no filter,
  they still name one that holds no chunk, so a rule that matches
  nothing shows.

## 0.18.4 - 2026-12-13

### Changed

- `ish remote COMMAND --help` shows the options of that command. The
  help of each command, also of `ish`, comes from the commands that each
  option names, so `ish list --help` no longer shows `--limit`.
- Shell completion offers the commands, the names that a command takes,
  such as the targets of `ish install`, and the flags of the command on
  the line. Before, `ish <Tab>` offered only the four filter keys.

## 0.18.3 - 2026-12-13

### Changed

- The chat of the terminal and of the window shows each step of a reply
  until its first words: each step done with a check and its time, the
  step under way with a spinner and a clock that moves, and the time in
  all. One line that named the last step read as stuck.

### Added

- `:q` ends the chat of the terminal, as `/quit` does.

## 0.18.2 - 2026-12-13

### Fixed

- `ish update` ran `uv tool upgrade` for a uv tool installed with one
  version, such as `==0.18.0`, which keeps that version and printed a
  hint of uv. ish now keeps a pin as chosen: the notice says the tool is
  pinned, and `ish update` runs nothing.

## 0.18.1 - 2026-12-13

### Fixed

- The `chats` tool of `ish mcp` failed with the word `chats` for a call
  to the server. The server handler of the tool was missing.

## 0.18.0 - 2026-12-13

### Added

- ish keeps each chat on this machine: the last 200, for 90 days. `/chats`
  lists the chats of the tree in `ish chat`, and `/resume N` shows one
  again and goes on with it. The window has a history button in its Chat
  view, and `ish mcp` a `chats` tool that lists the chats and gives one
  in full. A follow-up of a kept chat reads its history. A chat holds no
  text of a source. `keep_chats = false` turns it off.

- ish says when a newer version is out. It asks PyPI at most once a
  day, on a thread, so a search never waits. The window shows an Update
  button, the picker a notice, and `ish doctor` and `ish --version` a
  line. `check_updates = false` turns it off.
- `ish update` installs the newest ish with the tool that installed it:
  `uv tool upgrade`, `pipx upgrade`, or `mise upgrade`. It shows the
  command first. For pip, asdf, or an install from a folder, it says
  what is out and runs nothing. `--check` installs nothing.

- `ish setup` sets up search, answers, and a server with the recommended
  choice of each, and asks nothing. `ish setup --url URL` also sets the
  server of a team and signs in, so one line sets up a colleague.
  `--ask` asks each step, and `--status --json` gives the state to a
  program. The Setup view of the window shows the same steps, and a
  first window opens on it. `ish remote` with no server, and a question
  with no language model, offer the step that fixes it.

- `ish gui` offers to install what the window needs: on Linux it asks
  for Qt or GTK, elsewhere for the `gui` extra. It installs it the way
  ish was installed, uv, pipx, or pip, and starts the window again. The
  docs name `[gui]` as the install of the window.

- One MCP server reads this tree and the server. With `remote` set, each
  tool of `ish mcp` that reads takes `source`: `here`, `server`, or
  `auto`, the tree when it has an index and the server when it has none.
  The setting `mcp_source` gives the default, `auto`. A client no longer
  needs `ish remote mcp` beside `ish mcp`, and `ish install claude` sets
  up the one server.
- An `about` tool says what each place holds, so an agent knows where to
  search: the sentence of its owner and what its index counts. Write the
  sentence with `about` for a tree, and with `about` in a `[[sources]]`
  table for a source. The server over HTTP offers `about` for its tree.

- `ish install` and `ish uninstall` set up what works beside ish: the
  service, a launcher of the window, the completion of zsh or bash, and
  the Neovim client. `ish install` with no target lists each one and its
  state, and `--dry-run` says what an install writes. Each target writes
  below the home directory alone. The package now ships the Neovim
  modules and the completions, which only the repository held.
- `ish doctor` says when an installed completion or Neovim client is
  older than ish.
- The window has a Setup view. It lists what `ish install` sets up, with
  the state of each one, and installs, updates, or removes it.
- `ish install vscode` installs the VS Code extension from the
  Marketplace, and `ish doctor` names its version.
- The MCP servers on stdio, `ish mcp` and `ish remote mcp`, have a
  `chat` tool. It answers one turn of a chat in a call, and a follow-up
  passes the id of the chat, so an editor or an agent can hold the chat
  of `ish chat`. The model of the machine that asks writes each answer,
  and the history stays in the server process.
- `ish install claude` sets up a Claude Code plugin: the MCP server of
  this machine, the server that `remote` names when one is set, and two
  skills that tell Claude how to find a place in a tree and how to
  answer from it with citations.
- `ish install`, the Setup view, and `ish doctor` say when zsh does not
  read the folder of the completion, with the line for `~/.zshrc`.

- The GUI signs in to the server that `remote` names, as `ish remote
  login` does. The Trees view says who is signed in until when, with
  Sign in and Sign out, and the sign-in opens by itself when the server
  asks for a login.

### Changed

- Better defaults for an answer. `ask_turns` is 1, so the model may
  search once more when the first search falls short. With `claude-cli`
  and no `rerank_model`, Haiku reranks the candidates, which put the
  expected source in reach for 21 questions of 21 against 16 without.
  `rerank_model = "none"` turns it off. The `anthropic` backend still
  takes only a model it was given, because each call costs on the key
  of the person.
- The picker and the chat of `ish chat` take `ansi-light` or `ansi-dark`
  by the background of the terminal, so they paint with its colors.
  `tui_theme` names another.

- `ish --help` names every command, `gui`, `install`, `service`, and
  `doctor` among them. `ish COMMAND --help` shows the options that
  command reads: `ish chat --help` is 63 lines, where it was 367. The 33
  options that tune an answer, such as token budgets and timeouts, have
  a section of their own. `--help-all` shows every option, and each
  command still takes them all. The completions of zsh and bash read
  every flag from `--help-all`.

- The package says what it does on PyPI: a new description, keywords,
  the desktop systems it runs on, and the docs site as its homepage. It
  builds with the uv build backend, which ships every file of the
  package, so a prompt, an icon, or a client file needs no list of its
  own. The wheel holds `py.typed`, which the `Typing :: Typed`
  classifier promised.

- `ish service install` and `ish service uninstall` still work, and name
  `ish install service` and `ish uninstall service`.

- `ish chat` and `ish remote chat` fill the screen of a terminal: the
  replies on the left, and the sources of each reply on the right, with
  the text of the marked source below them. ctrl+o opens a source in
  `$EDITOR`. A pipe keeps the line mode. A reply is the full answer.
  ctrl+f opens the Type and Label filters, and a `--type` or `--label`
  of the line starts ticked. alt and an arrow, or a drag of the mouse
  on a divider, resize the panes.
- Both chats follow a reply to its end as it grows, unless the person
  scrolled up to read. The preview names the language of a source.
- An Office file opens in its own program from the GUI and from the
  chat, not in the editor. A server copy of one opens as text.
- The chat of the GUI lists the sources of a reply in its sidebar alone,
  not again at the end of the reply. The list of sources folds away, and
  the text of a source shows just below it.

### Fixed

- Under mise, the toolkit offer of `ish gui` installed the window as a
  new uv tool, beside the ish that mise runs. It now adds the packages
  to the environment of mise, and says that a mise upgrade drops them.

- A stopped `ish gui` left its window behind, empty, and a later window
  of the same tree showed that one. The window now closes when its
  server stops.
- `ish gui --browser` asked for port 8080 always, and failed when a
  program held it. The window takes a free port.
- An answer with one follow-up search did not stream on a terminal,
  because a challenge was taken to be able to run. A challenge needs two
  turns after the draft, so an answer streams with fewer.

- A source of a server no longer opens the page of the server, which
  asks a browser for a token it does not hold and gave 401. The window,
  the chat of the TUI, and the line chat open the copy of the text the
  server sent, and say so when it sent none. The replies of `ish remote
  mcp` name that copy for each source, as `copy`, so a client opens it.
- Two sources of a server with one file name and one line range shared
  one copy, so one showed the text of the other. Each copy now has a
  short hash of the whole path in its name.

- The picker no longer raises `NoMatches` when it closes as the results
  show. A highlight of the list, or a step of the index, that arrives
  after the picker closed now draws nothing.

## 0.17.0 - 2026-12-11

### Added

- `ish gui PATH --install-launcher` puts a launcher of the tree in the
  menu of macOS and Windows too: an application in `~/Applications`, and
  a shortcut in the Start menu that opens no console window. The window
  asks once to add a launcher, and Settings has a button for it.
- `ish service` runs ish serve as a service of the user that starts at
  login: a systemd user unit on Linux, a LaunchAgent on macOS, and a
  task of the Task Scheduler on Windows. `add` and `remove` choose the
  trees of `serve_trees`, and `ish service` shows each tree and what its
  server does. The Service view of the GUI does the same, and `ish
  doctor` says whether the service runs.
- `ish serve A B` keeps several trees current from one process, one
  refresh at a time, so the trees wait for the embedding backend in
  turn. With no tree on the line, it keeps the trees `serve_trees` names.
- `ish doctor` checks what ish needs on this machine: the config files
  and any key no option has, the embedding backend, the language model,
  the index of the tree, each ish-serve that runs, and the server. It
  says how to fix what is wrong, and exits with 1 when a check fails.
  The Health view of the GUI shows the same checks.
- `ish gui PATH` opens a desktop window of a tree, with four views:
  Search, Chat, Trees, and Settings. Install it with the `gui` extra.
  Search shows the results and a preview as you type. Enter opens a
  result in the default application, or with the command that `editor`
  names, such as `code -g {file}:{line}`. Chat streams each answer and
  shows its sources. The Settings view writes each change to the config
  file of the user and keeps its comments.
- The chat of the GUI lists the sources of each answer in a sidebar,
  which shows the text of a source. A reply says what the model does
  while it waits, and a name with underscores, such as a register, keeps
  them. Type and label filters narrow the search and the chat.
- The GUI has four color schemes, Gruvbox, Solarized, Nord, and
  Catppuccin, each dark and light. `gui_scheme` chooses one, and
  `gui_code_style` names any Pygments style for the code. The toggle in
  the status bar goes from system to dark to light, and `gui_theme`
  keeps the choice.
- `--browser` shows the GUI in a tab of the web browser.
- The Remote button in the status bar of the GUI changes between this
  machine and the server that `remote` names. Search and chat then read
  the server, and a result opens its link. `gui_remote` keeps the choice.
- The `gui-qt` and `gui-gtk` extras draw the GUI in a desktop window on
  Linux. Without either, it opens in a browser tab.
- On Linux, the system mode of the theme reads the dark preference of
  the desktop from `GTK_THEME`, gsettings, or the GTK settings file. A
  window manager such as sway runs no portal that tells the window.
- The Trees view of the GUI opens another tree of this machine: a typed
  path, the folder picker of the system, or a tree opened last. The
  status bar names the tree, and its menu opens another. The GUI indexes
  a tree only when Refresh asks for it, and searches what is stored.
- The GUI remembers its view, its icon bar, its side, the filters of
  each side, and the trees opened last in the state directory,
  `~/.local/state/ish/gui.json`, and leaves the config file alone. `gui_view` opens a fixed view in place of the
  last. The Settings view shows the options of the window first.
- A launcher keeps the `PATH` of the shell that made it, so the GUI
  finds a command such as `claude` that a tool manager puts on it.
- `editor`, `gui_theme`, `gui_scheme`, `gui_code_style`, and `gui_view`
  are new options.

### Fixed

- ish serve left a subtree with no index yet to another served subtree
  of the same repository, and never built it. Each served tree is now
  kept, and only a tree inside another one is kept with it.
- The service of `ish service` with no tree in `serve_trees` kept the
  directory it starts in, which is the home directory, and embedded
  every file of the user. It now keeps `serve_trees` alone, and exits
  when that names no tree. `install` asks for a tree first.
- A call of the picker that ended after its window closed ended the
  thread that runs the calls, and every later call waited for ever.

## 0.16.2 - 2026-12-10

### Changed

- A `label:` in a query adds to the labels of `--label`, `ISH_LABEL`, and
  the config file, and does not replace them. `ish remote chat --label hwe`
  with `label:specs` in a question keeps a source with both labels.

## 0.16.1 - 2026-12-09

### Changed

- On Windows, ish keeps its config in `%APPDATA%\ish` and its indexes
  in `%LOCALAPPDATA%\ish`, not in `~/.config` and `~/.local/share`. A
  folder of an earlier release at the old place is still read while the
  new one does not exist. Linux and macOS keep the XDG paths.

### Fixed

- On Windows, `ish remote` read no login token. Windows reports every
  file as readable by all, so ish refused the token file. A server on
  Windows failed to read its logins, because Windows has no
  `os.geteuid`.

## 0.16.0 - 2026-12-09

### Added

- `hidden_types` keeps a type out of a search, the picker, and `ish
  list chunks`, unless `type:` names it. Register maps can then stay
  out of the top of a search. An answer still reads the best chunks of
  each hidden type, so it can give a reset value.

- `ish list` names what a filter can find. `ish list types`, `ish list
  labels`, and `ish list sources` give each one with how many chunks it
  holds, and `ish list chunks` lists the chunks, as `ish` with no query
  does. The MCP tool `list` and `ish remote list` give the same
  listings. A server leaves out where each of its sources is.
- A `[[sources]]` entry takes `include` and `exclude`, as lists of
  globs from the root of the source. `include` replaces the `include`
  option for that source, and `exclude` adds to the `exclude` option.
- A `[[sources.paths]]` table gives `labels` or a `type` to the paths
  its `match` glob names. The options `path_labels` and `path_types` do
  the same outside a source, and match the end of a path.
- A type can be a new word, such as `regmap`, in `type_patterns` and in
  `path_types`. A chunk still has exactly one type. `type:` completes
  each type the rules name, and `label:` each label of a glob.

### Changed

- `/open N` in `ish remote chat` opens a source of the server in
  `$VISUAL` or `$EDITOR`. ish writes the text the answer read to a
  file only you can read, in the run-time directory, named after the
  source and its lines. Without an editor, it shows the link as before.

- `ish remote chat` takes `--label`, `--lang`, `--under`, and `--type`,
  and sends them with every question, follow-ups included. A filter
  word in a question still wins.

- `ish list` is a command. Search for the word with `ish search list`.
- The `type` argument of the MCP tools takes any type, not only `code`,
  `doc`, `test`, and `config`.

### Fixed

- A process looks up the address of a host once, and uses it for 10
  minutes. Each request of a git source, a login, and `ish remote`
  looked the host up again. On a server whose DNS never answered the
  IPv6 query of the Bitbucket host, one file cost 16 lookups of 5.5 s:
  105 s to read, now 25 s. A chat gave up before the answer.

- An AsciiDoc table with tag comments around its rows gets no
  windows, as any other table. The comment lines are left out when ish
  decides whether a chunk is a table. On one tree of register files,
  windows of those files went from 26,487 to 4,079.

- A server, a picker, or an `ish mcp` that stays open now reads the
  index of a source that `ish-serve` or `ish --refresh` creates after
  the first search. Before, a search with the label of that source
  found nothing until a restart.

- A server that answers from a git source reads its files in batches
  and keeps the files it read, within 512 MB. One specification of 26
  files cost 176 s, one fetch at a time, and a question waited behind
  the warm-up of the tree for hours.

- A chat no longer loses a reply when a part of the streamed reply is
  not JSON. The chat showed the whole answer, then `Expecting value`,
  and no sources.

## 0.15.0 - 2026-12-03

### Added

- A `[[sources]]` entry takes `labels`, such as `labels = ["hwe",
  "specs"]`. The filter word `label:` keeps the results of the sources
  with a label. `label:hwe,sys` takes either label, and two `label:`
  words take both. A label is read at query time, so a change of a
  label needs no new index. A directory with no entry has no label.
  `ish remote` with a label stops with an error when the server runs a
  release that cannot filter by label, so it never shows results that
  the server did not narrow.

- A `[[sources]]` entry with `path` in place of `url` names a directory
  on the disk. Every search reads it, `ish --refresh` and `ish-serve`
  keep it current, and a folder of names, such as `hwe/`, holds sources
  on the disk and on a server alike. The line and text output name a
  file of it as `NAME/path`. The grep output and MCP keep the path an
  editor opens and add a `name`.

- A source name may hold a folder, such as `hwe/fw-specs`. `ish "q" hwe/`
  searches every source in the folder, and `under:^/(hwe|sys)/` keeps two
  folders.

- The `sources` option indexes a tree of a Subversion repository with no
  checkout, and every search reads it beside its own tree. An entry is a
  `[[sources]]` table with `name`, `url`, and an optional `revision`, such
  as `url = "svn+https://svn.example.com/hw/trunk/docs"`. ish lists the
  tree with `svn list` and reads each file with `svn cat`, into memory,
  so no text of it is written to disk. A preview and an answer read the
  file from the server again. `ish --refresh` and `ish-serve` bring each
  tree up to date and read only the files whose revision moved. A file in
  a tree cannot set `sources`.

- The `sources` option also indexes a tree of a git repository over HTTP,
  with no clone, such as `url = "https://git.example.com/hw/fw.git"`.
  ish speaks version 2 of the git protocol and asks for the trees of one
  commit with no file in them, then for each file it reads. Any host
  that allows a partial clone serves it, GitHub, GitLab, Bitbucket, and
  Gerrit among them. A `revision` names a branch, a tag, a full ref, or a
  commit id. ish asks `git credential fill` for the credential git keeps
  for the server, and never prompts.

- A file of a tree on a server reads like a file on the disk in every
  interface. A result names it by the tree and its path, such as
  `specs/docs/spec.adoc:40-52`, and that path searches one place of the
  tree: `ish "watchdog" specs/docs`, or the `path` of an MCP tool. A text
  excerpt reads the server. A link opens the web page of the file on
  GitHub, GitLab, Bitbucket, Gerrit, Gitea, or Subversion over HTTP, or
  the page that the `link` of a `[[sources]]` entry gives. `under:`
  completes the name of a tree, and `index_status` counts the trees.

- The `encodings` option names the encodings to try for a source file
  that is not UTF-8, in order, such as `encodings = ["shift_jis",
  "cp1252"]`. ish indexed no such file before. It said only that the file
  could not be read. The scan, the preview, and the reader of an answer
  all use the same encodings, so line numbers agree.
- A file that starts with a UTF-16 or UTF-32 byte order mark is read in
  that encoding.
- Verilog and SystemVerilog: `.v`, `.vh`, `.sv`, and `.svh`, under the
  language `systemverilog`. A chunk is a module, an interface, a package,
  a class, a function, a task, an `always` or `initial` block, a typedef,
  a covergroup, a property, or a sequence. A block is named by its label,
  `m::p_count`, or by its keyword, `m::always_ff`. A header of parameters
  and macros is one chunk named after the file. `lang:verilog` and
  `lang:sv` select it.
- Word, PowerPoint, and Excel files, under the languages `docx`, `pptx`,
  and `xlsx`. A Word chunk is a section, `report.docx#section=2.3`. A
  PowerPoint chunk is a slide with its tables, SmartArt, and notes,
  `deck.pptx#slide=4`. An Excel chunk is a block of rows of a sheet under
  its first row, `regs.xlsx#'Budget'!A2:F40`. A large Word table is a
  chunk of its own. Word and PowerPoint are `type:doc`, and Excel is
  `type:config`. `lang:word`, `lang:powerpoint`, and `lang:excel` select
  them. A preview reads the file again with its parser.

### Changed

- The first refresh after the upgrade can take hours. It reads every
  file of every index again, because the C++ parser divides a file with
  SystemC macros in a new way. It keeps every vector, so a file whose
  chunks did not change embeds nothing. A tree with Verilog, Word,
  PowerPoint, or Excel files embeds those files for the first time, at
  about one chunk a second on a machine with no GPU. Search works
  through the whole refresh. To keep a language out, exclude its files
  before the upgrade, such as `exclude = ['\.(docx|pptx|xlsx)$']`.

- A search finds the whole index while a refresh reads every file again,
  after `--reindex` or after an upgrade that divides files in a new way.
  Each file keeps its stored chunks until its new chunks replace them.
  Before, the refresh emptied the index first, and a search found only
  the files the refresh had reached. A refresh that stops before the end
  reads every file again the next time.

- A preview, an answer, and a citation read a file of a tree on a server
  at the version the index holds. Before, they read the newest version,
  so between a commit and the next refresh a chunk could show the wrong
  lines. A server that no longer has the version, such as after a
  branch was deleted, gives the newest text, with a warning. The index
  of a git tree reads each file once more on its first refresh, to keep
  the whole id of each version.

- An upgrade of ish that changes the tables of the index keeps every
  vector, and reads the files again. Before, an index with no shared
  store of vectors, such as a tree on a server, embedded every chunk
  again, which takes hours on a server with no GPU.

- A search finds a file that moved at its old place until a refresh has
  written its new place. Before, a refresh dropped the files that were
  gone first, so a moved folder was in no place while the refresh read
  the rest.

- A terminal shows an answer rendered by default: tables, lists, and
  links in place of the Markdown. A pipe or a file still gets the
  Markdown. `--no-render`, or `render = false` in the configuration,
  shows the Markdown on a terminal. `ish chat` and `ish remote chat`
  now follow the same option. They rendered on a terminal whatever it
  said.
- The C++ parser reads a SystemC module. `SC_MODULE(fir)` is a struct
  named `fir`, `SC_CTOR(fir)` is its constructor `fir::fir`, and its
  processes are its methods. Each module was a function named
  `SC_MODULE`. The next refresh reads every C and C++ file again, and
  embeds only the chunks that changed.

### Fixed

- `ish specs/docs`, a lone name of a place in a tree on a server, lists
  that place. It searched every tree for the words.

- `under:` matches a file of a tree on a server by the path a result
  shows, `/NAME/path`, and no longer by its root on this machine.

- `index_status` with `--no-federate` no longer names a tree on a server.
  The search leaves that tree out, and the status now agrees.

## 0.14.1 - 2026-11-24

### Changed

- `ollama_pull` is on by default. A first run needs only `ollama serve`:
  ish pulls the default embedding model, `nomic-embed-text`, when the
  daemon does not have it. `--no-ollama-pull`, or `ollama_pull = false`,
  stops with the command to run instead.
- When ish cannot reach the Ollama daemon on this machine, the message
  says whether Ollama is installed. An installed Ollama gets the command
  to start the daemon. A missing one gets the install page and a backend
  that needs no daemon.
- The `claude-cli` backend runs `sonnet` when `answer_model` is empty.
  claude resolves the alias to its newest Sonnet. The `anthropic` and
  `ollama` backends still need `answer_model`.

## 0.14.0 - 2026-11-21

### Added

- `ollama_pull`, or `--ollama-pull`, lets ish pull the embedding model
  when the Ollama daemon does not have it. The first search or index run
  waits for the pull. The option is off by default, and the message for
  a missing model names it.

### Changed

- `check_claims` is off by default. On 41 questions, the check set
  correct facts apart as unconfirmed: 20 of 37 answers were correct with
  it, and 37 of 37 without it, at $0.045 against $0.136 and 21 s against
  47 s an answer. `--check-claims` turns it on.

### Fixed

- A refusal of Ollama shows the reason the daemon gives, such as
  `model "nomic-embed-text" not found`, and not the JSON body around it.

## 0.13.0 - 2026-11-17

### Added

- `render_theme`, or `--render-theme NAME`, sets the styles of a
  rendered answer: `quiet`, `accent`, `glow`, or `rich`. The default is
  `quiet`, with bold headings, dim lines and bullets, and no magenta.
  `rich` keeps the styles of Rich, which a rendered answer used before.

## 0.12.0 - 2026-11-17

### Added

- `grepable` names files that the index leaves out, with what they hold,
  as a `[[grepable]]` table of `path` and `holds`. A search never returns
  such a file, so the model did not know that it exists. An answer that
  reads the tree and the `instructions` of the MCP server over stdio now
  list each entry, so the model can grep the files. `index_status` lists
  them too. A walk warns when an `ignore` name or an `exclude` pattern
  also covers a grepable directory.

### Changed

- `ish --forget PATH` removes the index of every tree at or under
  `PATH`, and names each one. A worktree indexes its subtrees, not its
  top, so its own path named no index. The vectors stay in the shared
  store.

## 0.11.0 - 2026-11-17

### Added

- `--format text` prints the start of each chunk under its result line, at
  most 12 lines, and marks a cut. `search_code` takes `format: "text"` the
  same way. A heading tells where a chunk is, not what it says.
- The MCP server gives the agent rules in the `instructions` of its
  handshake, on stdio, over HTTP, and through `ish remote mcp`. The agent
  reads a chunk before it states what the chunk says, and does not report a
  gap from the top results alone.
- Each claim of an answer quotes the words of a source it rests on. ish
  finds the words in the source, then a model says whether they state
  the claim, only imply it, or do not support it. An implied claim starts
  with "Inference:". A claim that fails gets one turn of the model to fix
  it, and what still fails shows apart as unconfirmed, with the reason.
  The check reads each quote in the text of its source around it, and a
  quote of two words counts when it holds a name or a value. The JSON of
  `ask` lists the quotes of each citation and the unconfirmed claims.
  `check_claims`, `check_model`, and `repair_turns` set the check, and
  `check.md` is its instruction.
- `doc_windows` embeds each window of a few lines of a long document
  section as one more vector of it, so a search finds one sentence of a
  long section. A section scores the best of its own vector and its
  windows. Off by default. Turning it on reads every file again.
  A table, a chunk with 70 % or more of its lines in table cells, gets no
  windows. `--format text` and `search_code` with `format: "text"` show
  the window that matched the query.
- With the `claude-cli` backend, an answer reads the files of the tree
  before it replies, with Read, Grep, and Glob and no other tool, inside the
  tree only. A model that saw only the chunks of a search wrote what they
  implied. It cites a file it read as `path:first-last`, and the check finds
  each quote in those lines. The timing table counts its rounds of reading.
  `answer_tools` turns it off.
- With `ask_turns` of 2 or more, the model searches against its first draft
  before it answers, and puts each disagreement in the gaps. `challenge`
  turns it off.
- `ask_chunks`, `ask_chars`, and `ask_search_chunks` set how much an
  answer reads: the chunks it reads in full, the characters of their
  text, and the chunks each follow-up search adds. `ask_read_usd` sets
  what one call of `claude-cli` that reads the tree may cost.
- `ask_searches`, `rerank_preview_chars`, and `check_context_chars` set
  the searches of one turn, the start of a chunk that the rerank reads,
  and the source around a quote that the check reads.
  `chat_history_tokens` and `chat_query_tokens` set the history that a
  chat reads.
- `claude-cli` takes `answer_effort`, `rerank_effort`, and `check_effort`
  (`low` to `max`), `claude_fallback_model`, and `claude_command`.
  `answer_timeout` sets the seconds of a call for every backend. An
  Ollama answer gets a window that fits `ask_chars`.
- `resume_turns` lets each later turn of a `claude-cli` answer resume
  the session of the turn before and send only what is new, so it reads
  the rest from the cache. On 7 questions it cited the same sources and
  cost a third less. `--no-resume-turns` turns it off.
- `ish chat` and `ish remote chat` keep one session of `claude-cli` for
  the whole chat. Each follow-up searches again and sends only what the
  session does not hold. claude summarizes the session past
  `chat_autocompact` tokens, 100,000 by default, and the chat keeps a
  prompt in the cache for 1 hour, set by `chat_prompt_cache`.
- `ask_trace` names a directory where `claude-cli` writes one JSON file
  for each call: the instructions, the message, the reply, the tokens,
  and the cost. `scripts/replay_call.py` runs one such call again.

### Changed

- `claude-cli` keeps a prompt in its cache for 5 minutes, not 1 hour.
  Each turn of an answer is a new call, so the cache of 1 hour was
  written at twice the price of an uncached token and was rarely read.
  `prompt_cache` sets `5m`, `1h`, or `off`. On one question, the writes
  were 76 % of the cost of the answer.
- A checked answer shows on a terminal when the check ends, not part by
  part as the model writes it. Turn the check off with
  `--no-check-claims` to stream.
- The lexical half of a search matches the names in a query alone, such as
  `DMA_EN`, `IshApp`, or `FIFO`, and no longer its plain words. A query
  that named something and also said "control" lifted every section titled
  "... Control" above the section the vector ranked first.

### Fixed

- `--format text` shows the text the index read, so an AsciiDoc section
  shows the rows its includes bring and not the `include::` lines.
- A search with `--cache-dir` builds its own index when an `ish-serve` of
  another index directory keeps the tree current. It read the status of
  that server and built nothing. `ish-serve` now writes the directory of
  its indexes in its status.
- An AsciiDoc include that selects lines, such as `include::regs.adoc[lines=2..7]`
  or `lines="1,3..5"`, brings those lines alone, as Asciidoctor does. It
  brought the whole file, so a section that names 40 registers by their
  lines held 40 copies of the register file. A selection by lines wins over
  one by tags. The next refresh reads every file again.

## 0.10.1 - 2026-11-14

### Added

- `/auth` beside `/mcp` answers a GET with 204 for a token the server
  admits, and 401 for any other. A web server that serves the files of
  the tree asks it, or a reverse proxy through its forward
  authentication, so the files need the token `/mcp` needs, a login
  token included. A 204 names the user in `X-Ish-User` and the method in
  `X-Ish-Method`.
- `trusted_proxy` names the networks of the reverse proxy. A server that
  signs users in may then listen on a network, and answers 403 to a
  request from any other address. A config file in a tree cannot set it.

## 0.10.0 - 2026-11-14

### Added

- A full answer of `ish ask` and `ish remote ask`, and a full reply of a
  chat, shows on a terminal as the model writes it, one part at a time,
  with the backend `claude-cli`. A pipe and `--brief` get the whole
  answer at its end, as before.
- `answer_notes` and `rerank_notes`: text the answering model and the
  rerank model read after their instructions. A note adds to the
  instructions and replaces none of them.
- The timing table of an answer ends with what the answer cost, when the
  backend says so. claude-cli says what each call would cost at the
  prices of the API, also when a subscription pays for it. The `ask`
  tool sends it as `cost_usd`.
- Commands. `ish search QUERY [PATH]` searches, `ish ask QUESTION [PATH]`
  answers a question, and `ish pick [PATH]` opens the picker. `ish ask`
  takes `--brief`. Each command takes every option, and `--help`.
- `ish chat [PATH]` and `ish remote chat`: a conversation about the files.
  Each reply answers from the chunks a search finds, with a citation for
  each claim, and the chat keeps what was asked while it runs. A reply is
  short, with its sources named. `/more` writes the full answer from what
  the last answer read, `/sources` names those chunks, `/new` forgets the
  chat, and `--full` replies in full. The history stays in memory, and
  holds only what a source backs. A server gets the searches, and never
  an answer.
  On a terminal, a reply is rendered, a sent question and the sources
  turn grey, and each marker and source links to its file. `/open N`
  opens source N in the editor, and Tab finishes a command.
- `ish index [PATH]` builds the index of a tree, or brings it up to date,
  with no search, and says how many chunks it holds. When `ish-serve`
  keeps the tree, it names the server and leaves the work to it.
- `ish mcp`, `ish serve`, and `ish complete` start what `ish-mcp`,
  `ish-serve`, and `ish-complete` start. The three old names stay.
- A `sources` tool on a server over HTTP. It returns the chunks a search
  finds with the text of each, and the meaning of each acronym the texts
  use. A client reads it to write an answer with a model of its own. The
  tool runs no language model. A stdio server does not list it.
- `ish remote search QUERY` prints the results of a server over HTTP.
  `--limit`, `--format`, `--lang`, `--under`, and `--type` travel with
  the query.
- `ish remote ask QUESTION` answers from the tree of a server with the
  language model of this machine. The server returns chunks and runs no
  model. `--brief` gives the short answer, and `--ask-turns N` lets the
  model search the server again. The last line of stderr names the
  server and its version.
- `--url`, then `ISH_REMOTE`, then `remote` in the user config file names
  the server of `ish remote`. Its token is in `ISH_MCP_TOKEN`.
- `auth` names the ways a server over HTTP admits a request. `token`, the
  default, admits the token in `ISH_MCP_TOKEN`, as before. An empty `auth`
  stops the server with an error that names it.
- `ish remote login` signs in to the server, and `ish remote logout` signs
  out. A server that names a sign-in method in `auth` lists it at `/login`,
  beside `/mcp`, and gives a login token that lasts `login_days`, 30 by
  default. The client asks for the password with no echo, sends it in the
  body of one request, and keeps it nowhere. It keeps the token in
  `~/.config/ish/logins.json`, which only you can read, and every command
  of `ish remote` sends it when `ISH_MCP_TOKEN` is not set. A password goes
  only over https, or to a server on this machine.
- `ldap` in `auth` signs users in against an LDAP directory, with
  `ldap_url`, `ldap_user_dn`, and `ldap_starttls`. With `ldap_group`, only
  a member of that group gets a login token. A directory has 10 s to
  answer. It needs
  the `ldap` extra, which installs python-ldap. The user name is escaped
  before it reaches the directory, and an empty password never binds. A
  plain `ldap://` URL with no StartTLS starts with one warning.
- `ldap_bind_dn`, `ldap_base`, and `ldap_user_filter` sign users in
  through a service account, for a directory such as an Active Directory.
  The server binds as the account, finds the one entry of the user, checks
  `ldap_group`, and then binds as the user. The password of the account is
  in `ISH_LDAP_BIND_PASSWORD`, or in the file that
  `ISH_LDAP_BIND_PASSWORD_FILE` names, as Docker mounts a secret. Every
  option is also an `ISH_*` variable, so a container needs no config file.
- A server that signs users in listens on this machine only, behind a
  reverse proxy that holds the certificate, and refuses to start on
  another address. Five failed sign-ins for one user name in 15 minutes
  stop more attempts for 15 minutes, and the directory is not asked. A
  sign-in still in flight counts, so guesses sent at once do not pass the
  limit. The server answers 429 while it holds.
- A command that sends a token or a password follows no redirect, so the
  token goes only to the address you gave, and a plain http request goes
  to no proxy. A server error names the type of the error in its log, and
  never its text.
- A config file in a tree cannot set `auth`, `login_days`, or an `ldap_*`
  option, so a person who can commit to the tree cannot choose the
  directory that gets each password. `ish mcp --http` names such a file.
  The logins stay in the data directory whatever `cache_dir` says, and
  the server refuses a login file that another user can write.
- A server over HTTP serves at most 64 connections at once, closes one
  that sends nothing for 30 s, and checks at most 8 sign-ins at once. A
  user name has at most 256 characters, and a password 1024. A static
  token of fewer than 32 characters starts the server with a warning.
- A server keeps the SHA-256 of each login token, never the token, in
  `~/.local/share/ish/logins.jsonl`. The operator ends a login by deleting
  its line. Each tool call writes one line that names the user and the
  tool, never the query.
- The Neovim and VS Code clients search this tree, a server, or both:
  `vim.g.ish_source` or `ish.source`, `auto` by default. `auto` reads the
  local index when there is one, the server when one is set, and both when
  both are, with each line of the server marked. A question goes to this
  tree first and offers the server when the answer is not covered. With
  no index and no server, a client asks once a tree before it builds an
  index. `require('utils.ish').index()` and `ish: Refresh the index`
  build one by name.
- `index_exists` on `ish mcp` says whether a tree has an index, and starts
  none.
- `ish remote mcp` serves `search_code` and `ask` on stdio for the tree
  of a server, as `ish remote search` and `ish remote ask` do. An agent or
  an editor gets the tree of the server, and the language model of this
  machine writes each answer. `--url` names the server, as for the other
  commands of `ish remote`. A call takes no `path`. The reply of `ask`
  names the host and the version of the server. `list_chunks`,
  `index_status`, and `complete_filter` read the server as well.
  `refresh_index` changes the server, so it stays with its operator.

### Changed

- A search filtered by type takes about half the time: 465 ms against
  871 for code on a tree of 74,000 chunks. An answer with a rerank runs
  three of them.
- An answer says in one or two sentences what a source of code does or
  what a test checks, and writes paragraphs of two to three sentences.
  It costs 13 % less and takes 2.4 s less, with the same citations.
- A follow-up in a chat searches for one query that the rerank model
  writes from the history, and the chat names it. A follow-up such as
  "cool, what about ldap?" otherwise searched for its own words and for
  the question before it.
- A config file in a tree cannot set `prompt_dir`, `answer_notes`, or
  `rerank_notes`. A tree you cloned would otherwise choose what the model
  is told. Set them in the user config file.
- An answer with a rerank model chooses from the best docs, tests, and
  code of the tree, a fifth of the candidates each, beside the best
  overall. A question in prose otherwise found no code at all. A text
  that several files hold word for word is read once, and its title names
  the other files. Each source tells the model its type, and the model
  explains from the docs and says what the code does and what a test
  checks.
- The first word of a command line is a command when it is `search`,
  `ask`, `pick`, `index`, `chat`, `mcp`, `serve`, or `complete`. To search
  for one of these words, use `ish search WORD` or `ish -- WORD`.
- A line without the word `remote` reads the tree on this machine, also
  when `ISH_REMOTE` or a config file names a server. `ish --ask` with
  such a server answers here and prints a warning that names
  `ish remote ask`.
- The Neovim and VS Code clients ask through `ish ask`. An agent or an
  editor reads a server through `ish remote mcp`.
- A config file in a tree, at or above the working directory, does not
  name a server. ish ignores its `remote`, and `ish remote` prints a
  warning that names the file. A tree that named the server would choose
  where your token goes. Set `remote` in the user config file, or in a
  file you name with `--config`.
- `--remote URL` with `--ask` or `--brief` gets chunks from the server,
  and the language model of this machine writes the answer. This machine
  needs a `language_model` for it.

### Deprecated

- `--ask` and `--brief` on a line with no command. They work as before
  and print one warning that names `ish ask`. `-i` stays.
- `--remote URL` on a line with no command. It prints one warning that
  names `ish remote`. Use `ish remote` with `--url URL`.

### Fixed

- The picker marks the highlighted result in every theme. Under
  `ansi-dark` and `ansi-light` it looked like every other row.
- Ctrl-C stops `ish` with exit code 130 and the line `ish: stopped`, in
  place of a traceback.
- Quitting the picker while a search ran could fail on the way out with
  an error that no node matches `OptionList`. A search that ends after
  the picker closed now fills nothing.

### Removed

- The `ask` tool of `ish mcp --http`. A server over HTTP answers no
  question and builds no language model, so it needs no model and no API
  key. A client of an older release that calls `ask` gets "Unknown tool:
  ask". Use `ish remote ask`, which answers with the model of the machine
  that asks. A stdio server keeps its `ask`.

## 0.9.4 - 2026-11-10

### Added

- `--render` shows the answer of `ish --ask` rendered on a terminal: a
  table with its columns in line, lists, quotes, and each source as a link
  that opens with a click. Each citation is the number of its source and
  opens it. A pipe or a file still gets the Markdown. `render = true` in
  the configuration renders every answer, and `--no-render` turns it off
  for one question. Rich draws the answer. Textual installs Rich already,
  and ish loads it only to render.
- Ask from Neovim. `contrib/nvim/ish_ask.lua` asks a question through
  `ish --ask` and opens the Markdown answer in a split, so the `remote`
  server and the language model are the ones the command line uses. In the
  answer, `gf` opens the source under the cursor in the window the
  question came from.
- Ask from VS Code. `ish: Ask a question` in `contrib/vscode/` opens the
  answer as a Markdown document beside the editor.
- `contrib/nvim/ish_link.lua` follows a marker such as `[^1]` to its
  source, and a line of details to the source above it. `link()` returns
  the link the cursor points at, and `follow()` is the opener for `gf`: it
  leaves the name of a file, and a line with no link, to the built-in
  command.

### Changed

- `ish --ask` prints the answer as plain Markdown on a terminal again, as
  a pipe gets it. The colors of 0.9.3 made the markup harder to read. The
  timing table stays grey.

## 0.9.3 - 2026-11-09

### Added

- An answer names the acronyms it uses in a Terms section before the
  sources, each with what it stands for and a citation of the text that
  spells it out. A meaning comes from the results alone: the model lists
  the terms its sources spell out, ish keeps only those a source writes,
  and ish looks the rest up in what the tree defines, in text such as
  `Auto Exposure (AE)`, glossary tables, and description lists. A server
  collects the definitions of its whole tree when it starts. The `ask`
  tool sends them as `terms`.
- `--ask-turns N` travels with a question to a server, and the `ask` tool
  takes `ask_turns` from 0 to 5 for one question. Without it the server
  keeps its own setting. `ask_turns` is now an option of one question,
  like the filters.
- `ish --ask` colors the answer on a terminal: headings, markup, the gaps
  the documents leave, and source links that open with a click. It adds
  styles and changes no character, so a copy from the terminal is the
  Markdown a pipe gets.
- The time and tokens below an answer are a grey table after a blank
  line: one row for each stage, with its time, model, and tokens, then
  the total, and the version of ish and of the server that answered.
- `--color WHEN` covers the answer and the timing table as well as the
  logs, and `auto` honors `NO_COLOR`.
- `ish --help` starts with one line of usage and groups the options by
  what they do: search, answers, output, the index, embedding,
  maintenance, and the picker.

## 0.9.2 - 2026-11-09

### Added

- `ask_files` sets how many parsed files an answer keeps, 32 by default.
  With `ask_warm`, `ish-mcp` parses the files of its tree on a thread
  when it starts, so a server answers its first questions without
  parsing a file again. An answer on a 4-vCPU server spent 8 to 20 s
  parsing the AsciiDoc files it read.

- `ish --ask` and `ish --brief` end with one line on stderr that says
  where the time and the tokens went: the seconds of the search, of
  reading the chunks, of the rerank, and of the answer, with each model
  and its tokens. A remote answer also says how much of the wait the
  server spent. The `ask` tool of the MCP server sends the same as
  `timings`, `seconds`, and `rerank_model`.

### Fixed

- A K&R C function definition, which declares its parameters between the
  parameter list and the body, is read as a function. The C and C++
  parser dropped it with no message, and a file of such definitions
  alone failed to parse. A `.c` file that the C++ grammar cannot read
  cleanly is now read again with the C grammar, and that reading is kept
  when it holds fewer errors and loses no definition. Headers and modern
  C read as before.

## 0.9.1 - 2026-11-09

### Added

- `contrib/nvim/ish_link.lua` sends `ISH_MCP_TOKEN` as a bearer token
  when it fetches an https link, so the links of a server whose tree is
  behind that token open in Neovim. It sends the token only to the
  origin of `ISH_REMOTE` and to the origins in `token_origins`.

### Fixed

- A Markdown file lost every heading after a line of four or more
  hyphens or equal signs, such as a `----` thematic break or the `====`
  underline of a heading. The parser read the line as the start of a
  code block that never closed, so the file was one section. Markdown
  now opens a code block on backticks and tildes only. AsciiDoc blocks
  are read as before. The next refresh reads every file again and embeds
  only the sections it has not seen.

## 0.9.0 - 2026-11-06

### Added

- `ish --ask` and `ish --brief` can ask an `ish-mcp --http` server. Name
  it with `--remote URL` or `remote` in the config file, and put its
  token in `ISH_MCP_TOKEN`. The server searches its own tree and writes
  the answer, so the machine that asks needs no index and no model. A
  plain search and `-i` still read the local tree.
- The `ask` tool of the MCP server adds the answer as Markdown, the text
  `ish --ask` prints.
- `contrib/nvim/ish_link.lua` opens the source of an answer in Neovim, at
  the lines its link names. It reads a file URI from disk and an https
  link with curl, so the links of a server with `link_base` open too.

## 0.8.2 - 2026-11-06

### Added

- The documentation site has a page, "How it works", that describes the
  pipeline from scan to result: chunks, embedding, the SQLite index and
  the matrix file, vector and lexical search, and the fusion of the two.

### Fixed

- `ish-mcp --http` no longer warns about `ISH_MCP_TOKEN` at start. The
  settings read every `ISH_*` variable as an option, and logged the
  token as an unknown one three times beside a token that worked.
- An index run no longer prints the `SyntaxWarning`s of the Python files
  it reads. A warning such as an invalid escape belongs to the author of
  the file. One helper script in a documentation tree printed 13.

## 0.8.1 - 2026-11-02

### Fixed

- A long AsciiDoc specification with many includes no longer reads as a
  generated file. `max_chunks` counts a file's own sections and not the
  `table` chunks its includes bring in. One specification of 39
  sections and 900 includes yielded 1,005 chunks, and was indexed as
  one chunk under the default limit of 1000.

## 0.8.0 - 2026-11-02

### Added

- `ish --brief "question"` answers in a sentence or two, as plain text
  with no citations, for a script or a shell prompt. The model is told
  to write the short answer alone, so it writes about a third of the
  output tokens of a full answer, in about half the time. The `ask` MCP
  tool takes `brief` too. `brief.md` holds the instruction, and
  `prompt_dir` can replace it.

## 0.7.0 - 2026-10-31

### Changed

- AsciiDoc files are read as a reader sees them. An `include::`
  resolves, with attribute paths and tagged regions, so a section that
  assembles a register table from other files holds its rows and their
  values. A table that fits stays in one chunk, and a longer one keeps
  its header row in every chunk it divides into. A figure reads as a
  line of text with its alt text or file name. An include that brings
  in more than a few lines, such as a register table, is a `table`
  chunk of its own on its lines, and the section keeps its prose in
  another, so a question about the prose still finds it. The chunking
  stamp is raised, so the next refresh reads every AsciiDoc file again
  and embeds only the text it has not seen.

### Added

- `ish --ask "question" PATH` answers a question from the chunks a search
  finds, in Markdown: the question as a heading, the answer with a
  Markdown footnote for each claim, `[^1]`, and the cited sources as
  footnotes with links that open each file at its lines. It pipes into an editor as a document.
  An answer opens with a short answer, gives each part of the question
  a section, a procedure numbered steps, and registers or values a
  table, and gathers what the documents leave open in one block. Each
  source shows its file and lines, its type, its heading, and its
  directory. The `ask` MCP tool returns the same layout as data. A
  table keeps to a few words a cell and leaves out a column with no
  values, so it reads in a terminal. When the documents do not answer
  it, ish says so, lists the closest sources, and exits 2. A language
  model writes the answer, and it is off by default: set
  `language_model`, `answer_model`, and `allowed_language_models`. The
  `anthropic` backend reads its key from `ANTHROPIC_API_KEY`. The
  `ollama` backend runs a generation model on the local daemon and
  refuses a host that is not this machine. The `claude-cli` backend runs
  the Claude Code CLI on the account it is logged in to, with every
  tool, MCP server, and settings file off. It suits one person on their
  own machine, not a shared server. A search never builds a language
  model.
- `rerank_model` lets a cheap model of the same backend pick the ten
  chunks an answer reads from a wider search of `rerank_candidates`, 50
  by default, from the start of each chunk. Measured on 25 questions
  over a private specification tree, the expected source reached the
  answer for 21 of 21 questions against 16 of 21, and every answer
  cited it.
- `ish --ask` shows on stderr what it is doing while the models work,
  with the seconds each step has run: searching, choosing what to read,
  reading, writing the answer, and each follow-up search, which stays on
  the screen as a notice. stdout holds
  only the answer, so it pipes into an editor. Ctrl-C stops it with
  exit code 130 and no traceback, and stops a `claude` call with it.
- `ask_turns` lets the model ask for up to three follow-up searches a
  turn, for that many turns, before it answers. ish runs them with the
  same filters and adds what they find within the same budget. The
  model sees only what ish sends, so it works on a tree of documents
  alone. `ish --ask` lists the searches below the sources, and the
  `ask` tool returns them with the number of turns.
- The instructions a language model receives are text files that ship
  with ish. `prompt_dir` names a directory whose files replace them one
  by one, so an operator changes what a model is told without changing
  code. The limits an instruction names come from the code.
- The MCP server offers an `ask` tool. It returns JSON: the answer with
  `[n]` markers, and per citation the path, the location as data, and a
  link that opens the source. When the documents do not answer the
  question, `covered` is false and `sources` lists the closest chunks.
- `ish-mcp --http HOST:PORT` serves the same tools over MCP Streamable
  HTTP at `/mcp`, for clients on other machines. Every request carries
  the token in `ISH_MCP_TOKEN` as a bearer token, and the server refuses
  to start without one. A bare port listens on `127.0.0.1` only.
- `link_base` publishes the links of an answer under a base URL, such as
  `https://docs.example.com/spec/a.adoc#L120-164`. Empty links to the
  file on disk.

## 0.6.2 - 2026-10-29

### Changed

- An index run leaves the matrix file beside the index when it closes.
  The first query after `ish --refresh`, after a refresh of `ish-serve`,
  or after a background refresh in the TUI or the MCP server no longer
  reads every vector. Measured on 49,740 chunks, that query cost
  2,684 ms and now costs 325 ms, cold, median of 5. The index run takes
  that work on: 8,072 ms becomes 9,347 ms.

### Documentation

- The README says how to install and use ish, and links to the rest. Every
  option, the clients, configuration, the index, and extending ish each
  have a page under `docs/`, published at
  <https://davetothek.github.io/interactive-semantic-hunt/>.

## 0.6.1 - 2026-10-24

### Added

- Support Python 3.15. The suite runs on 3.12, 3.13, 3.14, and 3.15.

### Changed

- Only `ish --version` reads the package metadata. Every run built the
  argument parser with the version string in it, and the import and the
  lookup cost 20 ms of a run, a tenth of a warm query. Measured on this repository,
  `ish --help` cost 120 ms and now costs 100 ms, cold, median of 10.
- The git filter reads whether a file sits in the repository from the text
  of the two paths. It takes the top of the checkout from the composition
  root, which asked git for it already. Asking about the 184 files of this
  repository cost 2.25 ms and now costs 0.09 ms. A query runs two git
  commands in place of three. Loading the filter cost 10.9 ms and now costs
  8.2 ms, in-process, median of 10.
- A `type:` filter sorts a path into `test` with string operations. A
  filtered search asks about every chunk it walks. Measured on 49,740
  chunks, a `type:doc` search cost 1,034 ms and now costs 752 ms, warm,
  median of 5. Every path is sorted as before, checked over 460,665 paths.

### Fixed

- A tree outside a git repository asked git once for every file on every
  query, because the filter did not keep the answer that there was no
  repository. Measured on 20 copies of this repository outside git, a
  query ran 2,742 git processes in 6,177 ms and now runs 3 in 353 ms,
  cold, median of 5.

## 0.6.0 - 2026-10-23

### Added

- Remove the stored index of a tree with `ish --forget PATH`. A worktree is
  made for one branch and deleted with it, and its index outlived it. An
  index whose tree is gone is now left out of every search and said so
  once, with the command that removes it. The vectors stay: a checkout at
  an older commit still needs the vectors of text the main checkout has
  since changed, and a vector costs a second of embedding to make again.
- Delete the vectors no index of a repository references with
  `ish --sweep PATH`, on purpose. Measured on one firmware tree, sweeping
  them took a worktree from 100 % reuse to 87 %, so nothing sweeps them as
  a side effect.
- An index records the repository and the checkout its tree belongs to,
  as git names them, beside the tree itself. Every worktree of one
  repository names the same repository, which is what lets a second
  checkout reuse the work of the first, and an index that has recorded
  them is opened without asking git again.
- The vectors of a repository live in one shared store, which every index
  of the repository attaches. A vector is keyed by the text it stands for,
  so a second checkout, such as a git worktree, finds the vectors of the
  first and embeds only what differs. Measured on a monorepo, a tree of two
  worktrees shares 100 % of its chunk hashes with the main
  index. An index from the release before moves its vectors into the
  shared store on its first opening and embeds nothing again. Chunk rows
  and file stamps stay in the index of each tree, because a result names
  a file to open. A sweep of the shared store asks every index of the
  repository before it deletes a vector.
- Keep the indexes of a tree current with `ish-serve`, the one process
  that fills them. It refreshes the tree as soon as it starts, then every
  `refresh_seconds` or when a client asks, and it answers no query. It
  writes a status file under `$XDG_RUNTIME_DIR/ish/` every few seconds,
  and every client reads the index itself: one that finds the status of a
  live server leaves the refreshing to it, and one that finds none, or a
  status nobody has written for 30 seconds, brings the index up to date as
  before. `ish "query" path` then walks and embeds nothing before it
  answers, and says what the server is doing while a refresh runs.
  `ish-mcp` starts no refresh thread for a tree the server keeps, and
  `refresh_index` asks the server instead. One server keeps a whole
  repository current, the indexes of its worktrees included, wherever
  they are on disk. A second `ish-serve` for any checkout of the
  repository exits at once, a server whose tree is deleted stops, and
  `--once` refreshes once and exits. Measured on a firmware tree of 6,266
  chunks, a cold query took 691 ms on its own and 274 ms beside a server.
- `ish "query" path` shows what it is doing while it brings the index up
  to date: a spinner, the step, and while the model embeds the rate and
  about how long is left.

### Changed

- A search goes first while an index run embeds. Ollama serves one embedding
  request at a time, and every keystroke in a picker waited for the request
  `ish-serve` had in flight. A query now leaves a marker under
  `$XDG_RUNTIME_DIR/ish/`, and an index run holds its next request back for
  2 seconds after the last query. Measured with 64 chunks embedding in
  requests of 8 beside a picker typing 0.3 s apart, a keystroke after the
  first cost 605 ms and now costs 23 ms. An index run also sends one text a
  request instead of 8, so the first keystroke waits for one text at most:
  601 ms → 115 ms beside chunks of about 250 tokens, and 3.5 s → 45 ms
  beside chunks of about 1000 tokens. The vectors are the same bit for bit
  at any request size. The run pays about a fifth of its throughput on
  small chunks, 64 chunks of about 250 tokens in 9.1 s against 7.5 s, and
  nothing on large ones.
- `index_status` counts the chunks by language again only when the index
  changed, or when `ish-serve` finished another refresh. Measured on a root
  over 8 indexes and 74,459 chunks, a call cost 981 ms and a repeated one
  now costs 2 ms, which is what a picker polling once a second paid.
- `ignore` names and `exclude` patterns judge the path from the top of the
  checkout the tree belongs to, written with a leading slash, never the
  directories above it. A tree kept inside a directory its own
  configuration ignores, such as a git worktree under `.claude/worktrees/`,
  was indexed as empty: every file carried `.claude` in its path. A pattern
  such as `/vendor/` still matches at any depth, `^/vendor/` names the top
  of the checkout, and outside a repository the whole path is judged, as
  before.
- A search of a parent reads only the indexes of the checkout it starts
  in. A worktree kept under the main checkout, as `.claude/worktrees/`
  keeps them, no longer joins a search of the main tree, and a refresh of
  the main tree leaves the worktrees to their own. A search from a
  directory above several checkouts of one repository shows each chunk
  once, from the checkout nearest the path asked about.
- A search of a parent counts the chunks below it without building each
  one. The indexes of sibling trees cannot share a chunk, so their counts
  add up. Measured on a root over 7 indexes and 72,995 chunks, the count
  cost 0.92 s of a 1.57 s query. A tree indexed inside another still lists
  its chunks to count each once.
- The vectors a search scores are kept in a file beside each index, named
  `-matrix`, and mapped into memory. Every process read every vector out of
  SQLite and joined the blobs into one matrix, which cost 310 to 460 ms for
  224 MB of vectors. Mapping the same bytes costs 18 ms. The file carries a
  stamp of the index state it was built from, so a stale one is read past
  and written again. SQLite stays the source of truth, and the file holds
  ids and vectors only.

### Fixed

- An index of a checkout no longer covers a worktree kept inside it. A
  search of a worktree under `.claude/worktrees/` read the index of the
  main checkout, whose tree contains the worktree, and a refresh wrote the
  worktree's chunks into it. An index covers a path only within one
  checkout.
- Say what to do when a remote Ollama daemon does not answer. The message
  told every user to start a daemon with `ollama serve`, which cannot help
  when `OLLAMA_HOST` names another machine. The message now names that
  machine and says how to embed on this one instead. A local host keeps the
  advice it had.

## 0.5.0 - 2026-09-23

### Added

- Read more of each chunk, with `--context-tokens N` or the `context_tokens`
  key. The chunk cap of 8,000 characters follows from the 2048-token window
  Ollama serves by default, and `nomic-embed-text` accepts 8192. The cap
  scales with the window, the window reaches Ollama and llama.cpp, and a
  vector made under a wider window is kept apart from one made under the
  default, so the change embeds every chunk again and the old vectors stay
  for a return. The default is unchanged until the retrieval gain is
  measured.
- Guard against a machine-generated file. A file that yields more than
  `max_chunks` chunks, 1000 by default, is indexed as one chunk under its
  own name, and the run says so once with the count. One 26.3 MB register
  map produced 32,768 chunks, hours of embedding for text nobody searches
  by meaning. Set `--max-chunks N` for a tree whose hand-written files are
  larger.
- Index one tree that git ignores while git still filters the rest, with
  `--unignore REGEX` or the `unignore` key. A pattern is anchored at the
  tree root, like `include`. `git = false` was all or nothing: reaching one
  ignored checkout also reached a 386 MB virtual environment, 903 MB of
  build output, and a 621 MB cache, each found one crash at a time.
- Search from VS Code. `contrib/vscode/` is an extension that drives the
  resident `ish-mcp` server from a QuickPick, the same shape as the Neovim
  client: live results as you type, a preview of the highlighted chunk, the
  index refreshed when the picker opens with its progress in the status
  bar, and Tab to finish a filter word. It ships on its own schedule.
- Complete a filter word over MCP, with `complete_filter`. It answers with
  the completed query and the candidates in one call, from the registries
  the resident server already holds. `ish-complete` gave the same answer
  through a fresh process, which cost about 107 ms a Tab, nearly all of it
  interpreter start.
- Finish a filter word with Tab in the picker. `ty` becomes `type:` and
  `lang:cp` becomes `lang:cpp`, as in Neovim, and a word with several
  answers names them. The query field keeps focus.
- Finish a filter word in the shell. `contrib/shell/ish.bash` and
  `contrib/shell/_ish` bind `ish-complete` for bash and zsh, so
  `ish lang:cp<Tab>` becomes `ish lang:cpp` on the command line.
- Name the config file to read, with `--config PATH`, `-c`, or `ISH_CONFIG`.
  The named file stands in place of the files ish looks for by walking up
  from the tree. The user file below it still applies, so a machine-wide
  preference survives a file chosen for one run.
- Read the options from a `[tool.ish]` table when a config file holds one,
  so one file can carry sections for several tools. ish passes over
  `[tool.black]` and every other section beside its own. A file with no
  `[tool.ish]` table is a flat list of options, as before. The README shows
  both, beside the order ish reads the sources in.
- Choose the theme the picker draws in, with `--tui-theme NAME` or the
  `tui_theme` key. Textual holds a theme for a light terminal as well as for
  a dark one. An empty value keeps the Textual default, and a name no theme
  answers to is reported in the picker.
- Change the theme while the picker runs, with `ctrl+t`. Each press steps to
  the next theme and names it. The choice lasts for the run, and `tui_theme`
  says which theme the next run starts in. Textual keeps its own switcher on
  the command palette, which the picker turns off to keep `ctrl+p` for the
  previous result.

### Changed

- A change to how files divide into chunks reaches an existing index on
  its next refresh. Staleness is per file, so the size cap added in 0.1.0
  applied only to files that changed, and applying it to an existing index
  meant `--reindex`, 5,632 new chunks on one tree. The index now records
  the chunking it was read under. A refresh that finds another reads every
  file again and embeds only text it has never seen. This release re-reads
  every file once, and re-embeds nothing.
- The picker and the resident server load the model as soon as their
  refresh is done, while nothing waits on them. A daemon unloads an idle
  model and loads it again on the next request, which costs seconds, and
  the first keystroke paid that.
- The Neovim and VS Code clients ask the server to refresh when a file is
  saved, once a search has started the server. An edit was searchable only
  on the server's next poll, up to `refresh_seconds` later, which is 30 s
  by default. The editor is the one place that knows a file was saved.
- The picker paints before it scans. It lists what the index held last time
  at once, answers a query from that while the staleness scan and the
  refresh run behind the query field, and lists again when they land. The
  refresh progress moves to the header, so it never covers a preview. On
  23,215 chunks the scan was most of a 0.77 s startup, spent before anything
  was on screen.

### Fixed

- A Markdown or AsciiDoc file with no heading made no chunks and said
  nothing, while it entered the index as a file and looked indexed. On one
  tree 2,844 files held no chunks. Such a file is now one chunk named after
  the file when it holds a line of prose, and stays out when it holds only
  attribute definitions, includes, conditionals, comments, and table rows.
  `index_status` and `Ish.status()` report how many files were read and
  yielded nothing.
- An index run wrote every chunk row after the last vector of the run, so
  a reader saw 0 files and 0 chunks for the whole of one 2 h 43 m run under
  `--reindex`, and a run that stopped kept its vectors and none of its
  rows. The rows of a file now land as soon as its vectors are stored,
  every 64 chunks, so a second process sees the run as it goes and a
  stopped run keeps what it earned.
- An `exclude` pattern rejected each file after the walk had reached it,
  while `ignore` kept the walk out of a directory altogether. One query at
  the root of a 589,968-file tree took 10 s with its heavy directories in
  `exclude` and 1.8 s with the same names in `ignore`. An `exclude` pattern
  that matches a directory now keeps the walk out of it too.
- An `include` pattern matched a path segment at any depth, so a whitelist
  of one directory also admitted every copy of it under a worktree or an
  artifact tree. On one firmware tree that was 168,763 files for a corpus
  of a tenth that. An `include` pattern is now anchored at the root of the
  tree it indexes. Write `(?:.*/)?name/` to take a name at any depth.
- A call against an index that another process was writing waited without a
  limit. One index run held a status call for 1800 s, which returned no
  error and no progress. A store now waits two seconds for the lock and then
  names the file that is held. A search over several indexes leaves out the
  one under a writer, says which one, and answers from the rest.
- `index_status` and `Ish.status()` no longer bring the index up to date
  first. A status call reported nothing for as long as the run it started.
  They now report what the index holds. Call `build_index` or `index()` for
  fresh numbers.
- The preview pane read the source in a dark Pygments theme whatever the
  picker was drawing in, so a light theme still showed a dark code block.
  The preview now follows the picker: `gruvbox-dark` under a dark theme,
  `gruvbox-light` under a light one.

## 0.2.2 - 2026-09-19

### Fixed

- An index run that met a dead socket waited on it for hours while the
  daemon stayed healthy. A batch the daemon does not answer is now sent
  again, up to three times with a growing wait. A query is still sent once,
  because somebody is waiting on it.
- A generated document with thousands of values too large for the embedding
  window logged one warning for each of them, 12,795 lines in one run. The
  parser now reports once per file: how many, and the largest by name.

### Changed

- Keep everything about a language on the line that registers it. The names a
  reader may type for a language, such as `c` for the C++ parser, and whether
  it holds code, prose, or configuration, were tables away from the parsers
  they described. They are now fields on the registry entry, so adding a
  language is one module and one line. A parser a user wrote may name its own
  aliases and category the same way.

## 0.2.1 - 2026-09-18

### Added

- Say where a language or an embedding backend plugs in. Each adapter package
  opens with the recipe, the README has an Extend section, and the registry a
  new entry goes into sits beside the parsers or backends it lists.

## 0.2.0 - 2026-09-17

### Changed

- Bring the index up to date once per session in the Python API, on the first
  question, rather than on every call. Call `index()` to bring it up to date
  again. `chunks()` reads filter words out of a query line, and `scan()` lists
  what is on disk without an embedding backend.
- Show the embedding rate beside the count while `--refresh` runs, so a
  blocked run and a slow one no longer look the same.

### Fixed

- Apply `--type`, `--under` and `--lang` before the top slice of the ranking,
  so a narrow filter still fills its page. A filter applied after the slice
  returned nothing at a limit of 20 and two results at 100.

## 0.1.4 - 2026-09-07

### Changed

- Answer a search sooner while an index run is going. The daemon serves one
  embedding request at a time, so a query waits for the request in flight;
  sending fewer texts per request cuts that wait from about 97 s to about
  12 s. The whole run costs the same, and the vectors are unchanged.

### Fixed

- Report a busy embedding backend rather than waiting ten minutes for it. A
  query now says that an index run holds the daemon, and says it in a minute.

## 0.1.3 - 2026-09-07

### Fixed

- Stop writing to an index that is only being opened. A search, a status
  report, and a refresh of a tree nothing changed all wrote the tree path
  back over itself, which queued them behind any run that was indexing and
  made every other process rebuild the scored matrix it held.
- Read a file the parser rejects once, rather than on every refresh. Such a
  file is now recorded as holding nothing, and is read again when it changes.
  A file that could not be read at all is still asked about on the next run.

## 0.1.2 - 2026-09-05

### Added

- Keep this changelog. `poe release` names the `Unreleased` heading for the
  version it cuts, and refuses a release that has nothing under it.
- Publish a GitHub release beside the upload to PyPI, carrying the wheel, the
  sdist, and the notes for that version.
- Group the generated release notes under the labels the repository already
  uses: `indexing`, `speed`, `interfaces`, and `project`.
- Ship `CHANGELOG.md` in the sdist, and name it from the project links, so a
  reader who installs from PyPI can find it.

### Changed

- Refuse a pull request that changes the version unless it is a release. A
  version bump is its own pull request; it does not travel with the work that
  motivated it.

### Documentation

- Say how to keep generated code out of an index, with a worked pattern.
- Name the config file correctly. The documentation said `ish.toml`, which is
  read second for compatibility; the file to write is `.ish/config.toml`, and
  `~/.config/ish/config.toml` for a user default. Say also that every config
  file from the target path upward applies, each settling only the keys it
  names.

## 0.1.1 - 2026-09-05

### Fixed

- Size the interactive view to the terminal, not to a pipe. With stdout piped,
  `ish -i` read the wrong width and drew to it.

### Changed

- Cut a release with `poe release` rather than a workflow, so the tag is made
  where the version is set.
- Make the terminal-size tests fail when the code is wrong.

## 0.1.0 - 2026-09-03

### Added

- Search code by meaning, over four interfaces that share one index: the
  command line, an interactive picker, an MCP server, and a Python API.
- Keep the index in SQLite, one file for each tree. Key a vector by content and
  model, so a rename embeds nothing again and a change of model keeps both
  sets.
- Read Python, Markdown, AsciiDoc, C, and C++. A language is one module and one
  registry entry.
- Rank by a vector order fused with a BM25 order, gated to a query that names
  something.
- Narrow a search from the query itself, with `lang:`, `under:`, and `type:`.
- Configure from defaults, a user file, a project file, the environment, and
  the command line, in that order.
