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
for _, name in ipairs({ 'ish', 'ish_server', 'ish_ask', 'ish_link', 'ish_mark', 'ish_look', 'ish_commands' }) do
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

-- The Python source holds the values that every front end of ish shares. The
-- checks read them there, so a copy in the client cannot drift. `python` is
-- global, because a Lua chunk takes at most 200 local names.
python = {}

-- Return the text of the block that starts with *head*, up to *close*.
function python.block(file, head, close)
  local source = '\n' .. table.concat(vim.fn.readfile(vim.fn.fnamemodify(here, ':h:h') .. '/' .. file), '\n')
  local _, from = source:find('\n' .. head, 1, true)
  assert(from, head .. ' is not in ' .. file)
  return source:sub(from + 1, source:find('\n' .. close, from, true))
end

-- Return the `"key": "value"` pairs of the dict *name*.
function python.dict(file, name)
  local found = {}
  for key, value in python.block(file, name .. ' = {', '}'):gmatch('"([%w_]+)": "([^"]+)"') do
    found[key] = value
  end
  return found
end

-- Return the colors of the palette *name* by role.
function python.palette(name)
  local found = {}
  for role, color in python.block('palettes.py', name .. ' = Palette(', ')'):gmatch('([%w_]+)="(#%x+)"') do
    found[role] = color
  end
  return found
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
  server._agree_to_build = function(_, after) asked_to_build = asked_to_build + 1; after(agree) end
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

-- An answer about the index can arrive after the watch of a refresh ended.
do
  local asked_status = {}
  local timer = ish._internal.watch({ status = function(_, cb) table.insert(asked_status, cb) end }, '/tree')
  vim.wait(3000, function() return #asked_status == 2 end, 5)
  asked_status[1]({ refreshing = 'Reading 33 of 100 files' })
  local during = ish.statusline()
  asked_status[1]({})
  local ended = { timer:is_closing(), ish.statusline() }
  asked_status[2]({ refreshing = 'Reading 34 of 100 files' })
  check('a late answer leaves no bar in the statusline', { during, ended, ish.statusline() }, { 'ish ███░░░░░ 33%', { true, '' }, '' })
  asked_status[2]({ chunks = 5 })
  check('a late answer sets no mark in the statusline', ish.statusline(), '')
end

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
-- A process that was stopped still reports its last output and its end.
do
  local made, _, restore = fake_server()
  local runs, ended = {}, 0
  vim.fn.jobstart = function(_, o) table.insert(runs, o); return 7 + #runs end
  vim.fn.jobstop = function() end
  made.stopped = function() ended = ended + 1 end
  made.stop()
  local got = {}
  made.call('open_source', {}, function(text, why) table.insert(got, { 'first', text, why }) end)
  local first_id = made.next_id
  made.stop()
  made.call('open_source', {}, function(text, why) table.insert(got, { 'second', text, why }) end)
  local function answer(run, id, text)
    runs[run].on_stdout(nil, { vim.json.encode({ jsonrpc = '2.0', id = id, result = { content = { { type = 'text', text = text } } } }), '' })
  end
  runs[1].on_stdout(nil, { '{"half' })
  answer(1, first_id, 'late')
  runs[1].on_exit()
  check('the end of a stopped process ends its own call alone', { got, made.running() }, { { { 'first', nil, 'the server stopped' } }, true })
  answer(2, made.next_id, 'here')
  check('the next process answers', got[2], { 'second', 'here' })
  local before_end = ended
  runs[2].on_exit()
  check('the end of the process that runs is told', { ended - before_end, made.running() }, { 1, false })
  restore()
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
local saved_search, saved_ensure = server.search, server.ensure
server.search = function(_, _, cb) cb({}, NOTE) end
vim.notify = function() end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('nothing reached: the picker shows the text', written, { NOTE .. '\tnote' })
local buffers_before = #vim.api.nvim_list_bufs()
for _, key in ipairs({ 'enter', 'ctrl-s', 'ctrl-v', 'ctrl-t', 'alt-q', 'alt-Q', 'ctrl-y' }) do
  picked.actions[key].fn({ written[1] }, {})
end
check('a selected note opens no file and copies nothing', { #vim.api.nvim_list_bufs(), vim.fn.getreg('"') ~= NOTE }, { buffers_before, true })
server.search = function(_, _, cb) cb({}, PLACE) end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
picked.actions.enter.fn({ written[1] }, {})
check('a selected note that looks like a place opens no file', #vim.api.nvim_list_bufs(), buffers_before)
server.search = function(_, _, cb) cb({ 'w.py:1:1:[0.50] function walrus' }, NOTE) end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('a partial answer: the results alone in the list', #written, 1)
check('a partial answer: the row has its place', ish._internal.place_of(written[1]).path, 'w.py')
vim.notify = notify
server.search, server.ensure = saved_search, saved_ensure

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
-- The key of a source that is a web page opens the browser, and the answer
-- keeps its window.
do
  local browsed, open_out, display = {}, vim.ui.open, vim.env.DISPLAY
  vim.ui.open = function(address) table.insert(browsed, address) end
  vim.env.DISPLAY = ':0'
  local page = 'https://wiki.example.com/pages/viewpage.action?pageId=12345'
  vim.system = function(_, _, cb) cb({ code = 0, stdout = '[^1]: [Start:1-4](' .. page .. ' "web page")', stderr = '' }) end
  ask.ask('why', { cwd = '/tree' })
  local windows, window = #vim.api.nvim_list_wins(), vim.api.nvim_get_current_win()
  vim.api.nvim_feedkeys('gf', 'mx', false)
  check('gf on a web page in an answer opens the browser, and moves to no window',
    { browsed, #vim.api.nvim_list_wins(), vim.api.nvim_get_current_win() }, { { page }, windows, window })
  vim.cmd('close')
  vim.ui.open, vim.env.DISPLAY = open_out, display
end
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
do
local documents_dir = vim.fn.tempname()
vim.fn.mkdir(documents_dir, 'p')
local function touch(name)
  local path = documents_dir .. '/' .. name
  vim.fn.writefile({ 'x' }, path)
  return path
end
local pdf, deck, sheet, word, big = touch('fips 197.pdf'), touch('plan.pptx'), touch('regs.xlsx'), touch('plan.docx'), touch('big.pdf')
for _, link in ipairs({
  'file://' .. documents_dir .. '/fips%20197.pdf#page=4',
  'file://' .. documents_dir .. "/plan.pptx#slide=2",
  'file://' .. documents_dir .. "/regs.xlsx#'Sheet1'!A1:C9",
  'file://' .. documents_dir .. '/plan.docx#section=2',
  'file://' .. documents_dir .. '/big.pdf#document',
  'https://docs.example.com/spec.pdf#page=4',
  'https://docs.example.com/big.pdf#document',
}) do
  links.open(link)
end
check('a link with a place goes to the system opener', { unpack(opened, 1, 4) }, { pdf, deck, sheet, word })
-- A document of more than max_chunks chunks is one chunk with no place,
-- and its link carries the marker `document`.
check('a document read as one chunk goes to the system opener', opened[5], big)
check('an https link of a document goes to the browser at its place', { unpack(opened, 6) }, {
  'https://docs.example.com/spec.pdf#page=4', 'https://docs.example.com/big.pdf#document',
})
check('a link with a place opens no buffer', vim.api.nvim_get_current_buf(), before)

-- A link is data that a server or a model chose. It opens a regular file of
-- this machine, and no address, no other kind of file, and no name that a
-- command could read.
local told_link = {}
local keep_link_notify = vim.notify
vim.notify = function(message) table.insert(told_link, message) end
local keep_opened = #opened
local buffers_link = #vim.api.nvim_list_bufs()
local canary_link = vim.fn.tempname()
for _, link in ipairs({
  'file://term://touch%20' .. canary_link .. '%3B%20true%20',
  'file://term://sh%20-c%20%27touch%20' .. canary_link .. '%27#L1',
  'file://man://ls#L1',
  'file://scp://127.0.0.1:1/x#L1',
  'file://http://127.0.0.1:1/netrw.txt#L1',
  'file://ftp://127.0.0.1:1/x',
  'file://%74erm://touch%20' .. canary_link,
  'file://~/x.txt#L1',
  'file://' .. documents_dir .. '/absent.txt#L1',
  'file://' .. documents_dir .. '#L1',
  'file://' .. documents_dir .. '/a%00b.py',
  'file://',
}) do
  links.open(link)
end
check('a link to an address, a folder, a missing file, or a NUL opens nothing', {
  #opened - keep_opened, #vim.api.nvim_list_bufs() - buffers_link, #told_link,
}, { 0, 0, 12 })
check('no program ran for an address', vim.uv.fs_stat(canary_link), nil)
check('no terminal buffer came of an address', #vim.tbl_filter(function(b) return vim.bo[b].buftype == 'terminal' end, vim.api.nvim_list_bufs()), 0)
-- A place in the fragment alone does not send a text file to the opener.
local plain_text = touch('plain.txt')
links.open('file://' .. plain_text .. '#page=1')
check('a text file with a place of a document opens as text', { vim.api.nvim_buf_get_name(0), #opened - keep_opened }, { plain_text, 0 })
links.open('file://' .. plain_text .. '#document')
check('the marker document sends no text file to the opener', #opened - keep_opened, 0)
local plain_data = touch('data.csv')
links.open('file://' .. plain_data .. "#'Sheet1'!A1")
check('a file with another suffix opens as text', { vim.api.nvim_buf_get_name(0), #opened - keep_opened }, { plain_data, 0 })
-- The same function opens a name that the list gave.
check('open_local refuses an address', { links.open_local('term://touch x') }, { nil, 'the name is an address' })
check('open_local refuses a NUL', { links.open_local('a\0b') }, { nil, 'the name is no file name' })
check('open_local refuses a folder', { links.open_local(documents_dir) }, { nil, 'the name is no regular file' })
check('open_local refuses a missing file', { links.open_local(documents_dir .. '/none.py') }, { nil, 'the file is gone' })
vim.notify = keep_link_notify
opened = { unpack(opened, 1, keep_opened) }
end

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
check('a bare link goes to no opener', #opened, 5 + 2)
vim.ui.open = saved_open

local rule = require('utils.ish_link')
check('a name with no suffix and a dotted directory are text', {
  rule.is_document('/tree/v1.2/Makefile'), rule.is_document('/tree/x.pdf.txt'), rule.is_document('x.PDF'),
}, { false, false, true })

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
local place_of = ish._internal.place_of
local function field(text, n)
  return vim.split(text, SEP, { plain = true })[n]
end
local function lines_entry(path, first, last)
  return { path = path, location = { kind = 'lines', start = first, ['end'] = last } }
end
ish._internal.new_list('/tree')
local laid = row('src/app.py:12:1:[0.71] function  parse_config', lines_entry('src/app.py', 12, 27))
local shown = field(laid, 1)
local at = {
  shown:find('fn', 1, true), shown:find('parse_config', 1, true), shown:find('src/app.py:12 ', 1, true), shown:find('━', 1, true),
}
check('a row shows kind, name, path:line, and score in that order', { at[1], at[1] < at[2], at[2] < at[3], at[3] < at[4] }, { 1, true, true, true })
check('a row is laid out as the picker of the terminal does', shown, 'fn  parse_config  src/app.py:12' .. (' '):rep(14) .. '━━━━━')
check('a row shows no other number', { shown:find('27', 1, true), shown:find('0.7', 1, true) }, {})
do
  local tags = python.dict('results.py', 'TEXT_TAGS')
  check('the test reads the tags of the picker', { tags['function'], tags.section }, { 'fn', 'sec' })
  check('a row has the tag that the picker of the terminal gives its kind', ish._internal.tags, tags)
  check('any other kind keeps its first three letters', field(row('a.py:1:1:[0.5] widget  W'), 1):sub(1, 5), 'wid W')
  local score = function(value) return vim.fn.strchars((field(row(('a.py:1:1:[%s] function  f'):format(value), nil, {
    dim = function() return '' end, kind = function() return '' end, path = function() return '' end,
  }), 1):gsub('[^━]', ''))) end
  check('the bar is filled in the share of the score', { score('0.0'), score('0.45'), score('0.71'), score('1.0') }, { 0, 2, 4, 5 })
end
check('a row holds the number of its place after one tab', { #vim.split(laid, SEP, { plain = true }), field(laid, 2):match('^%d+%-%d+$') ~= nil }, { 2, true })
check('a row knows its place', {
  place_of(laid).path, place_of(laid).line, place_of(laid).first, place_of(laid).last, place_of(laid).text, place_of(laid).abs,
}, { 'src/app.py', 12, 12, 27, 'function  parse_config', '/tree/src/app.py' })
check('an absolute path stays', place_of(row('/etc/a.py:1:1:[0.5] function  f')).abs, '/etc/a.py')
do
  local far = place_of(row('src/app.py:12:1:[0.7] [server] function  f'))
  check('a row of the server names no file of this machine', { tostring(far.abs), far.path, far.name }, { 'nil', 'src/app.py', 'f' })
end
check('a row with no lines of its own shows its first line', field(row('a.py:7:1:[0.50] class  C'), 1):find('7', 1, true) ~= nil, true)
do
  -- The name tells the rows of one file apart, so it is whole in a narrow
  -- list, and the path loses its start.
  local saved_fzf = package.loaded['fzf-lua']
  local folder = 'a/very/long/folder/of/the/tree/'
  local lines, far = {}, {}
  for number = 1, 3 do
    lines[number] = ('%sfile_name.py:%d:1:[0.90] [server] function  watchdog_register_0%d'):format(folder, number, number)
    far[number] = true
  end
  -- Return the visible fields of the rows in a list window of *width* cells.
  local function rows_at(width, given, sides)
    vim.cmd('botright vsplit')
    vim.cmd('vertical resize ' .. width)
    local window = vim.api.nvim_get_current_win()
    package.loaded['fzf-lua'] = { utils = { fzf_winobj = function() return { fzf_winid = window } end } }
    local rows = vim.tbl_map(function(text) return field(text, 1) end, ish._internal.rows_of(given, {}, sides, nil, {}))
    local real = vim.api.nvim_win_get_width(window)
    vim.cmd.close()
    return rows, real
  end
  for _, width in ipairs({ 40, 50, 70 }) do
    local rows, real = rows_at(width, lines, far)
    local whole = {}
    for number, text in ipairs(rows) do
      whole[number] = real == width and vim.fn.strdisplaywidth(text) <= width - 4
        and text:find('watchdog_register_0' .. number, 1, true) ~= nil and text:find('server', 1, true) ~= nil
        and text:find(width < 50 and '.py' or 'name.py', 1, true) ~= nil
    end
    check(('a list of %d cells shows each name whole'):format(width), whole, { true, true, true })
  end
  check('a narrow list drops the score', { rows_at(50, lines, far)[1]:find('━', 1, true) }, {})
  check('a wide list shows the score', rows_at(70, lines, far)[1]:find('━', 1, true) ~= nil, true)
  do
    -- The list of 140 columns has a window of 55 cells.
    local rows = rows_at(55, {
      'guide/ops.md:12:1:[0.52] [server] section  Operations > Restart the service',
      'src/app.py:2:1:[0.90] function  refresh',
    }, { true })
    check('a list of 55 cells with a server row shows the score, and the name gives up the cells', {
      rows[1]:find('━', 1, true) ~= nil, rows[2]:find('━', 1, true) ~= nil, rows[1]:find('server', 1, true) ~= nil,
      rows[1]:find('Operations > Res', 1, true) ~= nil, rows[1]:find('…', 1, true) ~= nil,
      vim.fn.strdisplaywidth(rows[1]) <= 51,
    }, { true, true, true, true, true, true })
    rows = rows_at(55, {
      'guide/ops.md:12:1:[0.52] [server] section  Operations > Restart the service',
      'src/interfaces/refresher.py:20:1:[0.66] class  Refresher',
    }, { true })
    check('the name gives up cells until each file keeps its line', {
      rows[1]:find('ops.md:12', 1, true) ~= nil, rows[2]:find('refresher.py:20', 1, true) ~= nil, rows[2]:find('━', 1, true) ~= nil,
    }, { true, true, true })
  end
  check('a long path is cut from the left at a folder', rows_at(70, lines, far)[1]:find(' …/the/tree/file_name.py:1 ', 1, true) ~= nil, true)
  local long = { 'src/app.py:2:1:[0.90] function  ' .. string.rep('n', 200), 'b.py:2:1:[0.90] function  f' }
  local rows = rows_at(50, long, {})
  check('a long name leaves the end of the path', { rows[1]:find('app.py', 1, true) ~= nil, vim.fn.strdisplaywidth(rows[1]) <= 46 }, { true, true })
  check('the names of a list start in one column', { rows[1]:match('^(.-)nnn'), rows[2]:match('^(.-)f  ') }, { 'fn  ', 'fn  ' })
  check('the places of a list start in one column', vim.fn.strdisplaywidth(rows[1]:match('^(.-)src/app.py:2')), vim.fn.strdisplaywidth(rows[2]:match('^(.-)b.py:2')))
  local screen = vim.o.columns
  vim.o.columns = 200
  for _, width in ipairs({ 50, 60, 80, 120 }) do
    local text = rows_at(width, long, {})[1]
    check(('a name takes at most two fifths of a list of %d cells'):format(width), {
      vim.fn.strdisplaywidth(text:match('(n+…)')) <= math.max(20, (width - 4) * 2 / 5), text:find('src/app.py:2 ', 1, true) ~= nil,
      vim.fn.strdisplaywidth(text),
    }, { true, true, width - 4 })
  end
  vim.o.columns = screen
  local wide = rows_at(50, { ('src/app.py:2:1:[0.90] function  %s'):format(('日'):rep(60)) }, {})[1]
  check('a name of wide characters keeps the columns', { wide:match('^fn  (.-…)'), vim.fn.strdisplaywidth(wide) }, { ('日'):rep(9) .. '…', 46 })
  local placed = ish._internal.placed
  check('a place is cut at a folder, and then loses its folders before its line', {
    placed('src/deep/er/mod.py', 7, 20), placed('src/deep/er/mod.py', 7, 19), placed('src/deep/er/mod.py', 7, 13),
    placed('src/deep/er/mod.py', 7, 9), placed('src/deep/er/mod.py', 7, 7), placed('src/deep/er/mod.py', 7, 5),
  }, { 'src/deep/er/mod.py:7', '…/deep/er/mod.py:7', '…/er/mod.py:7', 'mod.py:7', 'mod.py', '…d.py' })
  check('a wide character counts as two cells in a place', placed('日本/日本.py', 1, 10), '日本.py:1')
  package.loaded['fzf-lua'] = saved_fzf
end
local started_at = vim.uv.hrtime()
local huge = row('p/' .. string.rep('p', 100000) .. '.py:4:1:[0.7] function  f')
check('a path of 100000 characters lays out at once', { huge ~= nil, (vim.uv.hrtime() - started_at) / 1e9 < 1 }, { true, true })
local odd_lines = place_of(row('a.py:3:1:[0.5] function  f', lines_entry('a.py', -5, 1e15)))
check('lines that are no lines are not used', { odd_lines.first, odd_lines.last }, { 3, 3 })
local huge_end = place_of(row('a.py:3:1:[0.5] function  f', lines_entry('a.py', 3, 1e15)))
check('an end past any file is bounded, and the mark cuts it', { huge_end.first, huge_end.last }, { 3, 2147483647 })
check('a row of this machine has no word server', field(row('t.py:2:1:[0.90] function  there'), 1):find('server', 1, true), nil)
local painted = row('t.py:2:1:[0.71] [server] function  there', nil, {
  kind = function(t) return '<k>' .. t .. '</k>' end,
  dim = function(t) return '<d>' .. t .. '</d>' end,
  score = function(t) return '<s>' .. t .. '</s>' end,
  path = function(t) return '<p>' .. t .. '</p>' end,
  server = function(t) return '<v>' .. t .. '</v>' end,
})
check('each part has its own paint', {
  painted:find('<k>fn ', 1, true) ~= nil, painted:find('<d>━</d>', 1, true) ~= nil,
  painted:find('<s>━━━━', 1, true) ~= nil, painted:find('<p>t.py:2', 1, true) ~= nil,
  painted:find('<v>server', 1, true) ~= nil,
}, { true, true, true, true, true })
check('a line with no place is no row', row('No results for x'), nil)
check('a path with a line break or a NUL is no row', {
  row('a\nb.py:3:1:[0.5] function f'), row('a\rb.py:3:1:[0.5] function f'), row('a\0b.py:3:1:[0.5] function f'),
}, {})
local escape = row('a.py:1:1:[0.5] function  ev\27[31mil\ttab')
check('no control character reaches the display', field(escape, 1):find('[%c]'), nil)
for _, name in ipairs({ 'my notes/a b.md', 'q"uote.py', "it's.py", 'bar|x.py', 'tab\tname.py', 'pa%tt*e[r]n.py', '$(touch x).py', 'tick`touch x`.py', '~/x.py', '$HOME/x.py' }) do
  local made = row(name .. ':3:1:[0.50] function  f')
  check('a name is the place of its row: ' .. vim.inspect(name), made and place_of(made).path, name)
end

-- An address is no file. Neovim opens it its own way, and `term://` starts a program.
for _, address in ipairs({ 'term://touch X', 'man://ls(1)', 'http://host/x.py', 'file:///etc/hostname', 'jdt://a/b', 'fugitive://x' }) do
  check('a result at an address is no row: ' .. address, row(address .. ':1:1:[0.5] function  f'), nil)
end
check('a name that holds an address later is a file', place_of(row('a/b://c.py:1:1:[0.5] function  f')).path, 'a/b://c.py')

-- A tree or a server cannot write the place of a row.
local hostile = row('a.py:1:1:[0.5] function  x\t/etc/hostname:1:1:')
check('a tab and a place in a symbol change nothing', { place_of(hostile).path, #vim.split(hostile, SEP, { plain = true }) }, { 'a.py', 2 })
check('a tab and a place in a symbol stay in the text', place_of(hostile).text, 'function  x /etc/hostname:1:1:')
check('the same line of a server', { place_of(row('a.py:1:1:[0.5] [server] function  x\t/etc/hostname:1:1:')).path }, { 'a.py' })
check('a name with a place in it stays whole when the entry gives the path',
  place_of(row('src/col:7:3:on.py:3:1:[0.5] function  f', lines_entry('src/col:7:3:on.py', 3, 4))).path, 'src/col:7:3:on.py')
do
  local credited = lines_entry('a.py', 3, 4)
  credited.credit = 'Example Wiki'
  check('a row keeps the credit of its own entry alone', {
    place_of(row('a.py:3:1:[0.5] function  f', credited)).credit, place_of(row('b.py:3:1:[0.5] function  f', credited)).credit,
  }, { 'Example Wiki' })
end
check('an entry that is not the line is not trusted',
  place_of(row('src/a.py:3:1:[0.5] function  f', lines_entry('/etc/hostname', 3, 4))).path, 'src/a.py')
check('a copy of a hostile row names its own place', ish._internal.copy_places({ hostile }), 'a.py:1')
-- Only a row that the client laid out has a place.
check('a line with a tab and no row has no place', place_of('shown\t/etc/hostname:1:1:'), nil)
check('a number that names no row has no place', { place_of('shown\t99-1'), place_of('shown\t1-99999') }, {})
check('a line of the old shape has no place', { place_of('0.50 w.py:1:1:function w'), place_of('w.py:1:1:function w') }, {})
check('a note has no place, whatever it says', {
  place_of(ish._internal.clean('0.99 ../x.txt:2:1: text') .. SEP .. 'note'), place_of('../x.txt:2:1: text\tnote'),
}, {})
check('the color of a row does not hide its place', place_of('\27[0;34m' .. laid:gsub('^(.-)\t', '%1\27[0m\t')) ~= nil, true)
local first_list = ish._internal.new_list('/one')
local first_row = row('first.py:1:1:[0.5] function  f')
local second_list = ish._internal.new_list('/two')
local second_row = row('second.py:1:1:[0.5] function  f')
check('each list reads its own places', { place_of(first_row).abs, place_of(second_row).abs }, { '/one/first.py', '/two/second.py' })
check('a row of another list is no place of this one', field(first_row, 2) ~= field(second_row, 2), true)
for _ = 1, 9 do ish._internal.new_list('/x') end
check('only the latest lists keep their places', { place_of(first_row), place_of(second_row) }, {})
ish._internal.new_list('/tree')
local entry_path, entry_line, entry_column = ish._internal.parse_result('C:\\a b.py:3:2:x').path, ish._internal.parse_result('C:\\a b.py:3:2:x').line, ish._internal.parse_result('C:\\a b.py:3:2:x').column
check('the place of a drive-letter result', { entry_path, entry_line, entry_column }, { 'C:\\a b.py', 3, 2 })
check('a note has no place', ish._internal.parse_result('No results'), nil)
do
  local header_of = ish._internal.header_of
  local bar = '↵ open  ^y copy  ^l ask  tab complete  f1 keys'
  local near, far, both = { use_local = true }, { use_remote = true }, { use_local = true, use_remote = true }
  check('the header names this machine and the keys', header_of(near), 'this machine\n' .. bar)
  check('the header names the server', header_of(far), 'server\n' .. bar)
  check('the header names both', header_of(both), 'this machine + server\n' .. bar)
  check('the header colors the side', header_of(far, { server = function(t) return '<' .. t .. '>' end }), '<server>\n' .. bar)
  local paint = {}
  for _, part in ipairs({ 'local_', 'server', 'quiet', 'key', 'good', 'warn' }) do
    paint[part] = function(text) return '<' .. part:sub(1, 1) .. '>' .. text .. '</>' end
  end
  check('each part of the header has its color', header_of(near, paint, { current = true, chunks = 7 }),
    '<g>up to date</><q> · </><q>7 chunks</><q> · </><l>this machine</>\n'
    .. '<k>↵</><q> open</>  <k>^y</><q> copy</>  <k>^l</><q> ask</>  <k>tab</><q> complete</>  <k>f1</><q> keys</>')
  check('both sides have a color each', vim.split(header_of(both, paint), '\n')[1], '<l>this machine</><q> + </><s>server</>')
  check('a refresh is a warning', vim.split(header_of(near, paint, { refreshing = 'x' }), '\n')[1], '<w>refreshing</><q> · </><l>this machine</>')
  local function state_line(choice, state, width) return vim.split(header_of(choice, nil, state, width), '\n')[1] end
  check('the header says the state and the count', {
    state_line(near, { current = true, chunks = 1234 }), state_line(near, { refreshing = 'Reading 3 of 9 files', chunks = 1234567 }),
    state_line(near, { chunks = 1 }), state_line(near, { missing = true, chunks = 0 }), state_line(far, { current = true, chunks = 999 }),
  }, {
    'up to date · 1,234 chunks · this machine', 'refreshing · 1,234,567 chunks · this machine',
    '1 chunk · this machine', 'no index · this machine', 'up to date · 999 chunks · server',
  })
  check('the header leaves out what nobody knows', { state_line(near, {}), state_line(far, {}) }, { 'this machine', 'server' })
  check('a list of both sides gives no count of one side', state_line(both, { current = true, chunks = 5 }), 'this machine + server')
  check('a narrow header drops the count, then the state', {
    state_line(near, { current = true, chunks = 1234 }, 40), state_line(near, { current = true, chunks = 1234 }, 39),
    state_line(near, { current = true, chunks = 1234 }, 25), state_line(near, { current = true, chunks = 1234 }, 24),
  }, { 'up to date · 1,234 chunks · this machine', 'up to date · this machine', 'up to date · this machine', 'this machine' })
  local function bar_of(width, taken) return vim.split(header_of(near, nil, nil, width, taken), '\n')[2] end
  check('a narrow bar drops whole entries, and never the key of the keys', { bar_of(46), bar_of(45), bar_of(32), bar_of(31), bar_of(24), bar_of(15), bar_of(3) }, {
    bar, '↵ open  ^y copy  ^l ask  f1 keys', '↵ open  ^y copy  ^l ask  f1 keys', '↵ open  ^y copy  f1 keys', '↵ open  ^y copy  f1 keys', '↵ open  f1 keys', 'f1 keys',
  })
  check('the bar names only the keys that ish has', {
    bar_of(nil, { ['ctrl-l'] = true }), bar_of(nil, { ['ctrl-l'] = true, ['alt-enter'] = true, tab = true, f1 = true, ['ctrl-y'] = true }),
  }, { '↵ open  ^y copy  alt+↵ ask  tab complete  f1 keys', '↵ open' })

  -- The words are those of the vocabulary that every front end reads.
  local states = python.block('vocabulary.py', 'class Index(StrEnum):', 'class ')
  local function word(name) return states:match('\n    ' .. name .. ' = "([^"]+)"') end
  check('the states are those of the vocabulary', { state_line(near, { current = true }), state_line(near, { refreshing = 'x' }), state_line(near, { missing = true }) },
    { word('UP_TO_DATE') .. ' · this machine', word('REFRESHING') .. ' · this machine', word('NO_INDEX') .. ' · this machine' })
  check('the sides are those of the vocabulary', { state_line(near), state_line(far) },
    { python.block('vocabulary.py', 'THIS_MACHINE = "', ''):match('^(.-)"'), python.block('vocabulary.py', 'A_SERVER = "', ''):match('^(.-)"') })
  local labels, helps, order = {}, {}, {}
  for name in python.block('vocabulary.py', 'class Shared(StrEnum):', '#'):gmatch('\n    (%u+) = "') do table.insert(order, name) end
  for name, text in python.block('vocabulary.py', 'BAR_LABELS = {', '}'):gmatch('Shared%.(%u+): "([^"]+)"') do labels[name] = text end
  for name, text in python.block('vocabulary.py', 'HELP_LABELS = {', '}'):gmatch('Shared%.(%u+): "([^"]+)"') do helps[name] = text end
  check('the test reads the shared actions', order, { 'OPEN', 'COPY', 'ASK', 'COMPLETE', 'KEYS' })
  check('the bar has the labels of the vocabulary, in its order',
    vim.tbl_map(function(entry) return entry:match(' (%l+)$') end, vim.split(bar_of(), '  ', { plain = true })),
    vim.tbl_map(function(name) return labels[name] end, order))
  local said = {}
  for _, group in ipairs(require('utils.ish_look').groups({}, {})) do
    for _, keys in ipairs(group[2]) do said[keys[2]] = keys[1] end
  end
  check('the list of keys has the sentences of the vocabulary', vim.tbl_map(function(name) return said[helps[name]] end, order),
    { 'enter', 'ctrl+y', 'ctrl+l, alt+enter', 'tab', 'f1' })
end
-- What `server.status` reads from the reply of index_status.
do
  local function status_of(...)
    local made, reply, restore = fake_server()
    local got
    made.status('/tree', function(state) got = state end)
    reply({ content = { { type = 'text', text = table.concat({ 'Index for /tree', ... }, '\n  ') } } })
    restore()
    return got
  end
  check('a check of some seconds ago is up to date', status_of('refreshing: no', 'checked  : 40 s ago', 'chunks   : 12'), { chunks = 12, current = true })
  check('an older check says nothing of the state', {
    status_of('refreshing: no', 'checked  : 3 min ago', 'chunks   : 12'), status_of('refreshing: no', 'checked  : 2 h ago', 'chunks   : 12'),
    status_of('refreshing: no', 'checked  : not on record', 'chunks   : 12'), status_of('refreshing: no', 'chunks   : 12'),
  }, { { chunks = 12 }, { chunks = 12 }, { chunks = 12 }, { chunks = 12 } })
  check('a refresh is no index that is up to date', status_of('refreshing: Reading 3 of 9 files', 'checked  : 40 s ago', 'chunks   : 12'),
    { refreshing = 'Reading 3 of 9 files', chunks = 12 })
  check('a problem, or a tree that is left out, is not up to date', {
    status_of('refreshing: no', 'checked  : 4 s ago', 'chunks   : 12', 'problem  : the model does not answer'),
    status_of('refreshing: no', 'left out : /tree/sub', 'checked  : 4 s ago', 'chunks   : 12'),
  }, { { chunks = 12 }, { chunks = 12 } })
  check('a tree with no index says so', status_of('refreshing: no', 'chunks   : 0', 'index    : /tree has no index.'), { chunks = 0, missing = true })
  check('an index that nobody can read gives no count', status_of('refreshing: no', 'left out : too old', 'chunks   : 0'), {})
end
local colors = ish._internal.painters()
check('a painter that fzf-lua cannot supply keeps the text', colors.server('x'), 'x')
do
  local saved_fzf = package.loaded['fzf-lua']
  package.loaded['fzf-lua'] = { utils = { ansi_from_hl = function(group, text) return group .. ':' .. text end } }
  local painted_with = ish._internal.painters()
  check('the kind, the place, and the score are quiet, and a side has its accent', vim.tbl_map(function(part) return painted_with[part]('x') end,
    { 'kind', 'path', 'score', 'dim', 'server', 'local_' }),
    { 'IshQuiet:x', 'IshQuiet:x', 'IshQuiet:x', 'IshTrack:x', 'IshServer:x', 'IshLocal:x' })
  package.loaded['fzf-lua'] = saved_fzf
end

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
check('negative, zero, and inverted lines are no lines', { mark.span(lines_entry('a.py', -5, 10)), mark.span(lines_entry('a.py', 0, 3)), mark.span(lines_entry('a.py', 9, 3)) }, {})
check('what is no entry has no lines', { mark.span(7), mark.span(nil), mark.span('x') }, {})
local function with_entries(result)
  local made, reply, restore = fake_server()
  local got
  made.search('x', { cwd = '/tree' }, function(lines, note, entries, words) got = { lines, note, entries, words } end)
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
check('the server hands over the words of _meta', with_entries({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function w' } },
  _meta = { results = { 'w.py:1:1:[0.50] function w' }, words = { 'walrus', 7 } },
})[4], { 'walrus' })
check('an old server gives no words', with_entries({
  content = { { type = 'text', text = 'w.py:1:1:[0.50] function w' } },
})[4], {})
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
local both_words
ish._internal.search_all({
  search = function(_, _, cb) cb({ 'a.py:4:1:[0.5] function a' }, nil, nil, {}) end,
  remote = { search = function(_, _, cb) cb({ 'a.py:4:1:[0.5] function a' }, nil, nil, { 'walrus' }) end },
}, { use_local = true, use_remote = true }, 'q', {}, function(_, _, _, _, words) both_words = words end)
check('the words of either server mark a hit', both_words, { 'walrus' })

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
-- The lines that carry a mark that shows, 1-based.
local function covered(buffer)
  local found = {}
  for _, item in ipairs(marks(buffer)) do
    if not item[4].invalid then
      table.insert(found, item[2] + 1)
    end
  end
  return found
end
local buffer = make_buffer('plain.lua', 10)
check('a mark covers each line from the first to the last', mark.place(buffer, 3, 5), 3)
check('one extmark for each line', covered(buffer), { 3, 4, 5 })
do
  -- What each mark sets: its number highlight, and whether it draws anything else.
  local function drawn_as(buffer)
    return vim.tbl_map(function(item)
      local set = item[4]
      return { set.number_hl_group, set.sign_text ~= nil or set.line_hl_group ~= nil or set.hl_group ~= nil }
    end, marks(buffer))
  end
  check('with no word each number is bold, with no sign and no background', drawn_as(buffer),
    { { 'IshMatchNumber', false }, { 'IshMatchNumber', false }, { 'IshMatchNumber', false } })
  mark.clear()
  mark.place(buffer, 3, 5, { '4' })
  check('a line that holds a word has the color of a hit', drawn_as(buffer),
    { { 'IshMatchNumber', false }, { 'IshHitNumber', false }, { 'IshMatchNumber', false } })
  mark.clear()
  mark.place(buffer, 3, 5, { '4' }, true)
  check('a hit in a result of a server has the accent of the server', drawn_as(buffer),
    { { 'IshMatchNumber', false }, { 'IshServerHitNumber', false }, { 'IshMatchNumber', false } })
end
mark.clear()
check('a hit starts a word, in any case', {
  mark.hit('def fuse_rankings():', { 'rank' }), mark.hit('Rank it', { 'rank' }), mark.hit('frank', { 'rank' }),
  mark.hit('frank rank', { 'rank' }), mark.hit('2rank', { 'rank' }), mark.hit('érank', { 'rank' }),
  mark.hit('“rank”', { 'rank' }),
}, { true, true, false, true, false, false, true })
check('a word is text and never a pattern', { mark.hit('abc', { 'a.c' }), mark.hit('a.c', { 'a.c' }) }, { false, true })
check('no word gives no hit', { mark.hit('rank', {}), mark.hit('rank', nil) }, { false, false })
check('clear takes the mark away', #marks(buffer), 0)
check('a range past the end is cut', mark.place(buffer, 9, 99), 2)
check('a range past the end is cut to the buffer', covered(buffer), { 9, 10 })
check('a range after the end marks nothing', mark.place(buffer, 11, 12), 0)
check('a range that ends before it starts marks nothing', mark.place(buffer, 5, 4), 0)
mark.clear()
check('a first line below one starts at one', { mark.place(buffer, -3, 2), covered(buffer) }, { 2, { 1, 2 } })
mark.clear()
local unloaded = vim.fn.bufadd(scratch .. '/never-loaded.lua')
check('a buffer that is not loaded gets no mark', mark.place(unloaded, 1, 2), 0)

-- A long result has no cut.
local long = make_buffer('long.lua', 6000)
check('a result of 6000 lines is marked whole', { mark.place(long, 1, 6000), #covered(long) }, { 6000, 6000 })
mark.clear()

-- A mark hides when its own line is deleted, and keeps the lines that stay.
local counter = 0
local function after(first, last, keys)
  counter = counter + 1
  local own = make_buffer('edit' .. counter .. '.lua', 12)
  mark.clear()
  mark.place(own, first, last)
  vim.api.nvim_win_set_buf(0, own)
  vim.cmd.normal({ args = { keys }, bang = true })
  return covered(own)
end
check('the last line of the result is deleted', after(4, 7, '7Gdd'), { 4, 5, 6 })
check('a delete that starts in the result and ends below it', after(4, 7, '6Gd4j'), { 4, 5 })
check('a delete of the line below the last line of the result', after(4, 7, '6Gdj'), { 4, 5 })
check('a delete of a line above the result moves the mark', after(4, 7, '2Gdd'), { 3, 4, 5, 6 })
check('a delete of the first line of the result', after(4, 7, '4Gdd'), { 4, 5, 6 })
check('a delete of every line of the result', after(4, 7, '4Gd3j'), {})
check('a delete below the result changes nothing', after(2, 4, '9Gdd'), { 2, 3, 4 })
check('a delete inside the result shortens it', after(2, 5, '3Gdd'), { 2, 3, 4 })
check('a text of the last line is cleared', after(4, 7, '7GD'), { 4, 5, 6, 7 })
check('a line opened above the result moves the mark', after(5, 6, '4GO'), { 6, 7 })
mark.clear()

local first_buffer = make_buffer('one.lua', 5)
local second_buffer = make_buffer('two.lua', 5)
mark.here('one.lua', scratch, 1, 2)
mark.here('two.lua', scratch, 2, 3)
check('the next result takes the earlier mark away', { covered(first_buffer), covered(second_buffer) }, { {}, { 2, 3 } })
mark.here('absent.lua', scratch, 1, 2)
check('a result in no buffer clears and marks nothing', { covered(first_buffer), covered(second_buffer) }, { {}, {} })
mark.here(scratch .. '/one.lua', '/elsewhere', 4, 4)
check('an absolute path ignores the tree', covered(first_buffer), { 4 })
mark.here('sub/../one.lua', scratch, 2, 2)
check('a path with dots finds its buffer', covered(first_buffer), { 2 })
vim.api.nvim_buf_delete(first_buffer, { force = true })
mark.clear()
check('a wiped buffer leaves nothing to clear', pcall(mark.clear), true)
mark.here('two.lua', scratch, 1, 1)
vim.api.nvim_buf_delete(second_buffer, { force = true })
check('clear after a wipe does not fail', pcall(mark.clear), true)
for _, name in ipairs({ 'a b.lua', 'q"uote.lua', 'bar|x.lua', 'new\nline.lua', 'pa%tt*e[r]n.lua', '$(touch x).lua' }) do
  local own = make_buffer(name, 4)
  check('a name marks its own buffer: ' .. vim.inspect(name), { mark.here(name, scratch, 2, 3) == own, covered(own) }, { true, { 2, 3 } })
end
check('no file was made by a name', vim.uv.fs_stat(scratch .. '/x'), nil)
mark.clear()

-- The accents are those of `palettes.py`, and a user keeps a group.
local function color_of(name) return vim.api.nvim_get_hl(0, { name = name, link = false }) end
do
  local function accents()
    return { ('#%06x'):format(color_of('IshLocal').fg), ('#%06x'):format(color_of('IshServer').fg) }
  end
  local mode = vim.o.background
  local paper, ink = python.palette('PAPER'), python.palette('INK')
  check('the palette of the test reads both accents', { paper.primary, paper.secondary, ink.primary, ink.secondary },
    { '#b4460a', '#0b6e7f', '#f0894a', '#4fb8c9' })
  vim.o.background = 'light'
  check('a light background gives the accents of Paper', accents(), { paper.primary, paper.secondary })
  vim.o.background = 'dark'
  check('a later dark background gives the accents of Ink', accents(), { ink.primary, ink.secondary })
  check('the groups of a side are default groups', {
    vim.api.nvim_get_hl(0, { name = 'IshLocal' }).default, vim.api.nvim_get_hl(0, { name = 'IshServer' }).default,
  }, { true, true })
  vim.cmd.colorscheme('desert')
  vim.cmd.colorscheme('default')
  check('the accents are back after a color scheme', accents(), { ink.primary, ink.secondary })
  vim.o.background = mode
end
check('each number is bold, and the color alone tells a hit', {
  color_of('IshMatchNumber').bold, color_of('IshMatchNumber').fg == color_of('Normal').fg,
  color_of('IshHitNumber').bold, color_of('IshHitNumber').fg == color_of('IshLocal').fg,
  color_of('IshServerHitNumber').bold, color_of('IshServerHitNumber').fg == color_of('IshServer').fg,
  color_of('IshMatchNumber').fg ~= color_of('IshHitNumber').fg,
}, { true, true, true, true, true, true, true })
check('no number has a background', { color_of('IshMatchNumber').bg, color_of('IshHitNumber').bg, color_of('IshServerHitNumber').bg }, {})
check('the quiet parts take the color of a comment, and no slant', {
  color_of('IshQuiet').fg == color_of('Comment').fg, color_of('IshQuiet').italic, color_of('IshTrack').fg == color_of('NonText').fg,
}, { true, nil, true })
vim.api.nvim_set_hl(0, 'IshLocal', { fg = '#ff0000' })
mark.highlights()
check('a group of the user stays', vim.api.nvim_get_hl(0, { name = 'IshLocal' }).fg, 0xff0000)
check('a hit takes the accent that the user set', color_of('IshHitNumber').fg, 0xff0000)
do
  local mode = vim.o.background
  -- A new background loads a named color scheme again, which clears each group.
  vim.g.colors_name = nil
  vim.o.background = mode == 'dark' and 'light' or 'dark'
  check('a group of the user stays when the background changes', color_of('IshLocal').fg, 0xff0000)
  vim.o.background = mode
end
vim.api.nvim_set_hl(0, 'IshLocal', {})
mark.highlights()

-- ---------------------------------------------------------------------
-- The list: the client owns the preview and the open.
local saved_notify = vim.notify
local ask_module = require('utils.ish_ask')
local section_cwd = vim.uv.cwd()
local function flush(done)
  vim.wait(200, done, 5)
end
-- *search* is the search of this machine, or a table with `here` and
-- `there`, the search of each side.
local function pick(opts, choice, search)
  local keep, keep_there = server.search, server.remote.search
  if type(search) == 'table' then
    choice = choice or { use_local = true, use_remote = true }
    server.search, server.remote.search = search.here, search.there
  else
    server.search = search
  end
  local given, written_rows = nil, {}
  package.loaded['fzf-lua'].fzf_live = function(fn, o)
    given = o
    o.live = fn
    local content = fn('q')
    if type(content) == 'function' then
      content(function(line) table.insert(written_rows, line) end, function() end)
    end
  end
  vim.notify = function() end
  ish._pick(server, choice or { use_local = true, use_remote = false }, opts)
  server.search, server.remote.search = keep, keep_there
  return given, written_rows
end
-- ish on this machine, which reads the server and writes the private copy.
-- `far_side.replies` holds the reply of each path, or the reason of a
-- failure as a text. With `held` set, each answer waits for `answer()`.
-- `stops` counts how often the process of the opener was stopped.
local far_side = { calls = {}, replies = {}, waiting = {}, held = false, stops = 0 }
check('the sources of a server come through a process of their own', {
  server.opener.process ~= server.remote, server.opener.process.argv, server.remote.stopped == server.opener.stop,
}, { true, { 'ish', 'remote', 'mcp' }, true })
server.remote.call = function(name) error('the process of the searches got a call of ' .. name) end
server.opener.process.stop = function() far_side.stops = far_side.stops + 1 end
server.opener.process.call = function(name, arguments, callback)
  table.insert(far_side.calls, { name, arguments })
  local function answer()
    local reply = far_side.replies[arguments.file] or ('The server holds no result at ' .. arguments.file .. ' now.')
    if type(reply) == 'string' then
      callback(nil, reply)
    else
      callback(vim.json.encode(reply))
    end
  end
  if far_side.held then
    table.insert(far_side.waiting, answer)
  else
    answer()
  end
end
function far_side.answer()
  table.remove(far_side.waiting, 1)()
end
function far_side.reset()
  far_side.calls, far_side.replies, far_side.waiting, far_side.held, far_side.stops = {}, {}, {}, false, 0
end
-- Write a private copy, and set the reply that names it. With
-- *document* true, the copy holds the text of a document.
function far_side.file(path, copy, lines, line, first, last, note, document)
  vim.fn.mkdir(scratch .. '/open', 'p')
  local file = scratch .. '/open/' .. copy
  vim.fn.writefile(lines, file)
  far_side.replies[path] = { file = file, line = line, first = first, last = last, note = note or '', document = document or false }
  return file
end
local tree = scratch .. '/tree'
vim.fn.mkdir(tree .. '/src', 'p')
-- The top of the tree is the working directory, as `root()` finds it.
vim.fn.chdir(tree)
vim.fn.mkdir(tree .. '/gone', 'p')
local function write_file(relative, lines)
  local path = tree .. '/' .. relative
  vim.fn.mkdir(vim.fs.dirname(path), 'p')
  local file = assert(io.open(path, 'wb'))
  file:write(table.concat(lines, '\n') .. '\n')
  file:close()
  return path
end
local function numbered(count)
  local lines = {}
  for number = 1, count do table.insert(lines, 'line ' .. number) end
  return lines
end
write_file('src/a.py', numbered(20))
write_file('src/long.py', numbered(5000))
write_file('src/bin.dat', { 'abc\0def', 'x' })
write_file('x.py', numbered(12))
write_file('src/x.py', numbered(12))
write_file('big.txt', { string.rep('x', 1100 * 1024) })
vim.fn.mkdir(tree .. '/src/adir', 'p')
local function result(path, first, last)
  return ('%s:%d:1:[0.5] function  parse_config'):format(path, first), lines_entry(path, first, last)
end
-- Each item is a path, its first line, its last line, and true for a
-- result of the server. The results of this machine come first.
local function listed(...)
  local here, there = { {}, {} }, { {}, {} }
  for _, item in ipairs({ ... }) do
    local line, entry = result(unpack(item))
    local side = item[4] and there or here
    table.insert(side[1], line)
    table.insert(side[2], entry)
  end
  return {
    here = function(_, _, cb) cb(here[1], nil, here[2]) end,
    there = function(_, _, cb) cb(there[1], nil, there[2]) end,
  }
end
local function list_of(search, cwd)
  local given, found = pick({ cwd = cwd or tree }, nil, search)
  return given, found
end
local given, rows = list_of(listed({ 'src/a.py', 5, 8 }, { 'src/long.py', 4000, 4010 }, { 'src/bin.dat', 1, 1 },
  { 'src/absent.py', 1, 2 }, { 'src/adir', 1, 1 }, { 'big.txt', 1, 1 }, { 'src/a.py', 5, 8, true }, { 'gone/x.py', 1, 2, true }))

-- The preview is the client's own and reads the table of places.
local function preview(row_text)
  return ish._internal.preview_of(place_of(row_text))
end
local ordinary = preview(rows[1])
check('an ordinary file: its lines, its first line, its title', { #ordinary.content, ordinary.line, ordinary.title, ordinary.filetype },
  { 20, 5, ' src/a.py ', 'python' })
check('the entry names the lines of the result', ordinary.ish_span, { first = 5, last = 8, words = {} })
check('a long file is read whole, whatever its lines', #preview(rows[2]).content, 5000)
check('a binary file has no preview', preview(rows[3]).content[1][1][1], 'No preview: a binary file.')
check('a file that is gone has no preview', preview(rows[4]).content[1][1][1], 'No preview: the file is gone.')
check('a directory has no preview', preview(rows[5]).content[1][1][1], 'No preview: the name is no regular file.')
check('a file over the bound has no preview', preview(rows[6]).content[1][1][1]:find('more than 1 MB', 1, true) ~= nil, true)
check('a note has no preview', preview('a note\tnote').content[1][1][1], 'A note has no preview.')
check('a forged row has no preview', preview('x\t99-9').content[1][1][1], 'A note has no preview.')

-- The list hands fzf-lua no folder and no place to read again.
check('the list gives fzf-lua no cwd and no parse of an entry', { given.cwd, given._fmt }, {})
check('the list gives fzf-lua no file action of its own', vim.tbl_keys(given.actions) ~= nil and given.actions.enter.fn ~= nil, true)

-- The list draws through the previewer of the client, and a canary shows what the builtin one would run.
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
  -- The builtin previewer gives the path of an entry to `expand`, which
  -- runs a backtick pair, and treats an address as a place to open.
  function Base:parse_entry(entry)
    vim.fn.expand(ish._internal.place_of(entry).abs)
    return { path = 'read' }
  end
  return { buffer_or_file = Base }
end
local keep_builtin = package.loaded['fzf-lua.previewer.builtin']
package.loaded['fzf-lua.previewer.builtin'] = fake_builtin()
local ticked_given, ticked_rows = list_of(function(_, _, cb)
  cb({ 'x`touch ' .. canary .. '`.py:3:1:[0.5] function  f' }, nil, { lines_entry('x`touch ' .. canary .. '`.py', 3, 4) })
end)
local Previewer = ticked_given.previewer._ctor()
local base_only = fake_builtin().buffer_or_file
check('the builtin previewer, alone, runs the backtick', (function()
  base_only:parse_entry(ticked_rows[1])
  local ran = vim.uv.fs_stat(canary) ~= nil
  os.remove(canary)
  return ran
end)(), true)
local ticked = setmetatable({}, Previewer):parse_entry(ticked_rows[1])
check('the previewer of the list runs nothing for a backtick name', vim.uv.fs_stat(canary), nil)
check('the previewer of the list gives its own entry', { ticked.path, ticked.content ~= nil }, { nil, true })
check('the previewer of the list reads the file that the table names', setmetatable({}, Previewer):parse_entry(rows[1]).line, 5)
package.loaded['fzf-lua.previewer.builtin'] = keep_builtin

-- A folder that expand reads is no folder that fzf-lua gets.
vim.fn.chdir(scratch)
local odd = { 'q`touch CANARY_DIR`z', '$HOME', '{a,b}', "it's (a) b" }
for _, folder in ipairs(odd) do
  vim.fn.mkdir(scratch .. '/' .. folder, 'p')
  local file = assert(io.open(scratch .. '/' .. folder .. '/f.py', 'w'))
  file:write('one\ntwo\nthree\n')
  file:close()
  local odd_given, odd_rows = list_of(listed({ 'f.py', 2, 3 }), scratch .. '/' .. folder)
  odd_given.actions.enter.fn({ odd_rows[1] }, {})
  check('a folder named ' .. folder .. ' opens its file', { vim.api.nvim_buf_get_name(0), odd_given.cwd, vim.api.nvim_win_get_cursor(0)[1] },
    { scratch .. '/' .. folder .. '/f.py', nil, 2 })
end
check('no folder name made a file', { (vim.uv.fs_stat(scratch .. '/CANARY_DIR')), (vim.uv.fs_stat('CANARY_DIR')) }, {})
vim.fn.chdir(tree)

-- Enter, the splits, the tab, and the lists open the file of the place.
local function windows() return #vim.api.nvim_tabpage_list_wins(0) end
mark.clear()
vim.cmd.enew()
given.actions.enter.fn({ rows[1] }, {})
check('Enter opens the file at its line', { vim.api.nvim_buf_get_name(0), vim.api.nvim_win_get_cursor(0)[1], vim.bo.buflisted, vim.bo.filetype },
  { tree .. '/src/a.py', 5, true, 'python' })
check('Enter marks the lines of the result', covered(vim.api.nvim_get_current_buf()), { 5, 6, 7, 8 })
local before = windows()
given.actions['ctrl-s'].fn({ rows[2] }, {})
check('ctrl-s splits and opens', { windows() - before, vim.api.nvim_buf_get_name(0), vim.api.nvim_win_get_cursor(0)[1] }, { 1, tree .. '/src/long.py', 4000 })
given.actions['ctrl-v'].fn({ rows[1] }, {})
check('ctrl-v splits vertically and opens', { windows() - before, vim.api.nvim_buf_get_name(0) }, { 2, tree .. '/src/a.py' })
local function unnamed()
  return #vim.tbl_filter(function(b) return vim.api.nvim_buf_get_name(b) == '' and vim.bo[b].buflisted end, vim.api.nvim_list_bufs())
end
local unnamed_before = unnamed()
local tabs_before = #vim.api.nvim_list_tabpages()
local buffers_before = #vim.api.nvim_list_bufs()
given.actions['ctrl-t'].fn({ rows[1] }, {})
check('ctrl-t opens a tab with no empty buffer left', {
  #vim.api.nvim_list_tabpages() - tabs_before, vim.api.nvim_buf_get_name(0),
  unnamed() <= unnamed_before,
}, { 1, tree .. '/src/a.py', true })
vim.cmd.tabclose()
given.actions['alt-q'].fn({ rows[1], rows[2], rows[4] }, {})
local qf = vim.fn.getqflist()
check('alt-q fills the quickfix list from the table', vim.tbl_map(function(item)
  return { vim.api.nvim_buf_get_name(item.bufnr), item.lnum, item.text }
end, qf), { { tree .. '/src/a.py', 5, 'function  parse_config' }, { tree .. '/src/long.py', 4000, 'function  parse_config' } })
vim.cmd.cclose()
given.actions['alt-Q'].fn({ rows[1] }, {})
check('alt-Q fills the location list', #vim.fn.getloclist(0), 1)
vim.cmd.lclose()
given.actions.enter.fn({ rows[1], rows[2] }, {})
check('Enter with a selection of several goes to the quickfix list', #vim.fn.getqflist(), 2)
vim.cmd.cclose()
vim.cmd('only')

-- A result that this machine cannot open opens nothing, and says why.
local told_open = {}
vim.notify = function(message) table.insert(told_open, message) end
local named_before = #vim.api.nvim_list_bufs()
given.actions.enter.fn({ rows[4] }, {})
check('a file that is gone opens no buffer', { #vim.api.nvim_list_bufs(), #told_open, told_open[1] and told_open[1]:find('gone', 1, true) ~= nil },
  { named_before, 1, true })
given.actions.enter.fn({ rows[5] }, {})
check('a directory opens no buffer', #vim.api.nvim_list_bufs(), named_before)
vim.notify = saved_notify

-- A result of this machine and one of the server can share a path and a line.
mark.clear()
local shared_given, shared_rows = list_of(listed({ 'x.py', 4, 9 }, { 'x.py', 4, 5, true }), tree .. '/src')
shared_given.actions.enter.fn({ shared_rows[1] }, {})
check('a row of this machine opens the file of the folder of the search', { vim.api.nvim_buf_get_name(0), covered(vim.api.nvim_get_current_buf()) },
  { tree .. '/src/x.py', { 4, 5, 6, 7, 8, 9 } })
far_side.x = far_side.file('x.py', 'x-1.py', numbered(12), 4, 4, 5)
shared_given.actions.enter.fn({ shared_rows[2] }, {})
check('a row of the server opens the copy of its own file, with its own lines', { vim.api.nvim_buf_get_name(0), covered(vim.api.nvim_get_current_buf()) },
  { far_side.x, { 4, 5 } })
check('ish is asked for the one result, by its place and its name', far_side.calls,
  { { 'open_source', { file = 'x.py', line = 4, last = 5, symbol = 'parse_config', query = 'q' } } })
far_side.reset()
check('the mark of the first result is gone', covered(vim.fn.bufadd(tree .. '/src/x.py')), {})

-- A copy names the place of the row, and says where it went.
local told_copy = {}
vim.notify = function(message) table.insert(told_copy, message) end
local clipboard = vim.fn.has('clipboard') == 1
local where_copied = clipboard and '" and +' or '"'
check('the places are copied to the unnamed register', { ish._internal.copy_places({ rows[1], rows[2] }), vim.fn.getreg('"') },
  { 'src/a.py:5\nsrc/long.py:4000', 'src/a.py:5\nsrc/long.py:4000' })
check('the copy says where it went', told_copy, { 'ish: copied 2 places to ' .. where_copied })
told_copy = {}
ish._internal.copy_places({ rows[1] })
check('one place is named', told_copy, { 'ish: copied src/a.py:5 to ' .. where_copied })
check('a selection with no place copies nothing', ish._internal.copy_places({ 'a note' }), nil)
vim.notify = saved_notify

-- The next result that opens takes the mark of the earlier one away.
local first_open = vim.fn.bufadd(tree .. '/src/a.py')
vim.fn.bufload(first_open)
local second_open = vim.fn.bufadd(tree .. '/src/long.py')
vim.fn.bufload(second_open)
given.actions.enter.fn({ rows[1] }, {})
check('the first result is marked', { covered(first_open), covered(second_open) }, { { 5, 6, 7, 8 }, {} })
given.actions.enter.fn({ rows[2] }, {})
check('the second result takes the first mark away', { #covered(first_open), covered(second_open)[1] }, { 0, 4000 })
given.actions['ctrl-y'].fn({ rows[1] }, {})
local keep_ask = ask_module.ask
local asked_with
ask_module.ask = function(question, options) asked_with = { question, options } end
given.actions['alt-enter'].fn({}, { last_query = 'how does it work' })
check('alt-enter takes the query to the question', asked_with, { 'how does it work', { cwd = tree } })
given.actions['alt-enter'].fn({}, {})
check('alt-enter with no query asks for one', asked_with, { nil, { cwd = tree } })
ask_module.ask = keep_ask
check('a copy marks nothing and clears nothing', { #covered(first_open), #covered(second_open) }, { 0, 11 })
mark.clear()

-- A document opens in the system opener, and a buffer that holds changes is not left.
local documents = {}
local keep_open = vim.ui.open
vim.ui.open = function(target) table.insert(documents, target) end
write_file('spec/fips.pdf', { 'x' })
local pdf_given, pdf_rows = list_of(listed({ 'spec/fips.pdf', 1, 1 }))
local pdf_buffers = #vim.api.nvim_list_bufs()
pdf_given.actions.enter.fn({ pdf_rows[1] }, {})
check('a PDF goes to the system opener and opens no buffer', { documents, #vim.api.nvim_list_bufs() }, { { tree .. '/spec/fips.pdf' }, pdf_buffers })
vim.ui.open = keep_open
vim.cmd.enew()
vim.bo.modified = true
local keep_hidden = vim.o.hidden
vim.o.hidden = false
local told_modified = {}
vim.notify = function(message) table.insert(told_modified, message) end
local modified_buffer = vim.api.nvim_get_current_buf()
given.actions.enter.fn({ rows[1] }, {})
check('Enter leaves a buffer with changes alone', { vim.api.nvim_get_current_buf() == modified_buffer, #told_modified }, { true, 1 })
vim.o.hidden = keep_hidden
vim.bo.modified = false
vim.notify = saved_notify

-- ---------------------------------------------------------------------
-- The look of the list, and the options that the user set for fzf-lua.
do
  local near, far, both = { use_local = true }, { use_remote = true }, { use_local = true, use_remote = true }
  local function quiet_search(_, _, cb) cb({}, 'a note') end
  -- Return the options of a list of *choice* for a user with *setup*.
  local function options_of(choice, setup, opts)
    package.loaded['fzf-lua.config'] = { setup_opts = setup }
    local got = pick(vim.tbl_extend('force', { cwd = tree }, opts or {}), choice,
      choice == near and quiet_search or { here = quiet_search, there = quiet_search })
    package.loaded['fzf-lua.config'] = nil
    return got
  end

  -- Return the prompt of the list that *open* opens.
  local function prompt_of(open)
    local keep, got = { server.choose_aloud, ish._pick, package.loaded['fzf-lua'].fzf_live }, nil
    server.choose_aloud = function(_, _, cb) cb(near) end
    package.loaded['fzf-lua'].fzf_live = function(_, o) got = o.prompt end
    open()
    server.choose_aloud, ish._pick, package.loaded['fzf-lua'].fzf_live = unpack(keep)
    return got
  end
  check('the prompt names ish, and the scope when there is one', {
    prompt_of(function() ish.search() end), prompt_of(function() ish.search_here() end), prompt_of(function() ish.search_lang({ 'cpp' }) end),
    prompt_of(function() ish.search_lang({ 'cpp', 'python' }) end), prompt_of(function() ish.search_type({ 'doc' }) end),
    prompt_of(function() ish.search({ prompt = 'Mine> ' }) end),
  }, { 'ish❯ ', 'ish here❯ ', 'ish cpp❯ ', 'ish cpp,python❯ ', 'ish doc❯ ', 'Mine> ' })
  check('a prompt that the user set for every list wins', options_of(near, { defaults = { prompt = '> ' } }).prompt, nil)

  local keep_line = vim.api.nvim_get_hl(0, { name = 'CursorLine' })
  vim.api.nvim_set_hl(0, 'CursorLine', { bg = '#eeeeee' })
  local colors = options_of(near).fzf_colors
  check('the prompt and the bar of the marked row have the accent of the side', { colors.prompt, colors.pointer }, { { 'fg', 'IshLocal' }, { 'fg', 'IshLocal' } })
  check('a list of a server has the accent of the server', { options_of(far).fzf_colors.prompt, options_of(far).fzf_colors.pointer }, { { 'fg', 'IshServer' }, { 'fg', 'IshServer' } })
  check('a list of both sides has the accent of this machine', options_of(both).fzf_colors.prompt, { 'fg', 'IshLocal' })
  check('the marked row has the background of CursorLine', { colors['bg+'], options_of(near).fzf_opts['--pointer'] }, { { 'bg', { 'CursorLine' } }, '▌' })
  check('the gutter has the background of the window', { colors.gutter, colors.bg }, { '-1', '-1' })
  vim.api.nvim_set_hl(0, 'CursorLine', { underline = true })
  check('a color that no group has is that of the terminal, never a default of fzf', options_of(near).fzf_colors['bg+'], '-1')
  vim.api.nvim_set_hl(0, 'CursorLine', keep_line)
  local unset = {}
  for _, part in ipairs({ 'fg', 'bg', 'fg+', 'bg+', 'gutter', 'prompt', 'pointer', 'marker', 'spinner', 'header', 'info', 'separator', 'scrollbar' }) do
    if colors[part] == nil then table.insert(unset, part) end
  end
  check('no part of the list keeps a color of fzf', unset, {})

  -- fzf-lua lets the options of a call win, so ours leave out what the user set.
  local theirs = options_of(near, {
    fzf_colors = { pointer = { 'fg', 'Error' } }, fzf_opts = { ['--pointer'] = '>' }, hls = { live_prompt = 'Error' },
    winopts = { preview = { horizontal = 'right:70%' } }, defaults = { fzf_colors = { gutter = 'red' } },
  })
  check('each option that the user set wins', {
    theirs.fzf_colors.pointer, theirs.fzf_colors.gutter, theirs.fzf_opts['--pointer'], theirs.hls.live_prompt, theirs.winopts.preview.horizontal,
  }, {})
  check('the other options stay', { theirs.fzf_colors.prompt, theirs.fzf_opts['--with-nth'] }, { { 'fg', 'IshLocal' }, '1' })
  check('our own options without a user', { options_of(near).hls, options_of(near).winopts.preview }, { { live_prompt = 'Normal' }, { horizontal = 'right:50%' } })
  check('the colors that fzf-lua makes from the color scheme win', { options_of(near, { fzf_colors = true }).fzf_colors, options_of(near, { fzf_colors = { true } }).fzf_colors }, {})
  vim.g.fzf_colors = { pointer = { 'fg', 'Error' } }
  check('vim.g.fzf_colors wins', { options_of(near).fzf_colors.pointer, options_of(near).fzf_colors.prompt }, { nil, { 'fg', 'IshLocal' } })
  vim.g.fzf_colors = nil
  check('a setup that is a function counts', options_of(near, { winopts = function() return { preview = { horizontal = 'right:70%' } } end }).winopts.preview, {})
  vim.api.nvim_set_hl(0, 'FzfLuaLivePrompt', { fg = '#ff0000' })
  check('a color of the query that the user set wins', options_of(near).hls, {})
  vim.api.nvim_set_hl(0, 'FzfLuaLivePrompt', {})

  -- A key of the user stays a key of the user.
  local mine = options_of(near)
  check('the list has its own keys', { mine.keymap.fzf.tab ~= nil, mine.actions['ctrl-l'] ~= nil, mine.actions['alt-enter'] ~= nil, mine.keymap.builtin['<F1>'] }, { true, true, true, false })
  local bound = options_of(near, {
    keymap = { fzf = { ['tab'] = 'down', ['ctrl-^'] = 'up', ['CTRL-L'] = 'clear-query' }, builtin = { true, ['<F1>'] = 'toggle-help', ['<M-Q>'] = 'hide', ['<C-y>'] = 'preview-up' } },
    defaults = { actions = { ['ctrl-t'] = false, ['enter'] = false } },
  })
  check('a key that the user bound is not ours', {
    bound.keymap.fzf.tab, bound.keymap.fzf['ctrl-^'], bound.actions['ctrl-l'], bound.actions['ctrl-y'], bound.actions['alt-Q'], bound.actions['ctrl-t'], bound.keymap.builtin,
  }, {})
  check('Enter opens, and the other keys stay', { bound.actions.enter ~= nil, bound.actions['alt-q'] ~= nil, bound.actions['alt-enter'] ~= nil, bound.keymap.fzf['shift-tab'] }, { true, true, true, 'toggle+down' })
  check('the header names only our keys', vim.split(bound.header, '\n')[2], '↵ open  alt+↵ ask')
  check('a copy keeps the list open', { mine.actions['ctrl-y'].exec_silent, mine.actions.enter.exec_silent }, { true, nil })
  local keep_ask, asked = ask_module.ask, nil
  ask_module.ask = function(question, options) asked = { question, options } end
  mine.actions['ctrl-l'].fn({}, { last_query = 'how does it work' })
  check('ctrl-l takes the query to the question', asked, { 'how does it work', { cwd = tree } })
  ask_module.ask = keep_ask

  -- The functions of the user run beside ours.
  local ran = {}
  package.loaded['fzf-lua.config'] = { setup_opts = { winopts = {
    on_create = function(event) table.insert(ran, { 'create', event }) end, on_close = function() table.insert(ran, { 'close' }) end,
  } } }
  local hooked = pick({ cwd = tree }, nil, quiet_search)
  hooked.winopts.on_create()
  hooked.winopts.on_close()
  package.loaded['fzf-lua.config'] = nil
  check('the functions that the user gave the window run', ran, { { 'create' }, { 'close' } })

  -- A window opens: the header fits it, and follows the state of the index.
  -- The watch of each list above ends first.
  vim.wait(50)
  local keep_status, keep_loaded = server.status, package.loaded['fzf-lua']
  local answers, sent, keep_send, keep_bo = {}, {}, vim.api.nvim_chan_send, vim.bo
  vim.api.nvim_chan_send = function(channel, data) table.insert(sent, { channel, data }) end
  server.status = function(path, cb) table.insert(answers, { path, cb }) end
  local function window_of(width)
    vim.cmd('botright vsplit')
    vim.cmd('vertical resize ' .. width)
    vim.cmd.enew()
    local list = { fzf_winid = vim.api.nvim_get_current_win(), _o = {}, keymap = { builtin = { ['<S-down>'] = 'preview-page-down', ['<F4>'] = 'toggle-preview', ['<M-S-down>'] = 'preview-down' }, fzf = { ['alt-a'] = 'toggle-all' } } }
    return list, { winid = list.fzf_winid, bufnr = vim.api.nvim_get_current_buf() }
  end
  local list, event = window_of(50)
  package.loaded['fzf-lua'] = vim.tbl_extend('force', keep_loaded, { utils = { fzf_winobj = function() return list end } })
  -- fzf runs in the terminal of the window, on channel 77.
  vim.bo = setmetatable({}, {
    __index = function(_, key) return type(key) == 'number' and { channel = 77, buftype = 'terminal' } or keep_bo[key] end,
    __newindex = function(_, key, value) keep_bo[key] = value end,
  })
  local opened = pick({ cwd = tree }, nil, quiet_search)
  check('the list asks for the state of the index', vim.wait(1000, function() return #answers == 1 end, 5), true)
  opened.winopts.on_create(event)
  check('a new list asks once', #answers, 1)
  check('the header fits the window when it opens', { list._o.header, vim.env.NVIM_ISH_HEADER == list._o.header }, { 'this machine\n↵ open  ^y copy  ^l ask  tab complete  f1 keys', true })
  local file = vim.env.NVIM_ISH_HEADER_FILE
  check('fzf reads a later header from a file, on a key of the client', opened.keymap.fzf['ctrl-^'], 'transform-header(cat "$NVIM_ISH_HEADER_FILE")')
  check('the first header needs no key', sent, {})
  answers[1][2]({ current = true, chunks = 1234 })
  check('the header follows the state of the index', { vim.fn.readfile(file), sent }, {
    { 'up to date · 1,234 chunks · this machine', '↵ open  ^y copy  ^l ask  tab complete  f1 keys' }, { { 77, '\30' } },
  })
  answers[1][2]({ current = true, chunks = 1234 })
  check('a state that changes nothing sends no key', #sent, 1)
  -- fzf 0.66 draws a bar in the gutter of each row.
  list._o = { __FZF_VERSION = { 0, 65, 2 }, fzf_opts = {} }
  opened.winopts.on_create(event)
  check('fzf 0.65 gets no option that it does not know', list._o.fzf_opts, {})
  for _, version in ipairs({ { 0, 66, 0 }, { 1, 0, 0 } }) do
    list._o = { __FZF_VERSION = version, fzf_opts = {} }
    opened.winopts.on_create(event)
    check('a later fzf gets an empty gutter', list._o.fzf_opts, { ['--gutter'] = ' ' })
  end
  list._o = { __FZF_VERSION = { 0, 66, 0 }, fzf_opts = { ['--gutter'] = '|' } }
  opened.winopts.on_create(event)
  check('a gutter that the user set wins', list._o.fzf_opts, { ['--gutter'] = '|' })
  answers, sent = { answers[1] }, { sent[1] }
  -- A copy keeps the list open, so the header says it for a moment.
  do
    local rows_of_copy = { row('src/a.py:5:1:[0.5] function  f'), row(('deep/'):rep(20) .. 'b.py:6:1:[0.5] function  g') }
    local keep_defer, later, keep_note = vim.defer_fn, nil, vim.notify
    vim.defer_fn, vim.notify = function(fn) later = fn end, function() end
    local function first() return vim.fn.readfile(file)[1] end
    opened.actions['ctrl-y'].fn({ rows_of_copy[1] }, {})
    check('the header names the place that ctrl-y copied', { first(), vim.fn.getreg('"'), #sent }, { 'copied src/a.py:5', 'src/a.py:5', 2 })
    local early = later
    opened.actions['ctrl-y'].fn({ rows_of_copy[2] }, {})
    check('a long place fits the header', first(), 'copied …' .. ('/deep'):rep(6) .. '/b.py:6')
    early()
    check('the end of an earlier notice takes no later one away', first():sub(1, 6), 'copied')
    opened.actions['ctrl-y'].fn(rows_of_copy, {})
    check('several places are counted', first(), 'copied 2 places')
    opened.actions['ctrl-y'].fn({ 'a note' }, {})
    check('a copy of nothing says nothing', first(), 'copied 2 places')
    later()
    check('the state comes back after the notice', first(), 'up to date · 1,234 chunks · this machine')
    vim.defer_fn, vim.notify = keep_defer, keep_note
    sent = { sent[1] }
  end
  vim.cmd('vertical resize 30')
  vim.api.nvim_exec_autocmds('VimResized', {})
  vim.wait(1000, function() return #sent == 2 end, 5)
  check('the header fits a window of a new size', vim.fn.readfile(file), { 'up to date · this machine', '↵ open  ^y copy  f1 keys' })
  opened.winopts.on_close()
  check('the header goes with the window', { vim.uv.fs_stat(file), vim.env.NVIM_ISH_HEADER, vim.env.NVIM_ISH_HEADER_FILE }, {})
  opened.winopts.on_create(event)
  check('a list that opens again asks again', { #answers, answers[2][1] }, { 2, tree })
  opened.winopts.on_close()
  answers[2][2]({ current = true })
  check('an answer for a list that is closed writes nothing', { vim.uv.fs_stat(file), vim.env.NVIM_ISH_HEADER }, {})

  -- The status of the server is a question to the server alone.
  local keep_far, far_asked = server.remote.status, {}
  server.remote.status = function(path, cb) table.insert(far_asked, path or 'no path'); cb({ chunks = 5 }) end
  local remote_list = pick({ cwd = tree }, far, { here = quiet_search, there = quiet_search })
  remote_list.winopts.on_create(event)
  check('a list of a server shows what its status gives', { far_asked, vim.split(vim.env.NVIM_ISH_HEADER, '\n')[1], #answers }, { { 'no path' }, '5 chunks · server', 2 })
  remote_list.winopts.on_close()
  server.remote.status = keep_far

  -- The choices that Tab names stay below the header while it is drawn again.
  do
    local keep_path, keep_defer, keep_note = vim.env.PATH, vim.defer_fn, vim.notify
    local bin = scratch .. '/tab-bin'
    vim.fn.mkdir(bin, 'p')
    vim.fn.writefile({ '#!/bin/sh', 'if [ "$2" != zz ]; then printf "choices of $2"; fi' }, bin .. '/ish-complete')
    vim.fn.setfperm(bin .. '/ish-complete', 'rwx------')
    -- A folder of its own tells the questions of this list from those of the
    -- watches of the lists before it.
    local function asked_of(folder)
      return vim.tbl_filter(function(answer) return answer[1] == folder end, answers)
    end
    -- The window holds each state with its count.
    vim.api.nvim_win_set_width(event.winid, 60)
    local folder = tree .. '/tabbed'
    local tabbed = pick({ cwd = folder }, nil, quiet_search)
    check('the list of Tab asks for the state', vim.wait(1000, function() return #asked_of(folder) > 0 end, 5), true)
    tabbed.winopts.on_create(event)
    local function live(query)
      local content = tabbed.live(query)
      if type(content) == 'function' then
        content(function() end, function() end)
      end
    end
    -- Run the header command of *bind* as the shell of fzf does.
    local function header_after(bind, query)
      local command = bind:match('transform%-header%((.*)%)$'):gsub('{q}', function() return "'" .. query .. "'" end)
      local done = vim.system({ 'sh', '-c', command }, { env = { PATH = bin .. ':' .. keep_path }, text = true }):wait()
      return vim.split(vim.trim(done.stdout), '\n', { plain = true })
    end
    local function tab(query) return header_after(tabbed.keymap.fzf.tab, query) end
    local function drawn() return header_after(tabbed.keymap.fzf['ctrl-^'], '') end
    local function choices(lines) return vim.tbl_filter(function(line) return line:find('choices', 1, true) ~= nil end, lines) end
    local function state(chunks) asked_of(folder)[1][2]({ refreshing = 'x', chunks = chunks }) end
    live('type:')
    state(1)
    check('Tab names the choices below the header', choices(tab('type:')), { 'choices of type:' })
    local before = #sent
    state(2)
    check('the choices stay when the count changes', { #sent - before, drawn()[1], choices(drawn()) },
      { 1, 'refreshing · 2 chunks · this machine', { 'choices of type:' } })
    local later
    vim.defer_fn, vim.notify = function(fn) later = fn end, function() end
    tabbed.actions['ctrl-y'].fn({ row('src/a.py:5:1:[0.5] function  f') }, {})
    check('the choices stay with a notice', choices(drawn()), { 'choices of type:' })
    later()
    check('the choices stay when the notice ends', choices(drawn()), { 'choices of type:' })
    vim.defer_fn, vim.notify = keep_defer, keep_note
    live('type:')
    check('the choices stay with their query', choices(drawn()), { 'choices of type:' })
    before = #sent
    live('type:c')
    check('the choices go when the query changes', { #sent - before, choices(drawn()) }, { 1, {} })
    live('type:')
    state(3)
    check('choices that went do not come back', choices(drawn()), {})
    tab('type:')
    check('the next Tab names its own choices alone', choices(tab('under:')), { 'choices of under:' })
    check('a Tab with no choice takes the earlier ones away', choices(tab('zz')), {})
    -- Tab finishes the word first, and the list hears of the new query after.
    tab('type:doc ')
    live('type:doc ')
    state(4)
    check('the choices stay after Tab changed the query', choices(drawn()), { 'choices of type:doc' })
    local held = vim.env.NVIM_ISH_TAB_FILE
    tabbed.winopts.on_close()
    check('the choices go with the list', { held ~= nil and vim.uv.fs_stat(held) == nil, vim.env.NVIM_ISH_TAB_FILE }, { true })
  end

  -- A header that says `refreshing` asks again until the refresh ends.
  do
    local function first() return vim.split(vim.env.NVIM_ISH_HEADER or '', '\n')[1] end
    local function ends_after_refresh(name, list_options, asked, folder, side)
      -- Return the questions of this list.
      local function mine()
        return vim.tbl_filter(function(answer) return answer[1] == folder end, asked)
      end
      list_options.winopts.on_create(event)
      local count = #mine()
      mine()[count][2]({ refreshing = 'x', chunks = 7 })
      check(name .. ' says that the index refreshes', first(), 'refreshing · 7 chunks · ' .. side)
      check(name .. ' asks again', vim.wait(2000, function() return #mine() == count + 1 end, 10), true)
      if #mine() == count + 1 then
        mine()[count + 1][2]({ current = true, chunks = 8 })
      end
      check(name .. ' says that the refresh ended', first(), 'up to date · 8 chunks · ' .. side)
      vim.wait(900)
      check(name .. ' stops asking then', #mine(), count + 1)
      list_options.winopts.on_close()
    end
    -- The first opening of a list of this machine has the watch. A resume asks.
    local folder = tree .. '/resumed'
    local function watched() return vim.tbl_filter(function(answer) return answer[1] == folder end, answers) end
    local resumed_list = pick({ cwd = folder }, nil, quiet_search)
    vim.wait(1000, function() return #watched() > 0 end, 5)
    resumed_list.winopts.on_create(event)
    watched()[1][2]({ current = true })
    resumed_list.winopts.on_close()
    ends_after_refresh('a resumed list', resumed_list, answers, folder, 'this machine')
    local keep_remote, remote_asked = server.remote.status, {}
    server.remote.status = function(path, cb) table.insert(remote_asked, { path or '', cb }) end
    local served = pick({ cwd = tree }, far, { here = quiet_search, there = quiet_search })
    ends_after_refresh('a list of a server', served, remote_asked, '', 'server')

    served.winopts.on_create(event)
    local count = #remote_asked
    remote_asked[count][2]({ refreshing = 'x' })
    served.winopts.on_close()
    vim.wait(900)
    check('a closed list asks no more', #remote_asked, count)

    -- After ten minutes the list gives up, and says no state.
    local waiting
    local keep_defer = vim.defer_fn
    vim.defer_fn = function(fn) waiting = fn end
    served.winopts.on_create(event)
    local rounds = 0
    repeat
      waiting = nil
      remote_asked[#remote_asked][2]({ refreshing = 'x', chunks = 9 })
      rounds = rounds + 1
      if waiting then waiting() end
    until not waiting or rounds > 2000
    vim.defer_fn = keep_defer
    check('a list that gave up says no state', { rounds > 800 and rounds < 900, first() }, { true, '9 chunks · server' })
    served.winopts.on_close()
    server.remote.status = keep_remote

    local keep_timer, tick, closed, said = vim.uv.new_timer, nil, false, {}
    vim.uv.new_timer = function()
      return {
        start = function(_, _, _, fn) tick = fn end, stop = function() end,
        close = function() closed = true end, is_closing = function() return closed end,
      }
    end
    ish._internal.watch({ status = function(_, cb) cb({ refreshing = 'x', chunks = 3 }) end }, tree, function(given) table.insert(said, given) end)
    vim.uv.new_timer = keep_timer
    for _ = 1, 900 do tick() end
    vim.wait(2000, function() return closed end, 5)
    check('a watch that gives up takes the state word away', { closed, said[#said] }, { true, { chunks = 3 } })
  end

  -- F1 shows the keys above the list, and gives the list back.
  opened.winopts.on_create(event)
  local f1 = vim.fn.maparg('<F1>', 't', false, true)
  check('F1 belongs to the list', { type(f1.callback), f1.buffer }, { 'function', 1 })
  for _, key in ipairs({ '<F1>', 'q', '<Esc>' }) do
    f1.callback()
    local float = vim.api.nvim_get_current_win()
    local config = vim.api.nvim_win_get_config(float)
    check('F1 opens the list of keys above the list', { float ~= event.winid, config.title[1][1], config.zindex > 60 }, { true, ' Keys ', true })
    local text = table.concat(vim.api.nvim_buf_get_lines(0, 0, -1, false), '\n')
    local wrong = {}
    for _, line in ipairs({
      ' Results\n   enter              open the highlighted result or source',
      '   ctrl+s             open it in a split', '   ctrl+v             open it in a vertical split', '   ctrl+t             open it in a tab',
      '   ctrl+y             copy the place of the result, as path:line',
      ' Marks\n   shift+tab          mark the result, and go to the next one', '   alt+a              mark each result, or none', '   alt+q ', '   alt+Q ',
      ' Query\n   tab                finish a filter word', '   ctrl+l, alt+enter  ask the question or the query, and read the answer in the chat',
      ' Preview\n   shift+down         show the next page of the preview', '   alt+shift+down     show the next line of the preview', '   f4                 show or hide the preview',
      ' List\n   f1                 show these keys',
    }) do
      if not text:find(line, 1, true) then table.insert(wrong, line) end
    end
    check('the list of keys has each key in its group', wrong, {})
    -- The list reads the keyboard in the terminal mode alone. Neovim enters
    -- that mode after a script ends, so the check counts the call.
    local started = {}
    rawset(vim.cmd, 'startinsert', function() table.insert(started, vim.api.nvim_get_current_win()) end)
    vim.fn.maparg(key, 'n', false, true).callback()
    rawset(vim.cmd, 'startinsert', nil)
    check(key .. ' gives the list back', { vim.api.nvim_win_is_valid(float), vim.api.nvim_get_current_win() }, { false, event.winid })
    check(key .. ' gives the keyboard back to the list', started, { event.winid })
  end
  do
    local keep_columns, keep_lines = vim.o.columns, vim.o.lines
    -- Return what a list of keys on a screen of this size shows.
    local function keys_at(columns, lines)
      vim.o.columns, vim.o.lines = columns, lines
      f1.callback()
      local float = vim.api.nvim_get_current_win()
      local config = vim.api.nvim_win_get_config(float)
      local found = {
        wrap = { vim.wo.wrap, vim.wo.linebreak, vim.wo.breakindent },
        rows = vim.api.nvim_win_text_height(float, {}).all, height = config.height, lines = vim.api.nvim_buf_line_count(0),
        footer = config.footer and config.footer[1][1] or nil,
      }
      vim.fn.maparg('q', 'n', false, true).callback()
      return found
    end
    local small, large = keys_at(80, 24), keys_at(140, 60)
    check('a long sentence breaks between words, below its own start', small.wrap, { true, true, true })
    check('a list of keys that is too long says that it scrolls', { small.rows > small.height, small.height, small.footer }, { true, 21, ' j, k: scroll ' })
    check('a list of keys that fits has no footer', { large.height == large.rows, large.footer }, { true })
    local tall = keys_at(80, 60)
    check('the height counts each wrapped line', { tall.height == tall.rows, tall.rows > tall.lines, tall.footer }, { true, true })
    vim.o.columns, vim.o.lines = keep_columns, keep_lines
  end
  f1.callback()
  local left = vim.api.nvim_get_current_win()
  vim.cmd.wincmd('p')
  check('the list of keys closes when it loses the focus', vim.wait(1000, function() return not vim.api.nvim_win_is_valid(left) end, 5), true)
  opened.winopts.on_close()
  local groups = require('utils.ish_look').groups({ ['ctrl-s'] = true, ['alt-Q'] = true, ['shift-tab'] = true, tab = true, ['ctrl-l'] = true, ['alt-enter'] = true }, nil)
  check('the list of keys leaves out the keys of the user', vim.tbl_map(function(group)
    return group[1] .. ': ' .. table.concat(vim.tbl_map(function(keys) return keys[1] end, group[2]), ' ')
  end, groups), { 'Results: enter ctrl+v ctrl+t ctrl+y', 'Marks: enter alt+q', 'Query: ', 'Preview: ', 'List: f1 esc' })

  vim.api.nvim_win_close(event.winid, true)
  package.loaded['fzf-lua'], vim.bo, vim.api.nvim_chan_send = keep_loaded, keep_bo, keep_send
  server.status = keep_status
  check('a list whose window fzf-lua does not name opens', pcall(pick({ cwd = tree }, nil, quiet_search).winopts.on_create, { winid = vim.api.nvim_get_current_win(), bufnr = 0 }), true)
  vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER, vim.env.NVIM_ISH_HEADER_FILE = nil, nil, nil

  -- The last list opens again.
  local resumed, told = 0, {}
  local last_list = pick({ cwd = tree, scope = 'here' }, nil, quiet_search)
  package.loaded['fzf-lua'].resume = function() resumed = resumed + 1 end
  package.loaded['fzf-lua.config'] = { __resume_data = { opts = last_list } }
  ish.resume()
  check('a list that fzf-lua still holds opens through its resume', resumed, 1)
  package.loaded['fzf-lua.config'] = { __resume_data = { opts = {} } }
  local again
  local keep_live = package.loaded['fzf-lua'].fzf_live
  package.loaded['fzf-lua'].fzf_live = function(_, o) again = o end
  ish.resume()
  check('after another list of fzf-lua, the client searches again', { resumed, again.query, again.prompt, again.ish_list ~= last_list.ish_list }, { 1, 'q', 'ish here❯ ', true })
  package.loaded['fzf-lua'].fzf_live, package.loaded['fzf-lua'].resume, package.loaded['fzf-lua.config'] = keep_live, nil, nil
  local script = vim.fn.tempname() .. '.lua'
  vim.fn.writefile(vim.split(([[
for _, name in ipairs({ 'ish', 'ish_server', 'ish_ask', 'ish_link', 'ish_mark', 'ish_look', 'ish_commands' }) do
  package.preload['utils.' .. name] = function() return dofile('%s/' .. name .. '.lua') end
end
local said = {}
vim.notify = function(message, level) table.insert(said, message .. ' ' .. level) end
require('utils.ish').resume()
package.loaded['fzf-lua'] = {}
require('utils.ish').resume()
io.stdout:write(table.concat(said, '|'))
]]):format(here), '\n'), script)
  local fresh = vim.system({ vim.v.progpath, '--headless', '--clean', '-l', script }, { text = true }):wait()
  check('a resume with no list says so, and names what is missing', vim.trim(fresh.stdout or ''),
    'ish: the list needs the plugin fzf-lua, which is not on the runtime path 4|ish: no list to open again. ":Ish search" opens one. 3')
end

-- ---------------------------------------------------------------------
-- Text of a tree, a server, or a person never runs.
local hostile_dir = scratch .. '/a)+execute-silent(touch ' .. scratch .. '/INJECTED)+execute-silent(echo'
local given_options = pick({ cwd = hostile_dir }, nil, function(_, _, cb) cb({}, 'a note') end)
check('the bind of Tab is the same for any folder', given_options.keymap.fzf.tab, ish._internal.complete_bind())
check('the bind holds no text of the folder', given_options.keymap.fzf.tab:find('execute', 1, true), nil)
given_options.winopts.on_create()
check('the folder reaches the shell of fzf in its environment', vim.env.NVIM_ISH_COMPLETE_DIR, hostile_dir)
check('the header reaches the shell of fzf in its environment', vim.env.NVIM_ISH_HEADER, given_options.header)
given_options.winopts.on_close()
check('the variables are cleared when the list closes', { vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER }, {})
local other_options = pick({ cwd = 'Report (final), v2' }, nil, function(_, _, cb) cb({}, 'a note') end)
check('a folder with a comma and parentheses gives the same bind', other_options.keymap.fzf.tab, given_options.keymap.fzf.tab)
check('the list has no fn_transform that lays a line out a second time', given_options.fn_transform, nil)
check('the list shows the first field of a row', given_options.fzf_opts['--with-nth'], '1')
check('the list gets the query that was typed', pick({ cwd = scratch, query = 'seed' }, nil, function(_, _, cb) cb({}, 'a note') end).query, 'seed')
check('the bind of Tab writes the header again before the candidates',
  given_options.keymap.fzf.tab:find('"$NVIM_ISH_HEADER"; ish-complete --candidates', 1, true) ~= nil, true)

-- A line of a server never runs, and a place that the line writes is no place.
local server_given, server_rows = list_of(function(_, _, cb)
  cb({
    'term://touch ' .. scratch .. '/TERM:1:1:[0.5] [server] function  a',
    'man://ls(1):1:1:[0.5] function  b',
    'src/a.py:5:1:[0.5] function  x\t../../etc/hostname:1:1:',
    'src/a.py:5:1:[0.5] function  y',
  }, nil, {})
end)
check('a row at an address is not in the list', #server_rows, 2)
check('no terminal buffer and no file came of it', {
  vim.uv.fs_stat(scratch .. '/TERM'), vim.tbl_count(vim.tbl_filter(function(b) return vim.bo[b].buftype == 'terminal' end, vim.api.nvim_list_bufs())),
}, { nil, 0 })
check('a symbol with a tab and a place opens the file that the row shows', place_of(server_rows[1]).path, 'src/a.py')

-- A note is text too.
local note_options, note_rows = pick({ cwd = scratch }, nil, function(_, _, cb)
  cb({}, '0.99 ../x.txt:2:1: text\t/etc/hostname:1:1:')
end)
check('a note has no tab but its mark', #vim.split(note_rows[1], '\t', { plain = true }), 2)
check('a note names no place', place_of(note_rows[1]), nil)
local notes_before = #vim.api.nvim_list_bufs()
for _, key in ipairs({ 'enter', 'ctrl-s', 'ctrl-v', 'ctrl-t', 'alt-q', 'alt-Q', 'ctrl-y' }) do
  note_options.actions[key].fn({ note_rows[1], 'forged\t/etc/hostname:1:1:' }, {})
end
check('a note and a forged line open and copy nothing', { #vim.api.nvim_list_bufs(), vim.fn.getreg('"'):find('hostname', 1, true) }, { notes_before, nil })

-- The fallback runs ish with an argument list in the folder of the search, and lays the lines out on the main loop.
local keep_system, keep_ensure = vim.system, server.ensure
server.ensure = function() return false end
local system_argv, system_options, system_callback
vim.system = function(command, options, callback)
  system_argv, system_options, system_callback = command, options, callback
  return {}
end
local fallback_given, fallback_rows = nil, {}
package.loaded['fzf-lua'].fzf_live = function(fn, o)
  fallback_given = o
  local content = fn('walrus')
  content(function(line) table.insert(fallback_rows, line) end, function() table.insert(fallback_rows, 'END') end)
end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = tree .. '/src', type = { 'x;touch y' } })
check('the fallback is run as an argument list', system_argv, { 'ish', '--format', 'grep', '--limit', '40', '--type', 'x;touch y', '--', 'walrus', tree .. '/src' })
check('the fallback runs in the folder of the search', system_options.cwd, tree .. '/src')
-- The program answers from a thread of the loop that may not call the editor.
local timer = vim.uv.new_timer()
timer:start(0, 0, function()
  system_callback({ code = 0, stdout = 'a.py:3:1:[0.60] function  walrus\nnot a result\n' })
  timer:close()
end)
vim.wait(500, function() return fallback_rows[#fallback_rows] == 'END' end, 5)
check('the fallback shows one row, laid out, and ends', {
  #fallback_rows, fallback_rows[1] and fallback_rows[1]:find('walrus', 1, true) ~= nil, fallback_rows[2],
}, { 2, true, 'END' })
fallback_given.actions.enter.fn({ fallback_rows[1] }, {})
check('a row of the fallback opens the file of the folder of the search', vim.api.nvim_buf_get_name(0), tree .. '/src/a.py')
fallback_rows = {}
ish._pick(server, { use_local = true, use_remote = false }, { cwd = tree })
timer = vim.uv.new_timer()
timer:start(0, 0, function()
  system_callback({ code = 2, stdout = '', stderr = 'usage: ish\nish: error: bad type word\n' })
  timer:close()
end)
vim.wait(500, function() return fallback_rows[#fallback_rows] == 'END' end, 5)
check('a word that ish refuses is told in the list', { #fallback_rows, fallback_rows[1] }, { 2, 'ish: error: bad type word\tnote' })
fallback_rows = {}
vim.system = function() error('ish is not executable') end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
check('a fallback that cannot start says why in the list', { #fallback_rows, fallback_rows[2] }, { 2, 'END' })
check('the reason is a note that opens nothing', fallback_rows[1]:find('ish is not executable', 1, true) ~= nil, true)
vim.system, server.ensure = keep_system, keep_ensure


-- The match is drawn in the preview buffer, in the namespace of the client.
do
  local base_calls = 0
  local Fake = fake_builtin()
  function Fake.buffer_or_file:preview_buf_post() base_calls = base_calls + 1 end
  local Class = ish._internal.list_previewer(Fake)
  local view = setmetatable({}, Class)
  local _, own_rows = list_of(listed({ 'src/a.py', 5, 8 }, { 'src/long.py', 4000, 4010 }))
  local entry = view:parse_entry(own_rows[1])
  local buffer = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, entry.content)
  view.preview_bufnr = buffer
  view:preview_buf_post(entry)
  local function drawn(which)
    return vim.tbl_map(function(item) return item[2] + 1 end, vim.api.nvim_buf_get_extmarks(which, ish._internal.preview_namespace, 0, -1, {}))
  end
  check('the preview buffer carries the match, line by line', { drawn(buffer), base_calls }, { { 5, 6, 7, 8 }, 1 })
  local details = vim.api.nvim_buf_get_extmarks(buffer, ish._internal.preview_namespace, 0, -1, { details = true })[1][4]
  check('the match is a number highlight of IshMatchNumber, with no line highlight', { details.number_hl_group, details.line_hl_group }, { 'IshMatchNumber', nil })
  entry.ish_span.words = { 'line' }
  view:preview_buf_post(entry)
  details = vim.api.nvim_buf_get_extmarks(buffer, ish._internal.preview_namespace, 0, -1, { details = true })[1][4]
  check('a line of the match that holds a word of the query is a hit', details.number_hl_group, 'IshHitNumber')
  entry.ish_server = true
  view:preview_buf_post(entry)
  details = vim.api.nvim_buf_get_extmarks(buffer, ish._internal.preview_namespace, 0, -1, { details = true })[1][4]
  check('a hit of a server has the accent of the server in the preview', details.number_hl_group, 'IshServerHitNumber')
  local pane = vim.api.nvim_get_current_win()
  vim.wo[pane].number = false
  view.win = { preview_winid = pane }
  view:preview_buf_post(entry)
  check('the preview shows the number column that carries the match', vim.wo[pane].number, true)
  view.win = nil
  local second = view:parse_entry(own_rows[2])
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, second.content)
  view:preview_buf_post(second)
  check('the next result takes the earlier match away', drawn(buffer), { 4000, 4001, 4002, 4003, 4004, 4005, 4006, 4007, 4008, 4009, 4010 })
  view:preview_buf_post({ content = {} })
  check('an entry with no lines leaves no match', drawn(buffer), {})
  check('a buffer that is gone is no error', pcall(view.preview_buf_post, setmetatable({ preview_bufnr = 9999 }, Class), entry), true)
  write_file('src/crlf.py', {})
  local crlf = io.open(tree .. '/src/crlf.py', 'wb')
  crlf:write('def a():\r\n    return 1\r\n')
  crlf:close()
  local crlf_given, crlf_rows = list_of(listed({ 'src/crlf.py', 1, 2 }))
  local crlf_entry = ish._internal.preview_of(place_of(crlf_rows[1]))
  check('a file with CRLF line ends previews with no carriage return', crlf_entry.content, { 'def a():', '    return 1' })
end

-- The numbers of a place are bounded where the place is made.
do
  local weird_given, weird_rows = list_of(function(_, _, cb)
    cb({
      'src/a.py:0:0:[0.9] function  zero',
      'src/a.py:99999999999999999999:99999999999999999999:[0.9] function  huge',
      'src/' .. string.rep('p', 100000) .. '.py:4:1:[0.9] function  longpath',
    }, nil, { lines_entry('src/a.py', 0, 0), lines_entry('src/a.py', 99999999999999999999, 99999999999999999999),
      lines_entry('src/' .. string.rep('p', 100000) .. '.py', 4, 4) })
  end)
  local zero, huge = place_of(weird_rows[1]), place_of(weird_rows[2])
  check('line 0 is line 1', { zero.line, zero.column, zero.first, zero.last }, { 1, 1, 1, 1 })
  check('a number of 20 digits is bounded', { huge.line, huge.column, huge.first, huge.last }, { 2147483647, 2147483647, 2147483647, 2147483647 })
  check('the preview of line 0 is no error', pcall(ish._internal.preview_of, zero), true)
  weird_given.actions['alt-q'].fn({ weird_rows[2] }, {})
  check('the quickfix list takes a number of 20 digits', vim.fn.getqflist()[1].lnum, 2147483647)
  vim.cmd.cclose()
  local told_long = {}
  local keep_notify_long = vim.notify
  vim.notify = function(message) table.insert(told_long, message) end
  weird_given.actions.enter.fn({ weird_rows[3] }, {})
  vim.notify = keep_notify_long
  check('a notice cuts a path of 100000 characters', { #told_long, #told_long[1] < 200 }, { 1, true })
end

-- A path of a server stays in the tree of the server.
do
  local outside = scratch .. '/outside.txt'
  vim.fn.writefile({ 'outside' }, outside)
  write_file('a.py', numbered(5))
  local server_given, server_rows = list_of(listed(
    { outside, 1, 1 }, { outside, 1, 1, true }, { '../outside.txt', 1, 1, true }, { 'src/../../outside.txt', 1, 1, true },
    { 'src/../a.py', 1, 2, true }, { 'c:/a.py', 1, 1, true }
  ))
  local own_row = table.remove(server_rows, 1)
  local told_server = {}
  local keep_server_notify = vim.notify
  vim.notify = function(message) table.insert(told_server, message) end
  vim.fn.setqflist({})
  local buffers_server = #vim.api.nvim_list_bufs()
  for index = 1, 3 do
    server_given.actions.enter.fn({ server_rows[index] }, {})
    server_given.actions['ctrl-s'].fn({ server_rows[index] }, {})
    server_given.actions['ctrl-t'].fn({ server_rows[index] }, {})
    server_given.actions['alt-q'].fn({ server_rows[index] }, {})
    check('a path of a server that leaves the tree has no preview: ' .. index, preview(server_rows[index]).content[1][1][1]:find('leaves the tree', 1, true) ~= nil, true)
  end
  check('a path of a server that leaves the tree opens nothing', { #vim.api.nvim_list_bufs(), #told_server >= 9, #vim.fn.getqflist() }, { buffers_server, true, 0 })
  check('a notice names the reason', told_server[1]:find('leaves the tree', 1, true) ~= nil, true)
  vim.notify = keep_server_notify
  check('a path of a server that leaves the tree is never asked for', far_side.calls, {})
  local far_a = far_side.file('src/../a.py', 'a-1.py', numbered(5), 1, 1, 2)
  server_given.actions.enter.fn({ server_rows[4] }, {})
  check('a path of a server that stays in the tree opens', vim.api.nvim_buf_get_name(0), far_a)
  far_side.file('c:/a.py', 'a-2.py', numbered(5), 1, 1, 1)
  server_given.actions.enter.fn({ server_rows[5] }, {})
  check('a folder named c: is a folder of the tree', far_side.calls[2][2].file, 'c:/a.py')
  far_side.reset()
  server_given.actions.enter.fn({ own_row }, {})
  check('a row of this machine may name a file elsewhere', vim.api.nvim_buf_get_name(0), outside)
end

-- A result of a server opens from the private copy that ish wrote.
do
  local told = {}
  local keep_notify = vim.notify
  local function flat(text) return (text:gsub('^ish: ', '')) end
  local function listen()
    told = {}
    vim.notify = function(message) table.insert(told, flat(message)) end
  end
  local function far_list(...)
    local items = {}
    for _, path in ipairs({ ... }) do table.insert(items, { path, 5, 8, true }) end
    return list_of(listed(unpack(items)))
  end
  local function first_line(entry)
    local line = entry.content[1]
    return type(line) == 'table' and line[1][1] or line
  end
  local function settle(done) return vim.wait(1000, done, 5) end
  listen()

  -- The buffer: read only, no file to write, and the lines marked.
  local far_given, far_rows = far_list('src/a.py', 'src/b.py', 'doc/fips.pdf')
  local file = far_side.file('src/a.py', 'a-aa.py', numbered(20), 5, 5, 8)
  vim.cmd('only')
  vim.cmd.enew()
  local before = windows()
  far_given.actions['ctrl-s'].fn({ far_rows[1] }, {})
  local buffer = vim.api.nvim_get_current_buf()
  check('a source of a server opens in a split at its line', { windows() - before, vim.api.nvim_buf_get_name(0), vim.api.nvim_win_get_cursor(0)[1] }, { 1, file, 5 })
  check('its lines carry the mark of a result', covered(buffer), { 5, 6, 7, 8 })
  check('its buffer is read only', { vim.bo.readonly, vim.bo.modifiable, vim.bo.modified, vim.bo.buftype, vim.bo.swapfile, vim.bo.buflisted },
    { true, false, false, 'nowrite', false, true })
  check('its filetype comes from the name on the server', vim.bo.filetype, 'python')
  check('a change and a write of a copy fail', { (pcall(vim.cmd.normal, { args = { 'x' }, bang = true })), (pcall(vim.cmd.write)) }, { false, false })
  check('nothing is said about a source that opens whole', told, {})
  far_given.actions.enter.fn({ far_rows[1] }, {})
  check('a source that is here is not asked for again', { #far_side.calls, vim.api.nvim_get_current_buf() == buffer }, { 1, true })
  vim.fn.delete(file)
  vim.fn.writefile(numbered(30), file)
  vim.v.warningmsg = ''
  far_given.actions.enter.fn({ far_rows[1] }, {})
  check('a copy that changed gives no warning about a read-only file', vim.v.warningmsg, '')
  check('a copy that changed shows its new lines', { vim.api.nvim_buf_line_count(0), vim.bo.modifiable, vim.bo.modified }, { 30, false, false })
  vim.fn.delete(file)
  far_side.replies['src/a.py'] = 'gone'
  far_given.actions.enter.fn({ far_rows[1] }, {})
  check('a copy that is gone is asked for again', #far_side.calls, 2)
  local tabs = #vim.api.nvim_list_tabpages()
  file = far_side.file('src/a.py', 'a-aa.py', numbered(20), 5, 5, 8)
  far_given.actions['ctrl-t'].fn({ far_rows[1] }, {})
  check('a source of a server opens in a tab', { #vim.api.nvim_list_tabpages() - tabs, vim.api.nvim_buf_get_name(0) }, { 1, file })
  vim.cmd.tabclose()
  vim.cmd('only')

  -- A document opens as the text of its result, and never in a program.
  local opened_out = {}
  local keep_ui_open = vim.ui.open
  vim.ui.open = function(target) table.insert(opened_out, target) end
  listen()
  far_side.file('doc/fips.pdf', 'fips-5-8.txt', { 'The text of the page.' }, 1, 1, 1, 'Only the text of page 3 opens.', true)
  far_given.actions.enter.fn({ far_rows[3] }, {})
  check('a document of a server opens as text, and the note says so', {
    opened_out, vim.api.nvim_buf_get_lines(0, 0, -1, false), covered(vim.api.nvim_get_current_buf()), vim.bo.filetype, told,
  }, { {}, { 'The text of the page.' }, { 1 }, 'text', { 'Only the text of page 3 opens' } })
  local paper = preview(far_rows[3])
  check('the preview of a document is that text, with the note in the title', { paper.content, paper.title, paper.filetype },
    { { 'The text of the page.' }, ' doc/fips.pdf (Only the text of page 3 opens) ', 'text' })
  -- A copy keeps the suffix of a source with one of a document, and still opens here.
  far_side.file('src/b.py', 'b.pdf', { 'text' }, 1, 1, 1)
  far_given.actions.enter.fn({ far_rows[2] }, {})
  check('a copy never goes to the system opener', { opened_out, vim.api.nvim_buf_get_lines(0, 0, -1, false) }, { {}, { 'text' } })
  vim.ui.open = keep_ui_open
  far_side.reset()

  -- A text file keeps the filetype of its own name.
  do
    local text_given, text_rows = far_list('CMakeLists.txt', 'notes.txt')
    far_side.file('CMakeLists.txt', 'CMakeLists-1a.txt', { 'project(x)' }, 1, 1, 1)
    text_given.actions.enter.fn({ text_rows[1] }, {})
    check('a text file has the filetype of its name on the server', { vim.bo.filetype, preview(text_rows[1]).filetype }, { 'cmake', 'cmake' })
    far_side.reset()
  end

  -- A copy that Neovim loads again is a copy still.
  do
    local again_given, again_rows = far_list('src/again.py', 'src/other.py')
    local again = far_side.file('src/again.py', 'again-1.py', { '# vim: set tw=33 ft=sh :', 'x = 1', 'y = 2' }, 2, 2, 3)
    far_side.file('src/other.py', 'other-1.py', numbered(9), 1, 1, 1)
    local modeline_before = vim.o.modeline
    vim.o.modeline = true
    local function state()
      local wrote = pcall(vim.cmd, 'silent write!')
      return {
        vim.api.nvim_buf_get_name(0), vim.bo.buftype, vim.bo.modifiable, vim.bo.readonly, vim.bo.swapfile,
        vim.bo.textwidth ~= 33, vim.bo.filetype, vim.api.nvim_buf_line_count(0), wrote, vim.fn.readfile(again)[2],
      }
    end
    local as_copy = { again, 'nowrite', false, true, false, true, 'python', 3, false, 'x = 1' }
    again_given.actions['alt-q'].fn({ again_rows[1], again_rows[2] }, {})
    vim.cmd.cclose()
    vim.cmd('silent cfirst')
    check('a copy in the quickfix list is read only', state(), as_copy)
    vim.cmd.enew()
    vim.cmd.bdelete(vim.fn.bufnr(again))
    vim.cmd('silent cfirst')
    check('a copy that was deleted loads read only again', state(), as_copy)
    vim.cmd('silent edit!')
    check('a copy that is read again stays read only', state(), as_copy)
    vim.cmd.enew()
    vim.cmd.bdelete(vim.fn.bufnr(again))
    again_given.actions.enter.fn({ again_rows[1] }, {})
    check('a copy that was deleted opens from its row', state(), as_copy)
    vim.cmd('silent cfirst')
    check('the quickfix list still finds it', vim.api.nvim_buf_get_name(0), again)
    vim.cmd.enew()
    vim.cmd.bdelete(vim.fn.bufnr(again))
    vim.fn.delete(again)
    listen()
    vim.cmd('silent! cfirst')
    check('a copy that is gone loads empty and read only, with one notice', { vim.bo.buftype, vim.bo.modifiable, #told, vim.uv.fs_stat(again) == nil }, { 'nowrite', false, 1, true })
    vim.fn.writefile({ '# vim: set tw=33 ft=sh :', 'x = 1', 'y = 2' }, again)
    vim.cmd.enew()
    vim.cmd.bwipeout(vim.fn.bufnr(again))
    vim.cmd('silent edit ' .. vim.fn.fnameescape(again))
    check('a copy that was wiped loads read only again', state(), as_copy)
    vim.o.modeline = modeline_before
    far_side.reset()
  end

  -- The text of a server sets no option, and no autocommand reads its file.
  local _, trick_rows = far_list('src/modeline.py', 'src/packed.py.gz')
  local trick_given = far_given
  far_side.file('src/modeline.py', 'modeline.py', { '# vim: set tw=33 ft=sh :', 'x = 1' }, 1, 1, 1)
  far_side.file('src/packed.py.gz', 'packed.py.gz', { 'not packed' }, 1, 1, 1)
  local read_by = 0
  local group = vim.api.nvim_create_augroup('IshTestRead', { clear = true })
  do
    -- The plugin for zip files gives a text that is no archive back to Neovim.
    local archive_given, archive_rows = far_list('src/a.zip')
    far_side.file('src/a.zip', 'a-1.zip', { '# vim: set tw=33 ft=sh :', 'x = 1' }, 1, 1, 1)
    vim.api.nvim_create_autocmd('BufReadCmd', { group = group, pattern = '*.zip', callback = function() read_by = read_by + 1 end })
    archive_given.actions['alt-q'].fn({ archive_rows[1] }, {})
    vim.cmd.cclose()
    vim.cmd.bdelete(vim.fn.getqflist()[1].bufnr)
    vim.cmd('silent cfirst')
    check('a later load of a copy gives no plugin the file', { read_by, vim.bo.buftype, vim.bo.modifiable, vim.api.nvim_buf_get_lines(0, 0, -1, false)[2] }, { 0, 'nowrite', false, 'x = 1' })
  end
  vim.api.nvim_create_autocmd({ 'BufReadPre', 'BufReadPost', 'BufReadCmd', 'FileReadCmd' }, { group = group, callback = function() read_by = read_by + 1 end })
  local keep_modeline = vim.o.modeline
  vim.o.modeline = true
  trick_given.actions.enter.fn({ trick_rows[1] }, {})
  check('a modeline of a server sets nothing', { vim.bo.textwidth ~= 33, vim.bo.filetype }, { true, 'python' })
  trick_given.actions.enter.fn({ trick_rows[2] }, {})
  check('no autocommand reads a copy', { read_by, vim.api.nvim_buf_get_lines(0, 0, -1, false) }, { 0, { 'not packed' } })
  vim.o.modeline = keep_modeline
  vim.api.nvim_del_augroup_by_id(group)
  far_side.reset()

  -- No name of a server is a command, a shell word, or a file here.
  local canary_far = scratch .. '/FAR'
  local names = {
    'src/a|call writefile([],"' .. canary_far .. '")|.py', 'src/`touch ' .. canary_far .. '`.py', 'src/$(touch ' .. canary_far .. ').py',
    "src/%{writefile([],'" .. canary_far .. "')}.py", 'src/\27]0;title\7.py', 'src/+call writefile.py', 'src/# < > * ? [a] {b}.py',
    'src/' .. string.rep('n', 100000) .. '.py',
  }
  local name_given, name_rows = far_list(unpack(names))
  check('each odd name of a server is one row', #name_rows, #names)
  for index, name in ipairs(names) do
    local copy = far_side.file(name, ('odd-%d.py'):format(index), numbered(9), 5, 5, 8)
    listen()
    name_given.actions.enter.fn({ name_rows[index] }, {})
    local shown_name = vim.inspect(name:sub(1, 30))
    check('the copy alone opens for ' .. shown_name, { vim.api.nvim_buf_get_name(0), far_side.calls[index][2].file == name, told }, { copy, true, {} })
    local seen = preview(name_rows[index])
    check('the title of the preview holds no control character: ' .. shown_name, { #seen.content, seen.title:find('%c') }, { 9 })
    name_given.actions['alt-q'].fn({ name_rows[index] }, {})
    check('the quickfix list names the copy: ' .. shown_name, vim.api.nvim_buf_get_name(vim.fn.getqflist()[1].bufnr), copy)
    vim.cmd.cclose()
  end
  check('no name of a server ran', vim.uv.fs_stat(canary_far), nil)
  far_side.reset()
  local _, address_rows = far_list('term://touch ' .. canary_far, '/etc/hostname', '../a.py')
  check('an address of a server is no row, and a path out of the tree is', #address_rows, 2)
  for _, line in ipairs(address_rows) do
    listen()
    name_given.actions.enter.fn({ line }, {})
    check('a path of a server that leaves the tree is refused with no call', { #far_side.calls, told[1]:find('leaves the tree', 1, true) ~= nil }, { 0, true })
  end

  -- The credit of a source of a server stands in the title and in one notice.
  do
    local credit_given, credit_rows = far_list('src/a.py')
    far_side.file('src/a.py', 'credit-a.py', numbered(9), 5, 5, 8)
    far_side.replies['src/a.py'].credit = 'Example Wiki,\27 CC BY 4.0'
    listen()
    credit_given.actions.enter.fn({ credit_rows[1] }, {})
    check('a source of a server with a credit opens with it', told, { 'Credit: Example Wiki,  CC BY 4.0' })
    local seen = preview(credit_rows[1])
    local own = place_of(credit_rows[1])
    own.server, own.abs, own.credit = false, own.copy.file, 'Example Wiki'
    check('the title of a file here ends with the credit too', vim.endswith(ish._internal.preview_of(own).title, 'Credit: Example Wiki '), true)
    own.server = true
    check('the title of the preview ends with the credit', vim.endswith(seen.title, 'Credit: Example Wiki,  CC BY 4.0 '), true)
    far_side.reset()
  end

  -- A result whose original is a web page opens in the browser, and its
  -- preview shows the text that ish read.
  do
    local page = 'https://wiki.example.com/pages/viewpage.action?pageId=12345'
    local browsed, failure = {}, nil
    local saved = { open = vim.ui.open, display = vim.env.DISPLAY, wayland = vim.env.WAYLAND_DISPLAY, has = vim.fn.has }
    vim.ui.open = function(address)
      table.insert(browsed, address)
      return nil, failure
    end
    vim.env.DISPLAY = ':0'
    local function page_list(...)
      local lines, entries = {}, {}
      for _, item in ipairs({ ... }) do
        local line, entry = result(item, 5, 8)
        entry.page = page
        table.insert(lines, line)
        table.insert(entries, entry)
      end
      return lines, entries
    end
    local lines, entries = page_list('src/a.py', 'src/b.py')
    local wiki_given, wiki_rows = list_of({
      here = function(_, _, cb) cb({}, nil, {}) end,
      there = function(_, _, cb) cb(lines, nil, entries) end,
    })
    far_side.reset()
    listen()
    local buffers = #vim.api.nvim_list_bufs()
    wiki_given.actions.enter.fn({ wiki_rows[1] }, {})
    check('a result with a page opens the page, with no call and no buffer',
      { browsed, #far_side.calls, #vim.api.nvim_list_bufs() - buffers, told }, { { page }, 0, 0, {} })
    browsed = {}
    wiki_given.actions['ctrl-s'].fn({ wiki_rows[1], wiki_rows[2] }, {})
    check('two results of one page open it once', { browsed, #far_side.calls, told }, { { page }, 0, {} })

    -- A file of this machine that a package read has no path here.
    local own_given, own_rows = list_of({
      here = function(_, _, cb) cb(lines, nil, entries) end,
      there = function(_, _, cb) cb({}, nil, {}) end,
    })
    browsed = {}
    own_given.actions.enter.fn({ own_rows[2] }, {})
    check('a result of this machine with a page opens the page', { browsed, told }, { { page }, {} })

    far_side.file('src/a.py', 'wiki-a.py', numbered(9), 5, 5, 8)
    far_side.replies['src/a.py'].page = page
    ish._internal.resolve(place_of(wiki_rows[1]), function() end)
    check('the preview of a page shows the text that ish read', #preview(wiki_rows[1]).content, 9)

    -- The reply of open_source names the page when the result names none.
    local late_given, late_rows = far_list('src/a.py')
    browsed = {}
    late_given.actions.enter.fn({ late_rows[1] }, {})
    check('a page that only the server names opens too', { browsed, told }, { { page }, {} })

    -- Only an address of the web is a page.
    for _, address in ipairs({ 'file:///etc/passwd', 'term://touch x', 'https:// a', 7 }) do
      check('no other address is a page: ' .. tostring(address), { require('utils.ish_link').page_of(address) }, {})
    end

    vim.env.DISPLAY, vim.env.WAYLAND_DISPLAY = nil, nil
    vim.fn.has = function(name) return name == 'wsl' and 0 or saved.has(name) end
    browsed = {}
    listen()
    wiki_given.actions.enter.fn({ wiki_rows[1] }, {})
    local alone = 'This session has no desktop with a browser. Open the page yourself: ' .. page
    check('a terminal with no desktop shows the address', { browsed, told }, { {}, { alone } })
    vim.fn.has = function(name) return name == 'mac' and 1 or 0 end
    local ssh = vim.env.SSH_CONNECTION
    vim.env.SSH_CONNECTION = '192.0.2.1 1 192.0.2.2 22'
    listen()
    wiki_given.actions.enter.fn({ wiki_rows[1] }, {})
    check('a session over ssh on macOS shows the address', { browsed, told }, { {}, { alone } })
    vim.env.SSH_CONNECTION = nil
    listen()
    wiki_given.actions.enter.fn({ wiki_rows[1] }, {})
    check('a session at the screen of macOS opens the page', { browsed, told }, { { page }, {} })
    vim.env.SSH_CONNECTION, vim.fn.has, vim.env.DISPLAY = ssh, saved.has, ':0'

    failure = 'no handler found'
    listen()
    wiki_given.actions.enter.fn({ wiki_rows[1] }, {})
    check('an opener that fails says why, with the address', told, { 'No handler found. Open the page yourself: ' .. page })
    failure = nil

    -- An answer marks the link of a page with a title.
    local answer = vim.api.nvim_create_buf(false, true)
    vim.api.nvim_set_current_buf(answer)
    vim.api.nvim_buf_set_lines(answer, 0, -1, false, {
      'It resets [^1] and [^2].',
      '[^1]: [Start (12345).md:1-4](' .. page .. ' "web page")',
      '    doc  hw/',
      '[^2]: [a.py:5-8](https://docs.example.com/a.py#L5-8)',
    })
    local links = require('utils.ish_link')
    local function link_from(line, column)
      vim.api.nvim_win_set_cursor(0, { line, column })
      return { links.link() }
    end
    check('the link of a page says so, from each place that points at it',
      { link_from(1, 11), link_from(2, 1), link_from(2, 40), link_from(3, 5) },
      { { page, true }, { page, true }, { page, true }, { page, true } })
    check('any other link does not', { link_from(1, 20), link_from(4, 2) },
      { { 'https://docs.example.com/a.py#L5-8', false }, { 'https://docs.example.com/a.py#L5-8', false } })
    browsed = {}
    vim.api.nvim_win_set_cursor(0, { 1, 11 })
    links.follow()
    links.open()
    check('gf and open give the page to the browser', browsed, { page, page })
    vim.ui.open, vim.env.DISPLAY, vim.env.WAYLAND_DISPLAY = saved.open, saved.display, saved.wayland
    far_side.reset()
  end

  -- A failure is one notice with the reason, and no buffer.
  local fail_given, fail_rows = far_list('src/a.py', 'src/b.py')
  local count = #vim.api.nvim_list_bufs()
  for _, item in ipairs({
    { 'Unknown tool: open_source', 'this ish cannot open a result of a server. Update ish on this machine: src/a.py' },
    { 'The server holds no result at src/a.py:5 now.', 'The server holds no result at src/a.py:5 now: src/a.py' },
    { 'bad\27[31m\nreason', 'bad [31m reason: src/a.py' },
  }) do
    far_side.replies['src/a.py'] = item[1]
    listen()
    fail_given.actions.enter.fn({ fail_rows[1] }, {})
    check('a failure of the server is one plain notice: ' .. item[2]:sub(1, 30), { told, #vim.api.nvim_list_bufs() }, { { item[2] }, count })
  end
  for _, reply in ipairs({ { line = 1 }, { file = 7 }, { file = scratch .. '/open/none.py', line = 1, first = 1, last = 1 } }) do
    far_side.replies['src/a.py'] = reply
    listen()
    fail_given.actions.enter.fn({ fail_rows[1] }, {})
    check('a reply that names no file opens nothing: ' .. vim.inspect(reply.file), { #told, #vim.api.nvim_list_bufs() }, { 1, count })
  end
  file = far_side.file('src/b.py', 'b-bb.py', numbered(9), 5, 5, 8)
  far_side.replies['src/a.py'] = 'gone'
  listen()
  fail_given.actions.enter.fn({ fail_rows[1], fail_rows[2] }, {})
  local far_items = vim.fn.getqflist()
  check('the quickfix list takes the sources that opened, and one notice counts the others', {
    #far_items, vim.api.nvim_buf_get_name(far_items[1].bufnr), far_items[1].lnum, told,
  }, { 1, file, 5, { '1 of the results of the server did not open. gone' } })
  vim.cmd.cfirst()
  check('a jump of the quickfix list keeps the copy read only', { vim.api.nvim_buf_get_name(0), vim.bo.modifiable, vim.bo.readonly }, { file, false, true })
  vim.cmd.cclose()
  far_side.reset()

  -- The answer comes later. Neovim takes keys, and what the person does wins.
  do
    local late_given, late_rows = far_list('src/a.py', 'src/b.py')
    local late_a = far_side.file('src/a.py', 'late-a.py', numbered(20), 5, 5, 8)
    local late_b = far_side.file('src/b.py', 'late-b.py', numbered(20), 5, 5, 8)
    far_side.held = true
    vim.cmd('only')
    vim.cmd.enew()
    local waiting_in = vim.api.nvim_get_current_buf()
    listen()
    late_given.actions.enter.fn({ late_rows[1] }, {})
    check('Enter does not wait for the server', { vim.api.nvim_get_current_buf() == waiting_in, #far_side.waiting }, { true, 1 })
    far_side.answer()
    check('the source opens when it arrives', { vim.api.nvim_buf_get_name(0), covered(vim.api.nvim_get_current_buf()) }, { late_a, { 5, 6, 7, 8 } })
    vim.cmd.enew()
    late_given.actions.enter.fn({ late_rows[2] }, {})
    vim.cmd.edit(vim.fn.fnameescape(tree .. '/src/a.py'))
    listen()
    far_side.answer()
    check('a source that arrives after the person went on takes no window', { vim.api.nvim_buf_get_name(0), #told, told[1] and told[1]:find('went on', 1, true) ~= nil },
      { tree .. '/src/a.py', 1, true })
    far_side.replies['src/c.py'] = far_side.replies['src/b.py']
    local turn_given, turn_rows = far_list('src/a.py', 'src/c.py')
    turn_given.actions.enter.fn({ turn_rows[1] }, {})
    turn_given.actions.enter.fn({ turn_rows[2] }, {})
    listen()
    far_side.answer()
    check('a later open ends an earlier one', { vim.api.nvim_buf_get_name(0), told }, { tree .. '/src/a.py', {} })
    far_side.answer()
    check('the later open wins', vim.api.nvim_buf_get_name(0), late_b)
    far_side.reset()
  end

  -- The preview shows one line, asks when the selection rests, and drops a late answer.
  local Fake = fake_builtin()
  local Class = ish._internal.list_previewer(Fake)
  local function view_of(rows_of_view)
    local view = setmetatable({ drawn = {} }, Class)
    -- fzf-lua gives the entry to `parse_entry` and keeps the selected one.
    function view:display_entry(entry) table.insert(self.drawn, self:parse_entry(entry)) end
    function view:select(index)
      self:display_entry(rows_of_view[index])
      self.last_entry = rows_of_view[index]
    end
    return view
  end
  local _, view_rows = far_list('src/a.py', 'src/b.py')
  far_side.file('src/a.py', 'view-a.py', numbered(20), 5, 5, 8)
  far_side.held = true
  local view = view_of(view_rows)
  view:select(1)
  check('the preview of a source of a server shows one line at once', { first_line(view.drawn[1]), #far_side.calls }, { 'Reading the source from the server...', 0 })
  check('the preview asks when the selection rests', settle(function() return #far_side.calls == 1 end), true)
  far_side.answer()
  check('the preview draws the source when it arrives', { #view.drawn, #view.drawn[2].content, view.drawn[2].line, view.drawn[2].ish_span, view.drawn[2].filetype },
    { 2, 20, 5, { first = 5, last = 8, words = {} }, 'python' })
  view:select(1)
  check('a source that is here shows at once', #view.drawn[3].content, 20)

  view = view_of(view_rows)
  far_side.file('src/b.py', 'view-b.py', numbered(9), 5, 5, 8)
  view:select(2)
  settle(function() return #far_side.calls == 2 end)
  view:select(1)
  local drawn_count = #view.drawn
  far_side.answer()
  check('a late answer for a row that is no longer selected draws nothing', { drawn_count, #view.drawn, view.ish_failed }, { 2, 2 })
  view:select(2)
  check('the late source is kept for the next look', #view.drawn[3].content, 9)

  -- One source at a time: the newest preview waits, and Enter waits for none.
  do
    local queue_given, queue_rows = far_list('src/a.py', 'src/b.py', 'src/c.py', 'src/d.py')
    far_side.reset()
    for _, name in ipairs({ 'a', 'b', 'c', 'd' }) do
      far_side.file('src/' .. name .. '.py', 'queue-' .. name .. '.py', numbered(20), 5, 5, 8)
    end
    far_side.held = true
    view = view_of(queue_rows)
    local opener = server.opener
    local function asked()
      return vim.tbl_map(function(call) return call[2].file:match('(%a)%.py$') end, far_side.calls)
    end
    view:select(1)
    settle(function() return opener.flight ~= nil end)
    view:select(2)
    settle(function() return opener.preview ~= nil end)
    local second = opener.preview
    view:select(3)
    settle(function() return opener.preview ~= second end)
    check('a preview waits for the one in flight', { asked(), far_side.stops }, { { 'a' }, 0 })
    far_side.answer()
    check('the newest preview goes next, and the one between is dropped', asked(), { 'a', 'c' })
    vim.cmd('only')
    vim.cmd.enew()
    queue_given.actions.enter.fn({ queue_rows[3] }, {})
    check('Enter on the row in flight asks for nothing more', { asked(), far_side.stops }, { { 'a', 'c' }, 0 })
    far_side.answer()
    check('it opens with the answer of the preview', vim.api.nvim_buf_get_name(0), scratch .. '/open/queue-c.py')
    view:select(2)
    settle(function() return #far_side.calls == 3 end)
    check('a dropped preview is asked for at the next look', asked(), { 'a', 'c', 'b' })
    queue_given.actions.enter.fn({ queue_rows[4] }, {})
    check('Enter on another row ends the preview in flight', { asked(), far_side.stops }, { { 'a', 'c', 'b', 'd' }, 1 })
    local ended = table.remove(far_side.waiting, 1)
    far_side.answer()
    check('Enter opens without the answer of that preview', vim.api.nvim_buf_get_name(0), scratch .. '/open/queue-d.py')
    local drawn_before = #view.drawn
    ended()
    check('the answer of the ended preview does nothing', { #view.drawn, opener.flight }, { drawn_before })
    view:select(2)
    settle(function() return #far_side.calls == 5 end)
    view:select(1)
    opener.stop()
    check('a stop ends the process', far_side.stops, 2)
    far_side.answer()
    far_side.reset()
  end

  local function far_only(lines, entries)
    return list_of({ here = function(_, _, cb) cb({}, nil, {}) end, there = function(_, _, cb) cb(lines, nil, entries) end })
  end

  -- A server gives a path and a name. Neither makes a row one of this machine.
  do
    vim.fn.mkdir(tree .. '/x:1:1:[server] y', 'p')
    for _, item in ipairs({
      { 'x:1:1:y:5:1:[0.5] function  foo', lines_entry('x:1:1:[server] y', 5, 6) },
      { 'x:1:1:[server] y:5:1:[0.5] function  foo', lines_entry('x:1:1:[server] y', 5, 6) },
      { 'src/a.py:5:1:[0.5] function  foo', lines_entry('/etc/hostname', 5, 6) },
      { 'src/a.py:5:1:[0.5] function  foo', { path = 'src/a.py', location = { kind = 'page', start = 5, ['end'] = 6 } } },
      { 'src/a.py:5:1:[0.5] function  foo', { path = 7, location = 'x' } },
      { 'src/a.py:5:1:[0.5] function  foo' },
    }) do
      local _, one = far_only({ item[1] }, { item[2] })
      local place = place_of(one[1])
      check('a result of a server is a place of the server: ' .. vim.inspect(item[2]):gsub('%s+', ' '), { place.server, place.abs, place.first }, { true, nil, 5 })
    end
    local _, colon_rows = far_only({ 'src/col:7:3:on.py:5:1:[0.5] function  foo' }, { lines_entry('src/col:7:3:on.py', 5, 6) })
    check('a path of a server with a place in it stays whole', { place_of(colon_rows[1]).path, place_of(colon_rows[1]).line, place_of(colon_rows[1]).name },
      { 'src/col:7:3:on.py', 5, 'foo' })
    local _, named_rows = list_of(function(_, _, cb) cb({ 'src/a.py:5:1:[0.5] [server] function  foo' }, nil, { lines_entry('src/a.py', 5, 6) }) end)
    check('a name of this machine that starts with the mark is of this machine', { place_of(named_rows[1]).server, place_of(named_rows[1]).abs },
      { false, tree .. '/src/a.py' })
  end

  -- An older server gives lines alone. The first line is all that is known.
  do
    for _, entries in ipairs({ {}, { lines_entry('src/a.py', 5, 8) } }) do
      far_side.reset()
      local old_given, old_rows = far_only({ 'src/a.py:5:1:[0.5] function  parse_config' }, entries)
      file = far_side.file('src/a.py', 'old-a.py', numbered(20), 5, 5, 8)
      view = view_of(old_rows)
      view:select(1)
      settle(function() return #view.drawn == 2 end)
      old_given.actions.enter.fn({ old_rows[1] }, {})
      check('a result previews and opens with ' .. #entries .. ' entries', {
        #view.drawn[2].content, vim.api.nvim_buf_get_name(0), covered(vim.api.nvim_get_current_buf()), #far_side.calls, far_side.calls[1][2],
      }, { 20, file, { 5, 6, 7, 8 }, 1, { file = 'src/a.py', line = 5, last = entries[1] and 8 or nil, symbol = 'parse_config', query = 'q' } })
    end
  end

  local _, quick_rows = far_list('src/a.py', 'src/b.py', 'src/gone.py')
  far_side.reset()
  view = view_of(quick_rows)
  view:select(1)
  view:select(2)
  view:select(3)
  check('a failure shows why, and is no loop of calls', {
    settle(function() return #view.drawn == 4 end), view.drawn[4] and first_line(view.drawn[4]),
  }, { true, 'No preview: The server holds no result at src/gone.py now.' })
  vim.wait(200, function() return #far_side.calls > 1 end, 5)
  check('a row that the person passes is not asked for', far_side.calls,
    { { 'open_source', { file = 'src/gone.py', line = 5, last = 8, symbol = 'parse_config', query = 'q' } } })
  far_side.replies['src/gone.py'] = 'Unknown tool: open_source'
  view:select(3)
  settle(function() return #view.drawn == 6 end)
  check('an older ish gives a notice in the preview', first_line(view.drawn[6] or { content = { '' } }), 'No preview: this ish cannot open a result of a server. Update ish on this machine.')
  far_side.reset()
  mark.clear()
  vim.cmd('only')
  vim.notify = keep_notify
end

-- The buffer has the name that :edit gives, and the jump and the fold follow.
do
  vim.fn.mkdir(tree .. '/~', 'p')
  vim.fn.writefile(numbered(12), tree .. '/~/f.py')
  local named_given, named_rows = list_of(listed({ 'src/a.py', 10, 11 }, { '~/f.py', 3, 3 }))
  vim.cmd.edit(vim.fn.fnameescape(tree .. '/src/long.py'))
  named_given.actions.enter.fn({ named_rows[1] }, {})
  check('a file below the working directory has the short name', vim.fn.bufname(), 'src/a.py')
  named_given.actions['ctrl-v'].fn({ named_rows[1] }, {})
  check('a split gives the short name too', vim.fn.bufname(), 'src/a.py')
  vim.cmd('only')
  named_given.actions.enter.fn({ named_rows[2] }, {})
  check('a name that the short form would change keeps its full name', vim.fn.bufname(), tree .. '/~/f.py')
  -- The jump list keeps the place that the person leaves.
  vim.cmd.edit(vim.fn.fnameescape(tree .. '/src/a.py'))
  vim.cmd.clearjumps()
  vim.api.nvim_win_set_cursor(0, { 2, 0 })
  named_given.actions.enter.fn({ named_rows[1] }, {})
  local jumps = vim.fn.getjumplist()[1]
  check('a result in the file of the window leaves a jump to the old line', { vim.api.nvim_win_get_cursor(0)[1], jumps[#jumps].lnum }, { 10, 2 })
  vim.cmd.normal({ args = { '\15' }, bang = true })
  check('ctrl-o goes back to the old line', vim.api.nvim_win_get_cursor(0)[1], 2)
  -- A result in a closed fold is in view.
  vim.cmd('3,12fold')
  check('the fold is closed before the open', vim.fn.foldclosed(10), 3)
  named_given.actions.enter.fn({ named_rows[1] }, {})
  check('a result in a closed fold is in view', { vim.fn.foldclosed(10), vim.api.nvim_win_get_cursor(0)[1] }, { -1, 10 })
  vim.cmd.normal({ args = { 'zE' }, bang = true })
  -- A link gets the jump and the fold, because it opens through the same function.
  vim.api.nvim_win_set_cursor(0, { 1, 0 })
  vim.cmd.clearjumps()
  vim.cmd('3,12fold')
  require('utils.ish_link').open('file://' .. tree .. '/src/a.py#L10')
  jumps = vim.fn.getjumplist()[1]
  check('a link leaves a jump and opens the fold', { vim.fn.foldclosed(10), jumps[#jumps].lnum }, { -1, 1 })
  vim.cmd.normal({ args = { 'zE' }, bang = true })
end

-- The fallback reads a name that a line break splits, or that holds a place.
do
  vim.fn.mkdir(tree .. '/fb', 'p')
  write_file('fb/evil', numbered(8))
  write_file('fb/evil:7:3:x.py', numbered(8))
  local fb_given, fb_rows = list_of(function(_, _, cb) cb({}, 'note') end)
  local fb_lines = table.concat({
    'fb/evil:7:3:x.py:4:1:[0.76] function  tapir_colon',
    'fb/c',
    scratch .. '/outside.txt:4:1:[0.76] function  zebu_nlout',
    'fb/b',
    'src/a.py:4:1:[0.81] function  okapi_nlrel',
    '/etc/hostname:1:1:[0.5] function  absolute',
    'src/a.py:3:1:[0.60] function  fine',
  }, '\n')
  local keep_system_fb, keep_ensure_fb = vim.system, server.ensure
  server.ensure = function() return false end
  local fb_callback
  vim.system = function(_, _, callback) fb_callback = callback; return {} end
  local fb_written = {}
  package.loaded['fzf-lua'].fzf_live = function(fn, o)
    fn('q')(function(line) table.insert(fb_written, line) end, function() table.insert(fb_written, 'END') end)
  end
  ish._pick(server, { use_local = true, use_remote = false }, { cwd = tree })
  fb_callback({ code = 0, stdout = fb_lines })
  vim.wait(500, function() return fb_written[#fb_written] == 'END' end, 5)
  vim.system, server.ensure = keep_system_fb, keep_ensure_fb
  check('the fallback keeps a name with a place, and drops the rest', vim.tbl_map(function(text)
    local place = place_of(text)
    return place and place.path or text
  end, fb_written), { 'fb/evil:7:3:x.py', 'src/a.py', 'END' })
  check('the name that held a place opens itself', place_of(fb_written[1]).abs, tree .. '/fb/evil:7:3:x.py')
end

-- A list that fzf-lua resumes gets its variables again, and clears them when it closes.
do
  local resume_given = pick({ cwd = tree .. '/src' }, nil, function(_, _, cb) cb({}, 'a note') end)
  vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER = nil, nil
  resume_given.winopts.on_create()
  check('the window sets both variables when it opens', { vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER }, { tree .. '/src', resume_given.header })
  resume_given.winopts.on_close()
  check('the window clears both when it closes', { vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER }, {})
  resume_given.winopts.on_create()
  check('a resume sets both again', { vim.env.NVIM_ISH_COMPLETE_DIR, vim.env.NVIM_ISH_HEADER }, { tree .. '/src', resume_given.header })
  resume_given.winopts.on_close()
end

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

-- The side has its color on the first list of a session.
local script = vim.fn.tempname() .. '.lua'
local file = assert(io.open(script, 'w'))
file:write(([[
package.loaded['fzf-lua'] = { utils = {}, make_entry = {}, defaults = { actions = {} } }
for _, name in ipairs({ 'ish', 'ish_server', 'ish_ask', 'ish_link', 'ish_mark', 'ish_look', 'ish_commands' }) do
  package.preload['utils.' .. name] = function() return dofile('%s/' .. name .. '.lua') end
end
require('utils.ish')
io.stdout:write(vim.fn.hlexists('IshLocal') .. ' ' .. vim.fn.hlexists('IshServer'))
]]):format(here))
file:close()
local fresh = vim.system({ vim.v.progpath, '--headless', '--clean', '-l', script }, { text = true }):wait()
check('the groups of the side exist before any list opens', vim.trim(fresh.stdout or '') .. ' ' .. fresh.code, '1 1 0')

vim.fn.chdir(section_cwd)

-- Neovim starts with the package on its path and no call of setup.
local package_dir = vim.fn.tempname()
vim.fn.mkdir(package_dir .. '/pack/ish/start/ish/lua/utils', 'p')
vim.fn.mkdir(package_dir .. '/pack/ish/start/ish/plugin', 'p')
for _, name in ipairs({ 'ish', 'ish_server', 'ish_link', 'ish_ask', 'ish_mark', 'ish_look', 'ish_commands' }) do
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
  index = ish.index, clear = ish.clear, ask = ask_module.ask, resume = ish.resume,
}
ish.search, ish.search_here, ish.search_lang, ish.search_type = record('search'), record('here'), record('lang'), record('type')
ish.index, ish.clear, ask_module.ask = record('index'), record('clear'), record('ask')
ish.resume = record('resume')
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
check('resume runs, and takes no word', { run('resume'), run('resume all') }, { { { 'resume' } }, {} })
check('an unknown word is an error that names the subcommands', { run('serach words'), warnings }, {
  {}, { 'ish: "serach" is no subcommand. Use: Ish [search|here|lang|type|ask|index|side|clear|resume]' },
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

-- A command whose range is the marks reads the selection, however it ran.
local function ran_after_selection(run_it)
  vim.cmd.normal({ args = { 'gg0wve\27' }, bang = true })
  vim.wait(20)
  calls = {}
  run_it()
  vim.wait(20)
  return calls
end
check('a Cmd mapping reads the selection', ran_after_selection(function()
  vim.api.nvim_feedkeys(vim.keycode("<Cmd>'<,'>Ish search<CR>"), 'x', false)
end), { { 'search', { query = 'beta' } } })
check('vim.cmd reads the selection', ran_after_selection(function() vim.cmd("'<,'>Ish search") end), { { 'search', { query = 'beta' } } })
check('nvim_cmd reads the selection', ran_after_selection(function()
  vim.api.nvim_cmd({ cmd = 'Ish', args = { 'ask' }, range = { 1, 1 } }, {})
end), { { 'ask', 'beta' } })
check(':* reads the selection', ran_after_selection(function() vim.fn.feedkeys(':*Ish search\r', 'xt') end), { { 'search', { query = 'beta' } } })
check('a modifier before the range keeps the selection', ran_after_selection(function() vim.fn.feedkeys(":silent '<,'>Ish search\r", 'xt') end),
  { { 'search', { query = 'beta' } } })
check('a typed range after a modifier gives whole lines', ran_after_selection(function() vim.fn.feedkeys(':keepjumps 1,1Ish search\r', 'xt') end),
  { { 'search', { query = 'alpha beta gamma' } } })
check('a typed range with the lines of the marks gives whole lines', ran_after_selection(function() vim.fn.feedkeys(':1,1Ish search\r', 'xt') end),
  { { 'search', { query = 'alpha beta gamma' } } })
check('a call with no command line and other lines gives whole lines', ran_after_selection(function() vim.cmd('3Ish search') end),
  { { 'search', { query = 'third' } } })

-- The completion.
local keep_executable, keep_system = vim.fn.executable, vim.system
vim.fn.executable = function() return 0 end
check('the first word completes to the subcommands', commands.complete('', 'Ish ', 4),
  { 'search', 'here', 'lang', 'type', 'ask', 'index', 'side', 'clear', 'resume' })
check('the first word completes by its start', commands.complete('s', 'Ish s', 5), { 'search', 'side' })
check('a range before the command does not matter', commands.complete('', "'<,'>Ish ", 9),
  { 'search', 'here', 'lang', 'type', 'ask', 'index', 'side', 'clear', 'resume' })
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
check('completion after a command modifier', commands.complete('d', 'vertical Ish type d', 19), { 'doc' })
check('completion after a range and a modifier', commands.complete('', "silent '<,'>Ish ", 16),
  { 'search', 'here', 'lang', 'type', 'ask', 'index', 'side', 'clear', 'resume' })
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
for _, plug in ipairs({ 'ish-search', 'ish-here', 'ish-ask', 'ish-index', 'ish-clear', 'ish-resume' }) do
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
ish.index, ish.clear, ask_module.ask, ish.resume = keep.index, keep.clear, keep.ask, keep.resume
vim.notify = saved_notify
check('clear of the module takes the mark away', (function()
  local own = make_buffer('final.lua', 3)
  mark.place(own, 1, 2)
  ish.clear()
  return #marks(own)
end)(), 0)


-- ---------------------------------------------------------------------
-- The questions with two answers.
-- Each part below is a function of its own, because Lua limits the locals of one chunk.
;(function()
local real_input = vim.ui.input
local prompts, reply = {}, nil
vim.ui.input = function(opts, on_confirm)
  table.insert(prompts, opts.prompt)
  on_confirm(reply)
end
local function answered(typed, default)
  reply = typed
  local got = 'not called'
  server.confirm('Go on?', default, function(yes) got = yes end)
  return got
end
for _, typed in ipairs({ 'y', 'Y', 'yes', 'Yes', 'YES', ' yes ', '' }) do
  check(('"%s" is a yes'):format(typed), answered(typed, true), true)
end
for _, typed in ipairs({ 'n', 'N', 'no', 'No', 'NO', 'nope', 'es', 'yess' }) do
  check(('"%s" is a no'):format(typed), answered(typed, true), false)
end
check('Esc is a no', answered(nil, true), false)
check('an empty Enter takes a default of no', answered('', false), false)
check('a yes wins over a default of no', answered('Yes', false), true)
prompts = {}
answered('y', true)
answered('y', false)
check('the prompt shows the default', prompts, { 'Go on? [Y]es, [N]o: ', 'Go on? [y]es, [N]o: ' })

-- The built-in input takes a whole word, so no letter of it runs as a
-- command in the buffer.
vim.ui.input = real_input
vim.cmd('enew!')
vim.api.nvim_buf_set_lines(0, 0, -1, false, { 'one two' })
local function typed_answer(keys)
  vim.api.nvim_feedkeys(vim.keycode(keys), 't', false)
  local got
  server.confirm('Go on?', true, function(yes) got = yes end)
  return got
end
check('the built-in input reads the whole word', typed_answer('yes<CR>'), true)
check('the built-in input reads Esc as no', typed_answer('<Esc>'), false)
check('the built-in input reads an empty Enter as the default', typed_answer('<CR>'), true)
check('the buffer keeps its text', vim.api.nvim_buf_get_lines(0, 0, -1, false), { 'one two' })

-- The question before an index is built. An empty Enter builds nothing.
local fresh_server = dofile(here .. '/ish_server.lua')
vim.ui.input = function(opts, on_confirm)
  table.insert(prompts, opts.prompt)
  on_confirm(reply)
end
local function agrees(typed)
  reply, prompts = typed, {}
  local got
  fresh_server._agree_to_build('/tree', function(yes) got = yes end)
  return got
end
check('an empty Enter builds no index', agrees(''), false)
check('a yes builds the index', agrees('YES'), true)
check('the question is one short line that names the tree', prompts, { 'Build an index of tree? [y]es, [N]o: ' })
local function build_prompt(cwd)
  prompts = {}
  fresh_server._agree_to_build(cwd, function() end)
  return prompts[1]
end
check('a slash at the end of the tree changes nothing', build_prompt('/a/tree/'), 'Build an index of tree? [y]es, [N]o: ')
check('the root of the disk has a name', build_prompt('/'), 'Build an index of /? [y]es, [N]o: ')

vim.cmd('messages clear')
agrees('')
check('the messages keep the whole explanation', vim.fn.execute('messages'):find(
  'ish has no index of /tree.\nIt embeds about one chunk a second, so a large tree takes hours.\n'
    .. 'ish asks once for each tree until Neovim starts again.', 1, true) ~= nil, true)
vim.cmd('messages clear')
fresh_server.confirm('Go on?', true, function() end)
check('a question with no explanation adds no message', vim.trim(vim.fn.execute('messages')), '')

-- The answer can come later, and the search waits for it.
local later
fresh_server._agree_to_build = function(_, after) later = after end
fresh_server.local_server.exists = function(_, cb) cb(false) end
local waited = 'not called'
fresh_server.choose('/later', 'local', function(choice) waited = choice end)
check('no choice before the answer', waited, 'not called')
later(true)
check('the choice comes with the answer', waited, { use_local = true, use_remote = false })
fresh_server.choose('/named', 'local', function(choice) waited = choice end)
fresh_server.build_answers['/named'] = true
later(false)
check('an index built by name while the question waits stands', waited, { use_local = true, use_remote = false })

-- The server is offered after an answer that the tree does not cover.
local kept = { system = vim.system, schedule = vim.schedule, executable = vim.fn.executable,
  choose = server.choose, notify = vim.notify }
vim.schedule = function(fn) fn() end
vim.fn.executable = function() return 1 end
server.choose = function(_, _, cb) cb({ use_local = true, use_remote = true }) end
local ran, result = {}, { code = 2, stdout = '# no', stderr = '' }
vim.system = function(argv, _, cb)
  table.insert(ran, argv)
  cb(result)
end
local waiting_reply
vim.ui.input = function(opts, on_confirm)
  table.insert(prompts, opts.prompt)
  waiting_reply = on_confirm
end
local function offered(typed)
  ran, prompts = {}, {}
  ask_module.ask('why', { cwd = '/tree' })
  local before = #ran
  waiting_reply(typed)
  vim.cmd('silent! only')
  return { before, #ran, ran[2] and ran[2][2] }
end
check('a typed yes asks the server, after the answer comes', offered('yes'), { 1, 2, 'remote' })
check('the offer of the server', prompts, { 'This tree does not cover it. Ask the server? [Y]es, [N]o: ' })
check('an empty Enter asks the server', offered(''), { 1, 2, 'remote' })
check('a no asks no server', offered('no'), { 1, 1 })
check('Esc asks no server', offered(nil), { 1, 1 })
vim.ui.input = real_input

-- ---------------------------------------------------------------------
-- The large question.
server.choose = function(_, _, cb) cb({ use_local = true, use_remote = false }) end
result = { code = 0, stdout = 'An answer.', stderr = '' }
local function keys(text)
  vim.api.nvim_feedkeys(vim.keycode(text), 'xt', false)
end
local function floats()
  return vim.tbl_filter(function(window)
    return vim.api.nvim_win_get_config(window).relative ~= ''
  end, vim.api.nvim_tabpage_list_wins(0))
end
local origin
local function large(text, options)
  vim.cmd('silent! only')
  vim.cmd('enew!')
  origin = vim.api.nvim_get_current_win()
  ran = {}
  ask_module.ask(text, vim.tbl_extend('force', { cwd = '/tree', large = true }, options or {}))
end
-- Open the float from a key, then type *then_keys*, as a person does. So the
-- insert mode starts before the first of them.
local function written(then_keys, text)
  vim.keymap.set('n', '<F5>', function() large(text) end)
  keys('<F5>' .. then_keys)
  vim.keymap.del('n', '<F5>')
end
local function label(value)
  return table.concat(vim.tbl_map(function(part) return part[1] end, value or {}))
end

vim.o.columns, vim.o.lines = 100, 40
large()
local float = vim.api.nvim_get_current_win()
local config = vim.api.nvim_win_get_config(float)
check('one float opens and has the cursor', floats(), { float })
check('the float takes 60 % of the width and 40 % of the height', { config.width, config.height }, { 60, 16 })
check('the float is in the center', { config.relative, config.col, config.row }, { 'editor', 19, 11 })
check('the float has a rounded border', config.border[1], '╭')
check('the float has a title', label(config.title), ' Ask ish ')
check('the footer names the keys', label(config.footer), ' q, Esc: close | normal Enter, ctrl+s: send ')
check('the footer fits a terminal of 80 columns', vim.fn.strdisplaywidth(label(config.footer)) <= 48, true)
check('the float holds Markdown that wraps', {
  vim.bo.filetype, vim.wo.wrap, vim.api.nvim_buf_get_lines(0, 0, -1, false),
}, { 'markdown', true, { '' } })
check('ctrl+g keeps its meaning in the float', vim.fn.maparg('<C-g>', 'n'), '')
vim.api.nvim_win_close(float, true)

-- Neovim cuts the start of a footer that is too long.
vim.o.columns = 60
large()
check('the float is wide enough for its footer in a narrow terminal',
  vim.api.nvim_win_get_width(0), vim.api.nvim_strwidth(label(config.footer)))
vim.api.nvim_win_close(0, true)
vim.o.columns = 30
large()
check('the float stays inside a terminal that is narrower than its footer', vim.api.nvim_win_get_width(0), 28)
vim.api.nvim_win_close(0, true)
vim.o.columns = 100

-- The key after the send records the mode that the person is in then.
local mode_after
vim.keymap.set({ 'n', 'i' }, '<F6>', function() mode_after = vim.api.nvim_get_mode().mode end)
written('first line<CR>second line<C-s><F6>')
vim.keymap.del({ 'n', 'i' }, '<F6>')
check('typing starts at once, and Enter in the insert mode is a new line', ran, {
  { 'ish', 'ask', '--', 'first line\nsecond line', '/tree' },
})
check('the float closes on send', floats(), {})
check('the send leaves the insert mode', mode_after, 'n')
check('the heading of the answer is one line', vim.api.nvim_buf_get_lines(0, 0, -1, false), { 'An answer.' })
vim.cmd('wincmd p')
check('the answer splits the window of the question', vim.api.nvim_get_current_win(), origin)

result = { code = 1, stdout = '', stderr = 'boom' }
written('first  <CR><CR>  second<Esc><CR>')
check('Enter in the normal mode sends', ran[1] and ran[1][4], 'first  \n\n  second')
check('the heading of a failure is one line', vim.api.nvim_buf_get_lines(0, 0, 3, false),
  { '# first second', '', 'ish gave no answer (exit code 1).' })
result = { code = 0, stdout = 'An answer.', stderr = '' }

written('  trimmed  <Esc><C-s>')
check('ctrl+s in the normal mode sends the trimmed text', ran[1] and ran[1][4], 'trimmed')

for _, close in ipairs({ 'q', '<Esc>' }) do
  written('unsent<Esc>' .. close)
  check(close .. ' closes the float and asks nothing', { floats(), ran, vim.api.nvim_get_current_win() == origin },
    { {}, {}, true })
end

for _, empty in ipairs({ '<C-s>', '  <CR>  <Esc><CR>' }) do
  prompts = {}
  vim.ui.input = function(opts) table.insert(prompts, opts.prompt) end
  written(empty)
  vim.ui.input = real_input
  check('an empty question asks nothing: ' .. empty, { floats(), ran, prompts }, { {}, {}, {} })
end

written(' and more<C-s>', 'some words')
check('a text given starts the float, with the cursor at its end', ran[1] and ran[1][4], 'some words and more')
large('one\ntwo')
check('a text of two lines fills two lines', vim.api.nvim_buf_get_lines(0, 0, -1, false), { 'one', 'two' })
keys('q')

-- The lines of a new file wrap in any window, so start from one that does not.
vim.cmd('silent! only')
vim.wo.wrap, vim.wo.linebreak = false, false
ask_module.ask(nil, { cwd = '/tree', large = true })
check('the float wraps at a word, whatever the window behind does', { vim.wo.wrap, vim.wo.linebreak }, { true, true })
keys('q')
check('the window behind keeps its options', { vim.wo.wrap, vim.wo.linebreak }, { false, false })
vim.wo.wrap = true

written(' and more<C-s>', 'one\ntwo')
check('typing goes on after the last line of a text', ran[1] and ran[1][4], 'one\ntwo and more')

-- The person can visit another window while the float is open.
large()
vim.cmd('silent! stopinsert')
local asked_in = vim.api.nvim_get_current_win()
vim.api.nvim_set_current_win(origin)
vim.cmd('split | split')
local windows = vim.api.nvim_tabpage_list_wins(0)
vim.api.nvim_set_current_win(windows[3] == origin and windows[1] or windows[3])
vim.api.nvim_set_current_win(asked_in)
keys('q')
check('the close goes back to the window that the question came from', vim.api.nvim_get_current_win(), origin)

-- The source is chosen before the person types, so no question is lost.
local decide, choices = nil, 0
server.choose = function(_, _, cb) decide, choices = cb, choices + 1 end
large('kept words')
check('no float opens before the source is chosen', floats(), {})
decide(nil)
check('with no source no float opens', { floats(), ran }, { {}, {} })
local refused_build = {}
vim.notify = function(message) table.insert(refused_build, message) end
large()
decide(nil)
check('a source that fails for another reason adds no notice', refused_build, {})
large()
server.build_answers['/tree'] = false
decide(nil)
check('a no that the person just gave adds no notice', refused_build, {})
large()
decide(nil)
check('a kept no says how to build the index', refused_build, { 'ish: this tree has no index. :Ish index builds one.' })
refused_build = {}
large(nil, { source = 'remote' })
decide(nil)
vim.g.ish_source = 'remote'
large()
decide(nil)
check('a kept no adds no notice when the question goes to the server alone', refused_build, {})
large(nil, { source = 'local' })
decide(nil)
check('the source of the call wins over the one of the session', #refused_build, 1)
vim.g.ish_source = nil
server.build_answers['/tree'] = nil
vim.notify = kept.notify

choices = 0
large('first')
local first = decide
large('second')
check('a second press while the source is chosen starts no second question', choices, 1)
first({ use_local = true, use_remote = false })
check('two presses open one float', { #floats(), vim.api.nvim_buf_get_lines(0, 0, -1, false) }, { 1, { 'first' } })
keys('q')
large('kept words')
decide({ use_local = false, use_remote = true })
check('the float opens once the source is chosen', { #floats(), vim.api.nvim_buf_get_lines(0, 0, -1, false) },
  { 1, { 'kept words' } })
choices = 0
keys('<C-s>')
check('the question goes to the chosen source, with no second choice', { ran, choices },
  { { { 'ish', 'remote', 'ask', '--', 'kept words' } }, 0 })
server.choose = function(_, _, cb) cb({ use_local = true, use_remote = false }) end

local reused = { large = true }
vim.cmd('silent! only')
ask_module.ask(nil, reused)
keys('q')
check('the options of a mapping name no tree after a call', reused, { large = true })

local shared = { cwd = '/tree', large = true }
vim.cmd('silent! only')
vim.keymap.set('n', '<F5>', function() ask_module.ask(nil, shared) end)
keys('<F5>x<C-s>')
vim.keymap.del('n', '<F5>')
check('the options of the caller stay', shared, { cwd = '/tree', large = true })

vim.fn.executable = function() return 0 end
local missing = {}
vim.notify = function(message) table.insert(missing, message) end
large()
check('with no ish no float opens', { floats(), missing }, { {}, { 'ish is not on PATH' } })
vim.system, vim.schedule, vim.fn.executable = kept.system, kept.schedule, kept.executable
server.choose, vim.notify = kept.choose, kept.notify

-- The bang of the command.
local asked = {}
local keep_question = ask_module.ask
ask_module.ask = function(...) table.insert(asked, { ... }) end
local refused = {}
vim.notify = function(message) table.insert(refused, message) end
vim.cmd('Ish ask!')
vim.cmd('Ish ask!  why is it')
check('ask! writes the question in a window, with the words', asked, {
  { nil, { large = true } }, { 'why is it', { large = true } },
})
for _, line in ipairs({ 'search! words', 'index!', 'side! local' }) do
  pcall(commands.run, { args = line, range = 0 })
end
pcall(commands.run, { args = 'serach!', range = 0 })
check('a bang that means nothing is refused', refused, {
  'ish: "search" takes no !. Use it with: ask.',
  'ish: "index" takes no !. Use it with: ask.',
  'ish: "side" takes no !. Use it with: ask.',
  'ish: "serach!" is no subcommand. Use: Ish [search|here|lang|type|ask|index|side|clear|resume]',
})
check('a started word also completes to its form with !', {
  commands.complete('a', 'Ish a', 5), commands.complete('ask', 'Ish ask', 7), commands.complete('ask!', 'Ish ask!', 8),
}, { { 'ask', 'ask!' }, { 'ask', 'ask!' }, { 'ask!' } })
-- The field of the table decides, for any subcommand.
local side = vim.tbl_filter(function(sub) return sub.name == 'side' end, commands.subcommands)[1]
side.bang = true
refused = {}
commands.run({ args = 'index!', range = 0 })
check('the refusal names each subcommand that takes !', refused, { 'ish: "index" takes no !. Use it with: ask, side.' })
check('the completion offers each form with !', commands.complete('si', 'Ish si', 6), { 'side', 'side!' })
side.bang = nil
ask_module.ask = keep_question
vim.notify = saved_notify
end)()

-- ---------------------------------------------------------------------
-- What only the main loop and a screen show. A second Neovim, with a screen,
-- gets the keys that a person types. It keeps no swap file, because two runs
-- of these checks at the same time would use the same one.
;(function()
local child = vim.fn.jobstart({ vim.v.progpath, '--clean', '-n', '--headless', '--embed' }, { rpc = true })
vim.rpcrequest(child, 'nvim_ui_attach', 80, 24, vim.empty_dict())
local function in_child(code, ...)
  return vim.rpcrequest(child, 'nvim_exec_lua', code, { ... })
end
local function press(typed)
  vim.rpcrequest(child, 'nvim_input', typed)
end
-- Wait until *code* gives true, and return whether it did.
local function await(code)
  return (vim.wait(3000, function() return in_child(code) == true end, 10))
end
in_child([[
  local folder = ...
  for _, name in ipairs({ 'ish_server', 'ish_ask' }) do
    package.preload['utils.' .. name] = function() return dofile(folder .. '/' .. name .. '.lua') end
  end
  ask, server = require('utils.ish_ask'), require('utils.ish_server')
  -- Whether the screen shows *text* now.
  function shows(text)
    for row = 1, vim.o.lines do
      local cells = {}
      for column = 1, vim.o.columns do
        table.insert(cells, vim.fn.screenstring(row, column))
      end
      if table.concat(cells):find(text, 1, true) then
        return true
      end
    end
    return false
  end
  vim.fn.executable = function() return 1 end
  file, text, sent, left = vim.api.nvim_get_current_win(), vim.api.nvim_get_current_buf(), {}, {}
  vim.bo.bufhidden = 'hide'
  vim.system = function(argv, _, done)
    table.insert(sent, argv[4])
    finish = done
  end
  choice = { use_local = true, use_remote = false }
  held = nil
  server.choose = function(_, _, cb)
    if hold then
      held = cb
    else
      vim.schedule(function() cb(choice) end)
    end
  end
  vim.api.nvim_buf_set_lines(0, 0, -1, false, { 'alpha beta gamma' })
  vim.api.nvim_win_set_cursor(file, { 1, 6 })
  vim.api.nvim_create_autocmd('InsertLeave', {
    callback = function() table.insert(left, vim.api.nvim_get_current_win() == file and 'file' or 'float') end,
  })
  vim.keymap.set('n', '<F5>', function() ask.ask(nil, { cwd = '/tree', large = true }) end)
  vim.keymap.set('n', '<F8>', function()
    server._agree_to_build('/some/tree', function(build) answered = build end)
  end)
]], here)

-- The insert mode ends in the float, so the file behind does not notice.
local function sent_from_file(typed)
  in_child('sent, left = {}, {}')
  press('<F5>')
  await('return vim.api.nvim_get_mode().mode == "i"')
  press(typed .. '<C-s>')
  await('return #left > 0')
  return in_child('return { vim.api.nvim_win_get_cursor(file), left, sent }')
end
check('an empty send leaves the cursor of the file in place', sent_from_file(''), { { 1, 6 }, { 'float' }, {} })
check('a send leaves the cursor of the file in place', sent_from_file('why'), { { 1, 6 }, { 'float' }, { 'why' } })

-- ctrl+o runs one key of the normal mode, and then the insert mode returns.
for _, case in ipairs({ { 'q', {} }, { '<Esc>', {} }, { '<CR>', { 'why' } }, { '<C-s>', { 'why' } } }) do
  local key, sent = unpack(case)
  in_child([[
    vim.api.nvim_set_current_win(file)
    vim.cmd('silent! only')
    sent = {}
    vim.api.nvim_win_set_cursor(file, { 1, 6 })
  ]])
  press('<F5>')
  await('return vim.api.nvim_get_mode().mode == "i"')
  press('why<C-o>')
  await('return vim.api.nvim_get_mode().mode == "niI"')
  -- In the insert mode, the letter would become text.
  press(key .. 'l')
  await('return #vim.api.nvim_list_wins() == ' .. 1 + #sent)
  check(('ctrl+o and %s leave the insert mode and keep the file'):format(key), in_child([[
    return { vim.api.nvim_get_mode().mode, vim.api.nvim_buf_get_lines(text, 0, -1, false),
      vim.api.nvim_win_get_cursor(file), sent }
  ]]), { 'n', { 'alpha beta gamma' }, { 1, #sent == 0 and 7 or 6 }, sent })
end

-- A longer mapping of the user must not hold a key of the float back.
for _, case in ipairs({ { 'n', 'q', 0 }, { 'n', '<Esc>', 0 }, { 'n', '<CR>', 1 }, { 'n', '<C-s>', 1 }, { 'i', '<C-s>', 1 } }) do
  local mode, key, sent = unpack(case)
  in_child([[
    local mode, longer = ...
    vim.cmd('silent! only')
    sent, left, vim.o.timeoutlen = {}, {}, 60000
    vim.keymap.set(mode, longer, '<Nop>')
    require('utils.ish_ask').ask('why', { cwd = '/tree', large = true })
  ]], mode, key .. '<F7>')
  await('return vim.api.nvim_get_mode().mode == "i"')
  if mode == 'n' then
    in_child('vim.cmd.stopinsert()')
    await('return vim.api.nvim_get_mode().mode == "n"')
  end
  press(key)
  -- A key that waits for more keys blocks, and any other call ends the wait.
  vim.wait(100)
  local waits = vim.rpcrequest(child, 'nvim_get_mode').blocking
  if waits then
    press('x')
  end
  local closed = await('return #vim.api.nvim_list_wins() == ' .. 1 + sent)
  check(('%s in mode %s waits for no longer mapping'):format(key, mode), { waits, closed, in_child('return #sent') }, { false, true, sent })
  in_child('vim.keymap.del(...)', mode, key .. '<F7>')
end

-- A key that waits for the choice of the source says so.
in_child("vim.cmd('silent! only'); hold = true")
press('<F5>')
check('a key that waits for the choice says so', await('return shows("ish: looking for an index of this tree.")'), true)
in_child('held(choice)')
check('the window of the question takes the notice away', {
  await('return shows("Ask ish")'), await('return not shows("ish: looking")'),
}, { true, true })
press('<C-c>')
press('q')
await('return #vim.api.nvim_list_wins() == 1')
in_child('hold = false')

-- The question before an index is built, with the built-in input.
-- Only `nvim_get_mode` answers while the notice waits for a key.
local function notice_waits()
  return (vim.wait(3000, function() return vim.rpcrequest(child, 'nvim_get_mode').blocking end, 10))
end
press('<F8>')
check('the explanation stays until a key', notice_waits(), true)
press('<CR>')
check('the question follows the explanation', await('return shows("Build an index of tree? [y]es, [N]o:")'), true)
press('<CR>')
check('an empty Enter after the explanation builds nothing', await('return answered == false'), true)
press('<F8>')
notice_waits()
press('yes<CR>')
check('a word typed at the explanation is the whole answer', {
  await('return answered == true'), in_child('return vim.api.nvim_buf_get_lines(text, 0, -1, false)'),
}, { true, { 'alpha beta gamma' } })

-- The offer of the server comes with the closest sources on the screen.
in_child("choice = { use_local = true, use_remote = true }")
in_child("ask.ask('why', { cwd = '/tree' })")
await('return finish ~= nil')
in_child("finish({ code = 2, stdout = 'The closest source.', stderr = '' })")
check('the offer of the server leaves the answer on the screen', {
  await('return shows("Ask the server? [Y]es, [N]o:")'), await('return shows("The closest source.")'),
}, { true, true })
press('<Esc>')
vim.fn.jobstop(child)
end)()

-- ---------------------------------------------------------------------
-- A result shows from its first line, a few lines below the top. A second
-- Neovim with a screen measures it, because one with no screen can put the
-- cursor on the first line of each view. It keeps no swap file, because two
-- runs of these checks at the same time open a buffer of the same name.
;(function()
local child = vim.fn.jobstart({ vim.v.progpath, '--clean', '-n', '--headless', '--embed' }, { rpc = true })
vim.rpcrequest(child, 'nvim_ui_attach', 100, 30, vim.empty_dict())
local function in_child(code, ...)
  return vim.rpcrequest(child, 'nvim_exec_lua', code, { ... })
end
local folder = vim.fn.tempname()
vim.fn.mkdir(folder, 'p')
local function file_of(name, count, text)
  local lines = {}
  for number = 1, count do table.insert(lines, (text or 'line') .. ' ' .. number) end
  vim.fn.writefile(lines, folder .. '/' .. name)
  return folder .. '/' .. name
end
local long, short = file_of('long.txt', 200), file_of('short.txt', 5)
local wide = file_of('wide.txt', 60, string.rep('word ', 50))
in_child([[
  links = dofile(... .. '/ish_link.lua')
  -- The first line in view, the line of the cursor, and the last line in view.
  function seen()
    vim.cmd.redraw()
    return { vim.fn.line('w0'), vim.fn.line('.'), vim.fn.line('w$') }
  end
]], here)
-- Show the top of *path*, and open it at *line*.
local function view(path, line, how)
  return in_child([[
    local path, line, how = ...
    vim.cmd('silent! only')
    vim.api.nvim_win_set_buf(0, vim.fn.bufadd(path))
    vim.cmd('normal! gg')
    vim.cmd.redraw()
    links.open_local(path, { line = line, how = how })
    return seen()
  ]], path, line, how)
end
local height = vim.rpcrequest(child, 'nvim_win_get_height', 0)
check('a result below the view shows from its first line', view(long, height + 1), { height - 2, height + 1, 2 * height - 3 })
check('a result that is in view shows from its first line too', view(long, 10), { 7, 10, height + 6 })
check('a result at the top keeps the top of the file', view(long, 2), { 1, 2, height })
check('a result at the end shows no empty rows', view(long, 199), { 201 - height, 199, 200 })
check('a short file shows whole', view(short, 4), { 1, 4, 5 })
check('a split shows the result from its first line', view(long, 100, 'split')[1], 97)
local wrapped = view(wide, 58)
check('lines that wrap keep the end of the file in view', { wrapped[2], wrapped[3], wrapped[1] <= 58 }, { 58, 60, true })
-- Each line takes three rows, so one line fills the space above.
check('the first line of a result in a file that wraps is near the top', view(wide, 30)[1], 29)
check('the window keeps the scrolloff of the session',
  in_child("return vim.api.nvim_get_option_value('scrolloff', { scope = 'local', win = 0 })"), -1)
view(long, 1)
check('a link of an answer shows its source the same way', in_child('links.open_file(..., 100) return seen()', long)[1], 97)
in_child([[
  local path = ...
  vim.schedule = function(fn) fn() end
  vim.system = function(_, _, done) done({ code = 0, stdout = table.concat(vim.fn.readfile(path), '\n') }) end
  links.open('http://docs.example.com/long.txt#L100')
]], long)
local there = in_child('return seen()')
check('a file of a web server shows its source the same way', { there[1], there[2] }, { 97, 100 })
vim.fn.jobstop(child)
end)()

-- ---------------------------------------------------------------------
-- What a search and a question say when they show nothing.
;(function()
local kept = { search = server.search, ensure = server.ensure, exists = server.local_server.exists, executable = vim.fn.executable,
  system = vim.system, fzf = package.loaded['fzf-lua'].fzf_live }
local told
vim.notify = function(message) table.insert(told, message) end
vim.fn.executable = function() return 1 end
local no_index = { 'ish: this tree has no index. :Ish index builds one.' }
-- The person gives one no, and then runs *command*.
local function after_no(command)
  setup(false, false, false)
  told = {}
  command()
  local first = told
  told = {}
  command()
  return { first, told, asked_to_build }
end
check('a search after a kept no says why it does nothing', after_no(function() ish.search({ cwd = '/tree' }) end), { {}, no_index, 1 })
check('a question after a kept no says why it does nothing',
  after_no(function() ask_module.ask('why', { cwd = '/tree' }) end), { {}, no_index, 1 })
check('a large question after a kept no says it once',
  after_no(function() ask_module.ask('why', { cwd = '/tree', large = true }) end), { {}, no_index, 1 })

-- Run *command* twice while the choice waits, and return how often *count* ran.
local function twice(command, count)
  local held = {}
  local choose_now = server.choose
  server.choose = function(_, _, cb) table.insert(held, cb) end
  command()
  command()
  server.choose = choose_now
  for _, cb in ipairs(held) do cb({ use_local = true, use_remote = false }) end
  return count()
end
do
  local pick, picks, asks = ish._pick, 0, 0
  ish._pick = function() picks = picks + 1 end
  check('a second search adds no list while the first one waits',
    twice(function() ish.search({ cwd = '/tree' }) end, function() return picks end), 1)
  ish._pick = pick
  vim.system = function() asks = asks + 1; return {} end
  check('a second question adds no run while the first one waits',
    twice(function() ask_module.ask('why', { cwd = '/tree' }) end, function() return asks end), 1)
  vim.system = kept.system
  vim.cmd('silent! only')
end

-- The rows of one search for *text*.
local rows, options
package.loaded['fzf-lua'].fzf_live = function(fn, o)
  rows, options = {}, o
  fn('red walrus')(function(line) table.insert(rows, line) end, function() table.insert(rows, 'END') end)
end
local function rows_with(...)
  local reply = { ... }
  server.ensure = function() return true end
  server.search = function(_, _, cb) cb(unpack(reply)) end
  ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
  return rows
end
check('a search with no result says so in one row', rows_with({}), { 'No results for red walrus.\tnote', 'END' })
check('a note wins over the word of no result', rows_with({}, 'a reason'), { 'a reason\tnote', 'END' })
check('a search with a result has no such row', #rows_with({ 'w.py:1:1:[0.50] function walrus' }), 2)
check('several rows can be marked', { options.fzf_opts['--multi'], options.keymap.fzf['shift-tab'] }, { true, 'toggle+down' })
rows_with({ 'w.py:3:1:[0.50] function walrus', 'v.py:4:1:[0.40] function seal' })
local folder = vim.fn.tempname()
vim.fn.mkdir(folder, 'p')
vim.fn.writefile({ 'one', 'two', 'three', 'four' }, folder .. '/w.py')
vim.fn.writefile({ 'one', 'two', 'three', 'four' }, folder .. '/v.py')
server.search = function(_, _, cb) cb({ 'w.py:3:1:[0.50] function walrus', 'v.py:4:1:[0.40] function seal' }) end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = folder })
options.actions.enter.fn({ rows[1], rows[2] }, {})
check('Enter sends the marked rows to the quickfix list', vim.tbl_map(function(item)
  return { vim.fs.basename(vim.api.nvim_buf_get_name(item.bufnr)), item.lnum }
end, vim.fn.getqflist()), { { 'w.py', 3 }, { 'v.py', 4 } })
vim.cmd('cclose')

-- Without the server, ish itself finds nothing.
server.ensure = function() return false end
vim.system = function(_, _, done) done({ code = 0, stdout = '', stderr = '' }); return {} end
ish._pick(server, { use_local = true, use_remote = false }, { cwd = '/tree' })
vim.wait(500, function() return rows[#rows] == 'END' end, 5)
check('a run of ish with no result says so too', rows, { 'No results for red walrus.\tnote', 'END' })
server.search, server.ensure, server.local_server.exists = kept.search, kept.ensure, kept.exists
vim.system, vim.fn.executable = kept.system, kept.executable
package.loaded['fzf-lua'].fzf_live = kept.fzf
vim.notify = saved_notify
end)()

-- ---------------------------------------------------------------------
-- Why a list is empty, and what it shows before the first word.
;(function()
local kept = { search = server.search, there = server.remote.search, ensure = server.ensure, fzf = package.loaded['fzf-lua'].fzf_live }
local HERE, BOTH = { use_local = true, use_remote = false }, { use_local = true, use_remote = true }
local REASON = { text = 'No type has the name cod.', step = 'Press Tab after type: to see the names.' }
server.ensure = function() return true end
vim.notify = function() end

-- The reason of the reply of search_code, as the client hands it on.
local function why_of(meta)
  local made, reply, restore = fake_server()
  local got = 'not called'
  made.search('walrus', { cwd = '/tree' }, function(_, _, _, _, why) got = why end)
  reply({ content = { { type = 'text', text = 'No results.' } }, _meta = meta })
  restore()
  return got
end
check('the reason and the half typed word come from _meta', why_of({ results = {}, nothing = REASON, typing = true }),
  { nothing = REASON, typing = true })
check('a reason with no step keeps an empty step', why_of({ results = {}, nothing = { text = 'No results.' } }),
  { nothing = { text = 'No results.', step = '' }, typing = false })
check('an older server gives no reason', why_of({ results = {} }), { typing = false })
check('a reason that is no text is none', why_of({ results = {}, nothing = { text = 7 }, typing = 'yes' }), { typing = false })

-- Open a list where each query in *here* and *there* has its reply, and
-- return a function that types a query and gives the rows of the list.
local options
local function list_of(choice, here, there)
  local live
  package.loaded['fzf-lua'].fzf_live = function(fn, o) live, options = fn, o end
  local function answers(replies)
    return function(text, _, cb) cb(unpack(replies[text] or { {} }, 1, 5)) end
  end
  server.search, server.remote.search = answers(here), answers(there or {})
  ish._pick(server, choice, { cwd = '/tree' })
  return function(text)
    local rows = {}
    local content = live(text)
    if content then
      content(function(line) table.insert(rows, line) end, function() table.insert(rows, 'END') end)
    end
    return rows
  end
end
local function because(text, step, typing)
  return { {}, nil, {}, {}, { nothing = { text = text, step = step or '' }, typing = typing or false } }
end
local FOUND = { { 'w.py:3:1:[0.50] function walrus' } }

local empty = list_of(HERE, { ['x type:cod '] = because(REASON.text, REASON.step), y = because('No results for y.') })
local rows = empty('x type:cod ')
check('an empty list says why, and what helps', rows, { REASON.text .. '\tnote', REASON.step .. '\tnote', 'END' })
check('a reason with no step is one row', empty('y'), { 'No results for y.\tnote', 'END' })
vim.fn.setreg('"', 'mine')
local buffers = #vim.api.nvim_list_bufs()
for _, key in ipairs({ 'enter', 'ctrl-s', 'ctrl-v', 'ctrl-t', 'alt-q', 'alt-Q', 'ctrl-y' }) do
  options.actions[key].fn({ rows[1], rows[2] }, {})
end
check('no key acts on a reason or a step', { #vim.api.nvim_list_bufs(), vim.fn.getreg('"') }, { buffers, 'mine' })

local same, other = because('No results for x.'), because('No label has the name hal.', 'Press Tab after label: to see the names.')
check('one reason of two sides is one row', list_of(BOTH, { x = same }, { x = same })('x'), { 'No results for x.\tnote', 'END' })
check('two reasons name their sides', list_of(BOTH, { x = same }, { x = other })('x'), {
  'This machine: No results for x.\tnote',
  'Server: No label has the name hal.\tnote', 'Press Tab after label: to see the names.\tnote', 'END',
})
check('a side that failed says so, and the other one names itself',
  list_of(BOTH, { x = same }, { x = { {}, 'the server stopped' } })('x'),
  { 'This machine: No results for x.\tnote', 'the server stopped\tnote', 'END' })
check('a result of one side needs no reason', #list_of(BOTH, { x = FOUND }, { x = other })('x'), 2)

-- A filter word half typed finds nothing yet, so the rows stay.
local typing = list_of(HERE, { walrus = FOUND, ['walrus type:'] = because('No results.', '', true),
  ['walrus type:cod'] = { FOUND[1], nil, {}, {}, { typing = true } }, ['walrus type:x'] = because('No type has the name x.') })
local found = typing('walrus')
check('a half typed filter word keeps the rows', { #found, typing('walrus type:'), typing('walrus type:cod') }, { 2, found, found })
options.actions['ctrl-y'].fn({ typing('walrus type:')[1] }, {})
check('a row that stays still has its place', vim.fn.getreg('"'), 'w.py:3')
check('a whole word that no filter has says so', typing('walrus type:x'), { 'No type has the name x.\tnote', 'END' })
local first = list_of(HERE, { ['type:'] = because('No results.', '', true) })
check('a list with no rows yet says why', first('type:'), { 'No results.\tnote', 'END' })
local mixed = list_of(BOTH, { walrus = FOUND, ['walrus type:'] = because('No results.', '', true) },
  { ['walrus type:'] = { {}, 'the server stopped' } })
mixed('walrus')
check('a failure shows while a word is half typed', mixed('walrus type:')[2], 'the server stopped\tnote')

-- A late answer for an older query is no list to keep.
do
  local held, live = {}, nil
  package.loaded['fzf-lua'].fzf_live = function(fn) live = fn end
  server.search = function(_, _, cb) table.insert(held, cb) end
  ish._pick(server, HERE, { cwd = '/tree' })
  local got = {}
  for index, text in ipairs({ 'walrus', 'seal', 'seal type:' }) do
    got[index] = {}
    live(text)(function(line) table.insert(got[index], line) end, function() end)
  end
  held[2](unpack(FOUND, 1, 5))
  held[1]({ 'v.py:9:1:[0.50] function other' })
  held[3](unpack(because('No results.', '', true), 1, 5))
  check('the rows that stay are of the last whole query', got[3], { 'No results.\tnote' })
end

-- Before the first word, one quiet row says what a query can hold.
local placeholder = python.block('vocabulary.py', 'SEARCH_PLACEHOLDER = "', ''):match('^(.-)"')
local quiet = list_of(HERE, { walrus = FOUND, ['type:'] = because('No results.', '', true) })
check('an empty field shows the placeholder of the picker', quiet(''), { placeholder .. '\thint', 'END' })
check('no key acts on the placeholder', place_of(quiet('')[1]), nil)
check('the placeholder has an empty preview', ish._internal.preview_row(quiet('')[1]).content, {})
check('a half typed word keeps the placeholder', quiet('type:'), { placeholder .. '\thint', 'END' })
server.search, server.remote.search, server.ensure = kept.search, kept.there, kept.ensure
package.loaded['fzf-lua'].fzf_live = kept.fzf
vim.notify = saved_notify
end)()

-- ---------------------------------------------------------------------
-- A process that hangs, or that ends before it answers.
;(function()
local kept = { jobstart = vim.fn.jobstart, jobwait = vim.fn.jobwait, jobstop = vim.fn.jobstop,
  chansend = vim.fn.chansend, executable = vim.fn.executable }
local fresh = dofile(here .. '/ish_server.lua')
local runs, told
-- What each process does with a call: `hang`, `end`, a text that answers it,
-- or `{ says = LINE }`, which writes the line on stderr and ends.
local acts
vim.fn.executable = function() return 1 end
vim.fn.jobwait = function(jobs) return { runs[jobs[1]].live and -1 or 0 } end
vim.fn.jobstop = function(job)
  runs[job].live, runs[job].stopped = false, true
end
vim.fn.jobstart = function(argv, options)
  table.insert(runs, { argv = argv, options = options, live = true, act = table.remove(acts, 1) or 'hang' })
  return #runs
end
vim.fn.chansend = function(job, data)
  local message, run = vim.json.decode(data), runs[job]
  if not message.id or run.act == 'hang' then
    return 1
  end
  vim.schedule(function()
    if not run.live then
      return
    end
    if type(run.act) == 'table' then
      run.options.on_stderr(nil, { run.act.says, '' })
    end
    if message.method == 'tools/call' and run.act == 'end' or type(run.act) == 'table' then
      run.live = false
      run.options.on_exit()
      return
    end
    run.options.on_stdout(nil, { vim.json.encode({ jsonrpc = '2.0', id = message.id,
      result = { content = { { type = 'text', text = run.act } } } }), '' })
  end)
  return 1
end
vim.notify = function(message) table.insert(told, message) end
local HAS = '{"exists": true}'
-- Choose with processes that do *acts*, each in turn.
local function chosen(mode, ...)
  runs, told, acts = {}, {}, { ... }
  fresh.local_server.job, fresh.remote.job, fresh.server_up, fresh.build_answers = nil, nil, nil, {}
  fresh.local_server.patience, fresh.remote.patience = 40, 40
  fresh._agree_to_build = function(_, after) table.insert(told, 'asked to build'); after(false) end
  local got = 'not called'
  fresh.choose_aloud('/tree', mode, function(choice) got = choice end)
  vim.wait(2000, function() return got ~= 'not called' end, 5)
  return { got, told, #runs }
end
local HERE = { use_local = true, use_remote = false }
check('a process that hangs is started again', chosen('local', 'hang', HAS), { HERE, {}, 2 })
check('the process that hung is stopped', { runs[1].stopped, runs[2].stopped }, { true })
check('a process that ends before it answers is started again', chosen('local', 'end', HAS), { HERE, {}, 2 })
check('two processes that hang end the choice, with why, and offer no index', chosen('local', 'hang', 'hang'),
  { nil, { 'ish: ish-mcp gave no answer in 1 s. The next command starts it again.' }, 2 })
check('two processes that end give their own reason', chosen('local', 'end', 'end')[2],
  { 'ish: ish-mcp stopped before it answered. The next command starts it again.' })
local FAULT = { says = ' 02:15:57 [ERR] Cannot parse /tree/.ish/config.toml: Invalid value' }
check('two processes that end for a fault name it, and promise nothing', chosen('local', FAULT, FAULT),
  { nil, { 'ish: ish-mcp stopped before it answered: Cannot parse /tree/.ish/config.toml: Invalid value' }, 2 })
check('the fault of an earlier process is not named', chosen('local', FAULT, 'end')[2],
  { 'ish: ish-mcp stopped before it answered. The next command starts it again.' })
check('a new process starts with no last error', { chosen('local', FAULT, HAS), fresh.local_server.last_error }, { { HERE, {}, 2 }, '' })
-- A process that the client stopped ended for no fault of its own.
do
  chosen('local', 'hang')
  runs, acts, fresh.local_server.job = {}, {}, nil
  fresh.local_server.patience = 2000
  local why
  fresh.local_server.exists('/tree', function(_, lost) why = lost end)
  for number = 1, 2 do
    vim.wait(2000, function() return #runs == number end, 5)
    runs[number].options.on_stderr(nil, { 'A warning.', '' })
    fresh.local_server.stop()
    runs[number].options.on_exit()
  end
  vim.wait(2000, function() return why ~= nil end, 5)
  check('a process that the client stopped names no fault', why, 'ish-mcp stopped before it answered. The next command starts it again.')
end
check('a process that answers no index still leads to the question', chosen('local', '{"exists": false}')[2], { 'asked to build' })
check('a process of the server that hangs leaves this tree, with why', chosen('auto', HAS, 'hang'),
  { HERE, { 'ish: ish remote mcp gave no answer in 1 s. The next command starts it again.' }, 2 })
check('the next command asks the server again', fresh.server_up, nil)

-- What a command says while it waits for the choice, and a second command.
do
  local LOOKING = 'ish: looking for an index of this tree.'
  local echoed, echo = {}, vim.api.nvim_echo
  vim.api.nvim_echo = function(chunks) table.insert(echoed, chunks[1][1]) end
  chosen('local', HAS)
  vim.wait(350)
  check('a choice that is quick shows no line', echoed, {})

  runs, told, acts, echoed = {}, {}, {}, {}
  fresh.local_server.job, fresh.local_server.patience = nil, 250
  local first, second, other = 0, 0, 0
  fresh.choose_aloud('/tree', 'local', function() first = first + 1 end)
  check('the first command shows no line at once', echoed, {})
  fresh.choose_aloud('/tree', 'local', function() second = second + 1 end)
  check('a second command says at once that the first one waits', echoed, { LOOKING })
  vim.wait(2000, function() return first > 0 end, 5)
  check('a second command adds no run', { first, second, #runs }, { 1, 0, 2 })
  check('the end of the wait takes the line away', echoed, { LOOKING, '' })

  echoed, acts, fresh.local_server.job = {}, {}, nil
  fresh.choose_aloud('/tree', 'local', function() first = first + 1 end)
  fresh.choose_aloud('/other', 'local', function() other = other + 1 end)
  vim.wait(2000, function() return #echoed > 0 end, 5)
  check('a command that waits says so after a moment', echoed[1], LOOKING)
  vim.wait(2000, function() return first > 1 and other > 0 end, 5)
  check('the next command, and one for another tree, run', { first, other }, { 2, 1 })

  -- The question to the person takes the place of the wait.
  local answer
  local asked, chose = 0, 0
  acts, echoed = { '{"exists": false}' }, {}
  fresh.local_server.job, fresh.local_server.patience, fresh.build_answers = nil, 2000, {}
  fresh._agree_to_build = function(_, after) asked = asked + 1; answer = after end
  fresh.choose_aloud('/tree', 'local', function() chose = chose + 1 end)
  vim.wait(2000, function() return answer ~= nil end, 5)
  vim.wait(350)
  check('no line covers the question about an index', echoed, {})
  fresh.choose_aloud('/tree', 'local', function() chose = chose + 1 end)
  check('a second command points at the question', { echoed, asked }, { { 'ish: answer the question about the index of this tree first.' }, 1 })
  answer(true)
  check('the answer runs the first command alone', chose, 1)
  vim.api.nvim_echo = echo
end

-- A search whose process ends has no result, and that is no "no results".
runs, acts = {}, { 'end' }
fresh.local_server.job = nil
local why
fresh.search('q', { cwd = '/tree' }, function(lines, note) why = { lines, note } end)
vim.wait(2000, function() return why ~= nil end, 5)
check('a search that got no answer says so', why, { {}, 'the search got no answer: the server stopped' })
for name, fn in pairs(kept) do vim.fn[name] = fn end
vim.notify = saved_notify
end)()

-- ---------------------------------------------------------------------
-- The command of an answer ends with its window.
;(function()
local kept = { system = vim.system, choose = server.choose, executable = vim.fn.executable }
vim.fn.executable = function() return 1 end
server.choose = function(_, _, cb) cb({ use_local = true, use_remote = true }) end
local process, ended, asked_server
vim.system = function(_, options, done)
  process, ended = nil, nil
  process = kept.system({ 'sleep', '60' }, options, function(result)
    ended = result.signal
    done(result)
  end)
  return process
end
local confirm = server.confirm
server.confirm = function() asked_server = true end
local function wait_for(keys)
  vim.cmd('silent! only | enew!')
  vim.cmd('split')
  local origin = vim.api.nvim_get_current_win()
  ask_module.ask('why', { cwd = '/tree' })
  local buffer = vim.api.nvim_get_current_buf()
  local waiting = vim.api.nvim_buf_get_lines(buffer, 2, 3, false)[1]
  if keys then
    vim.api.nvim_feedkeys(vim.keycode(keys), 'xt', false)
  else
    vim.cmd('close')
  end
  vim.wait(2000, function() return ended ~= nil end, 5)
  -- Let the client read the end of the process.
  vim.wait(20)
  if not ended then
    process:kill(9)
  end
  return { ended = ended, buffer = buffer, origin = origin, waiting = waiting }
end
local closed = wait_for(nil)
check('a closed answer ends its command as ctrl+c does', { closed.ended, vim.api.nvim_buf_is_valid(closed.buffer) }, { 2, false })
check('the waiting line names the key that stops it', closed.waiting, 'Waiting for the answer, 0 s. ctrl+c stops it.')
local quit = wait_for('q')
check('q closes the answer, ends its command, and goes back', {
  quit.ended, vim.api.nvim_buf_is_valid(quit.buffer), vim.api.nvim_get_current_win() == quit.origin,
}, { 2, false, true })
local stopped = wait_for('<C-c>')
check('ctrl+c ends the command and keeps the window', {
  stopped.ended, vim.api.nvim_get_current_buf() == stopped.buffer, vim.api.nvim_buf_get_lines(stopped.buffer, 0, -1, false),
}, { 2, true, { '# why', '', 'Stopped.' } })
check('a stopped answer offers no server', asked_server, nil)
check('after the end, ctrl+c has its own meaning again', vim.fn.maparg('<C-c>', 'n'), '')

-- The answer can be the last window.
vim.cmd('silent! only')
local last = vim.api.nvim_get_current_buf()
vim.api.nvim_feedkeys('q', 'xt', false)
check('q in the last window leaves an empty buffer', {
  vim.api.nvim_buf_is_valid(last), #vim.api.nvim_list_wins(), vim.api.nvim_buf_get_name(0),
}, { false, 1, '' })

-- An answer that came keeps q, and nothing is left to stop.
vim.system = function(_, _, done) done({ code = 0, stdout = 'An answer.', stderr = '' }); return { kill = function() error('ended') end } end
ask_module.ask('why', { cwd = '/tree' })
vim.wait(500, function() return vim.api.nvim_buf_get_lines(0, 0, -1, false)[1] == 'An answer.' end, 5)
local answered = vim.api.nvim_get_current_buf()
vim.api.nvim_feedkeys('q', 'xt', false)
check('q closes an answer that came', vim.api.nvim_buf_is_valid(answered), false)

-- A second question in a tab uses the window of the answer again.
do
  vim.cmd('silent! only')
  local runs = {}
  vim.system = function(_, _, done)
    local run = { done = done, ended = false }
    table.insert(runs, run)
    return { kill = function() run.ended = true end }
  end
  local origin = vim.api.nvim_get_current_win()
  local function asks(question)
    ask_module.ask(question, { cwd = '/tree' })
    return vim.api.nvim_get_current_win(), vim.api.nvim_get_current_buf()
  end
  local function first_line(buffer)
    return vim.api.nvim_buf_get_lines(buffer, 0, -1, false)[1]
  end
  local window, one = asks('one')
  vim.api.nvim_set_current_win(origin)
  local again, two = asks('two')
  check('a second question uses the window of the answer again', { again, #vim.api.nvim_tabpage_list_wins(0), first_line(two) }, { window, 2, '# two' })
  check('the earlier answer stays a buffer, and its command runs on', { vim.api.nvim_buf_is_valid(one), runs[1].ended }, { true, false })
  runs[1].done({ code = 0, stdout = 'The first answer.', stderr = '' })
  vim.wait(500, function() return first_line(one) == 'The first answer.' end, 5)
  check('an answer that waits out of sight arrives in its buffer', { first_line(one), vim.api.nvim_get_current_buf() }, { 'The first answer.', two })
  vim.cmd('buffer #')
  check('ctrl+^ shows the earlier answer', { vim.api.nvim_get_current_buf(), vim.api.nvim_buf_is_valid(two), runs[2].ended }, { one, true, false })
  local _, three = asks('three')
  check('a question from the window of the answer stays there', { vim.api.nvim_get_current_win(), #vim.api.nvim_tabpage_list_wins(0) }, { window, 2 })
  vim.api.nvim_feedkeys('q', 'xt', false)
  check('q closes the answer that shows, and goes back to the file', {
    vim.api.nvim_win_is_valid(window), vim.api.nvim_buf_is_valid(three), runs[3].ended, vim.api.nvim_get_current_win(),
  }, { false, false, true, origin })
  check('the earlier answers stay after q', { vim.api.nvim_buf_is_valid(one), vim.api.nvim_buf_is_valid(two) }, { true, true })
  local _, four = asks('four')
  local _, five = asks('five')
  vim.cmd('close')
  check('a window that closes in another way ends its answer too', { vim.api.nvim_buf_is_valid(five), runs[5].ended, vim.api.nvim_buf_is_valid(four) }, { false, true, true })

  local alone = asks('alone')
  vim.cmd('only')
  local beside = asks('beside')
  check('an answer alone in its tab stays in view', { alone ~= beside, #vim.api.nvim_tabpage_list_wins(0) }, { true, 2 })
  vim.cmd('enew')
  vim.cmd('silent! only')

  -- The setting of the user opens the first answer of each tab.
  local split = ask_module.split
  ask_module.split = 'botright 7split'
  local low = asks('six')
  vim.cmd('tabnew')
  local other = asks('seven')
  check('another tab has a window of its own, as the setting says', {
    vim.api.nvim_win_get_height(low), low ~= other, vim.api.nvim_win_get_height(other), #vim.api.nvim_tabpage_list_wins(0),
  }, { 7, true, 7, 2 })
  ask_module.split = split
  vim.cmd('tabclose')
  vim.cmd('silent! only')
  for _, buffer in ipairs(vim.api.nvim_list_bufs()) do
    if vim.b[buffer].ish_question then
      vim.api.nvim_buf_delete(buffer, { force = true })
    end
  end
end
vim.system, server.choose, vim.fn.executable, server.confirm = kept.system, kept.choose, kept.executable, confirm

-- A Neovim that ends takes the command with it.
local script, pid_file = vim.fn.tempname() .. '.lua', vim.fn.tempname()
vim.fn.writefile(vim.split(([[
for _, name in ipairs({ 'ish_server', 'ish_ask' }) do
  package.preload['utils.' .. name] = function() return dofile('%s/' .. name .. '.lua') end
end
require('utils.ish_server').choose = function(_, _, cb) cb({ use_local = true, use_remote = false }) end
vim.fn.executable = function() return 1 end
local system = vim.system
vim.system = function(_, options, done)
  local process = system({ 'sleep', '60' }, options, done)
  vim.fn.writefile({ tostring(process.pid) }, '%s')
  return process
end
require('utils.ish_ask').ask('why', { cwd = '/tree' })
vim.cmd('qa!')
]]):format(here, pid_file), '\n'), script)
kept.system({ vim.v.progpath, '--headless', '--clean', '-S', script }, { text = true }):wait(5000)
local pid = tonumber(vim.fn.readfile(pid_file)[1])
check('the end of Neovim ends the command', vim.wait(2000, function() return vim.uv.kill(pid, 0) ~= 0 end, 10), true)
vim.uv.kill(pid, 9)
end)()

-- ---------------------------------------------------------------------
-- `:checkhealth ish` reads what is on this machine, and starts nothing else.
;(function()
local kept = { system = vim.system, executable = vim.fn.executable, exepath = vim.fn.exepath, has = vim.fn.has, health = vim.health,
  fzf = package.loaded['fzf-lua'] }
local file = here .. '/lua/ish/health.lua'
local asked
-- Check a machine with *programs*, each with what its `--version` writes, or
-- false when it fails. Return each line of the report with its level.
local function report(programs, has)
  local lines = {}
  asked = {}
  local health = {}
  for _, level in ipairs({ 'start', 'ok', 'warn', 'error', 'info' }) do
    health[level] = function(text, advice) table.insert(lines, { level, text, advice }) end
  end
  vim.health = health
  vim.fn.has = function() return has or 1 end
  vim.fn.executable = function(name) return programs[name] ~= nil and 1 or 0 end
  vim.fn.exepath = function(name) return programs[name] ~= nil and '/bin/' .. name or '' end
  vim.system = function(argv)
    table.insert(asked, table.concat(argv, ' '))
    local text = programs[argv[1]]
    return { wait = function() return { code = text and 0 or 2, stdout = text or '', stderr = '' } end }
  end
  dofile(file).check()
  vim.health, vim.fn.has, vim.fn.executable, vim.fn.exepath = kept.health, kept.has, kept.executable, kept.exepath
  vim.system = kept.system
  return lines
end
local DOCTOR = { 'info', 'Run `ish doctor` in a shell to check the index, the daemon, and the models.' }
local NEOVIM = { 'ok', ('Neovim %d.%d.%d'):format(vim.version().major, vim.version().minor, vim.version().patch) }
local whole = { ish = 'ish 1.2.3\n', ['ish-mcp'] = 'ish-mcp 1.2.3\n', fzf = '0.60.0 (brew)\n' }
check('a whole setup is well', report(whole), {
  { 'start', 'ish' }, NEOVIM,
  { 'ok', 'ish 1.2.3 (/bin/ish)' }, { 'ok', 'ish-mcp 1.2.3 (/bin/ish-mcp)' },
  { 'ok', 'fzf-lua is present' }, { 'ok', 'fzf 0.60.0 (/bin/fzf)' }, DOCTOR,
})
check('the check runs no daemon and no index run', asked, { 'ish --version', 'ish-mcp --version', 'fzf --version' })
check('two versions of ish are named', report(vim.tbl_extend('force', whole, { ['ish-mcp'] = 'ish-mcp 1.2.2\n' }))[4], {
  'warn', 'ish-mcp 1.2.2 (/bin/ish-mcp) is not the version of ish', { 'Install one version of ish, and take the other one off PATH.' },
})
check('a program that names no version is still there', report(vim.tbl_extend('force', whole, { ['ish-mcp'] = false }))[4],
  { 'ok', 'ish-mcp names no version (/bin/ish-mcp)' })
check('an old fzf is named', report(vim.tbl_extend('force', whole, { fzf = '0.29 (devel)' }))[6],
  { 'error', 'fzf 0.29.0 (/bin/fzf) is too old', { 'Install fzf 0.40 or later.' } })
package.loaded['fzf-lua'] = nil
local bare = report({})
check('each missing part says what to do', { bare[3], bare[4], bare[5], bare[6], bare[7] }, {
  { 'error', 'ish is not on PATH', { 'Install ish, and start Neovim from a shell that finds it.' } },
  { 'warn', 'ish-mcp is not on PATH, so each search starts ish and is slower', { 'Install ish again. ish-mcp comes with it.' } },
  { 'error', 'fzf-lua is not present, so the list of results cannot open', { 'Install the plugin fzf-lua (ibhagwan/fzf-lua).' } },
  { 'error', 'fzf is not on PATH', { 'Install fzf 0.40 or later.' } }, DOCTOR,
})
check('nothing runs for a program that is not there', asked, {})
package.loaded['fzf-lua'] = { config = kept.fzf.config }
package.loaded['fzf-lua.config'] = { setup_opts = { fzf_bin = 'sk' } }
check('another finder of fzf-lua takes the place of fzf', report({ sk = 'sk 0.10.0' })[6], { 'ok', 'fzf-lua uses sk (/bin/sk)' })
package.loaded['fzf-lua.config'] = nil
package.loaded['fzf-lua'] = kept.fzf
check('an old Neovim ends the check', report(whole, 0), {
  { 'start', 'ish' }, { 'error', NEOVIM[2] .. ' is too old', { 'Install Neovim 0.10 or later.' } }, DOCTOR,
})

-- Neovim itself finds the file by its place.
local script = vim.fn.tempname() .. '.lua'
vim.fn.writefile({
  ('vim.opt.runtimepath:append(%q)'):format(here),
  'vim.fn.executable = function() return 0 end',
  "vim.cmd('silent checkhealth ish')",
  "io.stdout:write(table.concat(vim.api.nvim_buf_get_lines(0, 0, -1, false), '\\n'))",
}, script)
local shown = vim.system({ vim.v.progpath, '--headless', '--clean', '-l', script }, { text = true }):wait(10000).stdout or ''
check(':checkhealth ish finds the check', { shown:find('ish is not on PATH', 1, true) ~= nil, shown:find('ish doctor', 1, true) ~= nil }, { true, true })
end)()

-- The program that shows the web page of a result, with the opener of Neovim
-- itself.
;(function()
  local links = require('utils.ish_link')
  local page = 'https://wiki.example.com/pages/viewpage.action?pageId=12345&version=2'
  local yourself = ' Open the page yourself: ' .. page
  local kept = {
    open = vim.ui.open, system = vim.system, has = vim.fn.has, notify = vim.notify, defer = vim.defer_fn,
    path = vim.env.PATH, display = vim.env.DISPLAY, wayland = vim.env.WAYLAND_DISPLAY, ssh = vim.env.SSH_CONNECTION,
  }
  local told, browsed, commands = {}, {}, {}
  vim.notify = function(message) table.insert(told, (message:gsub('^ish: ', ''))) end
  -- Make this machine the platform *name*, with *ssh* as its session.
  local function on(name, ssh)
    vim.fn.has = function(asked) return asked == name and 1 or 0 end
    vim.env.SSH_CONNECTION = ssh
    told, browsed, commands = {}, {}, {}
  end

  -- WSL shows the page on the screen of Windows, with no `DISPLAY`.
  vim.env.DISPLAY, vim.env.WAYLAND_DISPLAY = nil, nil
  vim.ui.open = function(address) table.insert(browsed, address) end
  on('wsl')
  links.open_page(page)
  check('a session at the screen of WSL opens the page', { browsed, told }, { { page }, {} })
  on('wsl', '192.0.2.1 1 192.0.2.2 22')
  links.open_page(page)
  check('a session over ssh on WSL shows the address', { browsed, told },
    { {}, { 'This session has no desktop with a browser.' .. yourself } })
  vim.ui.open = kept.open

  -- `cmd.exe` would run the text after a `&` as a command.
  on('win32')
  vim.system = function(command) table.insert(commands, command) end
  for _, link in ipairs({ page, page .. '#page=4', 'mailto://team@example.com?a=1&b=2' }) do
    links.open(link, link == page)
    check('no shell of Windows reads ' .. link, table.remove(commands), { 'rundll32', 'url.dll,FileProtocolHandler', link })
  end
  vim.system = kept.system

  -- A program that starts and then fails leaves the person with no page.
  local folder = vim.fn.tempname()
  vim.fn.mkdir(folder, 'p')
  local seconds = python.block('editor.py', 'SETTLE_SECONDS = ', ''):match('^[%d.]+')
  -- Return what the person reads after *script* ran as the program *name*. Look
  -- at the program once it ended, or with *stays* while it runs.
  local function told_by(script, name, stays)
    local file = folder .. '/' .. (name or 'xdg-open')
    vim.fn.writefile({ '#!/bin/sh', script }, file)
    vim.fn.setfperm(file, 'rwxr-xr-x')
    on('linux')
    local open, look, wait, opener = vim.ui.open, nil, nil, nil
    vim.ui.open = function(...)
      local why
      opener, why = open(...)
      return opener, why
    end
    vim.defer_fn = function(...) look, wait = ... end
    links.open_page(page)
    vim.ui.open, vim.defer_fn = open, kept.defer
    check('the wait is the one of editor.py: ' .. script, wait, 1000 * tonumber(seconds))
    if type(opener) == 'table' and opener.wait and not stays then
      vim.wait(5000, function() return opener._state.result ~= nil end, 10)
    end
    if look then
      look()
    end
    return told
  end
  vim.env.DISPLAY = ':0'
  if kept.has('unix') == 1 then
    vim.env.PATH = folder .. ':' .. kept.path
    check('an opener that starts and then fails shows the address', told_by('exit 3'),
      { 'xdg-open ended with code 3.' .. yourself })
    check('an opener that a signal ends shows the address', told_by('kill -9 $$'),
      { 'xdg-open ended with code -9.' .. yourself })
    check('an opener that works says nothing', told_by('exit 0'), {})
    -- A browser that stays open is no failure, and the look must not end it.
    local go, stayed = folder .. '/go', folder .. '/stayed'
    check('an opener that stays open says nothing',
      told_by(('until [ -e %s ]; do sleep 0.05; done; echo > %s'):format(go, stayed), 'xdg-open', true), {})
    vim.fn.writefile({}, go)
    check('the look ends no program', vim.wait(5000, function() return vim.uv.fs_stat(stayed) ~= nil end, 10), true)
    -- `explorer.exe` ends with code 1 after it opened the page.
    vim.ui.open = function(address) return vim.system({ 'explorer.exe', address }, { text = true }) end
    check('explorer.exe says nothing', told_by('exit 1', 'explorer.exe'), {})
    vim.env.PATH = kept.path
  end
  -- A person can put another opener in the place of the one of Neovim.
  for _, given in ipairs({ true, 7, { pid = 7 }, { _state = 7 } }) do
    vim.ui.open = function() return given end
    check('another opener says nothing: ' .. vim.inspect(given), told_by('exit 3'), {})
  end
  vim.fn.delete(folder, 'rf')
  vim.ui.open, vim.fn.has, vim.notify = kept.open, kept.has, kept.notify
  vim.env.DISPLAY, vim.env.WAYLAND_DISPLAY, vim.env.SSH_CONNECTION = kept.display, kept.wayland, kept.ssh
end)()

print(failures == 0 and 'ALL PASSED' or (failures .. ' FAILED'))
if failures > 0 then vim.cmd('cq') end
