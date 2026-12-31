# Changelog

The VS Code extension ships on its own schedule. Its version is the one
in `package.json` here, and it says nothing about the version of the
`interactive-semantic-hunt` package on PyPI, which the server comes
from. The extension talks to whichever `ish-mcp` it finds on PATH.

## Unreleased

## 0.16.0 - 2026-12-31

### Added

- A `-` before a label leaves out the files with that label, such as `label:-old` in a
  query and `/label -old` in the Chat view. The filter shows as a chip, and in the list
  of the filters, where you can take it away. Tab finishes the label after the `-`. It
  needs an ish newer than 0.34.0.

### Fixed

- The list of the filters shows each filter that is set, also one that the tree does
  not list, such as `hwe,sys`. The list dropped such a filter without a word.

## 0.15.0 - 2026-12-30

### Added

- A result whose original is a web page opens that page in the browser, from the Search
  view, the picker, and the Chat view. The card of a citation then says `Open the page`.
  The preview still shows the text that ish read. A source of a package of `extensions`
  can say that it holds web pages. It needs a newer ish.

## 0.14.0 - 2026-12-29

### Added

- `/about` in the Chat view says what the tree holds, in the words of its owner, with
  the chunks that pass the filters of the view. `/about NAME` says it of one source or
  folder. It asks no model and is no turn of the chat, so `/more` and `/retry` still
  mean the last answer. The list of the commands shows it once an ish that has it
  listed its commands.

## 0.13.0 - 2026-12-29

### Added

- An empty list of the Search view and of the picker says why it is empty and what
  helps, such as `No type has the name x.` It needs a newer ish. An older one gives
  the text `No results for QUERY.`
- An empty query in the Search view shows the last 8 searches of the workspace whose
  results you used. A click runs one again, and its cross removes it.
- An empty chat says what an answer reads, and offers three questions. A click puts one
  in the field and sends nothing.
- The switch of the Search view has a part `Both`, which searches this machine and the
  server.
- A tree with no index shows `Build the index` in the Search view, and a search that
  failed shows `Try again`. A build that fails shows its reason.
- Each entry of the key bar of the Search view and the Chat view is a button that does
  what its key does. The Chat view shows `stop` in the bar while an answer runs, with
  its key only while the field is empty.
- A result, and a source of an answer, shows buttons under the pointer and with the
  focus: open to the side, and copy `path:line`. A result also has `Ask about this`,
  which puts its place and your query in the field of the Chat view.
- A right click on a result or a source shows a menu with `Open`, `Open to the Side`,
  and `Copy Path and Line`. The menu of a result also has `Ask About This`.
- `Ctrl+Enter` opens the source with the focus to the side, and `Ctrl+Y` copies its
  `path:line`. In the normal mode of Vim, both keys act on the source that `J` or `K`
  selected.

### Changed

- `Esc` clears the query of the Search view when no list and no key card is open. The
  undo key brings the query back, and a query with results stays in the recent searches.
  Under the keymap `vim`, `Esc` still goes to the normal mode. With `ish.keymap` on
  `auto`, `Esc` clears nothing until a server of the folder gives the keymap.
- The Search view and the picker keep their results while a filter word is half typed.
- When no server answers a search, the Search view says what to check, and shows
  `Try again`. The button asks for the server again and runs the query of the field.
- A click on a type above the results gives the focus back to the query field. A click
  on the pressed type shows every type again.
- `F1` shows the keys in groups, in a card over the view. `F1`, `Esc`, a click outside
  the card, and the `keys` button close it. The two views have the same card.
- The key bars have the order and the labels of the picker and the chat of the
  terminal. A key with Ctrl shows as `^g`.
- The empty query field of the Search view names the filter words, as the picker of the
  terminal does.
- A copy in the Search view says `Copied path:line` on the view for two seconds.
- A change of the side keeps the chat in view. The chat goes on with its own side,
  which the chip above the field names, and the next new chat asks the side that you
  chose. `Alt+Enter` in a search, the chat button of a result, and `Ask ish about
  this` start that new chat, so their text goes to the side that you chose. The
  history then lists the chats of that side. Before, a change of the side in the
  Search view took the chat away.
- When an answer arrives, the Chat view shows it from its question. Of a question
  taller than a third of the view, only the end shows above the answer. A short answer
  shows whole, and a view that you scrolled stays where it is. Before, the view went
  to the sources at the end.

### Fixed

- A server of ish that stops as it starts gives its reason alone. The extension also
  raised an error that nothing handled.
- The Search view takes no focus from the editor when its page loads beside it.
- A list of sources that you opened in the Chat view stays open when the view draws the
  chat again.
- `Enter` with a follow-up in the field no longer stops the answer that runs. The text
  stays in the field, and the view says `Wait for the reply to finish.` until the
  reply is there. The Stop button stops the answer, and `Enter` in an empty field
  does too.
- `Copy` in the Chat view says `Copied the answer` for two seconds, over the answer.
  Before, a line stayed above the field and took height from the answer.
- With ish missing, a search no longer opens the dialog of the install at each pause
  in typing. The dialog opens by itself once in a window. After that, the
  `Install ish` button of the Search view, or of the message of a command, opens it.

## 0.12.0 - 2026-12-28

### Added

- The question field of the Chat view has two sizes. `Ctrl+G` in the field, the
  button beside Send, or `ish: Make the question field large, or small again`
  changes the size. The large field takes about 40 % of the height of the view, less
  in a short view. The text and the cursor stay, and the size stays as long as the
  window is open.

### Fixed

- In the Chat view, `Tab` completes a filter word at the start of a new line. Before,
  the cursor left the question field. This needs an ish that is newer than 0.30.1.

## 0.11.1 - 2026-12-28

### Fixed

- A result of the server previews and opens the file that the server holds, in the
  Search view and in the picker. Before, the extension looked for its path in the
  open folder, so nothing opened when the folder was not the tree of the server.
- A source of the server in the Chat view opens as its whole file, at the line of the
  source, as a result of a search does. Before, it opened a copy of its lines alone.
- With `ish.preview` off, a click on a result of the Search view opens the file.
  Before, the click did nothing, and only a double click or `Enter` opened it.

## 0.11.0 - 2026-12-28

### Changed

- After an update of ish, the status bar says that the index is not read, with the
  reason in its tip. Before, it said that the tree has no index.
- The README and the setting `ish.refreshOnSave` say that the ish daemon
  refreshes the index, and that `ish-mcp` asks it to.

## 0.10.0 - 2026-12-26

### Added

- A source can ask for a credit, such as the name of a wiki and its license.
  The Chat view shows it below the sources of an answer, and Copy takes it
  along. The tip of a result in the Search view ends with it. It needs an ish
  that sends the credit.
- More keys of Vim in the query field and the question field, with the
  keymap `vim`: text objects such as `ciw`, `di"`, and `dib`, `f` `F` `t`
  `T` with `;` and `,`, counts such as `3w` and `d2w`, `W` `B` `E` `ge`
  `gE`, `r` `s` `S` `X` `~` `Y`, `y` with a motion, `p`, `P`, and `.`. The
  register stays in the field and never reaches the clipboard. `5j` moves
  five results in the Search view.

### Fixed

- On macOS, the normal mode of the keymap `vim` reads a character that
  Option types. On a Nordic keyboard, `]f` and `[f` did nothing before.

## 0.9.0 - 2026-12-25

### Added

- A Search view in the side bar, behind an ish icon in the activity
  bar. It shows the results by file, with a facet for each type and a
  bar of each score. The arrow keys preview a result in the editor and
  keep the focus in the view, and Enter opens it. When a server is set,
  a switch at the top chooses the side. The picker on `Ctrl+Alt+I`
  works as before.
- The keys of Vim in the query field of the Search view and the question
  field of the Chat view. Esc goes to a normal mode that moves and edits
  as Vim does, moves the results, and selects the sources of an answer.
  The new `ish.keymap` setting chooses `auto`, the default, as `keymap`
  of the ish config says, `standard`, or `vim`.
- `F1` in the text box of the Chat view lists its keys, and a line
  below the box names the main ones.
- `ish: Open the chat` and `ish: Show or hide the chat` put the cursor in
  the question field.

### Changed

- The Chat view looks like the Search view. The title of the chat and
  its side head the view. The citations, the field, the send button,
  and the source opened last take the accent of the side. The sources
  are rows like the results, and a long place is cut from the left.

## 0.8.0 - 2026-12-25

### Added

- `Ctrl+Y` in the picker copies the place of the active row, as the
  copy button does. `Alt+Enter` takes the query to the Chat view as a
  question, with its filters, as `Alt+Enter` does in the window. A
  query of filters alone asks nothing. Both keys work only while the
  picker is open, and the command palette does not list them.
- Tab finishes a filter word in the text box of the Chat view, as it
  does in the picker. When several values fit, the view lists them
  with the commands. Tab, Enter, or a click takes one, and Escape hides
  the list. The view asks the server that the chat reads.
- The Chat view says where the next question goes, `this machine` or
  `the server`, before you send it. A question that would go to a
  server the view did not name waits until you send it again.
- A result of a page, a slide, a section, or a block of cells shows in
  the picker with the place the server gives, such as `pages 3–4`.

### Changed

- The picker groups the results by file, not by folder. The separator
  is the path of the file, cut from the left, and ends with `· server`
  for a result of the server in a list of both sides. A row shows the
  icon of the kind, the name, and the lines of the result, such as
  `41–118`. The file name leaves the row, and the kind stays below it
  as a word.
- The mark of an opened result stays until the next result opens, the
  file changes, or the file closes. It is a mark in the overview ruler
  alone, orange for this machine and teal for the server. The text and
  the gutter stay as they are. Only one mark exists in the window, and a
  source that the chat opens uses it too. The mark comes back when a tab
  comes back.
- The chat follows the setting `ish.source`, as the search does. The
  side that the chat kept in the workspace is deleted, and it is not
  copied to the setting. One command, `ish: Choose where a search and
  a chat read`, the menu of the status bar item, and the chip of the
  Chat view change the side. The side shows in the picker title, in
  the Chat view, and in the status bar item, and all three follow an
  edit of the setting. A change of the side starts a new chat.
- The menus, the titles, and the lines of the Chat view call the sides
  `this machine`, `the server`, and `this machine and the server`.
  The chip of the side no longer shows the name of the server. The
  name stays in its tooltip.

## 0.7.0 - 2026-12-20

### Added

- The history of the Chat view pins a chat, unpins it, and deletes it,
  with a button on each row. A pinned chat lists first, with a pin. A
  delete asks first, because nothing brings the chat back, and a delete
  of the chat in view starts a new chat. It needs an ish newer than
  0.21.0, and an older ish says to update.

### Changed

- The text box of the Chat view lists the commands of a chat that ish
  gives, in the words of `ish chat`, and asks for them once for each
  server. It lists only the commands that the view runs, each with
  what it takes, such as `/model NAME`. An ish of 0.21.0 or older gives
  no list, and the view lists its own.
- `/new` keeps the side and the model of the last chat, as `/new` of
  `ish chat` does. The filters stay too. A change of the side starts a
  chat that keeps neither the side nor the model. The cross of the
  model chip clears the kept model. A kept model that the server no
  longer offers fails one question, which says why, and the next
  question uses the model of the settings.

## 0.6.0 - 2026-12-19

### Changed

- The search picker groups the results by folder. Each row shows the
  symbol, the file and the line, and the first line of a docstring or
  the path of the headings of a section. The score is gone. The title
  names the side, the count of the results, and the time. The first
  line needs an ish newer than 0.20.0, and an older ish shows the kind.
- An opened result is in the center, with the cursor at its first
  line, and its lines are marked for a moment.
- The status bar item stays in view. It shows the chunks of the index
  and the side, such as `ish · 12,431 chunks · this machine`, or the
  step of a refresh that runs. It asks again every 30 seconds while the
  window has focus, and less often after a failure. A server whose
  process stopped shows as `ish · server stopped`, and a server that
  gave no answer as `ish · server not answering`. A click offers a
  refresh, a restart, and the choice of the side.
- History and New chat are the buttons of the title bar of the Chat
  view. The filters and the side are in its `...` menu.
- The commands, the steps, the footer, and the card of a citation of
  the Chat view need an ish newer than 0.20.0. With an older ish, the
  view shows each answer as before, and a command says to update.

### Added

- The buttons of a row open the result to the side, copy `path:line`,
  and open the Chat view with a question about the result started.
  `Ctrl+Enter` (`Cmd+Enter` on a Mac) also opens the result to the side.
- With text selected, `Ctrl+Alt+I` searches for that text. The context
  menu of the editor has `Search ish for the selection`.
- The Chat view shows each question as a bubble, and a line under it
  while the answer runs. When the answer is there, the line names the
  steps that ran. A Stop button ends the answer, and the model that
  writes it.
- Each citation is a chip. A card shows the source on hover, with
  Open, and a click opens the file with the lines of the source marked.
- Under each answer: `Open the N cited`, `Copy`, `/retry`, and a grey
  line of the time, the model, the chunks read, and the cost. The
  sources follow, the cited ones first.
- The text box completes the commands of a chat: `/retry`, `/edit`,
  `/model`, `/type`, `/label`, `/under`, `/more`, and `/new`. The
  filters and the side show as chips above it.
- `Ask ish about this` in the context menu of the editor quotes the
  selection in the text box.

### Fixed

- A server that started again right after a stop lost its calls when
  the stopped process ended, and was left running with no client.
- A stop of a server ends each process it started, its process group
  on Linux and macOS and its process tree on Windows.

## 0.5.0 - 2026-12-17

### Changed

- The search picker says once in a picker session that the tree has
  no index, when the sources beside it answer. The Chat view shows the
  same text with the turn. It needs an ish newer than 0.19.1.
- The search picker reads its results from the `results` part of the
  reply of `search_code`, so a line of prose, such as "No results for
  'foo:1:2:'", is never a result. Against an older server, it keeps
  the lines that look like a result.
- An answer that exits with 3 shows the answer, then a warning that it
  is partial. The warning says which tree has no index, this tree or the
  tree of the server, and that the command in a terminal prints the note.

## 0.4.0 - 2026-12-13

### Added

- A walkthrough, Get started with ish, in four steps: install the ish
  command line, set it up, search, and ask in the chat. The command
  Set up ish runs `ish setup` in a terminal, with the server of your
  team when you name one.
- The history command of the Chat view lists the chats ish kept of the
  tree, also those of an earlier window, and goes on with the one you
  pick. It needs the `chats` tool of ish.

- A Chat view in the secondary side bar, beside the other chats of VS
  Code. It holds a chat about the tree, with follow-up questions, and
  lists the sources of each reply. A click on a source, or on a `[n]`
  marker, opens the file at its lines. It needs ish 0.18.0 or later,
  and says so for an older ish.
- The view keeps the chats of the window, to go back to an earlier one.
- `ish: Show or hide the chat` takes the view out of the side bar, tab
  and all, and puts it back. The `ish.chat.show` setting keeps it.
- The view narrows each question by type and label, and asks this tree
  or the server. Both choices stay with the workspace.
- When the server asks for a sign-in, the view offers to run `ish
  remote login` in a terminal.
- A source of a server opens the copy of its text that `ish remote mcp`
  writes, not the page of the server, which gave 401 in a browser.

### Changed

- The extension needs VS Code 1.106 or later, for the secondary side
  bar.

## 0.3.0 - 2026-12-12

### Added

- When ish is not installed, a search, a question, and a refresh offer
  to install it with uv or pipx. The install runs in a terminal, and the
  next search finds the command with no reload of the window.

### Fixed

- The extension finds `ish-mcp` and `ish` in `~/.local/bin`, where uv
  and pipx put them. VS Code started from a menu has no PATH of a shell,
  so it did not find a command that was installed.

## 0.2.0 - 2026-12-12

### Added

- The listing in the Marketplace has the icon of ish.

- Tab finishes `label:` and its values, as for `lang:` and `type:`. A
  label keeps the results of the sources that have it, on a server of
  ish 0.15.0 or later.

- `ish: Ask a question` runs `ish --ask` and opens the answer as a
  read-only Markdown document beside the editor. The command line
  answers, so the `remote` server and the language model are the ones a
  shell uses. The notification has a Cancel button that stops the
  question, and the time and the tokens of the answer go to the `ish`
  output channel. `ish.askCommand` names the command.

### Fixed

- A search does not wait behind the index progress check. The server
  answers one call at a time, and an `index_status` call on a large
  index takes longer than the poll interval, so each search queued
  behind one. The status bar stops asking while the picker is open, and
  asks again when it closes.

## 0.1.0

### Added

- Search a workspace by meaning from a QuickPick, through one resident
  `ish-mcp` process per workspace folder. Filters typed into the query,
  such as `lang:cpp type:doc under:/src/`, are read by the server.
- Preview the highlighted chunk in the editor, with its lines selected,
  while the picker stays open. A cancelled picker puts the editor back.
- Refresh the index when the picker opens, and draw the progress in the
  status bar as `ish ███░░░░░ 38%`.
- Finish a filter word with Tab, and take a candidate from the head of
  the list with Enter.
- `ish: Search below this file's directory`, `ish: Refresh the index`,
  and `ish: Restart the server`.
- Refresh the index when a file is saved in a folder this window has
  searched, so an edit is searchable moments later.
