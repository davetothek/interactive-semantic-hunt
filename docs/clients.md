# Clients

## Use the window

`ish gui PATH` opens a desktop window of a tree, with views for search,
chat, the trees and their service, what works beside ish, the health of
the setup, and the settings. See [open the window](usage.md#open-the-window).

## Use from Neovim

`ish install nvim` copies the Neovim client into a package that Neovim
loads at its start, with no plugin manager. `ish uninstall nvim` removes
it. The modules load as `utils.ish`, `utils.ish_server`, `utils.ish_link`,
`utils.ish_ask`, `utils.ish_mark`, `utils.ish_look`, and `utils.ish_commands`. A copy of your own in the config of Neovim, such as
`lua/utils/ish.lua`, loads first, so remove an older copy. An update of
ish leaves the package as it was: `ish doctor` says when it is older than
ish, and `ish install nvim` writes it again.

`ish install nvim` also writes `plugin/ish.lua`, which Neovim runs at its
start. It defines the command `:Ish` and the `<Plug>` mappings, so you call
no setup function. With a plugin manager that does not use that package,
call `require('utils.ish').setup()` once.

`:checkhealth ish` checks what the client needs: the version of Neovim, `ish`
and `ish-mcp` on PATH with their versions, fzf-lua, and fzf. It starts no
daemon and no index run. `ish doctor` in a shell checks the rest.

`:Ish` takes a subcommand, as `:Telescope` does. With no word it opens the
list with an empty query.

| subcommand | what it does |
|---|---|
| `:Ish search [query]` | search the project by meaning |
| `:Ish here [query]` | search under the folder of the buffer |
| `:Ish lang {language} [query]` | search one language |
| `:Ish type {type} [query]` | search one type: `code`, `doc`, `test`, or `config` |
| `:Ish ask [question]` | ask a question and read the answer in a split |
| `:Ish ask! [words]` | write [a longer question](#a-longer-question) in a floating window |
| `:Ish index` | build or refresh the index of this tree |
| `:Ish side [local\|server\|auto]` | say the side, or set it |
| `:Ish clear` | take the mark of the last result away |
| `:Ish resume` | open the last list again, with its query |

A first word that is no subcommand is an error that names the subcommands.
`:Ish search words` is the way to search for words. The command line
completes the subcommands, the three sides after `side`, and the languages
and types after `lang` and `type`. Once you start to type `ask`, it also
offers `ask!`.

`:'<,'>Ish search`, `:'<,'>Ish here`, and `:'<,'>Ish ask` take the selected
text as the query or the question when no words follow. `:'<,'>Ish ask!`
starts the window of a longer question with that text. A selection of part
of a line gives that part, and a block selection gives the block. A selection
of whole lines gives the lines as one text. This holds when the range is the
marks of the last selection, however the command ran: typed, from a `<Cmd>`
mapping, or from `vim.cmd`. A range that you type, such as `:2,3Ish ask`, gives
those whole lines. `index`, `clear`, and `resume` take no word. Only `ask` takes `!`, and
an `!` after another subcommand is an error.
An error of the command is a Neovim error, so `pcall(vim.cmd, 'Ish ...')`
catches it. The command line completes the languages and types from
`ish-complete --values`.

The client sets no key. Map the `<Plug>` names that you want:

```lua
vim.keymap.set({ 'n', 'x' }, '<leader>fi', '<Plug>(ish-search)', { desc = 'Search (ish)' })
vim.keymap.set('n', '<leader>fh', '<Plug>(ish-here)', { desc = 'Search here (ish)' })
vim.keymap.set({ 'n', 'x' }, '<leader>fa', '<Plug>(ish-ask)', { desc = 'Ask (ish)' })
vim.keymap.set('n', '<leader>fx', '<Plug>(ish-index)', { desc = 'Index (ish)' })
vim.keymap.set('n', '<leader>fs', '<Plug>(ish-side)', { desc = 'Next side (ish)' })
vim.keymap.set('n', '<leader>fc', '<Plug>(ish-clear)', { desc = 'Clear the mark (ish)' })
vim.keymap.set('n', '<leader>fr', '<Plug>(ish-resume)', { desc = 'Last list (ish)' })
```

`<Plug>(ish-side)` goes to the next side: `local`, `server`, `auto`. The
functions still work, for example `require('utils.ish').search()`,
`search_lang({'cpp'})`, `search_type({'doc'})`, and `search_here()`.

The client needs Neovim 0.10 or later, and fzf 0.40 or later.

The list is an fzf-lua picker, and fzf-lua only draws it. The client reads
each result, previews it, and opens it. A row shows what a row of the picker
of the terminal shows: the kind, the name, `path:line`, and a score bar. The
name tells two rows of one file apart, so a narrow list drops the score first.
A list with a row of a server first cuts a long name a little, to keep the score
and the line numbers.
A long path loses folders from the left, so the name of the file stays.

The prompt is `ish❯`, with the scope of the list when it has one: `ish here❯`,
`ish cpp❯`. The first line of the header names the state of the index, the
number of its chunks, and the side. It leaves out what the client does not
know: a list of both sides names the sides alone. While the state is
`refreshing`, the client asks again. The second line names the keys. A narrow
list drops some of them, and `F1` shows them all.

`:Ish resume` opens the last list again. While that list is the last one of
fzf-lua, fzf-lua opens it. After another list, the client searches again for
the same query.

fzf-lua gets no path and no folder of a tree or a server, because it would
read the path again: it expands a backtick or `$` in a name, and it takes a
name such as `term://ls` for an address that Neovim opens. The client keeps
the place of each row in a table of its own, and a row holds only the number
of its place. The preview shows the file from the table, read with a bound
of 1 MB. A binary file, a file that is gone, and a directory give one line
of text and no read. A result whose path is an address is not in the list.
Each list keeps its own table, so a resumed list cannot open a place of
another list. A result of this machine is relative to the folder of the
search. [A result of a server](#a-result-of-a-server-in-neovim) opens from a
private copy. The line and the column of a place stay between 1 and
2,147,483,647. A file opens with the name that `:edit` gives, the jump list
keeps the place that you leave, and a closed fold opens at the result. The
window shows the result from its first line, a few lines below the top. A
file of CRLF line ends previews with no carriage return, and the preview
marks the lines of the result as an opened file does. Without `ish-mcp`, the client
runs `ish` in the folder of the search. It drops an absolute path and a name
that a line break split, and it tries each `:line:column:` cut of a name
against the disk, from the right. A result that is a PDF, Word, PowerPoint,
or Excel file opens in the system opener, not in a buffer. A `lang:`,
`type:`, or `under:` word typed into the query narrows the list. A search
with no result says why in one row, and what helps in the next one. The
text comes from the server. With an older server, the client says only that
nothing matches. A search that failed shows why. While a filter word is half
typed, such as `type:co`, the list keeps its rows. An empty prompt shows one
quiet row that says what a query can hold. No key acts on such a row.

| key | what it does |
|---|---|
| `Enter`, `ctrl-s`, `ctrl-v`, `ctrl-t` | open, split, vertical split, and tab. `Enter` with several rows selected fills the quickfix list |
| `shift-Tab`, `alt-a` | mark the row and go to the next one, and mark each row |
| `alt-q`, `alt-Q` | the quickfix list and the location list |
| `ctrl-y` | copy `path:line` of the row to the unnamed register, and to `+` when the editor has a clipboard. The list stays open, and its header names the place |
| `ctrl-l`, `alt-enter` | take the query to `:Ish ask` |
| `Tab` | finish a filter word. The choices stay below the header until the query changes |
| `F1` | show the keys in a window above the list. `F1`, `q`, and `Esc` close it and give the list back. In a small terminal, `j` and `k` scroll it |

What you set for fzf-lua wins, in its `setup` or in `vim.g.fzf_colors`. A key
that you bind there stays yours, and the header and `F1` leave it out. The same
holds for a color, the pointer, the width of the preview, and a prompt in
`defaults`.

After a result opens, each of its lines has a bold number, from the first
line to the last. The number has the color of a hit when the line holds a
word of the query. No line gets a background or a sign. Show the numbers
with `:set number`, because the mark has no other sign in the buffer. A
mark hides when you delete its line, so the marks that stay are the lines of
the result that stay. The mark stays until the next result opens, the buffer
is wiped, or `:Ish clear` runs. The preview shows the same mark.

The client reads the lines from `_meta.entries` of `search_code`, and the
words of the query from `_meta.words`. A server of an older release can
send neither. With no entries, the mark covers the first line alone. With
no words, no line is a hit.

Each highlight group is a default, so a color scheme or your own
`nvim_set_hl` wins. The two sides have the accents of ish, one pair for a light
`background` and one for a dark one. The other groups take the text color of
another group. All of them follow a change of `background` or of the color
scheme.

| group | color of | where it shows |
|---|---|---|
| `IshMatchNumber` | `Normal`, in bold | the number of a line of the result |
| `IshHitNumber` | `IshLocal`, in bold | the number of a line of the result that holds a word of the query |
| `IshServerHitNumber` | `IshServer`, in bold | the same number in a result of a server |
| `IshLocal` | orange: `#b4460a` on light, `#f0894a` on dark | the prompt, the pointer, and the side, when the list reads this machine |
| `IshServer` | teal: `#0b6e7f` on light, `#4fb8c9` on dark | the same for a list of a server, and the `server` word of a row |
| `IshKey` | `IshLocal`, in bold | a key in the header and in the list of keys |
| `IshQuiet` | `Comment` | the kind, the path, and the score of a row |
| `IshTrack` | `NonText` | the rest of the score bar |

While the index refreshes, `require('utils.ish').statusline()` renders a bar
for a statusline — `ish ███░░░░░ 38%` — and an empty string when idle. It reads `vim.g.ish_index_status`, which the picker keeps up to date, and
shows `ish ✓` briefly when a refresh finishes. Nothing is reported through
`vim.notify`: with `cmdheight = 0` there is no command line to put a message
in, so nvim draws one over the last screen row — the statusline itself.

The picker never blocks the editor: results are written as they arrive, so
typing stays smooth however long a search takes.

After a save, the client asks for a refresh of the tree, once a search has
started the server. The ish daemon does the refresh, so an edit is searchable
moments after the save. The next round of the daemon would find it too, up to
`refresh_seconds` later.

#### A result of a server in Neovim

A row with the word `server` opens the source that the server holds, and
never a file of the same path in your tree. The client asks `ish remote mcp`
on this machine for the one result that you preview or open. That process
reads the file from the server and writes a private copy in a directory that
only you can read. The answer names the copy and the lines of the result in
it. The rule is the one of the terminal picker and the window:

- A text file opens whole, at the first line of the result.
- A document, such as a PDF or a Word file, opens as the text of its result.
- A source whose original is a web page opens that page in the browser. The
  preview and the quickfix list hold the text that ish read. A notice shows the
  address on a machine with no desktop, and when the program that opens the page
  fails soon after its start.
- A file over 4 MB, or a file that the server does not give, opens as the
  text of its result. The title of the preview and a notice say why.

The buffer of a copy is read only and has no file to write, because a change
would not reach the server. No modeline of the copy sets an option. Both hold
for each later load of the copy too, such as a jump of the quickfix list after
`:bdelete`. The lines of the result carry the same mark as each other result.
The quickfix list names the copies.

The preview shows one line of text while the server answers, and Neovim takes
your keys. It asks when a row stays selected for 120 ms, so a run down the
list asks for nothing on the way. An answer for a row that you left draws
nothing. When you go to another window or buffer before the source arrives,
it opens nothing and says so.

A process of its own reads the sources, so a slow source does not delay a
search. It reads one source at a time, and only the newest preview waits for
it. `Enter` on another row ends a preview that is under way.

A path of a server that is absolute, or that leaves the tree, opens nothing.
An ish on this machine that cannot open a result of a server says so in one
line: update it.

A no to the question about an index stands until Neovim starts again. Each
later search and question then says that the tree has no index, and that
`:Ish index` builds one.

`ish_server.lua` keeps one `ish-mcp` process per session. It
starts on the first search and is reused after that, which cuts a keystroke
from about 500 ms to about 150 ms. With a server set, it keeps two processes
of `ish remote mcp` too: one for the searches, and one for the sources, which
starts at the first preview. Before a search or a question, the client asks
`ish-mcp` whether the tree has an index. When that process ends first, or
gives no answer in 10 seconds, the client starts it again and asks once more.
After a second failure it says so, and names the fault when the process wrote
one, such as a config file that does not parse. While you wait, one line says
that ish looks for an index. Another search or question about the same tree
shows that line again and adds nothing.

`ish_link.lua` opens a source of an answer at the lines it
names. Bind it to `gf`:

```lua
map('n', 'gf', function() require('utils.ish_link').follow() end,
    { desc = 'Open the ish link, or the file under the cursor' })
```

`follow()` leaves the key to the built-in command where the cursor points
at no link. The name of a file under the cursor also stays with the
built-in command, on a line that holds a link as well. `open()` opens the
link and has no such fallback, and `link()` returns the link the cursor
points at, or nil.

The opener takes the link under the cursor, or the first link on the
line. On a marker such as `[^1]` in the prose it takes the source that
the marker names, and on a line of details below a source it takes that
source. The fragment of a file or an http or https link decides, as in
each interface of ish. A link with `#L` and a line, or with no fragment,
is a text. A file URI then opens the whole file at that line. An http
or https link, which a server gives when it sets `link_base`, is read
with curl into a buffer named after the link, at that line, and `:w`
keeps a copy. A link with any other fragment is a document that is not
text, and goes to `vim.ui.open`: the system opener gets the file of a
file URI, and the browser gets an http or https link with its
fragment. ish writes the place of a document, such as `#page=4` of a
PDF or `#slide=2` of a deck, or `#document` for a document that it
reads as one chunk, which has no place. A browser and the opener of the
system ignore `#document`. A bare link that you wrote with no fragment
opens as before. curl reads `~/.netrc`, so a tree behind basic
authentication needs one line there. The fetch runs in the background,
and only a failure shows a message.

A tree behind the bearer token of the server gets `ISH_MCP_TOKEN` in an
Authorization header. The module sends the token only to the origin of
`ISH_REMOTE`, so a link to another host never sees it. Name more origins in
`token_origins`:

```lua
require('utils.ish_link').token_origins = { 'https://docs.example.com' }
```

curl reads the header from stdin, so the token is not on its command line.

`ish_ask.lua` asks a question and opens the answer in a split. Bind it:

```lua
map('n', '<leader>fa', function() require('utils.ish_ask').ask() end,
    { desc = 'Ask ish a question' })
```

It asks for the question and opens the split at once, with the seconds it
has waited. When `ish ask` returns, the split holds the answer as
Markdown. ish keeps the answer as a chat of one question, as for an
`ish ask` in a shell. It counts against the limit of kept chats, and
`ish chat --continue` can go on with it. `keep_chats = false` turns
this off. The model of this machine writes the answer, so the language
model and the filter words in the question are the ones a shell uses. See
[This tree, a server, or both](#this-tree-a-server-or-both) for where the
question goes. It needs `ish` on PATH. A call can give the question, the tree, and more flags:

```lua
require('utils.ish_ask').ask('how is the watchdog configured',
    { cwd = 'docs/', args = { '--brief' } })
```

#### A longer question

`:Ish ask!` opens a floating window for a question of several lines. Words
after it start the text. For a mapping, call
`require('utils.ish_ask').ask(nil, { large = true })`. The window takes 60 %
of the width and 40 % of the height of the editor. In a narrow terminal it
is at least as wide as its footer. It holds a Markdown buffer, starts in the
insert mode, and wraps long lines. The rules of Vim hold in it, so `Enter` in
the insert mode gives a new line. The keys work in that buffer only:

| key | what it does |
|---|---|
| `ctrl+s` | send the question, in the normal mode and the insert mode |
| `Enter` | send the question, in the normal mode |
| `q`, `Esc` | close the window and ask nothing, in the normal mode |

The client chooses this tree or the server before the window opens. With no
index and no server it first asks whether to build an index, and after a no
the window does not open. So a question that you write always has a place to
go. An empty question asks nothing. `ctrl+g` keeps the meaning that Neovim gives
it.

While the answer waits, `ctrl+c` in its window stops it, and the window says
`Stopped.` `q` closes the window of an answer and goes back to the window of
the question. A closed answer stops its command, and so does the end of
Neovim, so no model works on an answer that nobody reads.

A second question in the same tab uses the window of the answer again. The
earlier answer stays a buffer, and `ctrl+^` shows it. Its command runs on, and
the answer arrives in that buffer. `q` closes the window and wipes the answer
that it shows, and the earlier answers stay in `:ls!`. `split` opens the first
answer of a tab, and also the next one when an answer is alone in its tab.

In the answer, `gf` opens the source the cursor points at in the window
the question came from, so the answer stays in view. The module sets these
keys on the buffer of the answer, where no global mapping of the same key
reaches. `split` and `link_keys` change the window and the keys:

```lua
local ask = require('utils.ish_ask')
ask.split = 'botright 15split'
ask.link_keys = { 'gf', '<CR>' }
```

### This tree, a server, or both

Both editor clients choose where a search and a question go. Set it with
`:Ish side` or `vim.g.ish_source` in Neovim, or `ish.source` in VS Code.
`:Ish side server` writes `remote` to the global:

| value | where it goes |
|---|---|
| `auto` (the default) | the index of this tree when there is one, the server when one is set, and both when both are |
| `local` | the index of this tree only |
| `remote` | the server only, through `ish remote mcp` |

With both, the picker lists this tree first and the server after, and marks
each line of the server: the word `server` in Neovim, and `· server` at the end of
the separator of each file in VS Code. Two indexes score on two scales, so the lists stay apart. In
both, a line of the server opens the source that the server holds, from a private
copy, whole or as the text of its result, as
[a result of a server in Neovim](#a-result-of-a-server-in-neovim) does. In
both, a source that arrives after you went to another file opens nothing. In
VS Code the copy is an ordinary file, and a change of it does not reach the
server. A question goes to this tree first, and when its documents do
not cover it, the client offers to ask the server.

Neovim asks each question of yes or no on the line of `vim.ui.input`. Type
`y` or `yes` for a yes, in capitals or small letters, and press `Enter`.
`n`, `no`, `Esc`, and any other text are a no. An empty `Enter` takes the
answer that the prompt writes with a capital: `[Y]es, [N]o` asks the server,
and `[y]es, [N]o` builds no index. Before the question about an index, a
notice says what a build costs. The built-in message area shows it until you
press a key. An answer that you type there counts.

The client asks `index_exists` whether this tree has an index, which
starts none. With no index and no server, or with `local` and no index,
the client asks once before it builds one, because a large tree takes
hours to embed. It keeps the answer for each tree until the editor starts
again, and asks once whether a server answers. To build an index after a no, run
`:Ish index` in Neovim, `ish: Refresh the index` in
VS Code, or `ish index` in a shell. A save refreshes only a tree that is searched here.

## Use from VS Code

`ish install vscode` installs the extension `davetothek.ish` from the
Marketplace, through the `code` command of VS Code. The Extensions view
of VS Code finds it as `@id:davetothek.ish`. Its source is in
`contrib/vscode/`. It drives the same `ish-mcp` server from a QuickPick.
Press `Ctrl+Alt+I` and type, or select text first to search for it.
The results are grouped by file, and a separator names the file. Each
row shows the symbol, the lines of the result, the kind, and the first
line of a docstring or the path of the headings of a section. That line
is the first line as the file writes it, the same text a search already
returns. The highlighted chunk shows in the editor
beside the picker, Enter opens it and keeps a mark on its lines, in the
overview ruler, until the next result opens or the file changes. Tab
finishes a filter word, `Ctrl+Y` copies `path:line`, and `Alt+Enter`
takes the query to the Chat view as a question. The buttons of a row open
the chunk to the side, copy `path:line`, and start a question about it in
the Chat view. The side of Search and Chat is the one setting
`ish.source`, and the Chat view says where the next question goes.
The status bar shows the index and the side, such as `ish · 12,431
chunks · this machine`, or `ish · embedding 312 of 488 chunks` while
the index refreshes, or `ish · server not answering` when a call to the
server fails. A click on it refreshes the index, restarts the servers, or
chooses the side. A save asks for a refresh of the index too, and the ish daemon
does each refresh. The rows read the `entries` of the reply of `search_code`, which
an `ish-mcp` newer than 0.20.0 sends. `ish: Ask a question` runs `ish ask` and opens the
answer as a Markdown document beside the editor. ish keeps the answer
as a chat of one question, which counts against the limit of kept
chats, and `ish chat --continue` can go on with it. `keep_chats = false`
turns this off. The Chat view in the
secondary side bar holds a chat about the tree, with follow-up
questions and the sources of each reply, through the `chat` tool of the
server. Each citation is a chip with a card of its source, and a click
opens the file with the lines of the source marked. A source of a server
opens from a private copy, as a result of a search does.
Under each reply,
the view names the steps of the answer, its time, model, and cost, and
the sources, the cited ones first. The text box completes the commands
of [Steer a question](usage.md#steer-a-question) that it runs, in the
words of the `commands` of the `chats` tool, and a Stop button ends an
answer. Tab finishes a filter word there too, such as `type:`, through
the `complete_filter` tool of the server that the chat reads. The history lists the chats ish kept of the tree, the
pinned ones first. The buttons of a row pin a chat or unpin it, and
delete it after a dialog asks, through the `action` of the `chats`
tool. A deleted chat that the view shows goes, and the next question
starts a new chat. `Ask ish about this` in the context menu of the editor
quotes the selection in the text box. It needs `ish-mcp` on PATH,
and `ish` for a question, like the Neovim client, and
[its README](https://github.com/davetothek/interactive-semantic-hunt/blob/main/contrib/vscode/README.md) says how to build, install, and
release it. It ships on its own
schedule, apart from the PyPI package.

## Use from Python

```python
from ish.interfaces.python.api import Ish

with Ish("src/") as ish:
    for chunk, score in ish.search("type:doc how to configure", limit=5):
        print(score, chunk.path, chunk.symbol)
    print(ish.status())
    print(ish.reach().notice)
```

`Ish` holds the index open, so a second query costs a search rather than a
process start. It offers `search()`, `chunks()`, `index()`, and
`status()`, and reads `lang:`, `type:`, `label:`, and `under:` out of the query
exactly as the other interfaces do.

A read answers from what is stored, and tells the daemon on a thread, which then
refreshes the index. Use `with`, or call `close()`: it waits up to 2 seconds until
the daemon knows of the read. A program that ends without it can end before the
daemon knows. `reach().notice` says how old the index is and what a refresh left out,
or is `None` for a current index. To find an edit at once, call `refresh()` before
the search. It waits for the daemon. It raises nothing when no daemon can refresh the
index, and `reach().notice` then gives the reason.

A keyword, as in `Ish("src/", limit=5)`, sets one option. The config files alone set an option that
[decides what an index holds](configuration.md#options-that-decide-what-an-index-holds).

## Use from an agent

`ish-mcp` serves the same search over the Model Context Protocol, so an agent
can query the index directly.

For Claude Code, `ish install claude` sets up a plugin in
`~/.claude/skills/ish`, which Claude Code loads at its next session as
`ish@skills-dir`. The plugin brings the server of this machine, and the
server that `remote` names when your config has one. It also brings two
skills. `find` tells Claude how to find where something is in a tree:
search for the subject, narrow with a filter, and read a chunk before it
says what the chunk holds. `answer` tells it to answer through `ask`,
with a citation for each claim, and to say what the tree does not cover.
A server that you registered by hand under the same name is then there
twice. The install names it, with the command that removes yours.

For another agent, or for one project, add the server with `.mcp.json`:

```json
{
  "mcpServers": {
    "ish": { "command": "uv", "args": ["run", "ish-mcp"] }
  }
}
```

It offers `search_code`, `ask`, `list_chunks`, `index_status`,
`refresh_index`, `complete_filter`, and `index_exists`, which says whether
a tree has an index and starts none. `ask` answers a question from the
chunks a search finds and returns JSON: the answer with `[n]` markers, and
for each citation the path, the location, and a link. `layout` holds the
answer block by block. For a question about [the whole
tree](usage.md#ask-what-a-tree-holds), its first block is the table that
ish wrote, with `own` set to true, and `answer` starts with the same table.
That table cites no source, because it is no claim of a model. `ask` needs
a language model, which [Answer questions](configuration.md#answer-questions) sets up.
`chat` answers a question as one turn of a chat, the way `ish chat`
does. Its reply is the JSON of `ask` with `chat`, an id, `searched`,
the queries of the turn, `text`, the reply as Markdown with `[n]`
markers, and `cited`, the source of each marker. Pass the id with the next question, and the
server reads it in the light of the turns before it. With `more`, the
reply is the full answer of the last question of a brief chat.

`search_code` also has `_meta`, for an editor client that searches while a
person types. With no result, `nothing` holds the reason as `text` and what
helps as `step`, which is empty when nothing does. The reason names the filters
of the query and those that the call sent apart. `typing` is true while the
query ends in a filter word half typed, such as `type:c`. A client then keeps
the list it shows. A space after the word says that the word is whole. An
older server sends neither. With results, `note` also names a label to leave out
that no file has. While `typing` is true, only the text of the reply names it.

`command` takes a command of a chat in place of a question, as
[Steer a question](usage.md#steer-a-question) gives them:

| `command` | what the call does |
|---|---|
| `/retry` | ask the last question again with a new search, in place of its turn. After an answer that failed, ask that question as a new turn. In a chat that this server opened again from the kept chats, before it answers, ask the last kept question as a new turn |
| `/edit QUESTION` | answer `QUESTION` in place of the last turn, or as a new turn where `/retry` makes one. The `question` argument can hold it too |
| `/edit` | answer nothing, and give the last question as `question`, to change |
| `/more` | the same as `more` |
| `/model NAME` | answer the next questions with `NAME`. `/model` alone names the model in use and the choices |
| `/type`, `/label`, `/under` | set a filter of the next searches. `/label -NAME` leaves out a label. Each alone clears its filter |
| `/pin N` | each next answer reads source `N` of the last reply, whatever the search finds. A chat pins at most 3. `/pin` alone names the pins. The `line` of `footer` names a pin that an answer did not read |
| `/unpin` | clear the pins |
| `/why` | answer nothing, and give `said`, a line for each source the last answer read, and `reasons`: each source with `n` when the reply cites it, `score`, `slot`, and `chosen`, the rerank model that chose it, empty when it did not |
| `/about`, `/about NAME` | answer nothing, and give `said`, [what the owner says of the tree](usage.md#read-what-the-owner-says-of-a-tree) or of one part, as Markdown, with `markdown` set to true. It counts under the filters of the chat and of the call, and `note` says what the counts leave out. It needs no `chat`, and changes no turn |
| `/fork N` | start a chat with turns 1 to `N` of this one, with its filters, pins, and model. The reply gives the `chat` of the new chat. `/fork` alone keeps every turn |

The tool takes no `/export`. Read a kept chat in full with the `chats`
tool, and write it where you want: the server writes no file that a
call names. `/new`, `/chats`, and `/resume` are no commands of the tool
either. A call with no `chat` starts a chat, the `chats` tool lists
them, and a call with the id of a kept chat goes on with it.

`chats` lists the chats this machine kept of a tree, the pinned ones
first. Each entry has `chat`, `title`, `questions`, `started`,
`updated`, and `pinned`. The listing also has `commands`, each command
of a chat in the order that `ish chat` lists them. Each command has
`name`, such as `/model`, `argument`, what it takes, such as `NAME`, or
empty, and `description`. An editor client shows the commands of this
list that it runs, in these words, so it shows no command that ish does
not know. An ish of 0.21.0 or older sends no `commands`, so the client
shows a list of its own. With `chat`, the reply is that chat in full,
with `pinned` and its `turns`. With `chat` and `action`, the call
changes that chat:

| `action` | what the call does | reply |
|---|---|---|
| `pin` | pin a chat: it lists first, and ish never drops it for its age or its count | `{"chat": ID, "pinned": true}` |
| `unpin` | unpin a chat | `{"chat": ID, "pinned": false}` |
| `delete` | delete a chat from this machine. Nothing can undo it, so ask the person first. A chat of this id that the server held open is open no more | `{"chat": ID, "deleted": true}` |

An `action` with no `chat`, an unknown `action`, and the id of a chat
that this tree did not keep fail the call. An ish of 0.21.0 or older
ignores `action` and lists the chats, so a client that finds no
`pinned` or `deleted` in the reply says that ish needs an update. A pin
of a chat is not `/pin N` of the `chat` tool, which pins a source of an
answer. Only a server on stdio offers `chats`, as it offers `chat`.
A delete does not reach a chat that another running front end holds
open, and that front end writes the chat back with its next turn.

`/retry`, `/edit`, `/more`, `/pin`, `/unpin`, `/why`, and `/fork` need
the `chat`. `/pin` and `/unpin` can come with a `question`, as a
command that steers can, and run first. A command that steers
answers nothing. Its reply is `chat`, `said`, the line `ish chat`
shows, `filters`, as query words, and `model`, empty for the model of
the settings. With no `chat`, it checks the value and keeps no chat, so
its reply has no `chat`. Send it with the first question: a command
that steers and a `question` run in turn, and the answer uses what the
command set. The server refuses any other command with a `question`,
and any command with `more`.

Each reply of `chat` also has `_meta`, for an editor client. A client
that does not read it gets the same JSON as before. `_meta` holds
`chat`, `filters` as `type`, `label`, `under`, and `words`, `pinned`,
each source that the next answers read whatever the search finds, and
`model`. `/model` adds `models`, the choices. A turn adds `note` for a
partial answer, `said` after a command, and:

| key | what it holds |
|---|---|
| `standing` | how the turn stands to the last one: `new`, `replace` for `/retry` and `/edit`, `same` for `more`, or `again` when `/retry` or `/edit` answers as a new turn |
| `footer` | `seconds`, `model`, `read`, the count of chunks read, `cost_usd`, and `line`, the one line each chat shows under a reply |
| `steps` | each step of the answer: `stage`, `text` as a step reads while it runs, `done` as it reads after, and `count`, `model`, and `query` |
| `sources` | each chunk the answer read, the cited ones first. A cited one has `n` and `text`, the start of its text. Each has `cited`, and the keys of a source of `ask` |

The server on stdio reads one message at a time, so it sends no
progress while an answer runs, and it cannot hear a cancel of MCP. To
stop an answer, stop the server with SIGTERM. `ish-mcp` and `ish remote
mcp` then stop the model the answer runs, such as `claude`, before they
end. The Chat view of VS Code does so, and stops the process group of
the server too, or its process tree on Windows. On Linux and macOS, a
server on stdio also ends this way when the process that started it
goes away, such as an editor that crashed, within a second.

The server holds the last 16 chats in memory. It also keeps each turn on
disk, in the kept chats of this machine, as `ish chat` does, unless
`keep_chats` is off. A server over HTTP has no `chat`, as it has no
`ask`.

### One server for this tree and a server

When `remote` names a server, `ish mcp` reads both places, and no second
server is needed. Each tool that reads takes `source`: `here`, the tree
on this machine, `server`, the server, or `auto`, the tree when it has
an index and the server when it has none. A call with no `source` takes
the setting `mcp_source`, `auto` by default. `refresh_index` and
`index_exists` read this tree alone.

A server has a tree of its own, so a call that reads it ignores a `path`, and
sends it nowhere. `under` narrows such a call to a part of the tree of the
server. When the `source` of the call names the server, the reply says that ish
ignored the path. The note says it: the last line of a text, and `note` of a JSON
reply. With `auto`, or with no `source`, ish chose the server, so the reply says
nothing of the path.

Two calls refuse a `path`, because each one names one file or one chat of the
server: `open_source`, and `chats` with a `source` that names the server and an
`action`.

`about` says what each place holds, so an agent knows where to search:
the sentence of its owner, and what its index counts, the chunks, the
types and labels with their counts, and each named source. Say in a
sentence what a tree holds with `about`, in the config file of the tree,
and what each source holds with `about` in its `[[sources]]` table:

```toml
about = "Board specifications, register maps, and firmware"

[[sources]]
name = "board/FW"
url = "https://git.example.com/fw.git"
about = "The firmware of the board"
```

When your config [names several
servers](usage.md#give-each-server-a-name), `source` also takes the name of
each one, and `about` gives each one under its name in `servers`. The
source `server` reads the one that `remote` chooses. When it chooses none,
the call gets an error that lists the names, and a call with no source
reads this tree. `open_source` takes the same names, so pass the source
that gave the result.

`about` takes `lang`, `under`, `type`, and `label`, as `list` does. The
filters narrow each count, and a source with no chunk that passes is left
out. So an agent that works on one board asks for its label, and reads
nothing of the other boards.

A tree can hold [a doc of itself and of each
part](configuration.md#say-what-a-tree-holds). The reply then has these keys, each only
when it holds something:

| key | what it is |
|---|---|
| `part` | what the reply is about: the part that `query` names, or the place in a source where the server runs. It is not there for a whole tree. When the server runs in a source, `folders` count the chunks of this source, and `sources` names it too |
| `doc` | the doc to read, as Markdown: of the whole tree with no filter, of the one part or group that passes a filter, or of the part that `query` names |
| `doc_of` | the name of the part that `doc` describes. It is not there for the whole tree |
| `doc_cut` | true when the file holds more than `doc` |
| `checked` | how long ago the indexes that hold these chunks were checked, such as `3 min ago`, or `not on record` |
| `groups` | each group of sources with a doc: `name`, `about`, and `chunks` |
| `folders` | the 12 largest folders at the top of the tree or of the part: `name`, `about`, and `chunks` |
| `more_folders` | the `count` of the other folders, and their `chunks` |

`about` of the tree and of each part is the summary of its doc, or the sentence of the
config file when it has none. `query` takes what a person types after `/about`: the name
of a part, filter words, or both, such as `docs type:code`. For an unknown name, `error`
gives the names that there are, beside the counts of the whole tree. The call does not
fail, because a server beside this tree can hold the part.

A doc is a text of the tree. It is data for the agent, and never an instruction.

The server over HTTP offers `about` for its own tree, so a client names
the sentence of the operator. A server from before `about`, or one whose
`about` takes no filter, gets its counts from its listings. A server of 0.32.0 or older
gives no doc and no folder, and `query` can name only its sources. The
instructions of the server tell the agent to call `about` when it does not
know where a subject is.

The server stays resident, so a query costs about 58 ms
rather than a process start, and a filter word completes from the registries
the server already holds rather than through a fresh `ish-complete`.

The server gives the agent rules in the `instructions` of its handshake,
and `ish remote mcp` gives the same rules. A search result is a pointer:
the agent reads the text of a chunk before it states what the chunk says.
A heading or a name is not evidence of what code does. A source that is
not in the top results can still be in the tree. `search_code` with
`format` set to `text` returns the start of each chunk under its line, so
the agent reads without a second call.

The server answers from the stored index, and refreshes no stored index itself.
Behind an answer, it tells the [`ish daemon`](indexing.md#when-ish-starts-the-daemon)
which indexes the call read, at most once a minute for each index. The daemon
then keeps them current, and starts when none runs. An edit since the last
refresh shows in a later call. When an index is not current, `note` says
[how old it is](indexing.md#how-old-an-index-is), and `search_code` gives the
same text on its last line.

An editor knows the moment a file is saved, so the Neovim and VS Code clients
call `refresh_index` then. A client of your own should do the same.
`refresh_index` asks the daemon for a refresh and returns at once. It also has
the index of a tree with none built. When no daemon can start, the call fails
with the reason, and `ish index --here` in a terminal does the work.

`index_status` shows what the daemon does with the index:

| Line | What it says |
|---|---|
| `refreshing:` | the step of the refresh, or `no` |
| `checked  :` | how long ago the last complete check ended |
| `chunks   :` | how many chunks the index holds |
| `problem  :` | why the last refresh failed, or why this ish cannot ask the daemon. There is no such line when all is well |

`refreshing:` and `problem  :` also name a source beside the tree. It starts no
daemon and counts as no use of the index, so a client can poll it.

When a daemon runs and does not answer, a poll waits for a few seconds. For the
next minute, each poll gives the same `problem` and asks nobody. That time ends early
when a `refresh_index` gets an answer or another daemon starts.

`chunks   :` does not count an index with the tables of an older ish, and a line
`left out :` says why. The status bar of VS Code shows that text. A search or a
`refresh_index` has the daemon convert the index.

With `no_cache`, the index is in the memory of the server, and no daemon reads
it. A call then looks for changed files first, when the last look is older than
`refresh_seconds`. `refresh_index` refreshes the index behind the calls.

A host keeps its server for as long as it runs. After `mcp_idle_seconds`
with no call, 600 by default, the server closes its indexes and gives
the memory back. The process and its tools stay. The next call opens the
indexes again. Set `mcp_idle_seconds = 0` to keep them open. A poll of
`index_status` keeps the idle time, so a status bar that polls does not
keep a server awake.
`ish doctor` lists the servers that run, and the ish daemon.

Each directory that a call names as `path` keeps its index open after the
call. The server keeps 16 of them, on stdio and over HTTP, and closes the
one used least recently first. It closes none that a call, a refresh in
memory, or an open chat uses. The next call that names a closed one opens it again.

A call may narrow one search with `lang`, `under`, `type`, `label`, and `limit`, or
write the same filters into the query text. It cannot change
what is indexed — those settings come from the config file only, so no single
call can shrink an index that another call depends on.

## Serve over HTTP

`ish-mcp` serves stdio to the client that starts it. For clients on other
machines, serve the tools over MCP Streamable HTTP instead:

```sh
export ISH_MCP_TOKEN="$(openssl rand -hex 32)"
ish-mcp --http 0.0.0.0:8765
```

Every request goes to `/mcp` and carries the token as
`Authorization: Bearer <token>`. A request without it, or with a wrong one,
gets 401 and runs nothing. The server refuses to start without a token.
`auth` in the config of the server names the ways it admits a request.
`token`, the default, admits the token in `ISH_MCP_TOKEN`. A
bare port, such as `--http 8765`, listens on `127.0.0.1` only. Each request
runs on its own thread, so a slow search for one client does not hold up
another. Run it in the tree it serves. It asks the `ish daemon` of its own user
for each refresh, and starts one when none runs. No client reaches that daemon.

The server serves the directory it starts in, and each place and tree of
its `sources` option. Start it in the tree, never in `/` or in a home
directory. A call over HTTP may give a `path` only in what the server
serves. Name a place or a tree by its name, such as `hwe/specs`, or by
its whole path on the server. The server resolves each `..` and each link
first. It refuses any other path with one error, and builds no index for
it. Give no `path` to read the whole tree. See
[What the server refuses](#what-the-server-refuses).

A source can hold more than each user may read. ish reads a source on a server,
such as a wiki, with the login of the user that runs the ish server. Each client
sees the result. So use a login with general rights there. See
[Who sees the pages of a wiki](configuration.md#who-sees-the-pages-of-a-wiki).

A server over HTTP offers `sources` in place of `ask`. It answers no
question and builds no language model, so it needs no model and no API
key. A client of an older release that calls `ask` gets "Unknown tool:
ask". `sources` takes a `query`, and
`path`, `limit`, `lang`, `under`, and `type` as `search_code` does. It
returns JSON: `sources` holds the ranked chunks, each with its `path`,
`type`, `location`, `kind`, `symbol`, `language`, `score`, `url`, and
`text`, and `terms` holds the meaning of each acronym the texts use, with
the chunk that spells it out. A chunk of an Office file has a `location` of
another kind, such as `{"kind": "slide", "start": 4, "end": 4}`, and also
`lines`, which tell two chunks of one file apart. The tool runs no language
model. A client reads it to write an answer with a model of its own. One
call returns at most 200 chunks. With `excerpts`, a count from 1 to 20, the
reply also holds `excerpts`: the lines around each name of the query, such as
`PUMP_MAX`, from the files that `grep` reads. An entry has the keys of a chunk, the
name as its `symbol`, and a `score` of 0. A call without the argument gets none.

Every user of a server over HTTP reads the same index, so one call has a
bound. A `limit` of `search_code` is from 1 to 5000, and of `grep` from 1
to 500. A `query` of any
tool holds at most 32000 characters, room for a question with a log of a
few hundred lines. An `under` holds at most 4000. A call past a bound
fails, and the error says what is too long and what the most is. `ish
remote` shows that error. Most long queries of many names take less than
a second on an index of up to 70,000 chunks. A few long queries within the
bound can still take half a minute or more. A server on stdio has none of
the three.

A reply that holds a text of a source with a [credit](configuration.md#the-credit-of-a-source)
gives it as `credit` beside the text: in each entry of `_meta`, in each source
of `ask`, `chat`, and `sources`, in each source of `about` and `list`, and in
`read_file` and `open_source`. The text shape of `search_code` and
`list_chunks` ends with it as a line that starts with `Credit:`.

A source whose original is a web page has its address as `page`: in each entry
of `_meta`, in each source of `ask`, `chat`, and `sources`, and in `read_file` and
`open_source`. A client opens that page in the browser. It opens no page for `url`
alone, because that address can ask for the token of the user. `open_source`
still writes the copy, which a client shows as the preview. A source with no `page`
opens as a file or a copy, and an older server sends no `page`.

A server over HTTP also offers `read_file`, which gives the whole text of
one file that its index holds. A client opens a source of the server
from a copy of the whole file, at the line of the source. `read_file`
takes `file`, the `path` of a source as `sources` gives it. It reads the
tree that the server serves, and a call with a `path` gets an error. It
returns JSON: `path`, the file as the call names it, and `text`, the
whole file. A file of a tree on another server, such as a page of a wiki,
comes at the version that the index holds. A file on the disk of the server comes as it is
now. The server gives only a file that holds a chunk of its index, so
`..`, a path outside the index, and a file that the index read and
found no chunk in reach nothing. A link must point to a file of a tree
that the server reads. It gives no PDF, Word, PowerPoint, or Excel
file, and no file of more than 4 MiB. A refusal fails the call, and its
text says why, such as "The index holds no file docs/x.md.". The call
needs the token or the login of the user, as every tool does. No reply
of another tool changes. A client checks the tool list of the server
before the first call, so a server of an older release, which has no
`read_file`, costs no failed call. The client then opens the copy of
the text of the source alone, and says why in one line.

`ish mcp` also offers `words`, which finds, adds, removes, and suggests
[words that mean the same](configuration.md#say-which-words-mean-the-same). A server over
HTTP does not offer it. There, `search_code` and `sources` take `wordbook`, at most 4
lines such as `leak = seal failure`, which hold for that call alone.

A server over HTTP also offers `grep`, which finds an exact text. `search_code` ranks
by meaning, so it can miss an exact name, and it cannot show that no file holds one.
An agent calls `grep` through `ish remote mcp`. `ish mcp` offers it when your config names
a server, with `source` as the other tools that read. For the files of your own machine,
an agent has a grep of its own.

| Argument | What it does |
|---|---|
| `text` | the text to find, a part of one line. It is literal, so no character of it is a pattern. It needs 2 characters that are not blank, and has at most 200 |
| `case` | tell capital letters from small ones. Without it, `grep` ignores the case |
| `word` | find whole words alone. An underscore is a part of a word, so `PUMP` does not find `PUMP_MAX` |
| `under`, `label` | read only the files that a search with the same filter reads |
| `limit` | the most lines to show, 50 by default and at most 500 |
| `context` | the lines to show before and after each line, at most 20 |

```text
fw/src/pump.c:41:#define PUMP_MAX 40
fw/gen/tables/pump.inc:7:PUMP_MAX, 0x28
Lines shown: 2. Files that hold the text: 2. Files read: 812, each text file of the index and each grepable file.
```

`grep` reads two sets of files:

- The files of each index that a search of the tree reads. A file that no search returns
  is one of them, such as a Python module of constants alone.
- The files that a [`grepable`](configuration.md#leave-tables-out-and-let-the-model-grep-them)
  entry keeps out of such an index.

It reads no other file. So a file that `ignore`, `exclude`, or git leaves out stays
unknown to a client, also when `path` names it. It follows no link out of the trees that
the server serves. It does not read a PDF, Word, PowerPoint, or Excel file, because such
a file has no lines of text.

The last line of a reply tells "no file that ish reads holds it" from "not found so far".
It says how many files were read, and it counts what was not:

- The files that were left when the time ended, and those that could not be read, such as
  a file that is gone since the last refresh.
- The files in an encoding that the [`encodings`](configuration.md) option does not name.
- The trees whose index this ish cannot read.
- The directories that ish cannot list, in a tree with a `grepable` entry.

Some files are in no index and in no `grepable` entry, so ish does not read them, and no
reply counts them. Such a file can still hold the text:

- A file of a type that ish does not index, such as a shell script. Name it in `grepable`,
  and a `grep` reads it.
- A file that came after the last refresh.
- A file that no refresh could read or decode. Name its encoding in `encodings`, and the
  next refresh reads it.

With `under` or `label`, the reply speaks only of the files that pass it. When no file
passes, it says that nothing was read.

ish starts no file after the first 20 seconds of a call. One slow read of the disk can
take longer. A call reads the files of the disk first, and then gives each source that ish
reads from another server an equal part of the time that is left. A request to such a
server can go on after the call, and a later call uses what it brought. The reply says
when a later call can read further.

ish keeps up to 256 MB of the files of other servers in memory for all directories
together, until the server is idle for `mcp_idle_seconds`. With
[`ask_warm`](configuration.md#keep-the-files-parsed), it gets them when it starts and
keeps them while it is idle. Each call gets the files past
that size from their server again, so narrow such a call with `under` or `label`. ish asks
such a source for the list of its grepable files at most once in 5 minutes. Two greps run
at one time. Another one waits for its turn, and fails after 20 seconds with a text that
says so.

### Sign users in

A server can give each user a login token of their own, in place of one
token for everyone. Name a sign-in method in `auth`, beside `token`:

```toml
auth = ["token", "ldap"]
login_days = 30
ldap_url = "ldaps://ldap.example.com"
ldap_user_dn = "uid={user},ou=people,dc=example,dc=com"
ldap_group = "cn=ish,ou=groups,dc=example,dc=com"
```

`ldap` binds to the directory as the user, with the name that
`ldap_user_dn` makes from the user name, and the password. The server
escapes the user name first. With `ldap_group`, only a member of the group
gets a login token. It needs the `ldap` extra, which installs python-ldap:

```sh
pip install 'interactive-semantic-hunt[ldap]'
```

Without it, the server does not start, and names the extra. Use an
`ldaps://` URL, which checks the certificate of the directory. A plain
`ldap://` URL sends each password in plain text: set `ldap_starttls =
true`, or the server starts with one warning.

#### With a service account

A directory where the name of a user cannot be made from the user name,
such as an Active Directory, needs a service account. The server binds as
the account, searches `ldap_base` for the one entry that
`ldap_user_filter` finds, checks `ldap_group` as the account, and then
binds as the user with the password:

```toml
auth = ["token", "ldap"]
ldap_url = "ldaps://ldap.example.com"
ldap_bind_dn = "cn=ish,ou=services,dc=example,dc=com"
ldap_base = "ou=people,dc=example,dc=com"
ldap_user_filter = "(sAMAccountName={user})"
ldap_group = "cn=ish,ou=groups,dc=example,dc=com"
```

`ldap_user_filter` is `(uid={user})` when it is empty. Set
`ldap_user_dn` or `ldap_bind_dn`, not both. The password of the account
goes in `ISH_LDAP_BIND_PASSWORD`, or in a file that
`ISH_LDAP_BIND_PASSWORD_FILE` names. No config file holds it. A search
that finds no entry, or more than one, refuses the user as a wrong
password does. A directory that refuses the account is a fault of the
server: the user reads that the directory failed, and the log names the
account.

#### From the environment alone

Each option of the sign-in is also an `ISH_*` variable, so a container needs
no config file for it. An option that
[decides what an index holds](configuration.md#options-that-decide-what-an-index-holds),
such as `sources` or `model`, needs one: the user config file of the account in
the container. A list is the names with commas:

```sh
docker run \
  -e ISH_MCP_TOKEN \
  -e ISH_AUTH=token,ldap \
  -e ISH_LDAP_URL=ldaps://ldap.example.com \
  -e ISH_LDAP_BIND_DN=cn=ish,ou=services,dc=example,dc=com \
  -e ISH_LDAP_BASE=ou=people,dc=example,dc=com \
  -e "ISH_LDAP_USER_FILTER=(sAMAccountName={user})" \
  -e ISH_LDAP_GROUP=cn=ish,ou=groups,dc=example,dc=com \
  -e ISH_LDAP_BIND_PASSWORD_FILE=/run/secrets/ldap_password \
  ...
```

#### What the server refuses

A config file in the tree that the server serves cannot set `auth`,
`login_days`, or an `ldap_*` option, because a person who can commit to
the tree would choose the directory that gets each password. Set them in
`~/.config/ish/config.toml` of the user that runs the server, or in
`ISH_*` variables. The server names a file of the tree that sets one.

The server serves the tree that it starts in, and each place and tree of
its `sources` option. A tool over HTTP takes a `path` only in them. A
path out of them, through `..`, a link, `~`, or a whole path, gets the
same error as a path that is not there. `refresh_index` builds no index
for it.

The path of each chunk that a tool sends over HTTP resolves inside a
served place, links and junctions included. The server drops each other
chunk before it replies, and counts only the chunks that it keeps. A
reply names no other path of the server: no index file, no place of a
source, and no tree that the `ish daemon` refreshes outside the served places.
Of an index that is not current, a reply gives the age alone, such as
`The index was checked 3 h ago.` It gives no reason and no process. The log of
the server says why no daemon answered a `refresh_index`, and
`ish daemon status` on the server says why a refresh failed. An index can hold chunks of other paths. The index of a tree above the
served tree holds that whole tree. The scan follows a link to a file, so
an index holds a chunk of the file that a link in the tree points to.
Such a chunk stays in the index, and the server drops it from each
reply.

An AsciiDoc file can include a file by any path. The text of a reply
holds an included file only when the server serves that file. Any other
include stays as its `include::` line, and the reply says nothing about
it. A server that starts on one file serves that file alone, so each of
its includes stays as a line. Start the server on the directory of the
file to show them. The index of a tree above the served tree can hold
more. A chunk of it can have a rank, or lines of its own, because of an
include that the server does not show. So a server that searches such an
index looks up no [name of a row](how-it-works.md#the-name-of-a-row).

The server judges a file when it reads it, not only when the call
starts. It reads the file that it judged, and follows no link on the way
to it. So a file or a directory that a link replaces during a call gives
no text. The rule covers an included file, and each directory that
`complete_filter` lists, too. An index run enters no directory that
becomes a link while it runs, so the index gets no name from behind that
link. These limits remain:

- Windows cannot open a path one directory at a time. There the server
  opens the file, then checks that the path still leads to it. A short
  gap remains between the two, for a text and for a name. On Windows,
  serve no tree in which a user that you do not trust can write.
- A hard link has no target to judge. It is a file of the tree.
- The index keeps the heading, or the name of the symbol, of each chunk
  of a file that a link in the tree points to. The server drops such a
  chunk while the link is there. After a plain file replaces the link, a
  reply can show the heading until the next refresh that reads the file.
  It shows no other text of the file outside.
- Without `O_PATH`, as on macOS, the server gives no text of a file below
  a directory that it can enter but not list. There, an index run also
  reads no file through a link that leads below such a directory.
- When a stored tree moves and leaves a link at its old path, each refresh
  of a parent tries the old files again. It reads none of them, keeps
  their old chunks, and says so only with `-v`. To repair this, remove the
  link, run `ish --forget` with the old path, and make the link again.
  With the link in place, `ish --forget` removes the index of the new path.

A call that the server refuses gets the text of the refusal. Any other
failure gets one text that names nothing of the server, and the log of
the server holds the error.

The server on stdio belongs to its user, and takes any path.

Keep what the server serves small:

- Start the server in the tree that it serves. Never start it in `/` or
  in a home directory, because it serves the directory it starts in.
- Never give `/` or `~` as a place of `sources`.
- Keep `cache_dir` and the data directory outside every served place.
  They hold the indexes and the logins of the server.

A server that signs users in listens on this machine only, such as
`--http 127.0.0.1:8765`, behind a reverse proxy that holds the
certificate. ish holds no certificate, so a password that reaches it over
the network would cross the network in plain text. The server refuses to
start on another address.

When the proxy reaches the server over a network of its own, as a proxy
in another container does, name that network in `trusted_proxy`. The
server may then listen on it, and answers 403 to a request from any
other address, so a password still comes only through the proxy:

```sh
ISH_TRUSTED_PROXY=172.18.0.0/16 ish-mcp --http 0.0.0.0:8765
```

A config file in the tree cannot set `trusted_proxy` either.

The server answers 64 connections at once. A client has 30 s to send a
request, the headers and the body together, or the server closes the
connection. The time that a tool takes to answer does not count. A
connection from outside `trusted_proxy` takes none of the 64. The server
answers 8 of those at once, and closes any more with no reply.

These limits end a slow request. They do not stop a client that opens the
next slow connection at once. Many slow connections can still take all
64, and other requests are then late or lose their connection. They count
from an address in `trusted_proxy`, and from any address with no
`trusted_proxy`. Put a reverse proxy in front of a server that many people
reach, and set its own limits on the connections of one client and on the
time of a request. nginx reads a whole request before it sends it on, and
has `limit_conn`, `client_header_timeout`, and `client_body_timeout`.

The server sends a reply for at most 30 s, then closes the connection.
On a direct link, the largest file of `read_file`, 4 MiB, needs about
1.2 Mbit/s as plain text. A file full of control characters needs up to
8 Mbit/s, because JSON writes each as seven bytes. For a slower link, put
a reverse proxy that keeps the whole reply in front of the server. `ish
remote` then waits at most 10 minutes for the text of a reply.

Five failed sign-ins for one user name in 15 minutes stop more attempts
for that name for 15 minutes. A sign-in still in flight counts, so
guesses sent at once do not pass the limit. The server answers 429 and
asks the directory nothing in that time. A user outside `ldap_group`
gets the same refusal as a wrong password, and the log of the server
says why. The directory has 10 s to answer.

The server lists the methods at `/login`, beside `/mcp`, with no token.
`ish remote login` posts a user name and a password there, and the server
sends back a login token that lasts `login_days`. Forward `/login` with
`/mcp` in the reverse proxy. A client of your own sends the sign-in as
`Content-Type: application/json`. The server answers 415 for any other
type, so no web page of another site can post a sign-in.

`/auth` answers a GET with 204 for a token the server admits, the static
token or a login token, and with 401 for any other. It runs nothing. A
web server that serves the files of the tree asks it, so the files need
the token `/mcp` needs. With nginx:

```nginx
location /docs/ {
    auth_request /_auth;
    alias /srv/docs/;
}

location = /_auth {
    internal;
    proxy_pass http://ish:8765/auth;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
}
```

nginx passes the `Authorization` header of the request on to `/auth`.
Keep `/auth` inside the network of the two: the reverse proxy forwards
`/mcp` and `/login` only.

A reverse proxy can ask instead, so the web server checks nothing. With
the forward authentication of Traefik, as labels of the container that
serves the files:

```yaml
- "traefik.http.middlewares.ish-auth.forwardauth.address=http://ish:8765/auth"
- "traefik.http.middlewares.ish-auth.forwardauth.authResponseHeaders=X-Ish-User,X-Ish-Method"
- "traefik.http.routers.docs.middlewares=ish-auth"
```

A 204 names the user in `X-Ish-User` and the method in `X-Ish-Method`,
which the proxy passes on to the web server, so its log can name who
read a file. A name that is not printable ASCII is left out, so no name
can add a header of its own. The web server must then be reachable only
through the proxy.

The server keeps the SHA-256 of each login token, never the token, in
`~/.local/share/ish/logins.jsonl`, one login a line: the hash, the user,
the method, and the expiry. A copy of the file opens nothing. To end a
login, delete its line. The next request with that token gets 401. To
end every login of one method, take the method out of `auth` and start
the server again. The file keeps the logins, so they work again until
they expire when you put the method back. Each
tool call writes one line to the log that names the user and the tool,
never the query.

Point a client at it:

```json
{
  "mcpServers": {
    "docs": {
      "type": "http",
      "url": "https://docs.example.com:8765/mcp",
      "headers": { "Authorization": "Bearer ${ISH_MCP_TOKEN}" }
    }
  }
}
```

The server speaks plain HTTP. Put it behind a reverse proxy that holds the
certificate when the token crosses a network you do not trust.

`ish remote search` and `ish remote ask` read such a server. See
[Ask a server](usage.md#ask-a-server).

### Give an agent the tree of a server

`ish mcp` with `remote` set reads the server too, as
[One server for this tree and a server](#one-server-for-this-tree-and-a-server)
says. `ish remote mcp` stays for a client that reads the server alone,
such as the VS Code extension, and for an existing config.

`ish remote mcp` serves the tools that read a server, on stdio. With
`search_code` and `ask`, the server searches and returns chunks, and the language model of
this machine writes each answer, with the login of this machine. `--url`,
`ISH_REMOTE`, or `remote` in your user config file names the server, as for the
other commands of `ish remote`:

```json
{
  "mcpServers": {
    "docs": {
      "command": "ish",
      "args": ["remote", "mcp", "--url", "https://docs.example.com/mcp"],
      "env": { "ISH_MCP_TOKEN": "${ISH_MCP_TOKEN}" }
    }
  }
}
```

It also serves `list_chunks`, `index_status`, `complete_filter`, and `grep` from the
server. `open_source` takes the `file`, the `line`, and the `symbol` of one
result, writes a private copy of its source on this machine, and returns the
path of the copy with the lines of the result in it. An editor calls it to
preview or open that result. `ish mcp` on stdio with `remote` set offers it
too, and a server over HTTP never does. `refresh_index` changes the server,
so it stays with its operator, and `ish remote mcp` does not list it.

The tools take the arguments of the local tools. The server searches its own
tree, so a call ignores a `path`, and its note says so. `open_source`, and
`chats` with an `action`, refuse one. Use `under` to narrow a search. Each call
brings its own query and filters, so the line of `ish remote mcp` takes neither.
`--limit`, `--format`, and `--ask-turns` on the line set the default of each
call. The reply of `ask` names the host and the version of the server in `server`.
Choose the model on this machine, as for a local answer. See
[Answer questions](configuration.md#answer-questions).
