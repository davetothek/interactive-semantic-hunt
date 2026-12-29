-- lua/utils/ish_look.lua
-- How the list of results looks: its header, its keys, its colors, and the
-- window that lists the keys.
--
-- The words, the keys, and their order are those of `interfaces/vocabulary.py`,
-- which the other front ends of ish read. The checks of the client compare the
-- two. fzf-lua lets the options of a call win over the options of a user. So
-- this module drops each option of ours that the user set for fzf-lua.

local M = {}

-- The state of an index, as `Index` of the vocabulary writes it.
local STATES = { current = 'up to date', refreshing = 'refreshing', missing = 'no index' }
local HERE, SERVER = 'this machine', 'server'
M.HERE, M.SERVER = HERE, SERVER

-- The shared keys in the order of the bar. Each has the name of the key in
-- fzf, its short form in the bar, its label there, and its sentence in the
-- list of keys. The first key of an action that is ours stands in the bar.
local SHARED = {
  { id = 'open', keys = { { 'enter', '↵' } }, label = 'open', help = 'open the highlighted result or source' },
  { id = 'copy', keys = { { 'ctrl-y', '^y' } }, label = 'copy', help = 'copy the place of the result, as path:line' },
  {
    id = 'ask', keys = { { 'ctrl-l', '^l' }, { 'alt-enter', 'alt+↵' } }, label = 'ask',
    help = 'ask the question or the query, and read the answer in the chat',
  },
  { id = 'complete', keys = { { 'tab', 'tab' } }, label = 'complete', help = 'finish a filter word' },
  { id = 'keys', keys = { { 'f1', 'f1' } }, label = 'keys', help = 'show these keys' },
}

-- The cells that fzf takes from each line of the list for its pointer, its
-- marker, and its scrollbar.
M.FZF_CELLS = 4

local function identity(text)
  return text
end

-- Return *value*, or what it returns when the user gave a function.
local function read(value)
  if type(value) ~= 'function' then
    return value
  end
  local ok, given = pcall(value, {})
  return ok and given or nil
end

-- Return the options that the user gave to the `setup` of fzf-lua.
local function setup_options()
  local ok, config = pcall(require, 'fzf-lua.config')
  local given = ok and type(config) == 'table' and config.setup_opts
  return type(given) == 'table' and given or {}
end

-- Return what the user set for the option *name* of fzf-lua, for every list
-- or in its `defaults`, or nil.
local function chosen(name)
  local given = setup_options()
  local wide = read(given[name])
  local narrow = read(type(given.defaults) == 'table' and given.defaults[name] or nil)
  if type(wide) == 'table' and type(narrow) == 'table' then
    return vim.tbl_deep_extend('force', wide, narrow)
  end
  if narrow ~= nil then
    return narrow
  end
  return wide
end

-- Return the options of *ours* that *theirs* does not name.
local function without(ours, theirs)
  local kept = {}
  for name, value in pairs(ours) do
    if type(theirs) ~= 'table' or theirs[name] == nil then
      kept[name] = value
    end
  end
  return kept
end

-- Return the name that fzf gives to *key*, a key of fzf or of Neovim. The
-- case counts in `alt-q` and `alt-Q` alone.
local function key_name(key)
  local letter = key:match('^<?[AMam][Ll]?[Tt]?%-(%a)>?$')
  if letter then
    return 'alt-' .. letter
  end
  local name = key:lower():gsub('^<(.*)>$', '%1')
  name = name:gsub('^c%-', 'ctrl-'):gsub('^[am]%-', 'alt-'):gsub('^s%-', 'shift-'):gsub('%-s%-', '-shift-')
  name = name:gsub('cr$', 'enter'):gsub('return$', 'enter')
  return name == 'btab' and 'shift-tab' or name
end

--- Return the set of the keys that the user bound for fzf-lua, by the name
--- that fzf gives them.
function M.taken()
  local found = {}
  local function add(keys)
    for key in pairs(type(keys) == 'table' and keys or {}) do
      if type(key) == 'string' then
        found[key_name(key)] = true
      end
    end
  end
  local keymap = chosen('keymap')
  if type(keymap) == 'table' then
    add(keymap.fzf)
    add(keymap.builtin)
  end
  -- `actions` of the setup holds the keys of the lists of files. Those of
  -- `defaults` are for every list.
  local defaults = setup_options().defaults
  add(type(defaults) == 'table' and read(defaults.actions) or nil)
  -- A row opens with Enter in every list.
  found.enter = nil
  return found
end

-- Return the shared keys that are ours, each with its short form.
local function shared(taken)
  local found = {}
  for _, action in ipairs(SHARED) do
    local ours = vim.tbl_filter(function(key) return not taken[key[1]] end, action.keys)
    if #ours > 0 then
      table.insert(found, { id = action.id, keys = ours, label = action.label, help = action.help })
    end
  end
  return found
end

--- Return the key bar in at most *width* cells. A narrow list drops whole
--- entries from the right, and keeps the key that lists the others.
function M.bar(width, paint, taken)
  local entries = shared(taken or {})
  local function cells()
    local sum = 2 * (#entries - 1)
    for _, entry in ipairs(entries) do
      sum = sum + vim.fn.strdisplaywidth(entry.keys[1][2] .. ' ' .. entry.label)
    end
    return sum
  end
  while width and #entries > 1 and cells() > width do
    table.remove(entries, entries[#entries].id == 'keys' and #entries - 1 or #entries)
  end
  return table.concat(vim.tbl_map(function(entry)
    return (paint.key or identity)(entry.keys[1][2]) .. (paint.quiet or identity)(' ' .. entry.label)
  end, entries), '  ')
end

-- Return *count* chunks with a comma between the thousands.
local function counted(count)
  local digits = tostring(count):reverse():gsub('(%d%d%d)', '%1,'):reverse():gsub('^,', '')
  return digits .. (count == 1 and ' chunk' or ' chunks')
end

-- Return the state of the index and the count of its chunks, each nil when
-- the client does not know it. *state* is the reply of `server.status`.
local function known(state)
  local word = state.refreshing and 'refreshing' or state.missing and 'missing' or state.current and 'current' or nil
  return word, not state.missing and state.chunks and counted(state.chunks) or nil
end

--- Return the header of the list, in two lines: the state of the index with
--- the side, and the key bar. *state* is what `server.status` gave, or nil. A
--- list of both sides reads two indexes, so it names the sides alone. With
--- *width*, each line fits in that number of cells. A narrow list drops the
--- count, then the state. *taken* holds the keys of the user.
function M.header(choice, paint, state, width, taken)
  paint = paint or {}
  local here, far = paint.local_ or identity, paint.server or identity
  local quiet = paint.quiet or identity
  local parts = {}
  if choice.use_local and choice.use_remote then
    return here(HERE) .. quiet(' + ') .. far(SERVER) .. '\n' .. M.bar(width, paint, taken)
  end
  local side = choice.use_remote and SERVER or HERE
  local word, count = known(state or {})
  local room = (width or math.huge) - #side
  if word and #STATES[word] + 3 <= room then
    local color = word == 'current' and paint.good or paint.warn or identity
    table.insert(parts, color(STATES[word]))
    room = room - #STATES[word] - 3
  end
  if count and #count + 3 <= room then
    table.insert(parts, quiet(count))
  end
  table.insert(parts, (choice.use_remote and far or here)(side))
  return table.concat(parts, quiet(' · ')) .. '\n' .. M.bar(width, paint, taken)
end

-- Return the window object of the list of fzf-lua that is open, or nil.
local function open_list()
  local ok, list = pcall(function() return require('fzf-lua').utils.fzf_winobj() end)
  return ok and type(list) == 'table' and list or nil
end

-- The key that makes fzf draw the header again. The client sends it, as one
-- byte, to the terminal that fzf runs in. The bind needs the same fzf as the
-- one of Tab, and the key waits in the terminal while fzf starts.
M.HEADER_KEY = 'ctrl-^'
local HEADER_BYTE = '\30'
M.HEADER_BIND = 'transform-header(cat "$NVIM_ISH_HEADER_FILE")'

-- How long a notice stays in the header.
local NOTICE_MS = 2000

--- Return the header of one list, which follows the state of its index. The
--- shell of fzf reads the text from the file `NVIM_ISH_HEADER_FILE`, so no text
--- enters a bind. The choices that Tab names stand below the header until the
--- query changes. The bind of Tab writes them to the file `NVIM_ISH_TAB_FILE`.
function M.follow(choice, paint, taken)
  local self = { text = M.header(choice, paint, nil, nil, taken) }
  local file, tab = vim.fn.tempname(), vim.fn.tempname()
  local window, buffer, state, notice, query, written
  local openings = 0

  -- Return the query of the last Tab and the lines of its choices, or nil.
  local function tabbed()
    if not vim.uv.fs_stat(tab) then
      return nil
    end
    local lines = vim.fn.readfile(tab)
    return lines[1], vim.list_slice(lines, 2)
  end

  -- Lay the header out for the window, and write it where fzf reads it.
  local function lay()
    local shown = window and vim.api.nvim_win_is_valid(window)
    local width = shown and vim.api.nvim_win_get_width(window) - M.FZF_CELLS or nil
    self.text = M.header(choice, paint, state, width, taken)
    if notice then
      local said = (paint.good or identity)(notice(width or math.huge))
      self.text = said .. self.text:sub((self.text:find('\n', 1, true)))
    end
    vim.env.NVIM_ISH_HEADER = self.text
    vim.env.NVIM_ISH_HEADER_FILE = file
    vim.env.NVIM_ISH_TAB_FILE = tab
    local lines = vim.split(self.text, '\n', { plain = true })
    local asked, choices = tabbed()
    if asked and asked == query then
      vim.list_extend(lines, choices)
    end
    vim.fn.writefile(lines, file)
    written = table.concat(lines, '\n')
    -- fzf-lua reads its options after it makes the window.
    local list = shown and open_list() or nil
    if list and list.fzf_winid == window and list._o then
      list._o.header = self.text
    end
  end

  -- Draw the header of an open list again when its lines changed. With
  -- *again*, draw it also when they did not, because fzf may show other ones.
  local function draw(again)
    if not window or not vim.api.nvim_win_is_valid(window) then
      return
    end
    local before = written
    lay()
    local channel = vim.bo[buffer].channel
    if (again or written ~= before) and channel > 0 and not taken[M.HEADER_KEY] then
      pcall(vim.api.nvim_chan_send, channel, HEADER_BYTE)
    end
  end

  --- Take the query of the list. The choices of a Tab go with their query.
  function self.typed(text)
    local before = query
    query = text
    local asked = tabbed()
    if not asked then
      return
    end
    -- A query that the list did not reach yet is that of a Tab which finished
    -- a word. Its choices stay.
    if before == asked and text ~= asked then
      vim.fn.delete(tab)
    end
    draw(true)
  end

  --- Return a number for the window of the list that is open, or false.
  --- Each opening has a number of its own.
  function self.shown()
    return window and vim.api.nvim_win_is_valid(window) and openings or false
  end

  --- Take the state that `server.status` gave.
  function self.know(given)
    state = given
    draw()
  end

  --- Show a notice for a moment, in the place of the state. *say* gives its text
  --- in a number of cells. The terminal mode of Neovim draws over a message.
  function self.say(say)
    notice = say
    draw()
    vim.defer_fn(function()
      if notice == say then
        notice = nil
        draw()
      end
    end, NOTICE_MS)
  end

  --- The window of the list opens. *event* names it and its buffer.
  function self.open(event)
    window, buffer = event and event.winid or nil, event and event.bufnr or nil
    openings = openings + 1
    lay()
    local list = window and open_list() or nil
    local version = list and list._o and list._o.__FZF_VERSION
    if type(version) == 'table' and (version[1] > 0 or version[2] >= 66) and list._o.fzf_opts['--gutter'] == nil then
      -- fzf of 0.66 or later draws a bar beside each row, and not the marked
      -- one alone. An older one does not know the option.
      list._o.fzf_opts['--gutter'] = ' '
    end
    if window then
      vim.api.nvim_create_autocmd('VimResized', {
        group = vim.api.nvim_create_augroup('IshHeader', { clear = true }),
        -- fzf-lua gives the window its new size in the same event.
        callback = vim.schedule_wrap(draw),
      })
    end
  end

  --- The window of the list closes.
  function self.close()
    window = nil
    pcall(vim.api.nvim_del_augroup_by_name, 'IshHeader')
    vim.env.NVIM_ISH_HEADER = nil
    vim.env.NVIM_ISH_HEADER_FILE = nil
    vim.env.NVIM_ISH_TAB_FILE = nil
    vim.fn.delete(file)
    vim.fn.delete(tab)
  end

  return self
end

-- Return the color of *groups* for fzf, or the color of the terminal when no
-- group has one. fzf has a default of its own that fits a dark terminal alone.
local function color(what, groups)
  for _, group in ipairs(groups) do
    if vim.api.nvim_get_hl(0, { name = group, link = false })[what] then
      return { what, groups }
    end
  end
  return '-1'
end

-- Return the colors of the list in fzf. The background is that of the window.
local function colors(choice)
  local accent = choice.use_remote and not choice.use_local and 'IshServer' or 'IshLocal'
  local theirs = chosen('fzf_colors')
  if theirs == true or type(theirs) == 'table' and theirs[1] == true then
    return nil
  end
  local ours = {
    ['fg'] = '-1',
    ['bg'] = '-1',
    ['gutter'] = '-1',
    ['fg+'] = color('fg', { 'CursorLine', 'Normal' }),
    ['bg+'] = color('bg', { 'CursorLine' }),
    ['prompt'] = { 'fg', accent },
    ['pointer'] = { 'fg', accent },
    ['marker'] = { 'fg', accent },
    ['spinner'] = { 'fg', accent },
    ['header'] = { 'fg', 'IshQuiet' },
    ['info'] = { 'fg', 'IshQuiet' },
    ['separator'] = { 'fg', 'IshTrack' },
    ['scrollbar'] = { 'fg', 'IshTrack' },
  }
  return without(without(ours, theirs), vim.g.fzf_colors)
end

--- Return the options of fzf-lua that give the list its look, without those
--- that the user set. *prompt* is the prompt of the list.
function M.options(choice, prompt)
  local preview = (chosen('winopts') or {}).preview
  local hls = chosen('hls')
  local defaults = setup_options().defaults
  -- fzf-lua gives the query of a live list a color of its own.
  local query = vim.api.nvim_get_hl(0, { name = 'FzfLuaLivePrompt' })
  local plain = vim.tbl_isempty(query) or query.default == true
  return {
    prompt = not (type(defaults) == 'table' and defaults.prompt) and prompt or nil,
    fzf_colors = colors(choice),
    fzf_opts = without({ ['--pointer'] = '▌' }, chosen('fzf_opts')),
    hls = without(plain and { live_prompt = 'Normal' } or {}, hls),
    -- Half of the window holds the whole key bar at 140 columns.
    preview = without({ horizontal = 'right:50%' }, preview),
  }
end

--- Return the function of the user that fzf-lua runs at *event* of a window,
--- `on_create` or `on_close`. A function that does nothing stands in for none.
function M.hook(event)
  local given = (chosen('winopts') or {})[event]
  return type(given) == 'function' and given or function() end
end

-- The keys of the preview that the list of keys names, by the action that
-- fzf-lua gives to each.
local PREVIEW = {
  { 'preview-page-down', 'show the next page of the preview' },
  { 'preview-page-up', 'show the page of the preview before it' },
  { 'preview-down', 'show the next line of the preview' },
  { 'preview-up', 'show the line of the preview before it' },
  { 'toggle-preview', 'show or hide the preview' },
  { 'toggle-fullscreen', 'give the list the whole screen, and back' },
}

-- Return *key*, a key of fzf or of Neovim, as a list of keys writes it.
local function key_text(key)
  return (key_name(key):gsub('(%a+)%-', '%1+'))
end

--- Return the groups of the list of keys, each with a title and rows of a key
--- and what it does. *taken* holds the keys of the user. *builtin* is the
--- keymap that fzf-lua gives the window, `{ [key] = action }`, and *fzf* the one
--- that it gives fzf.
function M.groups(taken, builtin, fzf)
  local help = {}
  for _, action in ipairs(shared(taken)) do
    help[action.id] = {
      table.concat(vim.tbl_map(function(key) return (key_text(key[1])) end, action.keys), ', '), action.help,
    }
  end
  local function row(key, text)
    return not taken[key] and { key_text(key), text } or nil
  end
  -- Leave out each row whose key belongs to the user.
  local function rows(...)
    local found = {}
    for index = 1, select('#', ...) do
      table.insert(found, (select(index, ...)))
    end
    return found
  end
  -- Return the row of an action that fzf-lua binds in *keymap*, or nil.
  local function named(keymap, action, text)
    local keys = {}
    for key, does in pairs(keymap or {}) do
      if does == action then
        table.insert(keys, key_text(key))
      end
    end
    table.sort(keys)
    return #keys > 0 and { table.concat(keys, ', '), text } or nil
  end
  local preview = {}
  for _, action in ipairs(PREVIEW) do
    table.insert(preview, named(builtin, action[1], action[2]))
  end
  return {
    { 'Results', rows(
      help.open, row('ctrl-s', 'open it in a split'), row('ctrl-v', 'open it in a vertical split'),
      row('ctrl-t', 'open it in a tab'), help.copy
    ) },
    { 'Marks', rows(
      row('shift-tab', 'mark the result, and go to the next one'), named(fzf, 'toggle-all', 'mark each result, or none'),
      { 'enter', 'send the marked results to the quickfix list' },
      row('alt-q', 'send the result, or the marked ones, to the quickfix list'),
      row('alt-Q', 'send them to the location list')
    ) },
    { 'Query', rows(help.complete, help.ask) },
    { 'Preview', preview },
    { 'List', rows(help.keys, { 'esc', 'close the list' }) },
  }
end

-- The namespace of the colors in the list of keys.
local KEYS_NS = vim.api.nvim_create_namespace('ish.keys')

--- Show the keys in a window above the list. F1, `q`, and Esc close it, and
--- give the list back as it was: fzf runs on behind it.
function M.show_keys(taken)
  local list = open_list()
  local origin = vim.api.nvim_get_current_win()
  local lines, marks, column = {}, {}, 0
  local keymap = list and list.keymap or {}
  local groups = vim.tbl_filter(function(group) return #group[2] > 0 end, M.groups(taken, keymap.builtin, keymap.fzf))
  for _, group in ipairs(groups) do
    for _, row in ipairs(group[2]) do
      column = math.max(column, #row[1])
    end
  end
  for index, group in ipairs(groups) do
    if index > 1 then
      table.insert(lines, '')
    end
    table.insert(lines, ' ' .. group[1])
    table.insert(marks, { #lines, 0, #lines[#lines], 'Title' })
    for _, row in ipairs(group[2]) do
      table.insert(lines, ('   %-' .. column .. 's  %s '):format(row[1], row[2]))
      table.insert(marks, { #lines, 3, 3 + #row[1], 'IshKey' })
    end
  end
  local buffer = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, lines)
  for _, mark in ipairs(marks) do
    vim.api.nvim_buf_set_extmark(buffer, KEYS_NS, mark[1] - 1, mark[2], { end_col = mark[3], hl_group = mark[4] })
  end
  vim.bo[buffer].bufhidden = 'wipe'
  vim.bo[buffer].modifiable = false
  local width = 0
  for _, line in ipairs(lines) do
    width = math.max(width, #line)
  end
  -- The border takes two cells and two lines.
  width = math.max(1, math.min(width, vim.o.columns - 2))
  local height = math.max(1, math.min(#lines, vim.o.lines - 3))
  local function place(rows)
    return {
      relative = 'editor', width = width, height = rows,
      row = math.max(0, math.floor((vim.o.lines - rows) / 2) - 1), col = math.max(0, math.floor((vim.o.columns - width) / 2) - 1),
    }
  end
  local window = vim.api.nvim_open_win(buffer, true, vim.tbl_extend('force', place(height), {
    style = 'minimal', border = 'rounded', title = ' Keys ', title_pos = 'center',
    -- fzf-lua puts its windows at 50 and a little above.
    zindex = 100,
  }))
  -- A sentence that is wider than a narrow screen goes on below its start.
  local wrapped = vim.wo[window][0]
  wrapped.wrap, wrapped.linebreak, wrapped.breakindent = true, true, true
  wrapped.breakindentopt = 'shift:' .. (column + 2)
  local rows = vim.api.nvim_win_text_height(window, {}).all
  local shown = math.max(1, math.min(rows, vim.o.lines - 3))
  vim.api.nvim_win_set_config(window, vim.tbl_extend('force', place(shown),
    rows > shown and { footer = ' j, k: scroll ', footer_pos = 'center' } or {}))
  local closed = false
  local function close()
    if closed then
      return
    end
    closed = true
    if vim.api.nvim_win_is_valid(window) then
      vim.api.nvim_win_close(window, true)
    end
    if vim.api.nvim_win_is_valid(origin) then
      vim.api.nvim_set_current_win(origin)
      -- The list reads the keyboard in the terminal mode alone.
      if vim.bo[vim.api.nvim_win_get_buf(origin)].buftype == 'terminal' then
        vim.cmd.startinsert()
      end
    end
  end
  for _, key in ipairs({ '<F1>', 'q', '<Esc>' }) do
    vim.keymap.set('n', key, close, { buffer = buffer, nowait = true, desc = 'Close the list of keys' })
  end
  -- A window that lost the focus would stay above the list.
  vim.api.nvim_create_autocmd('WinLeave', { buffer = buffer, once = true, callback = vim.schedule_wrap(close) })
  return window
end

return M
