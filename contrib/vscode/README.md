# ish for VS Code

Search a workspace by meaning. Type what the code does, not what it is
called, and open the chunk that answers.

The extension is a client of `ish-mcp`, the Model Context Protocol
server that ships with [interactive-semantic-hunt](https://pypi.org/project/interactive-semantic-hunt/).
It is the same shape as the Neovim client that `ish install nvim` sets up: one
resident server per workspace folder, started on the first search and
reused after, so a query costs a round trip and no process start.
Nothing here searches on its own. A question runs `ish ask`, the
command line of the same package, or `ish remote ask` for a server.
`ish.source` chooses this machine, the server, or both, for the search and for the chat, as the
[client guide](https://davetothek.github.io/interactive-semantic-hunt/clients/#this-tree-a-server-or-both)
says.

The ish daemon, one process for each user, writes the indexes. The
`ish-mcp` that this extension starts reads the stored index and asks the
daemon for a refresh, so several windows, Neovim, and the command line share
one current index. `ish doctor` says whether a daemon runs, and what it did last.

## Setup

1. Install the extension: `davetothek.ish` from the Marketplace, with
   `ish install vscode`, or from a `.vsix` built as described below.
2. Install ish and a backend, as the [project README](https://github.com/davetothek/interactive-semantic-hunt#install)
   says. When ish is missing, the first search offers to install it with
   uv or pipx, in a terminal. This offer opens by itself once in a window.
   After that, the `Install ish` button opens it. The extension cannot install the backend
   that embeds, such as Ollama.
3. Open a folder and click the ish icon in the activity bar, or press
   `Ctrl+Alt+I` (`Cmd+Alt+I` on a Mac).

The extension finds `ish-mcp` and `ish` on the PATH, and in
`~/.local/bin`, where uv and pipx put them. VS Code started from a menu
has no PATH of a shell, so it looks there too, and in the folders of
mise, cargo, and Homebrew. Name another place in the
`ish.command` and `ish.askCommand` settings.

The first search of a tree indexes it, which takes a while on a large
one. The status bar shows how far it has got, and the results improve
as the index grows.

## Use

### The Search view

The ish icon in the activity bar opens the Search view in the side bar.
The editor beside it is the preview.

From top to bottom, the view shows:

- When a server is set, a switch between `This machine`, `The server`,
  and `Both`. It writes `ish.source`, so the chat, the picker, and the
  status bar follow. `Both` writes `auto`. The pressed part names the side
  that a search reads. With `auto` and a tree that has one side alone, that
  side is pressed, and a click on `Both` says so.
- The query field. It takes the filter words that every ish interface
  takes.
- A facet for each type of the results, with its count, and the time of
  the search. A click on a facet shows that type alone, and a second click
  shows every type again. A server of an
  older ish sends no types, so the view shows no facet for it.
- The results, in groups by file. A row shows the tag of its kind, the
  name, the lines or the place, and a bar of the score.
- The key bar. Each entry is a button that does what its key does.

The accent is orange for this machine and teal for the server. Every
other color comes from your theme.

An empty query shows the last searches of this workspace, at most 8, the
newest first. The view keeps a search when you preview, open, copy, or ask
about one of its results, or ask the query. It also keeps a query that you
clear with `Esc` while its results show. A click on a search runs it again,
and its cross removes it. The searches stay in the state of the workspace on
this machine.

An empty list says why it is empty, and what helps: a filter that nothing
passes, or a name that no language, type, or label has. The results stay
while a filter word is half typed. `Enter` searches with the word as it is.
After you move the highlight in those results, `Enter` opens the row, and so
does a double click.
A server of an older ish gives no reason, so the view then says that the
query has no results.

A tree with no index shows `Build the index`, which does what `Refresh the
index` does. The view searches again when the build ends. A build that failed
shows its reason. A search that failed shows its reason and `Try again`. When
no server answers, a new query asks for none, because the extension keeps that
answer. `Try again` asks for the server again and runs the query of the field.
`ish: Restart the server` stops every server of the window, and the next search
then asks again too. With ish missing, the view shows `Install ish` alone.

The `Refresh the index` button of the view refreshes the folder of the
view, not of the file in the editor. A change of the side, a refresh, or
a restart asks no question. When no side can be chosen, the view says
so, and `Enter` searches and asks.

| key or click | what it does |
|---|---|
| `↑` `↓`, `Ctrl+P` `Ctrl+N` | move the highlight, and preview the result. The focus stays in the query field |
| click | preview the result. With `ish.preview` off, open it |
| `Enter`, double click | open the result for editing, and move the focus to it |
| `Ctrl+Enter` (`Cmd+Enter` on a Mac) | open it to the side |
| `Ctrl+Y` | copy `path:line` |
| `Alt+Enter` | take the query to the Chat view as a question |
| `Tab` | finish a filter word |
| `Esc` | close the list of filter words or the key card. With none open, clear the query. The undo key brings the query back. With an empty query, or before [the keymap](#the-keys-of-vim) is known, `Esc` stays with VS Code |
| `F1` | show or hide the key card, which lists these keys |
| right click | show the menu of the result |

The row under the pointer, and the highlighted row while the query field has
the focus, show a button for each action: open to the side, copy `path:line`,
and ask about this. The menu of a right click has `Open`, `Open to the Side`,
`Copy Path and Line`, and `Ask About This`. `Ask About This` puts the place of
the result and your query in the field of the Chat view, and you press `Enter`
to send it. It shows when the query has a word to ask about.

The key card lies over the view. `F1`, `Esc`, a click outside it, and the
`keys` button of the key bar close it. The Chat view has the same card. After
a copy, each of the two views says `Copied path:line` for two seconds.

A preview opens in a preview tab. It puts the cursor at the first line
of the result and marks its lines in the overview ruler. A preview
marks nothing in the text or in the gutter. `ish.preview` turns it off.
A result of a page or a slide of this machine has no preview, and opens
on `Enter`.

A result of the server previews and opens the file that the server holds,
from a private copy that ish writes on this machine. It never opens a file
of the same path in your folder. A change of the copy does not reach the
server. A document, such as a PDF, opens as the text of the result. A result
whose original is a web page opens that page in the browser. The
picker and a source of the Chat view do the same. A page or a slide needs
ish newer than 0.30.0 on this machine and on the server.

### The keys of Vim

The query field of the Search view and the question field of the Chat
view have the normal mode of Vim, off by default. Set
`keymap = "vim"` in the ish config to turn it on in every interface of
ish. The `ish.keymap` setting of VS Code overrides it for the two views:
`auto`, the default, as the ish config says, `standard`, or `vim`. A
change of the setting applies at once.

Under `auto`, each view takes the keymap of the folder that it reads. The
Chat view reads the folder of its chat, else of the next chat. The Search
view reads the folder of its results. The ish server that runs in a
folder reads the config of that folder and gives the keymap. A server of
another folder does not change the view. A view keeps its keymap until a
server of its folder gives one. A folder with no local server, searched
on a server alone, can keep it for that reason. After a change of the
config, run `ish: Restart the server`. The views take the new value at
the next search or question. An ish that does not give the keymap changes
nothing, so the views stay `standard`.

Until a server of the folder gives the keymap, Esc clears no query in the
Search view, because the config can ask for `vim`. Set `ish.keymap` to
`standard` to clear the query with Esc in that state too.

Under `vim`, a field starts in the insert mode. Esc closes an open list
or the key card first, then goes to the normal mode, and clears no query. In
the normal mode, a letter is a command and types nothing. The prompt changes
from `❯` to `❮`, `-- NORMAL --` shows, the cursor is a block, and the key bar names the
keys of the mode. A click on an empty place of the view leaves the keys
active. The keys that edit the text are
[those of every ish interface](https://davetothek.github.io/interactive-semantic-hunt/usage/#use-the-keys-of-vim):
motions, text objects such as `ciw`, counts, `y` and `p`, and `.`.
A shortcut with Ctrl, Alt, or Cmd keeps its meaning, apart from
`Ctrl+D` and `Ctrl+U`, and in the Chat view `Ctrl+G`, `Ctrl+Enter`, and
`Ctrl+Y`. A character that Option types on macOS, such as `[` on a Nordic
keyboard, is a key like the others. The other keys act on the view:

| key | the Search view | the Chat view |
|---|---|---|
| `j`, `k` | move the highlight, and preview the result | move a line of the question, and scroll the chat from its first or last line |
| `gg`, `G` | the first or the last result | the start or the end of the chat |
| `Ctrl+D`, `Ctrl+U` | move half a page | scroll half a page |
| `J`, `K` | scroll the preview half its height | select the next or the previous source |
| `]f`, `[f` | the first result of the next or the previous file | the sources of the next or the previous answer |
| `o` | open the result | open the selected source |
| `Ctrl+Enter`, `Ctrl+Y` | open the result to the side, or copy `path:line` | the same for the selected source. With none selected, `Ctrl+Enter` asks |
| `yy` | copy `path:line` | copy the last answer |
| `Enter` | open the result | ask |
| `?` | list the keys | list the keys |

The key card shows the keys of the mode first in each group. In the normal
mode, `j`, `k`, the arrows, `Ctrl+D`, `Ctrl+U`, Page Up, and Page Down
scroll it, and `Esc`, `F1`, and `?` close it.

The picker on `Ctrl+Alt+I` and the other boxes of VS Code keep their
keys.

### The picker

`Ctrl+Alt+I` opens the same search in a quick pick, over the editor.
Type to search. With text selected, `Ctrl+Alt+I` starts the search with
that text, and `Search ish for the selection` in the context menu of
the editor does the same.

The results are grouped by file, best match first. A separator names
the file, cut from the left when the path is long, and a file takes the
place of its best result. When the list holds this machine and the
server, a separator of the server ends with `· server`. Each row shows
the symbol after the icon of its kind, then the lines of the result,
such as `41–118`, or one number for one line. A result of a page, a
slide, a section, or a block of cells shows the place the server gives,
such as `pages 3–4`, and no line. Below the row, the kind stands as a
word, then the first line of a docstring or a comment, or the path of the
headings of a section. That line comes from a file of this machine, so a
result of a tree on a server shows its kind alone. The score stays out of
the row. The title names the side, the count, and the time of the search:
`ish: tree · this machine · 6 results · 38 ms`.

Move the highlight and the chunk shows in the editor beside the
picker, with its lines selected. Press Enter to open it for editing, or
Escape to go back to where you were. An opened chunk is in the center,
with the cursor at its first line. Its lines keep a mark in the overview
ruler until you open the next result, edit the file, or close it. The
mark is orange for a result of this machine and teal for a result of the
server. The text and the gutter stay as they are. Only one mark exists
in the window, so a source that the Chat view opens takes the mark from
the chunk before it. When you switch to another tab and come back, the
mark is there.

The keys of the picker, and the buttons of a row:

| key | button | what it does |
|---|---|---|
| `Ctrl+Enter` (`Cmd+Enter` on a Mac) | split | open the chunk to the side |
| `Ctrl+Y` | copy | copy `path:line`, the way an editor and a terminal open it |
| `Alt+Enter` | | take the query to the Chat view as a question, with its filters, as `Alt+Enter` does in the window. A query of filters alone asks nothing |
| | chat | open the Chat view with a question about the chunk started |
| `Tab` | | finish a filter word |

The status bar item on the right shows the index and the side:
`ish · 12,431 chunks · this machine`, or `ish · embedding 312 of 488
chunks` while a refresh runs. It asks the server again every 30 seconds
while the window has focus, and never while the picker searches. It
starts no server of its own. When the process of the server stopped,
it shows `ish · server stopped`. When a call failed or took longer
than a minute, it shows `ish · server not answering`. It asks less
often after each failure, at most every 5 minutes. A restart ends the
watch of a refresh, so nothing calls the stopped server again. A click offers a refresh, a restart
of the servers, and the choice of the side, which is the `ish.source`
setting of the workspace. The same choice is in the menu of the chip of
the Chat view and in `ish: Choose where a search and a chat read`. A
change of the side, by any of them or in the settings, updates the picker
title, the Chat view, and this item.

Narrow without leaving the query line, with the same words every ish
interface takes:

```text
state machine transitions              every language
lang:cpp state machine transitions     the implementation
type:doc how do I configure this       the prose, not the code
under:/src/ retry backoff              one subtree
label:hwe,sys watchdog                 the sources with either label
label:-old watchdog                    everything except the sources with this label
```

Press Tab to finish a filter word. `ty` becomes `type:`, `lang:cp`
becomes `lang:cpp`, and a word with several answers grows as far as
they agree and lists them at the head of the results, where Enter takes
one. A QuickPick has no hook for a key inside its input, so Tab is
bound only while this picker is open. The text box of the Chat view
finishes a filter word the same way, with the same server call. When
several values fit, they show in the list of the commands. Tab, Enter,
or a click takes one, and Escape hides the list. Tab on a word that is no
filter word moves the focus as a browser does.

Run `ish: Ask a question` for an answer in place of a list. Type the
question, and the answer opens as a Markdown document beside the
editor, with each source as a link that opens the file at its lines.
The document is read-only and closes with no question about saving.
`Markdown: Open Preview to the Side` shows it rendered. An answer takes
seconds, so a notification names the question while it runs, and its
Cancel button stops it.

The command line answers, not the resident server. It asks this tree
first, and offers the server when the answer is not covered and a
server is set. The language model and the filter words in the question
are the ones a shell uses.
[Answer questions](https://davetothek.github.io/interactive-semantic-hunt/configuration/#answer-questions)
says how to choose a model.

The Chat view is a chat about the tree. It sits in the secondary side
bar, on the right, beside the other chats of VS Code. The icon in the
activity bar opens the Search view, not the chat. `ish: Open the chat` shows it, with the cursor
in the question field, and `ish: Show
or hide the chat` takes it out of the side bar or puts it back. The
`ish.chat.show` setting keeps that choice. No key opens it
until you bind one: in `Preferences: Open Keyboard Shortcuts`, search
for `ish.chat`.

Ask a question, and ask a follow-up in the same view: the server reads
it in the light of the questions before it. The question shows as a
bubble, and a line under it turns while the answer runs. ish reports
no step while an answer runs, so the line says what an answer does.
When the answer is there, the line names each step that ran, such as
`searched · read 10 chunks · wrote the answer`.

While the answer runs, you can write the next question. `Enter` then keeps
the text in the field and says `Wait for the reply to finish.` A long
answer shows from its question, and a short one shows whole. Of a long
question, only the end shows above the answer. When you
scrolled away from the end, the view stays where you are.

While the answer runs, the button of the text box is a Stop button.
`Enter` in an empty field does the same.
Stop ends the answer: the view stops the server of the chat, and the
next question starts it again. The server stops the model of the
answer, such as `claude`, before it ends, so a stopped answer costs
nothing more. The view stops each process the server started too. The
turn says that you stopped it, and `/retry` asks it again. The answers
before it stay in the chat. A model that `/model` chose is chosen again
on the server that starts next.

The view looks like the Search view. The title of the chat heads it,
with the side it reads. The citations, the field, the send button, and
the source you opened last take the accent of that side: orange for
this machine, teal for the server. The key bar shows below the field, and
each entry is a button that does what its key does. `stop` takes the place
of `ask` while an answer runs. It names `Enter` only while the field is
empty, because `Enter` stops no answer while the field holds a text. `F1`
shows the key card with all keys.

`Enter` asks the question, and `Shift+Enter` starts a new line. `Ctrl+G`,
also on a Mac, or the button beside Send, makes the question field large,
and small again. The large field takes about 40 % of the height of the
view, less in a short view. The text and the cursor stay. The size stays
until you change it, as long as the window is open.

`Ctrl+G` works while the cursor is in the question field, and VS Code does
not get the key there. In the normal mode of Vim, the key also works after
a click on an empty place of the view. In every other place, the key keeps
its meaning in VS Code, such as `Go to Line`. You cannot give `Ctrl+G` in
the field another meaning. To use one more key, bind `ish.largeQuestion`
in `Preferences: Open Keyboard Shortcuts`.

Each citation of a reply is a numbered chip. Point at a chip, or move
the focus to it, and a card shows the name of the source, its file and
line, the start of its text, and Open. A click on a chip, or on Open,
opens the file and marks the lines of the source. Under each reply:

- `Open the 3 cited` opens each cited source.
- `Copy` puts the reply on the clipboard, as Markdown. The view says
  `Copied the answer` for two seconds.
- `/retry` asks the last question again, with a new search.
- A grey line gives the time, the model, the chunks read, and the cost.

The sources follow: the cited ones first, then the ones the answer read
and did not cite, folded. A list that you open stays open while the chat
goes on. A click on a source opens it. A source under the pointer, or with the
focus, shows two buttons: open to the side, and copy `path:line`. `Ctrl+Enter`
and `Ctrl+Y` do the same for the source with the focus, which `Tab` gives it. In
the question field, `Ctrl+Enter` asks. A right click shows the same actions as a
menu.

The text box completes a command. Type `/`, then choose with the arrow
keys, and press Tab or Enter:

| command | what it does |
|---|---|
| `/retry` | ask the last question again with a new search, in place of its answer |
| `/edit` | put the last question in the box to change. Enter answers it in place of the last one, and Esc cancels |
| `/model NAME` | answer the next questions with another model of the settings. `/model` alone names the model and the choices |
| `/type`, `/label`, `/under` | narrow the next searches. `/label -NAME` leaves out a label, and needs a newer ish than 0.34.0. Each alone clears its filter |
| `/more` | write the full answer of a brief one |
| `/about` | say what the tree holds, in the words of its owner, under the filters. `/about NAME` says it of one source or folder. It is no turn of the chat, and needs a newer ish than 0.32.0 |
| `/new` | start a new chat, with the side, the model, and the filters of the last one. After a change of the side, it asks the side you chose, with the model of the settings |

The view asks ish for the commands of a chat once for each server, and
lists those of them that it runs, in the words of `ish chat`. An ish of
0.21.0 or older gives no list, and the view lists the commands above without
`/about`.

An empty chat says what an answer reads: the folder on this machine, or the
tree of the server. It offers three questions that fit any tree. A click puts
one in the field, for you to change or send.

The filters and the side show as chips above the text box. A click on
the cross of a filter clears it, and a click on the side chooses where
Search and Chat read. The line above the box says where the next
question goes, `this machine` or `the server`, before you send it. With
`auto`, a chat reads this machine when the tree has an index, and the
server otherwise. A question that would go to a server the line did not
name waits, and the view asks you to send it again. The ish server runs `/retry`, `/model`, `/type`,
`/label`, `/under`, `/more`, `/about`, and the changed question of `/edit`, as
`ish chat` does. The view runs `/new`, and puts the question of `/edit`
in the text box. Each acts as it does in `ish chat`, so a command works
the same in each chat of ish. The commands need an ish newer than
0.20.0. An older ish says so when you give one.

To ask about code, select it, and choose `Ask ish about this` in the
context menu of the editor. The text box gets the selection as a quote,
with its file and lines. Write the question under it, and press Enter.
`Chat about this`, a button of a result in the picker, starts a question
about that result the same way.

The buttons of the view title:

| button | what it does |
|---|---|
| history | show a chat that ish kept of this tree, and go on with it. The buttons of a row pin a chat, unpin it, or delete it after a dialog asks. A pinned chat lists first. After a change of the side, it lists the chats of the side you chose. Pin and delete need an ish newer than 0.21.0 |
| `+` | start a new chat. The chat you leave stays in the history |
| `...` → Narrow the chat by type and label | narrow each question to the types and the labels you tick. The tree gives the values |
| `...` → Choose where a search and a chat read | the side of Search and Chat: automatic, this machine, or the server. It writes `ish.source` |

The filters stay with the workspace. The side is the setting `ish.source`,
for Search and for Chat. A chat stays with the tree and the side of its
first question. A change of the side leaves a chat with a question in view, and the
next new chat asks the side you chose. A question that you type in the chat in
view goes to the side of that chat. `Alt+Enter` in a search, `Chat about this`,
and `Ask ish about this` start the new chat, so their text goes to the side you
chose. While an answer runs in a chat of the other side, they ask you to wait.
The view holds the chats of
a window in memory, so a reload of the window forgets them. ish keeps
each chat on this machine, as `ish chat` does, unless `keep_chats` is
off, and the history opens a kept chat again. When the server
asks for a sign-in, the view offers to run `ish remote login` in a
terminal.

The chat needs ish 0.18.0 or later, whose server has the `chat` tool,
and VS Code 1.106 or later, which lets an extension use the secondary
side bar. The view starts a server of its own for the chat, so an
answer that takes a minute does not hold a search. That server keeps
the last 16 chats. A follow-up of a chat it no longer holds starts a
new one, and the view says so.

| command | what it does |
|---|---|
| `ish: Open the chat` | show the Chat view |
| `ish: Show or hide the chat` | take the Chat view out of the side bar, tab and all, or put it back |
| `ish: New chat` | leave the chat of the view, and start a new one |
| `ish: Make the question field large, or small again` | change the size of the question field of the Chat view |
| `ish: Chats of this window` | show an earlier chat again |
| `ish: Narrow the chat by type and label` | choose the filters of each question |
| `ish: Choose where a search and a chat read` | choose the side of Search and Chat |
| `ish: Ask ish about this` | put the selection in the text box of the Chat view, as a quote |
| `ish: Search by meaning` | open the picker over the workspace folder of the file in view |
| `ish: Search below this file's directory` | the same, with `under:` set to the file's directory |
| `ish: Search ish for the selection` | open the picker with the selected text as the query |
| `ish: Refresh the index or choose the side` | the menu of the status bar item |
| `ish: Ask a question` | answer a question from this tree or the server, in a Markdown document beside the editor |
| `ish: Refresh the index` | build the index of this folder, or bring it up to date, and show the progress |
| `ish: Restart the server` | stop every `ish-mcp` this window started |

After a save, the extension asks for a refresh of the index of a folder that
is searched here. The ish daemon does the refresh, so an edit is searchable
moments after the save, and not only after the next round of the daemon. A folder searched on the server alone,
or one whose index you chose not to build, gets no refresh. `ish.refreshOnSave`
turns it off.

The server's stderr goes to the `ish` output channel, and so do the
time and the tokens of each answer.

## Settings

| setting | default | purpose |
|---|---|---|
| `ish.command` | `ish-mcp` | the command that starts the server |
| `ish.args` | `[]` | arguments for it |
| `ish.limit` | `40` | how many results one search returns |
| `ish.debounceMs` | `120` | how long typing must pause before a search is sent |
| `ish.preview` | `true` | show the highlighted result in the editor, from the Search view and from the picker |
| `ish.refreshOnSave` | `true` | refresh the index when a file in a searched folder is saved |
| `ish.askCommand` | `ish` | the command that answers a question, and starts `ish remote mcp` |
| `ish.source` | `auto` | the side of a search and of the chat: `auto`, `local` (this machine), or `remote` (the server) |

What is indexed, which backend embeds it, and how paths are sorted into
`code`, `doc`, `test`, and `config` come from ish's own config file,
`.ish/config.toml` at the root of the tree. The extension cannot change
them, so no window can shrink an index another depends on.

## Build

```sh
cd contrib/vscode
npm ci
npm run check        # compile, then run the tests under node --test
npm run package      # npx @vscode/vsce package --no-dependencies
```

`npm run check` is what CI runs. The tests drive the client against a
fake server that speaks the protocol, so they need no ish install.
`npm run package` writes `ish-<version>.vsix`, which
`code --install-extension ish-<version>.vsix` installs.

## Release

The extension ships on its own schedule, independent of the PyPI
package. A tag `vscode-vX.Y.Z` on `main` publishes it:

1. On a branch `release/vscode-X.Y.Z` from `main`, run `uv run poe
   release-vscode X.Y.Z` at the top of the repository. It sets the
   version in `package.json` and `package-lock.json`, puts the Unreleased
   entries of this directory's `CHANGELOG.md` under the version, runs
   `npm ci` and `npm run check`, commits, and tags `vscode-vX.Y.Z`
   locally.
2. Merge that branch with a merge commit.
3. Push the tag:

```sh
git fetch origin main
git push origin vscode-vX.Y.Z
```

`/release-vscode X.Y.Z` runs these steps in Claude Code, from the branch
to the listing.

The `publish-vscode` workflow refuses a tag that disagrees with
`package.json`, runs the checks, and publishes with `vsce publish
--oidc`. The Marketplace trusts that workflow of this repository,
through the trusted publishing policy of the `davetothek` publisher, so
no token is stored. The run keeps the `.vsix` it published.

The extension talks to whichever `ish-mcp` is on PATH, so
an extension release needs no PyPI release and a PyPI release needs no
extension release, unless a tool the extension calls changed shape.
