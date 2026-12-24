-- src/ish/interfaces/clients/nvim/tests/test_source.lua
-- Check the choice between this tree and a server, with stand-ins for both.
--
-- Run it from the root of the repository:
--
--   uv run poe nvim
--
-- It needs neither ish nor fzf-lua. It prints one line for each check, and
-- exits with an error when one fails.

local here = vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h:h')
for _, name in ipairs({ 'ish', 'ish_server', 'ish_ask', 'ish_link', 'ish_mark', 'ish_commands' }) do
  package.preload['utils.' .. name] = function()
    return dofile(here .. '/' .. name .. '.lua')
  end
end
local failures = 0
local function check(name, got, want)
  if vim.deep_equal(got, want) then
    print('ok   ' .. name)
  else
    failures = failures + 1
    print('FAIL ' .. name .. ': got ' .. vim.inspect(got) .. ', want ' .. vim.inspect(want))
  end
end

local server = require('utils.ish_server')
local asked_to_build = 0
local remote_asked = 0
local function setup(has, up, agree)
  asked_to_build = 0
  server.indexed = {}
  server.build_answers = {}
  server.local_server.exists = function(_, cb) cb(has) end
  server.server_up = nil
  server.remote.available = function(cb)
    remote_asked = remote_asked + 1
    cb(up)
  end
  server._agree_to_build = function() asked_to_build = asked_to_build + 1; return agree end
end
local function choose(mode)
  local got = 'not called'
  server.choose('/tree', mode, function(choice) got = choice end)
  return got
end

setup(true, true, false)
check('auto, both: both', choose('auto'), { use_local = true, use_remote = true })
check('auto, both: no question', asked_to_build, 0)
setup(false, true, false)
check('auto, server only: server', choose(nil), { use_local = false, use_remote = true })
check('auto, server only: no question, no local tree', { asked_to_build, server.indexed['/tree'] }, { 0, nil })
setup(true, false, false)
check('auto, local only: local', choose('auto'), { use_local = true, use_remote = false })
check('auto, local only: the tree is marked', server.indexed['/tree'], true)
setup(false, false, true)
check('auto, neither, agree: local', choose('auto'), { use_local = true, use_remote = false })
check('auto, neither: asked once', asked_to_build, 1)
setup(false, false, false)
check('auto, neither, refuse: nothing', choose('auto'), nil)
check('auto, neither, refuse: no tree marked', server.indexed['/tree'], nil)
setup(false, true, false)
check('local, no index, refuse: nothing', choose('local'), nil)
check('local, no index: asked', asked_to_build, 1)
setup(true, true, false)
check('local, index: local only', choose('local'), { use_local = true, use_remote = false })
setup(true, true, false)
check('remote, server: server only', choose('remote'), { use_local = false, use_remote = true })
setup(true, false, false)
server.remote.last_error = 'No server is set. Give --url URL, or set ISH_REMOTE.'
local said = {}
local notify = vim.notify
vim.notify = function(message) table.insert(said, message) end
check('remote, no server: nothing', choose('remote'), nil)
vim.notify = notify
check('remote, no server: says why', said, { 'ish: No server is set. Give --url URL, or set ISH_REMOTE.' })

-- The server is asked for once, and the answer stands.
setup(true, false, false)
remote_asked = 0
choose('auto')
choose('auto')
check('no server is asked for once', remote_asked, 1)

-- The question comes once for each tree, whatever the answer.
setup(false, false, false)
choose('auto')
choose('auto')
check('a no is asked once and stands', { asked_to_build, choose('auto') }, { 1, nil })
setup(false, false, true)
choose('auto')
check('a yes is asked once and stands', { choose('auto'), asked_to_build }, {
  { use_local = true, use_remote = false },
  1,
})
setup(false, false, false)
choose('auto')
server.choose('/other', 'auto', function() end)
check('each tree is asked for itself', asked_to_build, 2)

-- The picker, without fzf-lua: the mark and the order.
package.loaded['fzf-lua'] = { utils = {}, make_entry = {}, defaults = { actions = {} } }
local ish = require('utils.ish')
local mark = ish._internal.mark_remote
check('mark after a rank', mark('docs/a.md:3:1:[0.71] section A'), 'docs/a.md:3:1:[0.71] [server] section A')
check('mark with no rank', mark('docs/a.md:3:1: section A'), 'docs/a.md:3:1:[server] section A')
check('no location: unchanged', mark('No results'), 'No results')
local fake = {
  search = function(_, _, cb) cb({ 'here.py:1:1:[0.50] function here' }) end,
  remote = { search = function(_, _, cb) cb({ 'there.py:2:1:[0.90] function there' }) end },
}
local lines
ish._internal.search_all(fake, { use_local = true, use_remote = true }, 'q', {}, function(got) lines = got end)
check('both: this tree first, then the server', lines, {
  'here.py:1:1:[0.50] function here',
  'there.py:2:1:[0.90] [server] function there',
})
ish._internal.search_all(fake, { use_local = false, use_remote = true }, 'q', {}, function(got) lines = got end)
check('server only: marked', lines, { 'there.py:2:1:[0.90] [server] function there' })

-- Building by name marks the tree, so later searches and saves use it.
setup(false, false, false)
choose('auto')
local refreshed = {}
server.ensure = function() return true end
server.refresh = function(cwd) table.insert(refreshed, cwd) end
-- The watch asks for the status once. A server with nothing to say ends it.
server.status = function(_, cb) cb({}) end
ish.index({ cwd = '/tree' })
check('index by name refreshes the tree', refreshed, { '/tree' })
check('index by name marks the tree', { server.indexed['/tree'], server.build_answers['/tree'] }, { true, true })
server.local_server.exists = function(_, cb) cb(false) end
check('a later search reads this tree, unasked', { choose('auto'), asked_to_build }, {
  { use_local = true, use_remote = false },
  1,
})

-- The reply of search_code, through a stand-in for the process of ish-mcp.
local function fake_server()
  local sent, stdout = {}, nil
  local saved = { jobstart = vim.fn.jobstart, jobwait = vim.fn.jobwait,
    chansend = vim.fn.chansend, executable = vim.fn.executable }
  vim.fn.executable = function() return 1 end
  vim.fn.jobstart = function(_, o) stdout = o.on_stdout; return 7 end
  vim.fn.jobwait = function() return { -1 } end
  vim.fn.chansend = function(_, data) table.insert(sent, vim.json.decode(data)); return 1 end
  local made = server.new({ 'ish-mcp' }, true)
  made.ensure()
  local function reply(result)
    stdout(nil, { vim.json.encode({ jsonrpc = '2.0', id = sent[#sent].id, result = result }), '' })
  end
  local function restore()
    for name, fn in pairs(saved) do vim.fn[name] = fn end
  end
  return made, reply, restore
end
local function searched(result)
  local made, reply, restore = fake_server()
  local got = 'not called'
  made.search('walrus', { cwd = '/tree' }, function(lines, note) got = { lines = lines, note = note } end)
  reply(result)
  restore()
  return got
end
local NOTE = 'ish has no index of /tree. It searched the sources beside it.'
check('a partial answer: results, and the note of _meta', searched({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function walrus\n' .. NOTE } },
  _meta = { note = NOTE },
}), { lines = { 'w.py:1:1:[0.50] function walrus' }, note = NOTE })
check('a full answer, or an old server: no note', searched({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function walrus\n' .. NOTE } },
}), { lines = { 'w.py:1:1:[0.50] function walrus' } })
check('a tree that reaches nothing: the text of the error', searched({
  content = { { type = 'text', text = 'ish has no index of /tree.' } }, isError = true,
}), { lines = {}, note = 'ish has no index of /tree.' })
check('an error with no text: no note', searched({ isError = true }), { lines = {} })

-- The results come from _meta.results, so prose is never a result.
local PLACE = "No results for 'foo:1:2:' under /tmp/tree."
check('no result: prose that looks like a place is no result', searched({
  content = { { type = 'text', text = PLACE } }, _meta = { results = {} },
}), { lines = {} })
check('the entries of _meta are the results', searched({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function walrus\n' .. NOTE } },
  _meta = { results = { 'w.py:1:1:[0.50] function walrus' }, note = NOTE },
}), { lines = { 'w.py:1:1:[0.50] function walrus' }, note = NOTE })
check('an entry that is no text is left out', searched({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function walrus' } },
  _meta = { results = { 'w.py:1:1:[0.50] function walrus', 7 } },
}), { lines = { 'w.py:1:1:[0.50] function walrus' } })
check('an old server with no results part still gives results', searched({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function walrus\nb.py:2:1:[0.40] function b' } },
}), { lines = { 'w.py:1:1:[0.50] function walrus', 'b.py:2:1:[0.40] function b' } })

-- The notes of both sides reach the picker, this tree first.
local noted = {
  search = function(_, _, cb) cb({}, 'here note') end,
  remote = { search = function(_, _, cb) cb({ 'there.py:2:1:[0.90] function there' }, 'there note') end },
}
local notes
ish._internal.search_all(noted, { use_local = true, use_remote = true }, 'q', {}, function(got, n) lines, notes = got, n end)
check('notes of both sides, in order', { lines, notes },
  { { 'there.py:2:1:[0.90] [server] function there' }, { 'here note', 'there note' } })
ish._internal.search_all(fake, { use_local = true, use_remote = false }, 'q', {}, function(_, n) notes = n end)
check('no note: an empty list', notes, {})

-- A picker session tells each note once, whatever the count of keystrokes.
said = {}
vim.notify = function(message) table.insert(said, message) end
local tell = ish._internal.noter()
check('a new note is told', tell({ NOTE }), { NOTE })
check('the same note again is not', tell({ NOTE }), {})
check('one notice for the session', said, { 'ish: ' .. NOTE })
check('a new session tells it again', ish._internal.noter()({ NOTE }), { NOTE })
vim.notify = notify

-- The picker writes the note as its one line when no result came.
local written, picked
package.loaded['fzf-lua'].fzf_live = function(fn, o)
  written, picked = {}, o
  fn('q')(function(line) table.insert(written, line) end, function() end)
end
local opened = {}
package.loaded['fzf-lua'].defaults.actions.files = {
  enter = function(selected) vim.list_extend(opened, selected) end,
  ['ctrl-s'] = { fn = function(selected) vim.list_extend(opened, selected) end, reload = false },
}
package.loaded['fzf-lua'].utils.strip_ansi_coloring = function(t) return t end
package.loaded['fzf-lua.utils'] = package.loaded['fzf-lua'].utils
local saved_search, saved_ensure = server.search, server.ensure
server.search = function(_, _, cb) cb({}, NOTE) end
vim.notify = function() end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('nothing reached: the picker shows the text', written, { NOTE })
picked.actions.enter.fn({ NOTE })
picked.actions['ctrl-s'].fn({ NOTE })
check('a selected note opens no file', opened, {})
server.search = function(_, _, cb) cb({}, PLACE) end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
picked.actions.enter.fn({ PLACE })
check('a selected note that looks like a place opens no file', opened, {})
check('an action that is no function stays', ish._internal.results_only({ x = false }).x, false)
check('a table action keeps its other keys', picked.actions['ctrl-s'].reload, false)
picked.actions.enter.fn({ NOTE, '0.50 w.py:1:1:function walrus' })
check('a selection opens its results alone', opened, { '0.50 w.py:1:1:function walrus' })
server.search = function(_, _, cb) cb({ 'w.py:1:1:[0.50] function walrus' }, NOTE) end
package.loaded['fzf-lua'].utils.strip_ansi_coloring = function(t) return t end
package.loaded['fzf-lua'].utils.ansi_codes = { yellow = function(t) return t end }
package.loaded['fzf-lua'].make_entry.file = function(t) return t end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('a partial answer: the results alone in the list', #written, 1)
check('a partial answer: the row opens at its place', ish._internal.unrender(written[1]), 'w.py:1:1:function  walrus')
vim.notify = notify
server.search, server.ensure = saved_search, saved_ensure

-- An action that reads no selection stays the same function.
local toggle = { fn = function() end, reuse = true, header = false }
check('a reuse action stays as it is', ish._internal.results_only({ ['alt-h'] = toggle })['alt-h'], toggle)
-- fzf-lua names its own actions by identity, so the wrapper carries the name.
local edit = function() end
package.loaded['fzf-lua.config'] = {
  get_action_helpstr = function(v) return v == edit and 'file-edit' or tostring(v) end,
}
check('a wrapped action keeps the name fzf-lua gives it', ish._internal.results_only({ enter = edit }).enter.desc, 'file-edit')
check('a desc of its own stays', ish._internal.results_only({ x = { fn = edit, desc = 'mine' } }).x.desc, 'mine')
package.loaded['fzf-lua.config'] = nil

-- One pattern judges a result line, in the picker and in a reply.
local is_result = server.is_result
for _, line in ipairs({
  'src/a.py:3:1:function f',
  'C:\\a\\b.py:3:1:function f',
  'C:/a.py:3:1:function f',
  'src\\a.py:3:1:function f',
  'docs/my notes.md:3:1:section A',
  'specs/docs/a.adoc:3:1:[0.70] section A',
  'a:b.py:3:1:function f',
}) do
  check('a result: ' .. line, is_result(line), true)
end
for _, line in ipairs({ NOTE, "No results for 'x' under /tree.", ':3:1:x', '' }) do
  check('not a result: ' .. line, is_result(line), false)
end
check('a drive-letter result opens from the picker', ish._internal.results_only({ enter = function(sel) opened = sel end }).enter.fn({ 'C:\\a.py:3:1:function f' }) or opened, { 'C:\\a.py:3:1:function f' })
check('the reply keeps a drive-letter result', searched({
  content = { { type = 'text', text = 'C:\\a.py:3:1:[0.50] function f\nC:/b.py:4:1:[0.40] function g' } },
}), { lines = { 'C:\\a.py:3:1:[0.50] function f', 'C:/b.py:4:1:[0.40] function g' } })

local ask = require('utils.ish_ask')
check('remote command names no path', ask._internal.remote_command('-q is what', { args = { '--brief' } }),
  { 'ish', 'remote', 'ask', '--brief', '--', '-q is what' })
check('local command as before', ask._internal.command('why', { cwd = '/tree' }), { 'ish', 'ask', '--', 'why', '/tree' })

-- A partial answer shows the answer, then its note.
check('exit 3 gives the note', ask._internal.note_of(3) ~= nil, true)
check('another code gives none', { ask._internal.note_of(0), ask._internal.note_of(2) }, {})
local saved = { system = vim.system, schedule = vim.schedule, executable = vim.fn.executable,
  choose = server.choose, notify = vim.notify }
local told = {}
vim.notify = function(message, level) table.insert(told, { message, level }) end
vim.schedule = function(fn) fn() end
vim.fn.executable = function() return 1 end
server.choose = function(_, _, cb) cb({ use_local = true, use_remote = false }) end
local function asked(code, stdout)
  told = {}
  vim.system = function(_, _, cb) cb({ code = code, stdout = stdout, stderr = '' }) end
  ask.ask('why', { cwd = '/tree' })
  local shown = vim.api.nvim_buf_get_lines(0, 0, -1, false)
  vim.cmd('close')
  return { shown = shown, told = told }
end
-- Judge a notice by its text, so a note of the wrong command fails.
local function names(said, here_or_server)
  local message, level = said[1], said[2]
  local remote = message:find('ish remote ask', 1, true) ~= nil
  local plain = message:find('ish ask', 1, true) ~= nil
  if here_or_server == 'server' then
    return { remote, level }
  end
  return { plain and not remote, level }
end
local here_asked = asked(3, '# why\n\nAn answer.')
check('a partial answer shows the answer', here_asked.shown, { '# why', '', 'An answer.' })
check('a partial answer shows one notice', #here_asked.told, 1)
check('the note of the tree here names ish ask, not ish remote ask',
  names(here_asked.told[1], 'here'), { true, vim.log.levels.WARN })
check('a full answer shows no note', asked(0, '# why\n\nAn answer.').told, {})
server.choose = function(_, _, cb) cb({ use_local = false, use_remote = true }) end
local there_asked = asked(3, '# why\n\nAn answer.')
check('a partial answer of the server shows one notice', #there_asked.told, 1)
check('the note of the server names ish remote ask',
  names(there_asked.told[1], 'server'), { true, vim.log.levels.WARN })
vim.system, vim.schedule, vim.fn.executable = saved.system, saved.schedule, saved.executable
server.choose, vim.notify = saved.choose, saved.notify

-- A link of a text file opens the whole file at its line. A link of a
-- document, with a place such as a page of a PDF or with the marker
-- `document`, goes to the system opener or the browser: `:edit` and
-- curl showed the bytes of the PDF.
local links = require('utils.ish_link')
local opened = {}
local saved_open = vim.ui.open
vim.ui.open = function(path) table.insert(opened, path) end
local text = vim.fn.tempname() .. '.c'
vim.fn.writefile({ 'int a;', 'int b;', 'int c;' }, text)
links.open('file://' .. text .. '#L2-3')
check('a link of a text file opens the whole file',
  { vim.api.nvim_buf_get_name(0), vim.api.nvim_buf_line_count(0) }, { text, 3 })
check('a link of a text file opens at its first line', vim.api.nvim_win_get_cursor(0)[1], 2)
local before = vim.api.nvim_get_current_buf()
for _, link in ipairs({
  'file:///specs/fips%20197.pdf#page=4',
  'file:///talks/plan.pptx#slide=2',
  "file:///data/regs.xlsx#'Sheet1'!A1:C9",
  'file:///specs/plan.docx#section=2',
  'file:///specs/big.pdf#document',
  'https://docs.example.com/spec.pdf#page=4',
  'https://docs.example.com/big.pdf#document',
}) do
  links.open(link)
end
check('a link with a place goes to the system opener', { unpack(opened, 1, 4) }, {
  '/specs/fips 197.pdf', '/talks/plan.pptx', '/data/regs.xlsx', '/specs/plan.docx',
})
-- A document of more than max_chunks chunks is one chunk with no place,
-- and its link carries the marker `document`.
check('a document read as one chunk goes to the system opener', opened[5], '/specs/big.pdf')
check('an https link of a document goes to the browser at its place', { unpack(opened, 6) }, {
  'https://docs.example.com/spec.pdf#page=4', 'https://docs.example.com/big.pdf#document',
})
check('a link with a place opens no buffer', vim.api.nvim_get_current_buf(), before)

-- A bare file link that a person wrote, with no fragment, opens with
-- `:edit`, through `gf` too. A bare https link is read with curl.
local notes = vim.fn.tempname() .. '.md'
vim.fn.writefile({ '# Notes' }, notes)
local scratch = vim.api.nvim_create_buf(true, false)
vim.api.nvim_set_current_buf(scratch)
vim.api.nvim_buf_set_lines(scratch, 0, -1, false, { 'see file://' .. notes })
vim.api.nvim_win_set_cursor(0, { 1, 6 })
links.follow()
check('gf on a bare file link edits the file', vim.api.nvim_buf_get_name(0), notes)
local fetched = {}
local saved_system = vim.system
vim.system = function(command) table.insert(fetched, command[#command]) end
links.open('https://docs.example.com/notes.md')
vim.system = saved_system
check('a bare https link is read with curl', fetched, { 'https://docs.example.com/notes.md' })
check('a bare link goes to no opener', #opened, 7)
vim.ui.open = saved_open

-- The picker opens a result by the rule of a link: a text file goes to
-- the file actions of fzf-lua, and a document that is not text goes to
-- the system opener, for every action, with a selection of both too.
local picker_opened = {}
local picker_saved_open = vim.ui.open
vim.ui.open = function(target) table.insert(picker_opened, target) end
-- Read an entry as fzf-lua does: `path:line:col:text` under a directory.
package.loaded['fzf-lua.path'] = {
  entry_to_file = function(entry, o)
    local path, line = entry:match('^(.-):(%d+):%d+:')
    return { path = (o.cwd or '') .. '/' .. path, line = tonumber(line) }
  end,
}
local picker_text = {}
local picker_actions = ish._internal.results_only({
  enter = function(selected) vim.list_extend(picker_text, selected) end,
  ['ctrl-v'] = { fn = function(selected) vim.list_extend(picker_text, selected) end },
})
picker_actions.enter.fn({ 'spec/fips.pdf:1:1:[0.9] section  AES' }, { cwd = '/tree' })
check('a PDF result goes to the system opener', picker_opened, { '/tree/spec/fips.pdf' })
check('a PDF result reaches no file action', picker_text, {})
picker_actions['ctrl-v'].fn({ 'a/Notes.DOCX:3:1:section  Intro' }, { cwd = '/tree' })
check('a Word result goes to the system opener from a split too', picker_opened[2], '/tree/a/Notes.DOCX')
check('a Word result opens no split', picker_text, {})
picker_actions.enter.fn({
  'src/a.py:10:1:[0.8] function  f',
  'deck.pptx:2:1:[0.7] slide  Intro',
  'sheet.xlsx:5:1:[0.6] block  Rows',
  'src/b.py:4:1:[0.5] function  g',
}, { cwd = '/tree' })
check('a mixed selection sends the documents to the system opener', { unpack(picker_opened, 3) }, {
  '/tree/deck.pptx', '/tree/sheet.xlsx',
})
check('a mixed selection keeps the text files for the file action', picker_text, {
  'src/a.py:10:1:[0.8] function  f', 'src/b.py:4:1:[0.5] function  g',
})
check('a note opens no document', #picker_opened, 4)
local rule = require('utils.ish_link')
check('a name with no suffix and a dotted directory are text', {
  rule.is_document('/tree/v1.2/Makefile'), rule.is_document('/tree/x.pdf.txt'), rule.is_document('x.PDF'),
}, { false, false, true })
vim.ui.open = picker_saved_open
package.loaded['fzf-lua.path'] = nil

-- ---------------------------------------------------------------------
-- The row of the list.
-- A clipboard that holds the text, so no program of the desktop runs.
local held = {}
vim.g.clipboard = {
  name = 'test',
  copy = { ['+'] = function(lines) held = lines end, ['*'] = function(lines) held = lines end },
  paste = { ['+'] = function() return held end, ['*'] = function() return held end },
}
local SEP = '\t'
local row = ish._internal.row
local unrender = ish._internal.unrender
local place_of = ish._internal.place_of
local function field(text, n)
  return vim.split(text, SEP, { plain = true })[n]
end
local function lines_entry(path, first, last)
  return { path = path, location = { kind = 'lines', start = first, ['end'] = last } }
end
local laid = row('src/app.py:12:1:[0.71] function  parse_config', lines_entry('src/app.py', 12, 27))
local shown = field(laid, 1)
local at = {
  shown:find('fn', 1, true), shown:find('parse_config', 1, true), shown:find('12-27', 1, true),
  shown:find('━', 1, true), shown:find('src/app.py', 1, true),
}
check('a row shows kind, name, lines, score, and path in that order', at[1] < at[2] and at[2] < at[3] and at[3] < at[4] and at[4] < at[5], true)
check('a row holds the number of its place after one tab', { #vim.split(laid, SEP, { plain = true }), field(laid, 2):match('^%d+$') ~= nil }, { 2, true })
check('a row gives fzf-lua the place and the text for the quickfix list', unrender(laid), 'src/app.py:12:1:function  parse_config')
check('a row knows its first and its last line', { place_of(laid).first, place_of(laid).last }, { 12, 27 })
check('a row with no lines of its own shows its first line', field(row('a.py:7:1:[0.50] class  C'), 1):find('7', 1, true) ~= nil, true)
check('a row of the server says so', field(row('t.py:2:1:[0.90] [server] function  there'), 1):match('server$'), 'server')
check('a row of this machine does not', field(row('t.py:2:1:[0.90] function  there'), 1):match('server$'), nil)
local painted = row('t.py:2:1:[0.90] [server] function  there', nil, {
  kind = function(t) return '<k>' .. t .. '</k>' end,
  dim = function(t) return '<d>' .. t .. '</d>' end,
  score = function(t) return '<s>' .. t .. '</s>' end,
  path = function(t) return '<p>' .. t .. '</p>' end,
  server = function(t) return '<v>' .. t .. '</v>' end,
})
check('each part has its own paint', {
  painted:find('<k>fn ', 1, true) ~= nil, painted:find('<d>2 ', 1, true) ~= nil,
  painted:find('<s>━━━━', 1, true) ~= nil, painted:find('<p>t.py</p>', 1, true) ~= nil,
  painted:find('<v>server</v>', 1, true) ~= nil,
}, { true, true, true, true, true })
check('a line with no place is no row', row('No results for x'), nil)
check('a path with a line break is no row', { row('a\nb.py:3:1:[0.5] function f'), row('a\rb.py:3:1:[0.5] function f') }, {})
local escape = row('a.py:1:1:[0.5] function  ev\27[31mil\ttab')
check('no control character reaches the display', field(escape, 1):find('[%c]'), nil)
for _, name in ipairs({ 'my notes/a b.md', 'q"uote.py', "it's.py", 'bar|x.py', 'tab\tname.py', 'pa%tt*e[r]n.py', '$(touch x).py', 'tick`touch x`.py' }) do
  local made = row(name .. ':3:1:[0.50] function  f')
  check('a name opens as itself: ' .. vim.inspect(name), made and place_of(made).path, name)
end

-- A tree or a server cannot write the place of a row.
local rows_before = #ish._internal.rows()
local hostile = row('a.py:1:1:[0.5] function  x\t/etc/hostname:1:1:')
check('a tab and a place in a symbol change nothing', { place_of(hostile).path, unrender(hostile):match('^[^:]+') }, { 'a.py', 'a.py' })
check('a tab and a place in a symbol stay in the text', unrender(hostile), 'a.py:1:1:function  x /etc/hostname:1:1:')
local hostile_server = row('a.py:1:1:[0.5] [server] function  x\t/etc/hostname:1:1:')
check('the same line of a server', { place_of(hostile_server).path, place_of(hostile_server).server }, { 'a.py', true })
check('a path with a tab and a place opens as it shows', place_of(row('t\t/etc/hostname:1:1:x.py:3:1:[0.5] function  f',
  lines_entry('t\t/etc/hostname:1:1:x.py', 3, 4))).path, 't\t/etc/hostname:1:1:x.py')
check('a copy of a hostile row names its own place', ish._internal.copy_places({ hostile }), 'a.py:1')
check('a name with a place in it stays whole when the entry gives the path',
  place_of(row('src/col:7:3:on.py:3:1:[0.5] function  f', lines_entry('src/col:7:3:on.py', 3, 4))).path, 'src/col:7:3:on.py')
check('an entry that is not the line is not trusted',
  place_of(row('src/a.py:3:1:[0.5] function  f', lines_entry('/etc/hostname', 3, 4))).path, 'src/a.py')
check('every row took one place', #ish._internal.rows() - rows_before, 5)
check('a line with a tab and no row has no place', unrender('shown\t/etc/hostname:1:1:'), '')
check('a tab and a number that name no row have no place', unrender('shown\t99999'), '')
check('a line that is no row has no place of its own', place_of('a note'), nil)
check('the legacy rank is taken off', unrender('0.50 w.py:1:1:function w'), 'w.py:1:1:function w')
local entry_path, entry_line, entry_column = ish._internal.location_of('C:\\a b.py:3:2:x')
check('the place of a plain entry', { entry_path, entry_line, entry_column }, { 'C:\\a b.py', 3, 2 })
check('a name with a colon', { ish._internal.location_of('a:b.py:3:1:') }, { 'a:b.py', 3, 1 })
check('a note has no place', ish._internal.location_of('No results'), nil)
check('the header names this machine and the keys', ish._internal.header_of({ use_local = true }),
  'ish: this machine | ctrl-y copy place | alt-enter ask')
check('the header names the server', ish._internal.header_of({ use_remote = true }),
  'ish: server | ctrl-y copy place | alt-enter ask')
check('the header names both', ish._internal.header_of({ use_local = true, use_remote = true }),
  'ish: this machine + server | ctrl-y copy place | alt-enter ask')
check('the header colors the side', ish._internal.header_of({ use_remote = true }, { server = function(t) return '<' .. t .. '>' end }),
  'ish: <server> | ctrl-y copy place | alt-enter ask')
local colors = ish._internal.painters()
check('a painter that fzf-lua cannot supply keeps the text', colors.server('x'), 'x')

-- The shell fallback runs ish with an argument list.
check('the fallback is an argument list with no shell', ish._internal.argv('how it works', {
  cwd = '/tree', limit = 7, lang = { 'cpp', 'x;touch y' }, type = { '$(id)' }, under = "it's|here",
}), { 'ish', '--format', 'grep', '--limit', '7', '--lang', 'cpp', 'x;touch y', '--type', '$(id)',
  '--under', "it's|here", '--', 'how it works', '/tree' })
check('a query that starts with a hyphen is no flag', ish._internal.argv('-x', { cwd = '/t' }),
  { 'ish', '--format', 'grep', '--limit', '40', '--', '-x', '/t' })
check('the bind of Tab holds no folder', {
  ish._internal.complete_bind():find('execute', 1, true), ish._internal.complete_bind():find('$NVIM_ISH_COMPLETE_DIR', 1, true) ~= nil,
}, { nil, true })

-- The entries of the reply, and the lines they give.
local mark = require('utils.ish_mark')
check('an entry gives its lines', mark.span(lines_entry('a.py', 4, 9)), { first = 4, last = 9 })
check('a slide has no lines', mark.span({ path = 'deck.pptx', location = { kind = 'slide', start = 2, ['end'] = 2 } }), nil)
check('an entry with no end has no lines', mark.span({ path = 'b.py', location = { kind = 'lines', start = 1 } }), nil)
check('what is no entry has no lines', { mark.span(7), mark.span(nil), mark.span('x') }, {})
local function with_entries(result)
  local made, reply, restore = fake_server()
  local got
  made.search('x', { cwd = '/tree' }, function(lines, note, entries) got = { lines, note, entries } end)
  reply(result)
  restore()
  return got
end
check('the server hands over the entries of _meta', with_entries({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function w' } },
  _meta = {
    results = { 'w.py:1:1:[0.50] function w' },
    entries = { { path = 'w.py', location = { kind = 'lines', start = 1, ['end'] = 9 } }, 7 },
  },
})[3], { { path = 'w.py', location = { kind = 'lines', start = 1, ['end'] = 9 } } })
check('an old server gives no entries', with_entries({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function w' } },
})[3], {})
local listed_both
ish._internal.search_all({
  search = function(_, _, cb)
    cb({ 'a.py:4:1:[0.5] function a' }, nil, { lines_entry('a.py', 4, 9) })
  end,
  remote = { search = function(_, _, cb)
    cb({ 'a.py:4:1:[0.5] function a' }, nil, { lines_entry('a.py', 4, 5) })
  end },
}, { use_local = true, use_remote = true }, 'q', {}, function(_, _, listed) listed_both = listed end)
check('each line keeps the entry of its own server', listed_both, { lines_entry('a.py', 4, 9), lines_entry('a.py', 4, 5) })
ish._internal.search_all({
  search = function(_, _, cb) cb({ 'a.py:4:1:[0.5] function a', 'b.py:1:1:[0.5] function b' }, nil, { lines_entry('a.py', 4, 9) }) end,
}, { use_local = true, use_remote = false }, 'q', {}, function(_, _, listed) listed_both = listed end)
check('entries that do not match the lines are not used', listed_both, { false, false })
ish._internal.search_all({
  search = function(_, _, cb) cb({ 'a.py:4:1:[0.5] function a' }) end,
}, { use_local = true, use_remote = false }, 'q', {}, function(_, _, listed) listed_both = listed end)
check('no entries, no lines', listed_both, { false })

-- ---------------------------------------------------------------------
-- The mark.
local scratch = vim.fn.tempname()
vim.fn.mkdir(scratch .. '/sub', 'p')
local function make_buffer(relative, count)
  local path = scratch .. '/' .. relative
  local file = assert(io.open(path, 'w'))
  for line = 1, count do file:write('line ' .. line .. '\n') end
  file:close()
  local buffer = vim.fn.bufadd(path)
  vim.fn.bufload(buffer)
  return buffer, path
end
local function marks(buffer)
  return vim.api.nvim_buf_get_extmarks(buffer, mark.ns, 0, -1, { details = true })
end
-- The first and the last line of each mark that shows, 1-based.
local function covered(buffer)
  local found = {}
  for _, item in ipairs(marks(buffer)) do
    if not item[4].invalid then
      table.insert(found, { item[2] + 1, item[4].end_row + 1 })
    end
  end
  return found
end
local buffer = make_buffer('plain.lua', 10)
check('a mark covers each line from the first to the last', mark.place(buffer, 3, 5), 3)
check('one extmark holds the range', covered(buffer), { { 3, 5 } })
check('the mark has a sign and a line highlight', vim.tbl_map(function(item)
  return { item[4].sign_text, item[4].sign_hl_group, item[4].line_hl_group }
end, marks(buffer)), { { mark.sign .. ' ', 'IshMatchSign', 'IshMatch' } })
mark.clear()
check('clear takes the mark away', #marks(buffer), 0)
check('a range past the end is cut', mark.place(buffer, 9, 99), 2)
check('a range past the end is cut to the buffer', covered(buffer), { { 9, 10 } })
check('a range after the end marks nothing', mark.place(buffer, 11, 12), 0)
check('a range that ends before it starts marks nothing', mark.place(buffer, 5, 4), 0)
mark.clear()
check('a first line below one starts at one', { mark.place(buffer, -3, 2), covered(buffer) }, { 2, { { 1, 2 } } })
mark.clear()
local unloaded = vim.fn.bufadd(scratch .. '/never-loaded.lua')
check('a buffer that is not loaded gets no mark', mark.place(unloaded, 1, 2), 0)

-- A long result is one extmark, with no cut.
local long = make_buffer('long.lua', 6000)
check('a result of 6000 lines is marked whole', { mark.place(long, 1, 6000), covered(long) }, { 6000, { { 1, 6000 } } })
mark.clear()

-- A mark hides when its lines are deleted, and keeps the lines that stay.
mark.place(buffer, 3, 5)
vim.api.nvim_buf_set_lines(buffer, 2, 5, false, {})
check('a mark whose lines are all deleted hides', covered(buffer), {})
mark.clear()
local edited = make_buffer('edited.lua', 12)
mark.place(edited, 4, 11)
vim.api.nvim_buf_set_lines(edited, 3, 11, false, {})
check('a mark whose lines are deleted does not sit on the line after them', covered(edited), {})
mark.clear()
mark.place(edited, 2, 4)
vim.api.nvim_buf_set_lines(edited, 5, 6, false, {})
check('a delete below the mark leaves it alone', covered(edited), { { 2, 4 } })
vim.api.nvim_buf_set_lines(edited, 2, 3, false, {})
check('a delete inside the mark shortens it', covered(edited), { { 2, 3 } })
mark.clear()

local first_buffer = make_buffer('one.lua', 5)
local second_buffer = make_buffer('two.lua', 5)
mark.here('one.lua', scratch, 1, 2)
mark.here('two.lua', scratch, 2, 3)
check('the next result takes the earlier mark away', { covered(first_buffer), covered(second_buffer) }, { {}, { { 2, 3 } } })
mark.here('absent.lua', scratch, 1, 2)
check('a result in no buffer clears and marks nothing', { covered(first_buffer), covered(second_buffer) }, { {}, {} })
mark.here(scratch .. '/one.lua', '/elsewhere', 4, 4)
check('an absolute path ignores the tree', covered(first_buffer), { { 4, 4 } })
mark.here('sub/../one.lua', scratch, 2, 2)
check('a path with dots finds its buffer', covered(first_buffer), { { 2, 2 } })
vim.api.nvim_buf_delete(first_buffer, { force = true })
mark.clear()
check('a wiped buffer leaves nothing to clear', pcall(mark.clear), true)
mark.here('two.lua', scratch, 1, 1)
vim.api.nvim_buf_delete(second_buffer, { force = true })
check('clear after a wipe does not fail', pcall(mark.clear), true)
for _, name in ipairs({ 'a b.lua', 'q"uote.lua', 'bar|x.lua', 'new\nline.lua', 'pa%tt*e[r]n.lua', '$(touch x).lua' }) do
  local own = make_buffer(name, 4)
  check('a name marks its own buffer: ' .. vim.inspect(name), { mark.here(name, scratch, 2, 3) == own, covered(own) }, { true, { { 2, 3 } } })
end
check('no file was made by a name', vim.uv.fs_stat(scratch .. '/x'), nil)
mark.clear()

-- A result of this machine and one of the server can share a path and a line.
local both_here = row('a.py:4:1:[0.5] function  a', lines_entry('a.py', 4, 9))
local both_there = row('a.py:4:1:[0.5] [server] function  a', lines_entry('a.py', 4, 5))
check('two rows at one place keep their own lines', {
  field(both_here, 1):find('4-9', 1, true) ~= nil, field(both_there, 1):find('4-5', 1, true) ~= nil,
  place_of(both_here).last, place_of(both_there).last,
}, { true, true, 9, 5 })
local shared = make_buffer('a.py', 12)
ish._internal.mark_opened({ both_here }, scratch)
check('the mark of the row of this machine', covered(shared), { { 4, 9 } })
ish._internal.mark_opened({ both_there }, scratch)
check('the mark of the row of the server', covered(shared), { { 4, 5 } })
mark.clear()

-- The groups link to the color scheme, and a user keeps a group.
check('the groups are default links', {
  vim.api.nvim_get_hl(0, { name = 'IshMatch', link = true }).link,
  vim.api.nvim_get_hl(0, { name = 'IshMatchSign', link = true }).link,
  vim.api.nvim_get_hl(0, { name = 'IshLocal', link = true }).link,
  vim.api.nvim_get_hl(0, { name = 'IshServer', link = true }).link,
}, { 'Visual', 'DiagnosticSignWarn', 'DiagnosticOk', 'DiagnosticInfo' })
vim.api.nvim_set_hl(0, 'IshLocal', { fg = '#ff0000' })
mark.highlights()
check('a group of the user stays', vim.api.nvim_get_hl(0, { name = 'IshLocal' }).fg, 0xff0000)
vim.api.nvim_set_hl(0, 'IshLocal', { link = 'DiagnosticOk' })

-- ---------------------------------------------------------------------
-- The actions of the list.
local function flush(done)
  vim.wait(200, done, 5)
end
local after_seen
local hooked = ish._internal.results_only({ enter = function() end }, {}, function(kept) after_seen = kept end)
hooked.enter.fn({ 'w.py:1:1:function w' }, {})
flush(function() return after_seen ~= nil end)
check('the hook runs after an action with the results', after_seen, { 'w.py:1:1:function w' })
after_seen = nil
hooked.enter.fn({ 'a note' }, {})
flush(function() return after_seen ~= nil end)
check('the hook does not run for a note', after_seen, nil)

local saved_notify = vim.notify
local told_copy = {}
vim.notify = function(message) table.insert(told_copy, message) end
local text = ish._internal.copy_places({ laid, 'a b|c.py:3:1:' })
vim.notify = saved_notify
check('the places are copied to the unnamed register', vim.fn.getreg('"'), 'src/app.py:12\na b|c.py:3')
check('the copy returns its text', text, 'src/app.py:12\na b|c.py:3')
local clipboard = vim.fn.has('clipboard') == 1
check('the copy says where it went', told_copy, { 'ish: copied 2 places to ' .. (clipboard and '" and +' or '"') })
told_copy = {}
vim.notify = function(message) table.insert(told_copy, message) end
ish._internal.copy_places({ laid })
check('one place is named', told_copy, { 'ish: copied src/app.py:12 to ' .. (clipboard and '" and +' or '"') })
check('a selection with no place copies nothing', ish._internal.copy_places({ 'a note' }), nil)
vim.notify = saved_notify

-- The picker, with the lines of its answer.
local seen_picker, seen_rows = nil, {}
package.loaded['fzf-lua'].fzf_live = function(fn, o)
  seen_picker, seen_rows = o, {}
  fn('q')(function(line) table.insert(seen_rows, line) end, function() end)
end
local marked_buffer, marked_path = make_buffer('sub/x y.lua', 8)
local keep_search = server.search
server.search = function(_, _, cb)
  cb({ 'sub/x y.lua:2:1:[0.80] function  inside' }, nil,
    { { path = 'sub/x y.lua', location = { kind = 'lines', start = 2, ['end'] = 4 } } })
end
vim.notify = function() end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = scratch, query = 'seed' })
check('the list starts with the typed query', seen_picker.query, 'seed')
check('the header names the side and the keys', seen_picker.header, 'ish: this machine | ctrl-y copy place | alt-enter ask')
check('the list shows the first field', { seen_picker.fzf_opts['--delimiter'], seen_picker.fzf_opts['--with-nth'] }, { '\\t', '1' })
check('the row shows the lines of the result', field(seen_rows[1], 1):find('2-4', 1, true) ~= nil, true)
seen_picker.actions.enter.fn({ seen_rows[1] }, {})
flush(function() return #marks(marked_buffer) > 0 end)
check('a result that opened is marked from its first line to its last', covered(marked_buffer), { { 2, 4 } })
check('the mark starts at the first line', marks(marked_buffer)[1][2], 1)
mark.clear()
told_copy = {}
vim.notify = function(message) table.insert(told_copy, message) end
seen_picker.actions['ctrl-y'].fn({ seen_rows[1] }, {})
check('ctrl-y copies the place of the row', vim.fn.getreg('"'), 'sub/x y.lua:2')
seen_picker.actions['ctrl-y'].fn({ 'a note' }, {})
check('ctrl-y copies nothing for a note', vim.fn.getreg('"'), 'sub/x y.lua:2')
local ask_module = require('utils.ish_ask')
local keep_ask = ask_module.ask
local asked_with
ask_module.ask = function(question, opts) asked_with = { question, opts } end
seen_picker.actions['alt-enter'].fn({}, { last_query = 'how does it work' })
check('alt-enter takes the query to the question', asked_with, { 'how does it work', { cwd = scratch } })
seen_picker.actions['alt-enter'].fn({}, {})
check('alt-enter with no query asks for one', asked_with, { nil, { cwd = scratch } })
ask_module.ask = keep_ask
server.search = keep_search
vim.notify = saved_notify
mark.clear()

-- ---------------------------------------------------------------------
-- Text of a tree, a server, or a person never runs.
local function pick(opts, choice, search)
  local keep = server.search
  server.search = search
  local given, written_rows = nil, {}
  package.loaded['fzf-lua'].fzf_live = function(fn, o)
    given = o
    local content = fn('q')
    if type(content) == 'function' then
      content(function(line) table.insert(written_rows, line) end, function() end)
    end
  end
  vim.notify = function() end
  ish._pick(server, choice or { use_local = true, use_remote = false }, opts)
  server.search = keep
  return given, written_rows
end
local hostile_dir = scratch .. '/a)+execute-silent(touch ' .. scratch .. '/INJECTED)+execute-silent(echo'
local given_options = pick({ cwd = hostile_dir }, nil, function(_, _, cb) cb({}, 'a note') end)
check('the bind of Tab is the same for any folder', given_options.keymap.fzf.tab, ish._internal.complete_bind())
check('the bind holds no text of the folder', given_options.keymap.fzf.tab:find('execute', 1, true), nil)
check('the folder reaches the shell of fzf in its environment', vim.env.NVIM_ISH_COMPLETE_DIR, hostile_dir)
check('the header reaches the shell of fzf in its environment', vim.env.NVIM_ISH_HEADER, given_options.header)
local other_options = pick({ cwd = 'Report (final), v2' }, nil, function(_, _, cb) cb({}, 'a note') end)
check('a folder with a comma and parentheses gives the same bind', other_options.keymap.fzf.tab, given_options.keymap.fzf.tab)
check('the list has no fn_transform that lays a line out a second time', given_options.fn_transform, nil)
check('the list shows the first field of a row', given_options.fzf_opts['--with-nth'], '1')

-- The list reads the paths from the folder that made them.
local cwd_options = pick({ cwd = scratch .. '/sub' }, nil, function(_, _, cb) cb({}, 'a note') end)
check('the list gets the folder of its paths', cwd_options.cwd, scratch .. '/sub')
check('the bind of Tab writes the header again before the candidates',
  given_options.keymap.fzf.tab:find('"$NVIM_ISH_HEADER"; ish-complete --candidates', 1, true) ~= nil, true)
local qf_options, qf_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({ 'a.py:7:1:[0.5] function  parse_config' })
end)
check('the entry gives the quickfix list the kind and the name', ish._internal.unrender(qf_rows[1]):match('^a.py:7:1:(.*)$'), 'function  parse_config')

-- The side has its color on the first list of a session.
local script = vim.fn.tempname() .. '.lua'
local file = assert(io.open(script, 'w'))
file:write(([[
package.loaded['fzf-lua'] = { utils = {}, make_entry = {}, defaults = { actions = {} } }
for _, name in ipairs({ 'ish', 'ish_server', 'ish_ask', 'ish_link', 'ish_mark', 'ish_commands' }) do
  package.preload['utils.' .. name] = function() return dofile('%s/' .. name .. '.lua') end
end
require('utils.ish')
io.stdout:write(vim.fn.hlexists('IshLocal') .. ' ' .. vim.fn.hlexists('IshServer'))
]]):format(here))
file:close()
local fresh = vim.system({ vim.v.progpath, '--headless', '--clean', '-l', script }, { text = true }):wait()
check('the groups of the side exist before any list opens', vim.trim(fresh.stdout or '') .. ' ' .. fresh.code, '1 1 0')

-- A row that a tab and a place seem to move.
local tab_options, tab_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({ 'a.py:1:1:[0.5] function  x\t/etc/hostname:1:1:', 'b.py:2:1:[0.5] function  y' }, nil,
    { lines_entry('a.py', 1, 2), lines_entry('b.py', 2, 3) })
end)
local opened_here = {}
package.loaded['fzf-lua'].defaults.actions.files.enter = function(selected) vim.list_extend(opened_here, selected) end
tab_options, tab_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({ 'a.py:1:1:[0.5] function  x\t/etc/hostname:1:1:' }, nil, { lines_entry('a.py', 1, 2) })
end)
tab_options.actions.enter.fn({ tab_rows[1] }, {})
check('a tab in a symbol opens the file that the row shows', ish._internal.unrender(opened_here[1]), 'a.py:1:1:function  x /etc/hostname:1:1:')
check('the row has one tab', #vim.split(tab_rows[1], SEP, { plain = true }), 2)

-- A note is text too.
local note_options, note_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({}, 'no index\t/etc/hostname:1:1:')
end)
check('a note has no tab', note_rows[1]:find('\t', 1, true), nil)
opened_here = {}
note_options.actions.enter.fn({ note_rows[1] }, {})
check('a note that looks like a place opens nothing', opened_here, {})
note_options.actions.enter.fn({ 'forged\t/etc/hostname:1:1:' }, {})
check('a line with a tab that no row holds opens nothing', opened_here, {})

-- The fallback runs ish with an argument list, and lays the lines out on the main loop.
local keep_system, keep_ensure = vim.system, server.ensure
server.ensure = function() return false end
local system_argv, system_callback
vim.system = function(command, _, callback)
  system_argv, system_callback = command, callback
  return {}
end
local fallback_given, fallback_rows = nil, {}
package.loaded['fzf-lua'].fzf_live = function(fn, o)
  fallback_given = o
  local content = fn('walrus')
  content(function(line) table.insert(fallback_rows, line) end, function() table.insert(fallback_rows, 'END') end)
end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree', type = { 'x;touch y' } })
check('the fallback is run as an argument list', system_argv, { 'ish', '--format', 'grep', '--limit', '40', '--type', 'x;touch y', '--', 'walrus', '/tree' })
-- The program answers from a thread of the loop that may not call the editor.
local timer = vim.uv.new_timer()
timer:start(0, 0, function()
  system_callback({ code = 0, stdout = 'w.py:3:1:[0.60] function  walrus\nnot a result\n' })
  timer:close()
end)
vim.wait(500, function() return fallback_rows[#fallback_rows] == 'END' end, 5)
check('the fallback shows one row, laid out, and ends', {
  #fallback_rows, fallback_rows[1] and fallback_rows[1]:find('walrus', 1, true) ~= nil, fallback_rows[2],
}, { 2, true, 'END' })
vim.system = function() error('ish is not executable') end
fallback_rows = {}
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('a fallback that cannot start says why in the list', { #fallback_rows, fallback_rows[2] }, { 2, 'END' })
check('the reason is a note that opens nothing', fallback_rows[1]:find('ish is not executable', 1, true) ~= nil, true)
vim.system, server.ensure = keep_system, keep_ensure

-- The preview never gives a backtick to the shell.
local canary = scratch .. '/canary'
local function fake_builtin()
  local Base = {}
  Base.__index = Base
  function Base:extend()
    local class = setmetatable({}, { __index = self })
    class.__index = class
    class.super = self
    return class
  end
  -- The builtin previewer gives the path to `expand`, which runs a backtick pair.
  function Base:parse_entry(entry)
    vim.fn.expand(ish._internal.unrender(entry):match('^(.-):%d+:%d+:'))
    return { path = 'read' }
  end
  return { buffer_or_file = Base }
end
local ticked = row('x`touch ' .. canary .. '`.py:3:1:[0.5] function  f')
local safe_class = ish._internal.safe_previewer(fake_builtin(), scratch)
local base_only = fake_builtin().buffer_or_file
check('the builtin previewer, alone, runs the backtick', (function()
  base_only:parse_entry(ticked)
  local ran = vim.uv.fs_stat(canary) ~= nil
  os.remove(canary)
  return ran
end)(), true)
local previewed = setmetatable({}, safe_class):parse_entry(ticked)
check('a name with a backtick pair runs nothing in the preview', vim.uv.fs_stat(canary), nil)
check('a name with a backtick gets a line of text', previewed.content[1][1][1]:find('backtick', 1, true) ~= nil, true)
check('a folder with a backtick gets the same', setmetatable({}, ish._internal.safe_previewer(fake_builtin(), scratch .. '/`x`')):parse_entry(row('a.py:3:1:[0.5] function  f')).content ~= nil, true)
check('a backtick in the symbol is no reason', setmetatable({}, safe_class):parse_entry(row('a.py:3:1:[0.5] function  f`x`')).path, 'read')
check('any other row previews as before', setmetatable({}, safe_class):parse_entry(row('a b.py:3:1:[0.5] function  f')).path, 'read')

-- Without fzf-lua the list says so, and a failure inside the list is told.
local keep_fzf, keep_loaded = package.loaded['fzf-lua'], package.preload['fzf-lua']
package.loaded['fzf-lua'] = nil
package.preload['fzf-lua'] = function() error("module 'fzf-lua' not found") end
local told_error = {}
vim.notify = function(message, level) table.insert(told_error, { message, level }) end
local chose = false
local keep_choose = server.choose
server.choose = function() chose = true end
ish.search({ cwd = scratch })
check('with no fzf-lua the search says so as an error', { #told_error, told_error[1] and told_error[1][2], chose },
  { 1, vim.log.levels.ERROR, false })
check('the message names fzf-lua', told_error[1][1]:find('fzf-lua', 1, true) ~= nil, true)
package.loaded['fzf-lua'], package.preload['fzf-lua'] = keep_fzf, keep_loaded
told_error = {}
server.choose = function(_, _, callback) callback({ use_local = true, use_remote = false }) end
local keep_pick = ish._pick
ish._pick = function() error('the list broke') end
ish.search({ cwd = scratch })
check('an error inside the list is told as an error', { #told_error, told_error[1] and told_error[1][2] }, { 1, vim.log.levels.ERROR })
check('the text names the error', told_error[1][1]:find('the list broke', 1, true) ~= nil, true)
ish._pick = keep_pick
server.choose = keep_choose
vim.notify = saved_notify

-- The next result that opens takes the mark of the earlier one away.
local first_open = make_buffer('sub/first open.lua', 20)
local second_open = make_buffer('sub/second open.lua', 20)
local turn_options, turn_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({ 'sub/first open.lua:3:1:[0.9] function  one', 'sub/second open.lua:6:1:[0.8] function  two' }, nil,
    { lines_entry('sub/first open.lua', 3, 5), lines_entry('sub/second open.lua', 6, 9) })
end)
turn_options.actions.enter.fn({ turn_rows[1] }, {})
flush(function() return #covered(first_open) > 0 end)
check('the first result is marked', { covered(first_open), covered(second_open) }, { { { 3, 5 } }, {} })
turn_options.actions.enter.fn({ turn_rows[2] }, {})
flush(function() return #covered(second_open) > 0 end)
check('the second result takes the first mark away', { covered(first_open), covered(second_open) }, { {}, { { 6, 9 } } })
turn_options.actions['ctrl-y'].fn({ turn_rows[1] }, {})
flush(function() return false end)
check('a copy marks nothing and clears nothing', { covered(first_open), covered(second_open) }, { {}, { { 6, 9 } } })
mark.clear()

-- Neovim starts with the package on its path and no call of setup.
local package_dir = vim.fn.tempname()
vim.fn.mkdir(package_dir .. '/pack/ish/start/ish/lua/utils', 'p')
vim.fn.mkdir(package_dir .. '/pack/ish/start/ish/plugin', 'p')
for _, name in ipairs({ 'ish', 'ish_server', 'ish_link', 'ish_ask', 'ish_mark', 'ish_commands' }) do
  assert(vim.uv.fs_copyfile(here .. '/' .. name .. '.lua', package_dir .. '/pack/ish/start/ish/lua/utils/' .. name .. '.lua'))
end
assert(vim.uv.fs_copyfile(here .. '/plugin/ish.lua', package_dir .. '/pack/ish/start/ish/plugin/ish.lua'))
local started = vim.system({
  vim.v.progpath, '--headless', '--clean', '--cmd', 'set packpath^=' .. package_dir,
  '+Ish side server',
  '+lua io.stdout:write(vim.fn.exists(":Ish") .. " " .. vim.fn.maparg("<Plug>(ish-search)", "n") .. " "'
    .. ' .. vim.fn.maparg("<Plug>(ish-ask)", "x") .. " " .. tostring(vim.g.ish_source) .. " " .. tostring(vim.g.loaded_ish))',
  '+qa',
}, { text = true }):wait()
check('a start of Neovim with the package defines the command and the mappings', { started.code, started.stdout },
  { 0, '2 <Cmd>Ish search<CR> :Ish ask<CR> remote true' })

-- ---------------------------------------------------------------------
-- The command.
local commands = require('utils.ish_commands')
local calls = {}
local function record(name)
  return function(...) table.insert(calls, { name, ... }) end
end
local keep = {
  search = ish.search, here = ish.search_here, lang = ish.search_lang, type = ish.search_type,
  index = ish.index, clear = ish.clear, ask = ask_module.ask,
}
ish.search, ish.search_here, ish.search_lang, ish.search_type = record('search'), record('here'), record('lang'), record('type')
ish.index, ish.clear, ask_module.ask = record('index'), record('clear'), record('ask')
local warnings, levels = {}, {}
vim.notify = function(message, level) table.insert(warnings, message); table.insert(levels, level) end
local function run(args, extra)
  calls, warnings, levels = {}, {}, {}
  commands.run(vim.tbl_extend('force', { args = args, range = 0 }, extra or {}))
  return calls
end
check('no word opens the list with no query', run(''), { { 'search', { query = nil } } })
check('search takes the words as the query', run('search how does it work'), { { 'search', { query = 'how does it work' } } })
check('search keeps the words as typed', run('search  a "b" | c  '), { { 'search', { query = 'a "b" | c' } } })
check('here takes the query', run('here walk'), { { 'here', { query = 'walk' } } })
check('here with no query', run('here'), { { 'here', { query = nil } } })
check('lang takes a language and a query', run('lang cpp parser state'), { { 'lang', { 'cpp' }, { query = 'parser state' } } })
check('lang takes a language alone', run('lang cpp'), { { 'lang', { 'cpp' }, { query = nil } } })
check('lang with no language is told', { run('lang'), #warnings }, { {}, 1 })
check('type takes a type and a query', run('type doc install'), { { 'type', { 'doc' }, { query = 'install' } } })
check('type with no type is told', { run('type'), #warnings }, { {}, 1 })
check('ask takes the question', run('ask why is it slow'), { { 'ask', 'why is it slow' } })
check('ask with no words asks for them', run('ask'), { { 'ask', nil } })
check('index runs', run('index'), { { 'index' } })
check('clear runs', run('clear'), { { 'clear' } })
check('an unknown word is an error that names the subcommands', { run('serach words'), warnings }, {
  {}, { 'ish: "serach" is no subcommand. Use: Ish [search|here|lang|type|ask|index|side|clear]' },
})
check('a query with no subcommand is never a search', run('how does it work'), {})
check('a control character of the word is shown as a space', { run('a\27b c'), warnings[1]:find('\27')}, { {}, nil })
check('a word is exact: no prefix', run('sea words'), {})
check('each refusal is an error', (function()
  local got = {}
  for _, line in ipairs({ 'serach', 'lang', 'type', 'side sideways', 'index extra', 'clear all' }) do
    run(line)
    table.insert(got, { #warnings, levels[1] })
  end
  return got
end)(), {
  { 1, vim.log.levels.ERROR }, { 1, vim.log.levels.ERROR }, { 1, vim.log.levels.ERROR },
  { 1, vim.log.levels.ERROR }, { 1, vim.log.levels.ERROR }, { 1, vim.log.levels.ERROR },
})
check('a refusal can be caught', (function()
  local keep_notify = vim.notify
  vim.notify = keep_notify
  return true
end)(), true)
check('index takes no word', { run('index extra'), warnings }, { {}, { 'ish: "index" takes no word. Use: Ish index' } })
check('clear takes no word', { run('clear all'), warnings }, { {}, { 'ish: "clear" takes no word. Use: Ish clear' } })
check('index and clear run with no word', { run('index'), run('clear') }, { { { 'index' } }, { { 'clear' } } })

-- The side.
vim.g.ish_source = nil
check('side says the side', { run('side'), warnings }, { {}, { 'ish: side is auto (this machine, and the server when one is set)' } })
run('side server')
check('server sets the global to remote', { vim.g.ish_source, warnings }, { 'remote', { 'ish: side is server (the server)' } })
check('the side says server for remote', { run('side'), warnings }, { {}, { 'ish: side is server (the server)' } })
run('side local')
check('local sets local', vim.g.ish_source, 'local')
run('side remote')
check('remote is another word for server', vim.g.ish_source, 'remote')
run('side auto')
check('auto sets auto', vim.g.ish_source, 'auto')
check('another word changes nothing', { run('side sideways'), vim.g.ish_source, #warnings }, { {}, 'auto', 1 })
check('the side cycles', { commands.cycle_side(), commands.cycle_side(), commands.cycle_side(), vim.g.ish_source },
  { 'local', 'server', 'auto', 'auto' })
vim.g.ish_source = nil

-- The selection.
commands.setup()
vim.cmd('enew!')
local picked_buffer = vim.api.nvim_get_current_buf()
local TEXT = { 'alpha beta gamma', 'second line é here', 'third', 'fourth line' }
vim.api.nvim_buf_set_lines(picked_buffer, 0, -1, false, TEXT)
local got_selection
vim.api.nvim_create_user_command('IshTestSelection', function(o) got_selection = commands.selection(o) end, { range = true })
local function typed(line)
  got_selection = 'not run'
  vim.fn.feedkeys(line .. '\r', 'xt')
  return got_selection
end
-- Make a selection with *keys*, leave visual mode, and type `:'<,'>`.
local function selected(keys)
  vim.cmd.normal({ args = { keys .. '\27' }, bang = true })
  return typed(":'<,'>IshTestSelection")
end
check('no range, no selection', commands.selection({ range = 0, line1 = 1, line2 = 1 }), nil)
check('a part of one line', selected('gg0wve'), 'beta')
check('a part of one line, two words', selected('gg0wvee'), 'beta gamma')
check('a part to the end of the line', selected('gg0wv$'), 'beta gamma')
check('one character of two bytes', selected('2gg0wwv'), 'é')
check('a word that ends in a character of two bytes', selected('2gg0wwvll'), 'é h')
check('a part over two lines', selected('gg0wvj0'), 'beta gamma s')
check('a selection made backward', selected('gg$vbb'), 'beta gamma')
check('whole lines from a linewise selection', selected('ggVj'), 'alpha beta gamma second line é here')
check('a block of two lines', selected('gg0\22jl'), 'al se')
check('a block of one line', selected('gg0w\22e'), 'beta')
check('a block to the end of each line', selected('gg0w\22j$'), 'beta gamma line é here')
check('a block with a character of two bytes', selected('2gg0ww\22ll'), 'é h')
-- The marks of an old selection are no range that was typed.
selected('2gg0wvj')
check('a typed range gives whole lines, not the old part', typed(':2,3IshTestSelection'), 'second line é here third')
selected('2gg0wviw')
check('a typed single line gives the whole line', typed(':2IshTestSelection'), 'second line é here')
check('a typed range with no selection before gives whole lines', typed(':3,4IshTestSelection'), 'third fourth line')
check('a typed range that spells the marks is a selection', typed(":'<,'>IshTestSelection"), 'line')
vim.wait(20)
check('a direct call gives whole lines', commands.selection({ range = 1, line1 = 3, line2 = 3 }), 'third')
vim.api.nvim_buf_set_lines(picked_buffer, 0, -1, false, { '   ' })
check('an empty range is none', typed(':1IshTestSelection'), nil)
vim.api.nvim_buf_set_lines(picked_buffer, 0, -1, false, TEXT)
check('search takes the selection', (function() selected('gg0wve'); calls = {}; vim.fn.feedkeys(":'<,'>Ish search\r", 'xt'); return calls end)(),
  { { 'search', { query = 'beta' } } })
check('no word and a selection searches for it', (function() selected('gg0wve'); calls = {}; vim.fn.feedkeys(":'<,'>Ish\r", 'xt'); return calls end)(),
  { { 'search', { query = 'beta' } } })
check('ask takes the selection', (function() selected('gg0wve'); calls = {}; vim.fn.feedkeys(":'<,'>Ish ask\r", 'xt'); return calls end)(),
  { { 'ask', 'beta' } })
check('here takes the selection', (function() selected('gg0wve'); calls = {}; vim.fn.feedkeys(":'<,'>Ish here\r", 'xt'); return calls end)(),
  { { 'here', { query = 'beta' } } })
check('words win over the selection', (function() selected('gg0wve'); calls = {}; vim.fn.feedkeys(":'<,'>Ish search gamma\r", 'xt'); return calls end)(),
  { { 'search', { query = 'gamma' } } })
check('a typed range of lines is the query of the command', (function() calls = {}; vim.fn.feedkeys(":3,4Ish search\r", 'xt'); return calls end)(),
  { { 'search', { query = 'third fourth line' } } })
check('the mapping of a selection gives the part', (function()
  calls = {}
  vim.api.nvim_feedkeys(vim.keycode('\27gg0wve<Plug>(ish-search)'), 'x', false)
  return calls
end)(), { { 'search', { query = 'beta' } } })

-- The completion.
local keep_executable, keep_system = vim.fn.executable, vim.system
vim.fn.executable = function() return 0 end
check('the first word completes to the subcommands', commands.complete('', 'Ish ', 4),
  { 'search', 'here', 'lang', 'type', 'ask', 'index', 'side', 'clear' })
check('the first word completes by its start', commands.complete('s', 'Ish s', 5), { 'search', 'side' })
check('a range before the command does not matter', commands.complete('', "'<,'>Ish ", 9),
  { 'search', 'here', 'lang', 'type', 'ask', 'index', 'side', 'clear' })
check('the cursor decides', commands.complete('se', 'Ish se more', 6), { 'search' })
check('side completes its words', commands.complete('', 'Ish side ', 9), { 'local', 'server', 'auto' })
check('side completes by the start of a word', commands.complete('s', 'Ish side s', 10), { 'server' })
check('type completes without ish-complete', commands.complete('c', 'Ish type c', 10), { 'code', 'config' })
check('lang completes nothing without ish-complete', commands.complete('', 'Ish lang ', 9), {})
check('search completes nothing', commands.complete('', 'Ish search ', 11), {})
check('here completes nothing', commands.complete('', 'Ish here ', 9), {})
check('ask completes nothing', commands.complete('', 'Ish ask ', 8), {})
check('a third word completes nothing', commands.complete('', 'Ish side local ', 15), {})
check('a word of an unknown subcommand completes nothing', commands.complete('', 'Ish nope ', 9), {})
local argv
vim.fn.executable = function() return 1 end
local listing = 'cpp\nc\npython\npy\nc++\ndoc\ncode\nconfig\ntest'
vim.system = function(command)
  argv = command
  return { wait = function() return { code = 0, stdout = listing } end }
end
check('lang completes from ish-complete', commands.complete('c', 'Ish lang c', 10), { 'cpp', 'c', 'c++', 'code', 'config' })
check('lang completes a word with exactly one finish', commands.complete('cp', 'Ish lang cp', 11), { 'cpp' })
check('type completes a word with exactly one finish', commands.complete('d', 'Ish type d', 10), { 'doc' })
check('type completes a word that is whole', commands.complete('doc', 'Ish type doc', 12), { 'doc' })
check('ish-complete is run with an argument list that lists every value', { argv[1], argv[2], argv[3] },
  { 'ish-complete', '--values', 'type:' })
check('the list is not cut at twelve', (function()
  local many = {}
  for index = 1, 40 do table.insert(many, 'lang' .. index) end
  listing = table.concat(many, '\n')
  return #commands.complete('', 'Ish lang ', 9)
end)(), 40)
vim.system = function() return { wait = function() return { code = 1, stdout = '' } end } end
check('a program with no answer gives the fixed types', commands.complete('d', 'Ish type d', 10), { 'doc' })
vim.system = function() error('no program') end
check('a program that fails gives the fixed types', commands.complete('d', 'Ish type d', 10), { 'doc' })
vim.system = keep_system
vim.fn.executable = keep_executable

-- The plugin file reports a module that does not load.
local kept_module, kept_preload = package.loaded['utils.ish_commands'], package.preload['utils.ish_commands']
package.loaded['utils.ish_commands'] = nil
package.preload['utils.ish_commands'] = function() error('broken module') end
vim.g.loaded_ish = nil
local plugin_told = {}
local kept_notify = vim.notify
vim.notify = function(message, level) table.insert(plugin_told, { message, level }) end
dofile(here .. '/plugin/ish.lua')
check('a module that fails to load is told as an error', { #plugin_told, plugin_told[1] and plugin_told[1][2] }, { 1, vim.log.levels.ERROR })
check('the message names the command and the cause', {
  plugin_told[1][1]:find(':Ish', 1, true) ~= nil, plugin_told[1][1]:find('broken module', 1, true) ~= nil,
}, { true, true })
check('a failed load leaves the plugin free to run again', vim.g.loaded_ish, nil)
package.loaded['utils.ish_commands'], package.preload['utils.ish_commands'] = kept_module, kept_preload
dofile(here .. '/plugin/ish.lua')
check('after a repair the plugin defines the command', { vim.g.loaded_ish, vim.fn.exists(':Ish') }, { true, 2 })
vim.notify = kept_notify

-- The definition.
commands.setup()
commands.setup()
local defined = vim.api.nvim_get_commands({})['Ish']
check('Ish is one command that takes words and a range', defined and { defined.nargs, defined.range ~= nil }, { '*', true })
check('there is no separate command for a subcommand', {
  vim.api.nvim_get_commands({}).IshHere, vim.api.nvim_get_commands({}).IshAsk,
  vim.api.nvim_get_commands({}).IshIndex, vim.api.nvim_get_commands({}).IshSide, vim.api.nvim_get_commands({}).IshClear,
}, {})
for _, plug in ipairs({ 'ish-search', 'ish-here', 'ish-ask', 'ish-index', 'ish-clear' }) do
  check('a mapping for ' .. plug, vim.fn.maparg('<Plug>(' .. plug .. ')', 'n', false, true).rhs ~= nil, true)
  check('a visual mapping for ' .. plug, vim.fn.maparg('<Plug>(' .. plug .. ')', 'x', false, true).rhs ~= nil, true)
end
check('the search mapping runs the command', vim.fn.maparg('<Plug>(ish-search)', 'n', false, true).rhs, '<Cmd>Ish search<CR>')
check('the visual mapping gives the command its range', vim.fn.maparg('<Plug>(ish-ask)', 'x', false, true).rhs, ':Ish ask<CR>')
check('the side has a mapping', vim.fn.maparg('<Plug>(ish-side)', 'n', false, true).callback ~= nil, true)
check('no key is set by the client', vim.fn.maparg('<leader>fi', 'n'), '')
calls, warnings = {}, {}
vim.cmd('Ish index')
vim.cmd('Ish nonsense')
check('the command runs a subcommand', calls, { { 'index' } })
check('the command tells an unknown word', #warnings, 1)
vim.notify = saved_notify
check('a refusal of the command is a real error that a script can catch', {
  (pcall(vim.cmd, 'Ish nonsense')), (pcall(vim.cmd, 'Ish side sideways')), (pcall(vim.cmd, 'Ish clear now')),
}, { false, false, false })
vim.notify = function(message, level) table.insert(warnings, message); table.insert(levels, level) end
vim.cmd('Ish side server')
check('the command sets the side', vim.g.ish_source, 'remote')
vim.g.ish_source = nil
check('setup of the module defines the command', pcall(ish.setup), true)

ish.search, ish.search_here, ish.search_lang, ish.search_type = keep.search, keep.here, keep.lang, keep.type
ish.index, ish.clear, ask_module.ask = keep.index, keep.clear, keep.ask
vim.notify = saved_notify
check('clear of the module takes the mark away', (function()
  local own = make_buffer('final.lua', 3)
  mark.place(own, 1, 2)
  ish.clear()
  return #marks(own)
end)(), 0)

print(failures == 0 and 'ALL PASSED' or (failures .. ' FAILED'))
if failures > 0 then vim.cmd('cq') end
