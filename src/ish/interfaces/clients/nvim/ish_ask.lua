-- lua/utils/ish_ask.lua
-- Ask ish a question, and read the answer in a split.
--
-- The answer comes from `ish ask`, which writes Markdown on stdout
-- with each source as a link. Running the command line keeps one set of
-- settings: the language model and the filters are the ones a shell
-- uses, so an answer here is the answer there.
--
-- The split opens at once and names the question, because an answer
-- takes seconds and a key that shows nothing looks dead. The command
-- runs in the background, so Neovim keeps drawing while it waits.
--
-- In the answer, `link_keys` open the source the cursor points at in the
-- window the question came from, so the answer stays in view. They are
-- set on the buffer, where no global mapping of the same key reaches.
-- `q` closes the answer. While it waits, ctrl+c stops it. A closed answer
-- stops its command too, so no model works on an answer that nobody reads.
--
-- The next question in the same tab shows its answer in the same window. The
-- earlier answer stays a buffer, and ctrl+^ shows it again.
--
--   vim.keymap.set('n', '<leader>fa', function() require('utils.ish_ask').ask() end,
--     { desc = 'Ask ish a question' })
--
-- A longer question has a floating window of its own, with the Vim rules of
-- a buffer: `require('utils.ish_ask').ask(nil, { large = true })`.

local M = {}

-- The command that opens the window of the first answer in a tab, such as
-- 'split', 'vsplit', or 'botright 15split'.
M.split = 'vsplit'

-- Keys that open the source under the cursor, in the answer only.
M.link_keys = { 'gf' }

-- The part of the editor that the window of a large question takes.
local LARGE_WIDTH = 0.6
local LARGE_HEIGHT = 0.4

-- The keys of that window, which its footer names. Neovim cuts the start of
-- a footer that is too long, so the one key that sends from the insert mode
-- is near the end.
local LARGE_KEYS = ' q, Esc: close | normal Enter, ctrl+s: send '

-- How often the waiting line counts the seconds, in milliseconds.
local TICK_MS = 1000

-- Exposed for testing the pieces this module builds.
local _internal = {}

local function root()
  local found = vim.fs.find('.git', { upward = true, path = vim.uv.cwd() })[1]
  return found and vim.fs.dirname(found) or vim.uv.cwd()
end

-- Build the command that asks *question* about the tree at *cwd*. The
-- question follows `--`, so one that starts with a hyphen is not read
-- as a flag.
local function command(question, opts)
  local parts = { 'ish', 'ask' }
  vim.list_extend(parts, opts.args or {})
  vim.list_extend(parts, { '--', question, opts.cwd or root() })
  return parts
end
_internal.command = command

-- Build the command that asks the server. A server answers from its own
-- tree, so the command names no path.
local function remote_command(question, opts)
  local parts = { 'ish', 'remote', 'ask' }
  vim.list_extend(parts, opts.args or {})
  vim.list_extend(parts, { '--', question })
  return parts
end
_internal.remote_command = remote_command

-- The exit code of an answer that the documents do not cover.
local NOT_COVERED = 2

-- The exit code of an answer from the indexed sources beside a tree with
-- no index. Only that answer gives it, here and from a server. The text
-- of the note is on stderr among other lines, so the client names the
-- fact the code gives, and not the line. Each text is true for the
-- command that gave the answer.
local PARTIAL = 3
local PARTIAL_NOTE = {
  here = 'This answer is partial. This tree has no index, so ish read only the indexed sources beside it. ish ask in a terminal prints the note.',
  server = 'This answer is partial. The tree of the server has no index. ish remote ask in a terminal prints the note.',
}

-- Return the note of an answer that exited with *code*, or nil. *remote*
-- says that `ish remote ask` gave the answer.
local function note_of(code, remote)
  if code ~= PARTIAL then
    return nil
  end
  return remote and PARTIAL_NOTE.server or PARTIAL_NOTE.here
end
_internal.note_of = note_of

-- Defined below `M.ask`, which uses it.
local answer

local function lines_of(text)
  return vim.split(vim.trim(text), '\n', { plain = true })
end

-- The heading of the buffer of an answer. A buffer line holds no line end, so
-- a question of several lines joins into one.
local function heading(question)
  return '# ' .. (question:gsub('%s*[\r\n]%s*', ' '))
end

-- Return the text a buffer shows for a run that gave no answer: the
-- question, the exit code, and what ish wrote on stderr.
local function failure(question, code, stderr)
  local lines = { heading(question), '', ('ish gave no answer (exit code %d).'):format(code) }
  local said = vim.trim(stderr or '')
  if said ~= '' then
    vim.list_extend(lines, { '', '```text' })
    vim.list_extend(lines, lines_of(said))
    table.insert(lines, '```')
  end
  return lines
end
_internal.failure = failure

local function fill(buffer, lines)
  vim.bo[buffer].modifiable = true
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, lines)
  vim.bo[buffer].modifiable = false
end

-- Open the source the cursor points at in the window the question came
-- from. When that window is gone, make one, so the answer stays in view.
local function open_source()
  local links = require('utils.ish_link')
  local link, page = links.link()
  if not link then
    vim.notify('ish: no link under the cursor', vim.log.levels.WARN)
    return
  end
  if page then
    -- The browser shows it, so the answer keeps the window.
    return links.open(link, page)
  end
  local answer = vim.api.nvim_get_current_win()
  vim.cmd('wincmd p')
  if vim.api.nvim_get_current_win() == answer then
    vim.cmd('aboveleft vsplit')
  end
  links.open(link)
end

-- Close *window*, and go back to *origin*, the window that it came from. The
-- last window of the editor shows an empty buffer in its place.
local function leave(window, origin)
  if vim.api.nvim_win_is_valid(window) and not pcall(vim.api.nvim_win_close, window, true) then
    vim.api.nvim_win_call(window, vim.cmd.enew)
  end
  if origin and vim.api.nvim_win_is_valid(origin) then
    vim.api.nvim_set_current_win(origin)
  end
end

-- The window that a person goes back to from each window of an answer.
local origins = {}

-- Return the window of this tab that shows an answer, or nil. An answer that
-- is alone in its tab stays in view, so the next one opens beside it.
local function shown()
  local windows = vim.api.nvim_tabpage_list_wins(0)
  for _, window in ipairs(#windows > 1 and windows or {}) do
    if vim.b[vim.api.nvim_win_get_buf(window)].ish_question then
      return window
    end
  end
end

-- Wipe the answer that *window* shows once no window shows it. Its command
-- then stops.
local function drop(window)
  local buffer = vim.api.nvim_win_get_buf(window)
  if vim.b[buffer].ish_question then
    vim.bo[buffer].bufhidden = 'wipe'
  end
end

-- Go to the window of an answer, and return how its buffer ends when no
-- window shows it. An earlier answer in that window stays, so the new one
-- stays too when a person goes back to the earlier one.
local function take_window()
  local origin, window = vim.api.nvim_get_current_win(), shown()
  if window then
    vim.bo[vim.api.nvim_win_get_buf(window)].bufhidden = 'hide'
    vim.api.nvim_set_current_win(window)
    if origin ~= window then
      origins[window] = origin
    end
    return 'hide'
  end
  vim.cmd(M.split)
  window = vim.api.nvim_get_current_win()
  origins[window] = origin
  vim.api.nvim_create_autocmd('WinClosed', { pattern = tostring(window), once = true, callback = function()
    drop(window)
    origins[window] = nil
  end })
  return 'wipe'
end

-- Show a buffer that holds no file in the window of an answer, and
-- return the buffer.
local function open(question)
  local hidden = take_window()
  local buffer = vim.api.nvim_create_buf(false, true)
  vim.api.nvim_win_set_buf(0, buffer)
  vim.bo[buffer].bufhidden = hidden
  vim.bo[buffer].filetype = 'markdown'
  vim.b[buffer].ish_question = question
  -- After the filetype, so these keys win over the ones a ftplugin sets.
  for _, key in ipairs(M.link_keys) do
    vim.keymap.set('n', key, open_source, { buffer = buffer, desc = 'Open the source under the cursor' })
  end
  vim.keymap.set('n', 'q', function()
    local window = vim.api.nvim_get_current_win()
    drop(window)
    leave(window, origins[window])
  end, { buffer = buffer, nowait = true, desc = 'Close the answer' })
  return buffer
end

-- Open a floating window that takes a question of several lines, with *text*
-- in it, and call *send* with the question. An empty question sends nothing.
local function compose(text, send)
  local origin = vim.api.nvim_get_current_win()
  local buffer = vim.api.nvim_create_buf(false, true)
  vim.bo[buffer].bufhidden = 'wipe'
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, vim.split(text, '\n', { plain = true }))
  -- Neovim cuts a width that the screen does not have.
  local width = math.max(math.floor(vim.o.columns * LARGE_WIDTH), vim.api.nvim_strwidth(LARGE_KEYS))
  local height = math.max(1, math.floor(vim.o.lines * LARGE_HEIGHT))
  local window = vim.api.nvim_open_win(buffer, true, {
    relative = 'editor',
    width = width,
    height = height,
    -- The border adds one cell on each side.
    col = math.max(0, math.floor((vim.o.columns - width) / 2) - 1),
    row = math.max(0, math.floor((vim.o.lines - height) / 2) - 1),
    border = 'rounded',
    title = ' Ask ish ',
    title_pos = 'center',
    footer = LARGE_KEYS,
    footer_pos = 'center',
  })
  vim.wo[window].wrap = true
  vim.wo[window].linebreak = true
  vim.bo[buffer].filetype = 'markdown'

  local function close()
    -- After ctrl+o, Neovim goes back to the insert mode when the mapping
    -- ends. That mode would then start in the file behind.
    if vim.fn.mode(1):find('^ni') then
      vim.cmd.stopinsert()
    end
    leave(window, origin)
  end
  local function submit()
    local question = vim.trim(table.concat(vim.api.nvim_buf_get_lines(buffer, 0, -1, false), '\n'))
    close()
    if question ~= '' then
      send(question)
    end
  end
  local function map(modes, key, action, desc)
    vim.keymap.set(modes, key, action, { buffer = buffer, nowait = true, desc = desc })
  end
  -- After the filetype, so these keys win over the ones a ftplugin sets.
  map('n', '<CR>', submit, 'Send the question')
  map('n', '<C-s>', submit, 'Send the question')
  -- `stopinsert` takes effect after the mapping ends. So the insert mode
  -- ends here first, and then the key of the normal mode closes the window.
  -- In one step, it would end in the window behind and move its cursor.
  vim.keymap.set('i', '<C-s>', '<Cmd>stopinsert<CR><C-s>',
    { buffer = buffer, nowait = true, remap = true, desc = 'Send the question' })
  map('n', 'q', close, 'Close and ask nothing')
  map('n', '<Esc>', close, 'Close and ask nothing')

  vim.api.nvim_win_set_cursor(window, { vim.api.nvim_buf_line_count(buffer), 0 })
  vim.cmd('startinsert!')
end

-- Ask *question* where *choice* says: this tree, the server, or this tree and
-- then the server.
local function ask_at(choice, question, opts)
  if not choice.use_local then
    return answer(question, remote_command(question, opts))
  end
  answer(question, command(question, opts), function(code)
    -- The tree here does not cover it. The server may, so offer it.
    if code == NOT_COVERED and choice.use_remote then
      require('utils.ish_server').confirm('This tree does not cover it. Ask the server?', true, function(yes)
        if yes then
          answer(question, remote_command(question, opts))
        end
      end)
    end
  end)
end

-- Choose where to ask, then open the window of a large question. The choice
-- can end with no source, and a question typed before it would be lost.
local function ask_large(text, opts)
  require('utils.ish_server').choose_aloud(opts.cwd, opts.source, function(choice)
    if choice then
      compose(text, function(question)
        ask_at(choice, question, opts)
      end)
    end
  end)
end

--- Ask *question* and show the answer in a split. With no question, ask
--- for one first.
--- @param question string|nil
--- @param opts table|nil  cwd: the tree to ask about, the repository by
---   default. args: more flags for ish, such as { '--brief' }. large: write
---   the question in a floating window, which starts with *question*.
function M.ask(question, opts)
  opts = opts or {}
  question = question and vim.trim(question) or ''
  if question == '' and not opts.large then
    vim.ui.input({ prompt = 'Ask ish: ' }, function(typed)
      if typed and vim.trim(typed) ~= '' then
        M.ask(typed, opts)
      end
    end)
    return
  end
  if vim.fn.executable('ish') ~= 1 then
    vim.notify('ish is not on PATH', vim.log.levels.WARN)
    return
  end
  -- A copy, so a table that a mapping gives each time names no tree.
  opts = vim.tbl_extend('force', opts, { cwd = opts.cwd or root() })
  if opts.large then
    return ask_large(question, opts)
  end

  -- With no index and no server, the choice asks before it builds an index.
  require('utils.ish_server').choose_aloud(opts.cwd, opts.source, function(choice)
    if choice then
      ask_at(choice, question, opts)
    end
  end)
end

-- The signal of ctrl+c. ish stops the model that it started when it gets one,
-- and a harder signal would leave that model at work.
local INTERRUPT = 2

-- Run *argv* for *question*, show the answer in a split, and call
-- *after* with the exit code once it is shown. The command ends when a person
-- stops it, closes the answer, or leaves Neovim. A stopped one calls nothing.
answer = function(question, argv, after)
  local buffer = open(question)
  local started = vim.uv.now()
  local process
  local running, stopped = true, false
  local function stop()
    if running and not stopped then
      stopped = true
      if process then
        pcall(process.kill, process, INTERRUPT)
      end
    end
  end
  local function waiting()
    if vim.api.nvim_buf_is_valid(buffer) and not stopped then
      local seconds = math.floor((vim.uv.now() - started) / 1000)
      fill(buffer, { heading(question), '', ('Waiting for the answer, %d s. ctrl+c stops it.'):format(seconds) })
    end
  end
  waiting()
  vim.keymap.set('n', '<C-c>', function()
    stop()
    fill(buffer, { heading(question), '', 'Stopped.' })
  end, { buffer = buffer, nowait = true, desc = 'Stop the answer' })
  local group = vim.api.nvim_create_augroup('IshAnswer' .. buffer, { clear = true })
  vim.api.nvim_create_autocmd('BufWipeout', { group = group, buffer = buffer, callback = stop })
  vim.api.nvim_create_autocmd('VimLeavePre', { group = group, callback = stop })
  local timer = vim.uv.new_timer()
  timer:start(TICK_MS, TICK_MS, vim.schedule_wrap(waiting))

  process = vim.system(argv, { text = true }, function(result)
    running = false
    vim.schedule(function()
      timer:stop()
      timer:close()
      pcall(vim.api.nvim_del_augroup_by_id, group)
      -- A buffer closed while the question ran wants no answer.
      if not vim.api.nvim_buf_is_valid(buffer) then
        return
      end
      pcall(vim.keymap.del, 'n', '<C-c>', { buffer = buffer })
      if stopped then
        return
      end
      -- An answer that the documents do not cover exits with 2 and still
      -- prints the closest sources, so judge by the text, not the code.
      local text = vim.trim(result.stdout or '')
      if text == '' then
        fill(buffer, failure(question, result.code, result.stderr))
      else
        fill(buffer, lines_of(text))
        local note = note_of(result.code, argv[2] == 'remote')
        if note then
          vim.notify('ish: ' .. note, vim.log.levels.WARN)
        end
      end
      if after then
        after(result.code)
      end
    end)
  end)
end

M._internal = _internal

return M
