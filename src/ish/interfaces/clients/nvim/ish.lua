-- lua/utils/ish.lua
-- Semantic code search backed by ish, presented through fzf-lua.
--
-- Each keystroke asks the resident ish server one question. The index is
-- already built, so a query costs a search rather than a scan, and
-- fzf-lua debounces the typing.

local M = {}

-- Exposed for testing the pieces this module builds.
local _internal = {}

-- A rank as it is printed at the head of a line, for example "0.71 ".
local RANK = '^%s*%d+%.%d+%s+'

local function root()
  local found = vim.fs.find('.git', { upward = true, path = vim.uv.cwd() })[1]
  return found and vim.fs.dirname(found) or vim.uv.cwd()
end

-- fzf-lua hands the typed query to a live callback as a string in some
-- versions and as a table in others. Take either.
local function query_text(query)
  if type(query) == 'table' then
    query = query[1]
  end
  return type(query) == 'string' and query or ''
end

-- Build the command that runs ish directly, for when the server cannot
-- be reached.
local function command(query, opts)
  local parts = {
    'ish',
    vim.fn.shellescape(query_text(query)),
    vim.fn.shellescape(opts.cwd or root()),
    '--format grep',
    '--limit ' .. (opts.limit or 40),
  }
  if opts.lang and #opts.lang > 0 then
    table.insert(parts, '--lang ' .. table.concat(opts.lang, ' '))
  end
  if opts.type and #opts.type > 0 then
    table.insert(parts, '--type ' .. table.concat(opts.type, ' '))
  end
  if opts.under and opts.under ~= '' then
    table.insert(parts, '--under ' .. vim.fn.shellescape(opts.under))
  end
  -- ish reports progress on stderr; the picker wants only results.
  return table.concat(parts, ' ') .. ' 2>/dev/null'
end

-- The hidden part of a row starts here. A row reads as the picker of the
-- terminal reads, and the place that fzf-lua opens follows the mark:
--
--   fn  parse_config           12-27  ━━━━━  src/app.py<TAB>src/app.py:12:1:
--
-- fzf shows the first field only (`--with-nth 1`). Every action and the
-- previewer of fzf-lua get the whole line, and `unrender` hands them the
-- field after the mark, which is the `path:line:column:` they read.
local SEP = '\t'

-- The tag of each kind, as the picker of the terminal writes it. Any
-- other kind keeps its first three letters.
local TAGS = {
  ['function'] = 'fn', async_function = 'fn', method = 'mth', async_method = 'mth',
  class = 'cls', struct = 'cls', union = 'cls', interface = 'cls', enum = 'enm',
  module = 'mod', namespace = 'mod', package = 'mod',
  section = 'sec', page = 'sec', paragraph = 'sec',
  table = 'tbl', sheet = 'tbl', slide = 'sld', document = 'doc', file = 'doc',
  program = 'prg', property = 'prp', declaration = 'dcl',
}
local KIND_CELLS, NAME_CELLS, NAME_LIMIT, LINES_CELLS, BAR_CELLS = 3, 28, 48, 9, 5

local function identity(text)
  return text
end

-- Replace each control character of a text from a tree or a server, so
-- no text can start an escape sequence or split a row.
local function clean(text)
  return (text:gsub('[%c\127]', ' '))
end

local function pad(text, cells)
  local gap = cells - vim.fn.strdisplaywidth(text)
  return gap > 0 and text .. string.rep(' ', gap) or text
end

local function shorten(text, cells)
  if vim.fn.strdisplaywidth(text) <= cells then
    return text
  end
  return vim.fn.strcharpart(text, 0, cells - 1) .. '…'
end

-- Read a result in the grep shape, `path:line:column:[score] kind  symbol`,
-- with the `[server]` mark that `mark_remote` may add. Return nil for a
-- line that is no result, or that holds a line break, which no row of
-- fzf can carry.
local function parse_result(line)
  if line:find('[\r\n]') then
    return nil
  end
  local head, rest = line:match('^(.-:%d+:%d+:)(.*)$')
  if not head then
    return nil
  end
  local result = { head = head, path = head:match('^(.-):%d+:%d+:$'), line = tonumber(head:match(':(%d+):%d+:$')) }
  local rank, tail = rest:match('^%[([%d%.]+)%]%s*(.*)$')
  if not rank then
    tail = rest
  end
  local remote, after = tail:match('^(%[server%])%s*(.*)$')
  if remote then
    tail = after
  end
  result.score, result.server = tonumber(rank), remote ~= nil
  local kind, name = tail:match('^(%S+)%s+(.*)$')
  result.kind, result.name = kind or tail, name or ''
  return result
end

--- Lay out one result as a row of the list, and keep the place after
--- the mark. *ranges* gives the lines of a result by `path:line`, and
--- *paint* the function of each part: `kind`, `dim`, `score`, `server`,
--- and `path`. A part with no function stays plain. Return nil for a
--- line that is no result.
local function row(line, ranges, paint)
  local result = parse_result(line)
  if not result then
    return nil
  end
  paint = paint or {}
  local function colored(part, text)
    return (paint[part] or identity)(text)
  end
  local span = (ranges or {})[('%s:%d'):format(result.path, result.line)]
  local lines = span and ('%d-%d'):format(span.first, span.last) or tostring(result.line)
  local filled = result.score and math.floor(math.max(0, math.min(1, result.score)) * BAR_CELLS + 0.5) or 0
  local bar = result.score
      and (colored('score', string.rep('━', filled)) .. colored('dim', string.rep('━', BAR_CELLS - filled)))
    or string.rep(' ', BAR_CELLS)
  local kind = TAGS[result.kind] or result.kind:sub(1, KIND_CELLS)
  local parts = {
    colored('kind', pad(clean(kind), KIND_CELLS)),
    pad(shorten(clean(result.name), NAME_LIMIT), NAME_CELLS),
    colored('dim', pad(lines, LINES_CELLS)),
    bar,
    colored('path', clean(result.path)),
  }
  if result.server then
    table.insert(parts, colored('server', 'server'))
  end
  return table.concat(parts, ' ') .. SEP .. result.head
end

-- The functions that color the parts of a row, from fzf-lua.
local function painters()
  local utils = require('fzf-lua').utils
  local codes = utils.ansi_codes or {}
  local function hl(group)
    return function(text)
      if utils.ansi_from_hl then
        return (utils.ansi_from_hl(group, text))
      end
      return text
    end
  end
  return {
    kind = codes.blue or identity,
    dim = codes.grey or identity,
    score = codes.yellow or identity,
    path = codes.grey or identity,
    server = hl('IshServer'),
    local_ = hl('IshLocal'),
  }
end

-- Make the function that lays out a line, with the lines of each result
-- of the answers so far, by `path:line`.
local function render_with(ranges)
  return function(line)
    local fzf = require('fzf-lua')
    -- A row that is already laid out, or one of the legacy shape that
    -- opens with a rank, passes unchanged.
    local plain = fzf.utils.strip_ansi_coloring(line)
    if plain:find(SEP, 1, true) or plain:match(RANK) then
      return line
    end
    return row(line, ranges, painters())
  end
end

-- Mark a line of the server in its text, after the location, so the
-- actions that read the path out of a line read it as before.
local SERVER_MARK = '[server] '
local function mark_remote(line)
  local head, rest = line:match('^(.-:%d+:%d+:)(.*)$')
  if not head then
    return line
  end
  local rank, tail = rest:match('^(%[[%d%.]+%]%s*)(.*)$')
  if rank then
    return head .. rank .. SERVER_MARK .. tail
  end
  return head .. SERVER_MARK .. (rest:gsub('^%s+', ''))
end

-- Ask each chosen server for *text*, and hand the lines to *done* when
-- all have answered: the lines of this tree first, then the server's.
-- The second argument of *done* holds the note of each server that gave
-- one, in the same order. The third holds the lines of each result by
-- `path:line`, from the entries of both servers.
local function search_all(server, choice, text, opts, done)
  local wanted = (choice.use_local and 1 or 0) + (choice.use_remote and 1 or 0)
  local found = { here = {}, there = {} }
  local said = {}
  local entries = { here = {}, there = {} }
  local function answered()
    wanted = wanted - 1
    if wanted > 0 then
      return
    end
    local lines = vim.list_extend({}, found.here)
    for _, line in ipairs(found.there) do
      table.insert(lines, mark_remote(line))
    end
    local notes = {}
    for _, side in ipairs({ 'here', 'there' }) do
      if said[side] then
        table.insert(notes, said[side])
      end
    end
    local ranges = vim.tbl_extend(
      'force',
      require('utils.ish_mark').ranges(entries.here),
      require('utils.ish_mark').ranges(entries.there)
    )
    done(lines, notes, ranges)
  end
  if choice.use_local then
    server.search(text, opts, function(lines, note, listed)
      found.here, said.here, entries.here = lines, note, listed
      answered()
    end)
  end
  if choice.use_remote then
    server.remote.search(text, opts, function(lines, note, listed)
      found.there, said.there, entries.there = lines, note, listed
      answered()
    end)
  end
end

-- Make the function that shows the note of a search, once for each text
-- in one picker session. A note comes with each keystroke, and one
-- notice is enough. Return the notes that are new.
local function noter()
  local told = {}
  return function(notes)
    local new = {}
    for _, note in ipairs(notes) do
      if not told[note] then
        told[note] = true
        table.insert(new, note)
        vim.notify('ish: ' .. note, vim.log.levels.WARN)
      end
    end
    return new
  end
end

-- Give fzf-lua the place of a row. The previewer and every action parse
-- the entry through this hook, so one place covers them all. A row keeps
-- its place after the mark. A line of the legacy shape loses its rank.
local function unrender(entry)
  local plain = require('fzf-lua.utils').strip_ansi_coloring(entry)
  local at = plain:find(SEP, 1, true)
  if at then
    return plain:sub(at + 1)
  end
  return (plain:gsub(RANK, ''))
end

-- Whether *entry* of the picker is a result, with a path and a place.
-- A note is prose, and no action may read it as a file.
local function is_result(entry)
  return require('utils.ish_server').is_result(unrender(entry))
end

-- The name fzf-lua shows for *action* in its header and help. It finds
-- the name of one of its own actions by identity, so a wrapper has to
-- carry the name as `desc`.
local function action_name(action)
  local ok, config = pcall(require, 'fzf-lua.config')
  if ok and type(config) == 'table' and config.get_action_helpstr then
    return config.get_action_helpstr(action)
  end
end

-- Open each document that is not text in *entries* with the system
-- opener, and return the entries of the text files. Neovim cannot read
-- a PDF, so no file action of fzf-lua may open one. The path comes out
-- of the entry as fzf-lua reads it, relative to the directory of the
-- picker, and `ish_link` holds the rule of what a document is. An entry
-- that fzf-lua cannot read stays with the text files.
local function open_documents(entries, o)
  local ok, fzf_path = pcall(require, 'fzf-lua.path')
  if not ok or type(fzf_path) ~= 'table' or not fzf_path.entry_to_file then
    return entries
  end
  local links = require('utils.ish_link')
  local text = {}
  for _, entry in ipairs(entries) do
    local file = fzf_path.entry_to_file(entry, o)
    if file and file.path and links.is_document(file.path) then
      links.open_file(file.path, file.line, true)
    else
      table.insert(text, entry)
    end
  end
  return text
end

-- Wrap each action of *actions* so that it gets only the results of a
-- selection, and does nothing when the selection holds none. Every
-- action of the picker goes through here, so a selected note opens no
-- file. *prose* holds each line the picker wrote as a note, so a note
-- that looks like a place opens nothing either. fzf-lua gives an action
-- as a function or as a table with `fn`. *after*, when given, runs with
-- the results that the action got, once the action has returned. An action with `reuse`, such
-- as the toggle of hidden files, reads no selection, so it stays as it is.
-- A document that is not text opens in the system opener, whatever the
-- action is, and the action gets the text files of the selection alone.
local function results_only(actions, prose, after)
  prose = prose or {}
  local function kept_entry(entry)
    return not prose[unrender(entry)] and is_result(entry)
  end
  local guarded = {}
  for key, action in pairs(actions or {}) do
    local spec = type(action) == 'table' and action or { fn = action }
    if type(spec.fn) ~= 'function' or spec.reuse then
      guarded[key] = action
    else
      local fn = spec.fn
      guarded[key] = vim.tbl_extend('force', spec, {
        fn = function(selected, o)
          local kept = vim.tbl_filter(kept_entry, selected or {})
          kept = open_documents(kept, o)
          if #kept > 0 then
            local done = fn(kept, o)
            if after then
              -- The action may open its buffer after it returns.
              vim.schedule(function() after(kept, o) end)
            end
            return done
          end
        end,
        desc = spec.desc or action_name(action),
      })
    end
  end
  return guarded
end

-- Return the path, the line, and the column that a plain entry starts with.
local function location_of(entry)
  local path, line, column = entry:match('^(.-):(%d+):(%d+):')
  if path then
    return path, tonumber(line), tonumber(column)
  end
end

-- Mark the lines of each result that an action opened in a buffer, from
-- the first line to the last. A result that opened in no buffer, as one
-- sent to the quickfix list, gets no mark. *cwd* is the tree that the
-- paths of the results are relative to.
local function mark_opened(entries, cwd, ranges)
  local mark = require('utils.ish_mark')
  mark.clear()
  for _, entry in ipairs(entries) do
    local path, line = location_of(unrender(entry))
    local buffer = path and mark.buffer_of(path, cwd)
    if buffer then
      local span = ranges[('%s:%d'):format(path, line)] or { first = line, last = line }
      mark.place(buffer, span.first, span.last)
    end
  end
end

-- Copy the place, `path:line`, of each result to the unnamed register,
-- and to the clipboard register when the editor has a clipboard. Say so.
local function copy_places(entries)
  local places = {}
  for _, entry in ipairs(entries) do
    local path, line = location_of(unrender(entry))
    if path then
      table.insert(places, ('%s:%d'):format(path, line))
    end
  end
  if #places == 0 then
    return
  end
  local text = table.concat(places, '\n')
  vim.fn.setreg('"', text)
  local clipboard = vim.fn.has('clipboard') == 1 and pcall(vim.fn.setreg, '+', text)
  local shown = #places == 1 and places[1] or (#places .. ' places')
  vim.notify(('ish: copied %s to %s'):format(shown, clipboard and '" and +' or '"'))
  return text
end

-- The words that name the side a search reads.
local function side_of(choice)
  if choice.use_local and choice.use_remote then
    return 'this machine + server'
  end
  return choice.use_remote and 'server' or 'this machine'
end

-- The header of the list, in one line: the side, and the keys that
-- fzf-lua does not already show.
local function header_of(choice, paint)
  paint = paint or {}
  local color = choice.use_remote and paint.server or paint.local_ or identity
  return ('ish: %s | ctrl-y copy place | alt-enter ask'):format(color(side_of(choice)))
end

-- How often to ask what the index is doing, while it is doing it.
local WATCH_MS = 700
-- Give up watching after this long. fzf-lua offers no hook for the
-- picker closing, so the watch has to end on its own or it would poll
-- for the life of the session.
local WATCH_LIMIT_MS = 10 * 60 * 1000

-- Where a statusline can read what the index is doing, empty when idle.
vim.g.ish_index_status = ''

-- How wide to draw the bar. Narrow enough to sit in a statusline.
local BAR_WIDTH = 8
-- How long to leave the finished mark up before clearing it.
local DONE_MS = 1500
-- What a finished refresh publishes. It carries no counts, so the
-- statusline renders it as a mark rather than a bar.
local DONE = 'done'

-- Say it in the statusline, never through `vim.notify`. With
-- `cmdheight = 0` there is no command line to put a message in, so
-- nvim draws one over the last screen row, which is the statusline
-- itself. A progress report must not cover what it is reporting into.

--- Read how far along a refresh is, from what it says it is doing.
---
--- A refresh walks several trees and reports twice: which tree it is
--- on, and how far into that tree it has read. Combine them, so the bar
--- moves smoothly rather than jumping once per tree.
--- @return number|nil fraction between 0 and 1, or nil when unknown
function M.fraction(text)
  if not text or text == '' then
    return nil
  end
  -- Collect every "N of M" the line carries. When a tree is named it
  -- comes first, and what it is doing within that tree comes after.
  local counts = {}
  for done, total in text:gmatch('(%d+) of (%d+)') do
    counts[#counts + 1] = { tonumber(done), tonumber(total) }
  end
  if #counts == 0 then
    return nil
  end

  local function share(pair)
    return pair[2] > 0 and math.min(pair[1] / pair[2], 1) or 0
  end

  if not text:match('Refreshing %d+ of %d+') then
    return share(counts[1])
  end
  local tree, trees = counts[1][1], math.max(counts[1][2], 1)
  local within = counts[2] and share(counts[2]) or 0
  return math.min(((tree - 1) + within) / trees, 1)
end

--- Render the index progress for a statusline. Empty when idle.
---
--- Show a bar when the work can be measured and a plain word when it
--- cannot, rather than a bar that does not move.
function M.statusline()
  local text = vim.g.ish_index_status
  if not text or text == '' then
    return ''
  end
  if text == DONE then
    return 'ish ✓'
  end
  local fraction = M.fraction(text)
  if not fraction then
    return 'ish …'
  end
  local filled = math.floor(fraction * BAR_WIDTH + 0.5)
  return string.format(
    'ish %s%s %2d%%',
    string.rep('█', filled),
    string.rep('░', BAR_WIDTH - filled),
    math.floor(fraction * 100 + 0.5)
  )
end

-- Follow a refresh until it finishes, publishing what it is doing.
--
-- The index is brought up to date when the picker opens, not on every
-- keystroke, and the results improve while it runs. Say so: a picker
-- that quietly answers from yesterday's index is worse than a slow one.
local function watch(server, path)
  local timer = vim.uv.new_timer()
  local waited, told = 0, false

  local function show(text)
    if vim.g.ish_index_status ~= text then
      vim.g.ish_index_status = text
      vim.cmd('redrawstatus')
    end
  end

  local function finish(say_done)
    if not timer:is_closing() then
      timer:stop()
      timer:close()
    end
    if not say_done then
      return show('')
    end
    -- Leave a mark for a moment, so a refresh that finished is not
    -- indistinguishable from one that never ran.
    show(DONE)
    vim.defer_fn(function()
      if vim.g.ish_index_status == DONE then
        show('')
      end
    end, DONE_MS)
  end

  timer:start(0, WATCH_MS, vim.schedule_wrap(function()
    waited = waited + WATCH_MS
    if waited > WATCH_LIMIT_MS then
      return finish(false)
    end
    server.status(path, function(state)
      if state.refreshing then
        told = true
        show(state.refreshing)
      elseif state.chunks == nil then
        finish(false)                    -- the server stopped answering
      else
        finish(told)
      end
    end)
  end))
  return timer
end

-- Bind Tab to the completer, which reads the query and returns it
-- finished. Ask twice: once for the query, once for the choices to show
-- beside it when the word is still ambiguous.
local function complete_bind(cwd)
  local where = vim.fn.shellescape(cwd)
  return ('transform-query(ish-complete {q} %s)+transform-header(ish-complete --candidates {q} %s)')
    :format(where, where)
end

--- Search the whole project by meaning.
---
--- Pass `opts.query` to start the list with a query typed.
---
--- Narrow it by writing a filter into the query: `lang:cpp`, `type:doc`,
--- `type:test`, or `under:/src/`. The server reads them out of the query
--- and the embedder never sees them.
---
--- Ask the resident server, which is started on first use, and fall back
--- to running ish directly if it cannot be reached. A fresh process per
--- keystroke costs about half a second; the server answers in a tenth of
--- that.
function M.search(opts)
  opts = opts or {}
  opts.cwd = opts.cwd or root()
  local server = require('utils.ish_server')

  -- Choose this tree, the server, or both, before the picker opens. With
  -- no index and no server, the choice asks before it builds an index.
  server.choose(opts.cwd, opts.source, function(choice)
    if choice then
      M._pick(server, choice, opts)
    end
  end)
end

-- Open the picker on the servers that *choice* names.
function M._pick(server, choice, opts)
  -- Look for changes now, once, rather than on every keystroke. The
  -- search runs against whatever is already stored and improves as the
  -- refresh lands. Only this tree is refreshed: the server keeps its own.
  if choice.use_local and server.ensure() then
    server.refresh(opts.cwd)
    watch(server, opts.cwd)
  end

  local tell = noter()
  local prose = {}
  local ranges = {}
  local render = render_with(ranges)
  local fzf = require('fzf-lua')
  local actions = results_only(fzf.defaults.actions.files, prose, function(kept)
    mark_opened(kept, opts.cwd, ranges)
  end)
  actions['ctrl-y'] = results_only({ ['ctrl-y'] = { fn = copy_places, desc = 'copy place' } }, prose)['ctrl-y']
  -- The question needs no selection, so no wrapper judges it.
  actions['alt-enter'] = {
    fn = function(_, o)
      local text = query_text(o and (o.last_query or o.query))
      require('utils.ish_ask').ask(text ~= '' and text or nil, { cwd = opts.cwd })
    end,
    desc = 'ask',
  }
  fzf.fzf_live(function(query)
    local text = query_text(query)
    if text == '' then
      return nil
    end
    if choice.use_local and not choice.use_remote and not server.ensure() then
      return command(text, opts)
    end
    -- Hand fzf-lua a function rather than a list. It calls this with a
    -- pair of write callbacks, so the answer can arrive whenever it
    -- arrives. Waiting for it here would stop Neovim redrawing for the
    -- length of a round trip, which is what made typing feel heavy.
    return function(write_line, write)
      search_all(server, choice, text, opts, function(lines, notes, found)
        tell(notes)
        -- The lines of the results, for the rows and for the mark.
        for key, span in pairs(found or {}) do
          ranges[key] = span
        end
        local shown = 0
        for _, line in ipairs(lines) do
          local laid = render(line)
          if laid then
            write_line(laid)
            shown = shown + 1
          end
        end
        -- With no result, the picker shows why: a tree that reaches no
        -- index, rather than a list that looks like no match.
        if shown == 0 then
          for _, note in ipairs(notes) do
            prose[note] = true
            write_line(note)
          end
        end
        write(nil)
      end)
    end
  end, {
    prompt = opts.prompt or 'Semantic❯ ',
    query = opts.query,
    header = header_of(choice, painters()),
    previewer = 'builtin',
    fn_transform = render,
    _fmt = { from = unrender },
    actions = actions,
    fzf_opts = { ['--delimiter'] = '\\t', ['--with-nth'] = '1' },
    -- Tab finishes a filter word the way a shell does, and names the
    -- choices when it cannot finish one. The values are not guessable:
    -- `lang:` takes a parser name or an alias, `under:` takes a path.
    keymap = { fzf = { ['tab'] = complete_bind(opts.cwd) } },
  })
end

--- Take the mark of the last result away.
function M.clear()
  require('utils.ish_mark').clear()
end

--- Define the command `:Ish` and the `<Plug>` mappings. Calling it twice
--- changes nothing.
function M.setup()
  return require('utils.ish_commands').setup()
end

--- Build or refresh the index of the tree, as asked for by name.
---
--- The picker asks before it builds an index, once for each tree. This
--- is the way to build one after a "Not now", and a save refreshes the
--- tree from then on.
function M.index(opts)
  opts = opts or {}
  local cwd = opts.cwd or root()
  local server = require('utils.ish_server')
  if not server.ensure() then
    return
  end
  server.indexed[cwd] = true
  server.build_answers[cwd] = true
  server.refresh(cwd)
  watch(server, cwd)
end

--- Search only the languages given, for example { 'cpp' }.
function M.search_lang(languages, opts)
  opts = vim.tbl_extend('force', opts or {}, { lang = languages })
  opts.prompt = opts.prompt or ('Semantic[' .. table.concat(languages, ',') .. ']❯ ')
  return M.search(opts)
end

--- Search only the kinds given: code, doc, test, or config.
function M.search_type(types, opts)
  opts = vim.tbl_extend('force', opts or {}, { type = types })
  opts.prompt = opts.prompt or ('Semantic[' .. table.concat(types, ',') .. ']❯ ')
  return M.search(opts)
end

--- Search below the current file's directory.
function M.search_here(opts)
  local dir = vim.fs.dirname(vim.api.nvim_buf_get_name(0))
  opts = vim.tbl_extend('force', opts or {}, { cwd = dir ~= '' and dir or nil })
  opts.prompt = opts.prompt or 'Semantic(here)❯ '
  return M.search(opts)
end

-- Tell the server about a save, rather than have it find out on its
-- next poll, up to `refresh_seconds` later. The editor is the one place
-- that knows. Only a tree somebody has searched has a server, so a save
-- before the first search starts nothing. Wait a moment for the next
-- save, because a formatter writes a file twice within one.
local SAVE_DEBOUNCE_MS = 1000
local save_timer = nil

vim.api.nvim_create_autocmd('BufWritePost', {
  group = vim.api.nvim_create_augroup('IshRefreshOnSave', { clear = true }),
  callback = function()
    local server = require('utils.ish_server')
    -- Refresh only a tree this session chose to search here, so a save
    -- never starts an index the person did not ask for.
    if not server.running() or not server.indexed[root()] then
      return
    end
    if save_timer then
      save_timer:stop()
      save_timer:close()
    end
    save_timer = vim.uv.new_timer()
    save_timer:start(SAVE_DEBOUNCE_MS, 0, vim.schedule_wrap(function()
      save_timer:close()
      save_timer = nil
      local cwd = root()
      server.refresh(cwd)
      watch(server, cwd)
    end))
  end,
})

_internal.query_text = query_text
_internal.command = command
_internal.row = row
_internal.render_with = render_with
_internal.parse_result = parse_result
_internal.painters = painters
_internal.location_of = location_of
_internal.mark_opened = mark_opened
_internal.copy_places = copy_places
_internal.header_of = header_of
_internal.unrender = unrender
_internal.watch = watch
_internal.complete_bind = complete_bind
_internal.mark_remote = mark_remote
_internal.search_all = search_all
_internal.noter = noter
_internal.results_only = results_only
_internal.open_documents = open_documents
M._internal = _internal

return M
