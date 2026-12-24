-- lua/utils/ish.lua
-- Semantic code search backed by ish, presented through fzf-lua.
--
-- Each keystroke asks the resident ish server one question. The index is
-- already built, so a query costs a search rather than a scan, and
-- fzf-lua debounces the typing.

local M = {}

-- Exposed for testing the pieces this module builds.
local _internal = {}

-- Loading it defines the highlight groups before the first list opens.
local mark = require('utils.ish_mark')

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

-- Build the argument list that runs ish directly, for when the server
-- cannot be reached. No shell reads it, so no word of the query, the
-- folder, or a filter can run as a command. The query follows `--`, so
-- one that starts with a hyphen is not a flag.
local function argv(query, opts)
  local args = { 'ish', '--format', 'grep', '--limit', tostring(opts.limit or 40) }
  if opts.lang and #opts.lang > 0 then
    table.insert(args, '--lang')
    vim.list_extend(args, opts.lang)
  end
  if opts.type and #opts.type > 0 then
    table.insert(args, '--type')
    vim.list_extend(args, opts.type)
  end
  if opts.under and opts.under ~= '' then
    vim.list_extend(args, { '--under', opts.under })
  end
  vim.list_extend(args, { '--', query_text(query), opts.cwd or root() })
  return args
end

-- The hidden part of a row starts here. A row reads as the picker of the
-- terminal reads:
--
--   fn  parse_config           12-27  ━━━━━  src/app.py<TAB>7
--
-- fzf shows the first field only (`--with-nth 1`). The field after the
-- tab is the number of the row in `ROWS`, which the client keeps. The
-- place of a result never travels as text, so no tree and no server can
-- write a place that a row does not show. Every action and the previewer
-- of fzf-lua get the whole line, and `unrender` gives them the place.
local SEP = '\t'

-- The places of the rows laid out so far, by the number in the row.
local ROWS = {}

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
-- no text can start an escape sequence, hold a tab, or split a row.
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
-- with the `[server]` mark that `mark_remote` may add. *entry* is the
-- result as data from `_meta.entries`, when the server sent it. Its path
-- wins when the line starts with it, so a file name that holds `:7:3:`
-- stays whole. Return nil for a line that is no result, or that holds a
-- line break, which no row of fzf can carry.
local function parse_result(line, entry)
  if line:find('[\r\n]') then
    return nil
  end
  local head, rest = line:match('^(.-:%d+:%d+:)(.*)$')
  local known = type(entry) == 'table' and type(entry.path) == 'string' and entry.path or nil
  if known and line:sub(1, #known + 1) == known .. ':' then
    local number, column, after = line:sub(#known + 2):match('^(%d+):(%d+):(.*)$')
    if number then
      head, rest = ('%s:%s:%s:'):format(known, number, column), after
    end
  end
  if not head then
    return nil
  end
  local result = { path = head:match('^(.-):%d+:%d+:$'), line = tonumber(head:match(':(%d+):%d+:$')) }
  result.column = tonumber(head:match(':(%d+):$'))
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

--- Lay out one result as a row of the list, and keep its place in
--- `ROWS`. *entry* is the result as data, which gives its first and last
--- line. *paint* holds the function of each part: `kind`, `dim`,
--- `score`, `server`, and `path`. A part with no function stays plain.
--- Return nil for a line that is no result.
local function row(line, entry, paint)
  local result = parse_result(line, entry)
  if not result then
    return nil
  end
  paint = paint or {}
  local function colored(part, text)
    return (paint[part] or identity)(text)
  end
  -- The text after the place is what the quickfix list shows.
  local shown = clean(('%s  %s'):format(result.kind, result.name))
  local span = type(entry) == 'table' and entry.path == result.path and mark.span(entry) or nil
  local place = {
    path = result.path,
    line = result.line,
    column = result.column,
    first = span and span.first or result.line,
    last = span and span.last or result.line,
    server = result.server,
  }
  place.text = ('%s:%d:%d:%s'):format(result.path, result.line, result.column, shown)
  local lines = place.last > place.first and ('%d-%d'):format(place.first, place.last) or tostring(place.first)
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
  table.insert(ROWS, place)
  return table.concat(parts, ' ') .. SEP .. #ROWS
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
-- one, in the same order. The third holds the result as data of each
-- line, in the order of the lines, or false where a server sent none.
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
    local lines = {}
    local listed = {}
    for _, side in ipairs({ 'here', 'there' }) do
      -- The entries belong to the lines only when there is one for each.
      local aligned = #entries[side] == #found[side]
      for index, line in ipairs(found[side]) do
        table.insert(lines, side == 'there' and mark_remote(line) or line)
        table.insert(listed, aligned and entries[side][index] or false)
      end
    end
    local notes = {}
    for _, side in ipairs({ 'here', 'there' }) do
      if said[side] then
        table.insert(notes, said[side])
      end
    end
    done(lines, notes, listed)
  end
  if choice.use_local then
    server.search(text, opts, function(lines, note, listed)
      found.here, said.here, entries.here = lines, note, listed or {}
      answered()
    end)
  end
  if choice.use_remote then
    server.remote.search(text, opts, function(lines, note, listed)
      found.there, said.there, entries.there = lines, note, listed or {}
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

-- Return the place of a row that the client laid out, or nil. Only the
-- text after the one tab that `row` wrote can be a number of a row,
-- because `clean` took each tab out of the text before it.
local function row_of(entry)
  local plain = require('fzf-lua.utils').strip_ansi_coloring(entry)
  local number = plain:match('^[^\t]*\t(%d+)$')
  return number and ROWS[tonumber(number)] or nil, plain
end

-- Give fzf-lua the place of a row, as `path:line:column:text`. The
-- previewer and every action parse the entry through this hook, so one
-- place covers them all. A line of the legacy shape loses its rank. A
-- line with a tab that no row of the client holds has no place.
local function unrender(entry)
  local place, plain = row_of(entry)
  if place then
    return place.text
  end
  if plain:find('\t', 1, true) then
    return ''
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

-- Return the place of *entry* of the list: the first and the last line
-- of a row that the client laid out, or the line of a plain entry.
local function place_of(entry)
  local place = row_of(entry)
  if place then
    return place
  end
  local path, line, column = location_of(unrender(entry))
  if path then
    return { path = path, line = line, column = column, first = line, last = line }
  end
end

-- Mark the lines of each result that an action opened in a buffer, from
-- the first line to the last. A result that opened in no buffer, as one
-- sent to the quickfix list, gets no mark. *cwd* is the tree that the
-- paths of the results are relative to.
local function mark_opened(entries, cwd)
  mark.clear()
  for _, entry in ipairs(entries) do
    local place = place_of(entry)
    local buffer = place and mark.buffer_of(place.path, cwd)
    if buffer then
      mark.place(buffer, place.first, place.last)
    end
  end
end

-- Copy the place, `path:line`, of each result to the unnamed register,
-- and to the clipboard register when the editor has a clipboard. Say so.
local function copy_places(entries)
  local places = {}
  for _, entry in ipairs(entries) do
    local place = place_of(entry)
    if place then
      table.insert(places, ('%s:%d'):format(place.path, place.line))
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
-- beside it when the word is still ambiguous. The text is a constant.
-- The folder and the header reach the shell of fzf as the variables
-- `NVIM_ISH_COMPLETE_DIR` and `NVIM_ISH_HEADER`, because a folder name that is
-- written into a bind can end the action and add another. The names do
-- not start with `ISH_`, which ish reads as the name of an option.
local COMPLETE_BIND = 'transform-query(ish-complete {q} "$NVIM_ISH_COMPLETE_DIR")'
  .. '+transform-header(printf \'%s\\n\' "$NVIM_ISH_HEADER"; ish-complete --candidates {q} "$NVIM_ISH_COMPLETE_DIR")'

local function complete_bind()
  return COMPLETE_BIND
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
  if not pcall(require, 'fzf-lua') then
    vim.notify('ish: the list needs the plugin fzf-lua, which is not on the runtime path', vim.log.levels.ERROR)
    return
  end
  local server = require('utils.ish_server')

  -- Choose this tree, the server, or both, before the picker opens. With
  -- no index and no server, the choice asks before it builds an index.
  server.choose(opts.cwd, opts.source, function(choice)
    if not choice then
      return
    end
    -- The server calls this from a protected call, so an error would
    -- vanish. Say it.
    local ok, err = pcall(M._pick, server, choice, opts)
    if not ok then
      vim.notify('ish: ' .. tostring(err), vim.log.levels.ERROR)
    end
  end)
end

-- Return the previewer class of the list, from the module *builtin* of
-- fzf-lua. The builtin previewer hands the path of a file to
-- `vim.fn.expand`, and a backtick pair in a path starts a shell there.
-- So a path that holds a backtick, or a folder that does, gets a line of
-- text in the preview and no read. Any other row previews as before.
local function safe_previewer(builtin, cwd)
  local Safe = builtin.buffer_or_file:extend()
  function Safe:parse_entry(entry, callback)
    local place = place_of(entry)
    local path = place and place.path or unrender(entry)
    if path:find('`', 1, true) or (cwd or ''):find('`', 1, true) then
      return { content = { { { 'No preview: the name of the file holds a backtick.', 'Comment' } } } }
    end
    return Safe.super.parse_entry(self, entry, callback)
  end
  return Safe
end
_internal.safe_previewer = safe_previewer

-- Write one note as a line of the list. A note is text of a tree or a
-- server, so it passes through `clean` and holds no tab.
local function write_note(write_line, prose, note)
  local line = clean(note)
  prose[line] = true
  write_line(line)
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
  ROWS = {}
  local fzf = require('fzf-lua')
  local paint = painters()
  local actions = results_only(fzf.defaults.actions.files, prose, function(kept)
    mark_opened(kept, opts.cwd)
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
  -- The shell of fzf reads these in the bind of Tab.
  local header = header_of(choice, paint)
  vim.env.NVIM_ISH_COMPLETE_DIR = opts.cwd
  vim.env.NVIM_ISH_HEADER = header
  fzf.fzf_live(function(query)
    local text = query_text(query)
    if text == '' then
      return nil
    end
    if choice.use_local and not choice.use_remote and not server.ensure() then
      -- Run ish itself, with an argument list. The lines come back on
      -- the main loop, where the row can use the functions of the editor.
      return function(write_line, write)
        local started, err = pcall(vim.system, argv(text, opts), { text = true }, vim.schedule_wrap(function(result)
          for line in (result.stdout or ''):gmatch('[^\n]+') do
            local laid = row(line, nil, paint)
            if laid then
              write_line(laid)
            end
          end
          write(nil)
        end))
        if not started then
          write_note(write_line, prose, tostring(err))
          write(nil)
        end
      end
    end
    -- Hand fzf-lua a function rather than a list. It calls this with a
    -- pair of write callbacks, so the answer can arrive whenever it
    -- arrives. Waiting for it here would stop Neovim redrawing for the
    -- length of a round trip, which is what made typing feel heavy.
    return function(write_line, write)
      search_all(server, choice, text, opts, function(lines, notes, listed)
        tell(notes)
        local shown = 0
        for index, line in ipairs(lines) do
          local laid = row(line, listed[index] or nil, paint)
          if laid then
            write_line(laid)
            shown = shown + 1
          end
        end
        -- With no result, the picker shows why: a tree that reaches no
        -- index, rather than a list that looks like no match.
        if shown == 0 then
          for _, note in ipairs(notes) do
            write_note(write_line, prose, note)
          end
        end
        write(nil)
      end)
    end
  end, {
    prompt = opts.prompt or 'Semantic❯ ',
    -- The paths of the results are relative to this folder, for the
    -- previewer and for every action.
    cwd = opts.cwd,
    query = opts.query,
    header = header,
    previewer = {
      _ctor = function()
        return safe_previewer(require('fzf-lua.previewer.builtin'), opts.cwd)
      end,
    },
    _fmt = { from = unrender },
    actions = actions,
    fzf_opts = { ['--delimiter'] = '\\t', ['--with-nth'] = '1' },
    -- Tab finishes a filter word the way a shell does, and names the
    -- choices when it cannot finish one. The values are not guessable:
    -- `lang:` takes a parser name or an alias, `under:` takes a path.
    keymap = { fzf = { ['tab'] = complete_bind() } },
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
_internal.argv = argv
_internal.row = row
_internal.row_of = row_of
_internal.place_of = place_of
_internal.rows = function() return ROWS end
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
