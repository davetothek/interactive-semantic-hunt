-- lua/utils/ish_commands.lua
-- The user command `:Ish`, and the `<Plug>` mappings of the client.
--
-- One command takes a subcommand, as `:Telescope` and `:Lazy` do. One
-- table lists the subcommands. The dispatch, the line of the error, the
-- completion, and the docs all read that table, so a new subcommand is
-- one entry.
--
-- The client sets no global key. A person maps a `<Plug>` name, for
-- example:
--
--   vim.keymap.set('n', '<leader>fi', '<Plug>(ish-search)')
--
-- The text a person types, or selects, goes to a Lua function as a
-- string. No text reaches `vim.cmd`, a shell, or a pattern.

local M = {}

-- The sides that completion offers, and the value of `vim.g.ish_source`
-- that each word sets. `remote` is another word for `server`.
local SIDES = { 'local', 'server', 'auto' }
local SOURCE = { ['local'] = 'local', server = 'remote', remote = 'remote', auto = 'auto' }

-- What each side reads, in the words of the window.
local READS = {
  ['local'] = 'this machine',
  server = 'the server',
  auto = 'this machine, and the server when one is set',
}

-- The types that `type:` takes, for a machine with no `ish-complete`.
local TYPES = { 'code', 'config', 'doc', 'test' }

-- Report a refusal of the command as an error, which Neovim can catch.
local function fail(text)
  vim.notify('ish: ' .. text, vim.log.levels.ERROR)
end

-- Replace each control character of a typed word before it is shown.
local function plain(text)
  return (text:gsub('[%c\127]', ' '))
end

-- The words that a command line may start with before its range.
local MODIFIERS = {
  'aboveleft', 'belowright', 'botright', 'topleft', 'leftabove', 'rightbelow', 'vertical', 'tab', 'silent',
  'silent!', 'unsilent', 'keepjumps', 'keepmarks', 'keeppatterns', 'keepalt', 'lockmarks', 'noautocmd',
  'noswapfile', 'verbose', 'hide', 'confirm', 'browse', 'sandbox',
}

-- Return the command line *line* without its colons and its modifiers.
local function after_modifiers(line)
  local rest = line:gsub('^[%s:]+', '')
  local again = true
  while again do
    again = false
    for _, word in ipairs(MODIFIERS) do
      local tail = rest:match('^' .. vim.pesc(word) .. '%s+(.*)$')
      if tail then
        rest, again = tail:gsub('^[%s:]+', ''), true
      end
    end
  end
  return rest
end

-- Whether a person typed a range that is not the marks of the last
-- selection, as `:2,3Ish` does. `:'<,'>` and `:*` write the marks. A
-- command that no command line ran, such as `<Cmd>'<,'>Ish` or
-- `vim.cmd`, has no such range. The flag lasts until the command has run.
local typed_other = false

local function watch_ranges()
  vim.api.nvim_create_autocmd('CmdlineLeave', {
    group = vim.api.nvim_create_augroup('IshRange', { clear = true }),
    pattern = ':',
    callback = function()
      local rest = after_modifiers(vim.fn.getcmdline())
      typed_other = rest:match("^'<,'>") == nil and rest:match('^%*') == nil and rest:match("^[%d%.%$%%'/?\\,;+-]") ~= nil
      -- The command runs before the loop gets to this.
      vim.schedule(function()
        typed_other = false
      end)
    end,
  })
end

--- Return the text of the selection that a command with a range got, or
--- nil when it got none. *opts* is the table of a user command. A range
--- that is the marks of the last visual selection gives the region of
--- that selection, as `getregion` reads it: part of a line, whole lines,
--- or a block. This holds however the command ran: typed, from a
--- mapping, or from `vim.cmd`. A range that a person typed, such as
--- `:2,3`, gives those whole lines. The lines join with one space, so
--- the text is one query.
function M.selection(opts, buffer)
  if not opts or (opts.range or 0) == 0 then
    return nil
  end
  local lines
  local from, to = vim.fn.getpos("'<"), vim.fn.getpos("'>")
  if not typed_other and vim.fn.visualmode() ~= '' and from[2] == opts.line1 and to[2] == opts.line2 then
    local ok, region = pcall(vim.fn.getregion, from, to, { type = vim.fn.visualmode() })
    lines = ok and region or nil
  end
  lines = lines or vim.api.nvim_buf_get_lines(buffer or 0, opts.line1 - 1, opts.line2, false)
  local text = vim.trim((table.concat(lines, ' '):gsub('%s+', ' ')))
  return text ~= '' and text or nil
end

-- The text that follows a subcommand, or the selection when none does.
local function text_of(rest, opts)
  rest = vim.trim(rest or '')
  if rest ~= '' then
    return rest
  end
  return M.selection(opts)
end

-- Return every value of the filter *key*, such as `lang`, from
-- `ish-complete --values`, as an argument list that no shell reads. A
-- machine with no `ish-complete`, or a program that fails, gives nil.
local function candidates(key)
  if vim.fn.executable('ish-complete') ~= 1 then
    return nil
  end
  local ok, done = pcall(function()
    return vim.system({ 'ish-complete', '--values', key .. ':', vim.uv.cwd() }, { text = true }):wait(1000)
  end)
  if not ok or done.code ~= 0 then
    return nil
  end
  return vim.split(vim.trim(done.stdout or ''), '\n', { plain = true, trimempty = true })
end

local function starting(list, lead)
  return vim.tbl_filter(function(word)
    return vim.startswith(word, lead)
  end, list)
end

local function ish()
  return require('utils.ish')
end

-- The side that a search reads, as a person writes it.
local function side_name()
  local source = vim.g.ish_source or 'auto'
  return source == 'remote' and 'server' or source
end

--- Set the side, or say it with no word. Return the side.
function M.side(word)
  word = vim.trim(word or '')
  if word == '' then
    vim.notify(('ish: side is %s (%s)'):format(side_name(), READS[side_name()] or '?'))
    return side_name()
  end
  if not SOURCE[word] then
    fail(('"%s" is no side. Use %s.'):format(plain(word), table.concat(SIDES, ', ')))
    return nil
  end
  vim.g.ish_source = SOURCE[word]
  vim.notify(('ish: side is %s (%s)'):format(side_name(), READS[side_name()]))
  return side_name()
end

--- Set the next side in the order local, server, auto.
function M.cycle_side()
  for index, word in ipairs(SIDES) do
    if word == side_name() then
      return M.side(SIDES[index % #SIDES + 1])
    end
  end
  return M.side(SIDES[1])
end

-- The subcommands. Each has a `name`, a function `run(rest, opts)` that
-- gets the text after the name and the table of the user command, a
-- `help` line, and a `complete(lead)` that returns the candidates of the
-- word after the name, or none. A `plug` names the `<Plug>` mapping of
-- the action. An action that needs a word first has none. A `bare`
-- subcommand takes no word. A `bang` subcommand also takes `!` after its
-- name, which `run` gets as its third value.
M.subcommands = {
  {
    name = 'search',
    help = 'search the project by meaning, with a query or the selection',
    plug = 'ish-search',
    run = function(rest, opts)
      return ish().search({ query = text_of(rest, opts) })
    end,
  },
  {
    name = 'here',
    help = 'search under the folder of the buffer',
    plug = 'ish-here',
    run = function(rest, opts)
      return ish().search_here({ query = text_of(rest, opts) })
    end,
  },
  {
    name = 'lang',
    help = 'search one language: lang {language} [query]',
    complete = function(lead)
      return starting(candidates('lang') or {}, lead)
    end,
    run = function(rest)
      local language, query = vim.trim(rest or ''):match('^(%S+)%s*(.*)$')
      if not language then
        return fail('lang needs a language, for example: Ish lang cpp parser')
      end
      return ish().search_lang({ language }, { query = query ~= '' and query or nil })
    end,
  },
  {
    name = 'type',
    help = 'search one type: type {code|doc|test|config} [query]',
    complete = function(lead)
      return starting(candidates('type') or TYPES, lead)
    end,
    run = function(rest)
      local kind, query = vim.trim(rest or ''):match('^(%S+)%s*(.*)$')
      if not kind then
        return fail('type needs a type, for example: Ish type doc install')
      end
      return ish().search_type({ kind }, { query = query ~= '' and query or nil })
    end,
  },
  {
    name = 'ask',
    help = 'ask a question, with the words or the selection. ask! writes it in a window',
    plug = 'ish-ask',
    bang = true,
    run = function(rest, opts, bang)
      local ask = require('utils.ish_ask').ask
      if bang then
        return ask(text_of(rest, opts), { large = true })
      end
      return ask(text_of(rest, opts))
    end,
  },
  {
    name = 'index',
    help = 'build or refresh the index of this tree',
    plug = 'ish-index',
    bare = true,
    run = function()
      return ish().index()
    end,
  },
  {
    name = 'side',
    help = 'say the side, or set it: side [local|server|auto]',
    complete = function(lead)
      return starting(SIDES, lead)
    end,
    run = function(rest)
      return M.side(rest)
    end,
  },
  {
    name = 'clear',
    help = 'take the mark of the last result away',
    plug = 'ish-clear',
    bare = true,
    run = function()
      return ish().clear()
    end,
  },
  {
    name = 'resume',
    help = 'open the last list again, with its query',
    plug = 'ish-resume',
    bare = true,
    run = function()
      return ish().resume()
    end,
  },
}

-- The subcommand named *name*, or nil.
local function find(name)
  for _, sub in ipairs(M.subcommands) do
    if sub.name == name then
      return sub
    end
  end
end

--- Return the names of the subcommands, in the order of the table.
function M.names()
  return vim.tbl_map(function(sub)
    return sub.name
  end, M.subcommands)
end

-- Return the names of the subcommands that take `!`.
local function with_bang()
  return vim.tbl_map(function(sub)
    return sub.name
  end, vim.tbl_filter(function(sub)
    return sub.bang
  end, M.subcommands))
end

-- Return each word that can start the command: a name, and after it the form
-- with `!` where the subcommand takes one.
local function first_words()
  local words = {}
  for _, sub in ipairs(M.subcommands) do
    table.insert(words, sub.name)
    if sub.bang then
      table.insert(words, sub.name .. '!')
    end
  end
  return words
end

--- Return the line that names the subcommands.
function M.usage()
  return 'Use: Ish [' .. table.concat(M.names(), '|') .. ']'
end

--- Run the user command. *opts* is the table that Neovim gives to a user
--- command. With no word, search with no query. A first word that is no
--- subcommand is an error: never a query, because `:Ish search words`
--- is the way to search.
function M.run(opts)
  local args = vim.trim(opts.args or '')
  local name, rest = args:match('^(%S+)%s*(.*)$')
  if not name then
    name, rest = 'search', ''
  end
  local word, bang = name:match('^(.-)(!?)$')
  local sub = find(word)
  if not sub then
    return fail(('"%s" is no subcommand. %s'):format(plain(name), M.usage()))
  end
  if bang == '!' and not sub.bang then
    return fail(('"%s" takes no !. Use it with: %s.'):format(sub.name, table.concat(with_bang(), ', ')))
  end
  if sub.bare and rest ~= '' then
    return fail(('"%s" takes no word. Use: Ish %s'):format(sub.name, sub.name))
  end
  return sub.run(rest, opts, bang == '!')
end

--- Return the candidates for the word that ends *line*, up to *position*,
--- the way a user command asks for them.
function M.complete(lead, line, position)
  line = position and line:sub(1, position) or line
  local typed = line:match('%f[%w]Ish!?%s+(.*)$') or ''
  local words = {}
  for word in typed:gmatch('%S+') do
    table.insert(words, word)
  end
  -- A space after the last word starts a new, empty word.
  if typed == '' or typed:match('%s$') then
    table.insert(words, '')
  end
  if #words == 1 then
    -- With nothing typed, the list is the subcommands alone.
    return starting(lead == '' and M.names() or first_words(), lead)
  end
  local sub = #words == 2 and find(words[1])
  if sub and sub.complete then
    return sub.complete(lead)
  end
  return {}
end

--- Define `:Ish` and the `<Plug>` mappings. Calling it again changes
--- nothing.
function M.setup()
  watch_ranges()
  vim.api.nvim_create_user_command('Ish', M.run, {
    nargs = '*',
    range = true,
    complete = M.complete,
    desc = 'ish: semantic search, questions, and the index',
  })
  for _, sub in ipairs(M.subcommands) do
    if sub.plug then
      local name = '<Plug>(' .. sub.plug .. ')'
      -- A selection reaches the command as a range, from the colon.
      vim.keymap.set('n', name, '<Cmd>Ish ' .. sub.name .. '<CR>', { desc = 'ish ' .. sub.name })
      vim.keymap.set('x', name, ':Ish ' .. sub.name .. '<CR>', { desc = 'ish ' .. sub.name, silent = true })
    end
  end
  vim.keymap.set('n', '<Plug>(ish-side)', M.cycle_side, { desc = 'ish side' })
end

return M
