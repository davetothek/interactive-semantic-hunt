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

-- The list is drawn by fzf-lua and nothing else. The client reads the
-- place of a result, previews it, and opens it. fzf-lua never gets a path
-- of a tree or a server, because it would read the path again: it expands
-- it, takes a scheme for an address, and starts a program for `term://`.
--
-- A row holds what a person reads, and after one tab the number of its
-- place in the table that the client keeps for this list:
--
--   fn  src/app.py            parse_config   12-27  ━━━━━<TAB>3-7
--
-- fzf shows the first field only (`--with-nth 1`). The number is the
-- list and the row, so a list that fzf-lua resumes later reads its own
-- places and never those of another list. No text of a tree or a server
-- can write that number, because `clean` takes each tab out of the text.
local SEP = '\t'

-- The tables of places, by the number of the list. Only the latest
-- lists stay, so a long session does not grow without end.
local LISTS = {}
local MOST_LISTS = 8
local last_list = 0

-- The list that the rows are laid out for now.
local current = nil

-- Start the table of places of a new list. *cwd* is the folder that the
-- paths of this machine are relative to. *tree* is the top of the tree,
-- which the paths of a server are relative to.
local function new_list(cwd, tree)
  last_list = last_list + 1
  current = { id = last_list, places = {}, cwd = cwd, tree = tree }
  LISTS[current.id] = current
  LISTS[current.id - MOST_LISTS] = nil
  return current
end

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
-- The path and the word `server` come before the name, the lines, and the
-- score, because fzf cuts a row on the right and a list is narrow.
local KIND_CELLS, PATH_CELLS, SERVER_CELLS, NAME_CELLS, NAME_LIMIT, LINES_CELLS, BAR_CELLS = 3, 24, 6, 28, 48, 9, 5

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

-- Cut a path from the left, so the name of the file stays.
local function tail(text, cells)
  if vim.fn.strdisplaywidth(text) <= cells then
    return text
  end
  -- Start from the end, so a path of any length costs at most a few steps.
  local count = vim.fn.strchars(text)
  local start = math.max(count - (cells - 1), 0)
  while start < count and vim.fn.strdisplaywidth(vim.fn.strcharpart(text, start)) > cells - 1 do
    start = start + 1
  end
  return '…' .. vim.fn.strcharpart(text, start)
end

-- Whether *path* names an address, such as `term://ls` or `man://ls(1)`,
-- which Neovim opens in its own way and which may start a program.
local function is_uri(path)
  return path:match('^%a[%w+.%-]*://') ~= nil
end

-- Whether *path* is absolute. Outside Windows only a leading slash is,
-- so a folder named `c:` is a folder of the tree.
local function is_absolute(path)
  if path:sub(1, 1) == '/' then
    return true
  end
  return vim.fn.has('win32') == 1 and path:match('^%a:[/\\]') ~= nil
end

-- Whether the relative *path* leaves the folder that it starts in.
local function leaves(path)
  local depth = 0
  for part in path:gmatch('[^/]+') do
    if part == '..' then
      depth = depth - 1
      if depth < 0 then
        return true
      end
    elseif part ~= '.' then
      depth = depth + 1
    end
  end
  return false
end

-- The greatest line or column of a place. A number of a tree or a
-- server is data, so a place keeps it between one and this.
local MOST_LINE = 2147483647

local function bounded(number)
  number = tonumber(number)
  if not number or number ~= number then
    return 1
  end
  return math.max(1, math.min(math.floor(number), MOST_LINE))
end

-- Read a result in the grep shape, `path:line:column:[score] kind  symbol`,
-- with the `[server]` mark that `mark_remote` may add. *entry* is the
-- result as data from `_meta.entries`, when the server sent it. Its path
-- wins when the line starts with it, so a file name that holds `:7:3:`
-- stays whole. Return nil for a line that is no result, that holds a line
-- break or a NUL, which no row of fzf can carry, or whose path is an
-- address.
local function parse_result(line, entry, exists)
  if line:find('[\r\n]') or line:find('\0', 1, true) then
    return nil
  end
  local head, rest = line:match('^(.-:%d+:%d+:)(.*)$')
  local known = type(entry) == 'table' and type(entry.path) == 'string' and entry.path or nil
  -- With no entry, a name can hold `:7:3:`. Try each cut from the right
  -- against the disk, and keep the first path that is a file.
  if exists and not known and head then
    local cuts, from = {}, 1
    while #cuts < 256 do
      local start, stop = line:find(':%d+:%d+:', from)
      if not start then
        break
      end
      table.insert(cuts, { start, stop })
      from = start + 1
    end
    for index = #cuts, math.max(#cuts - 15, 1), -1 do
      if #cuts > 1 and exists(line:sub(1, cuts[index][1] - 1)) then
        head, rest = line:sub(1, cuts[index][2]), line:sub(cuts[index][2] + 1)
        break
      end
    end
  end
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
  if is_uri(result.path) then
    return nil
  end
  result.column = tonumber(head:match(':(%d+):$'))
  local rank, text = rest:match('^%[([%d%.]+)%]%s*(.*)$')
  if not rank then
    text = rest
  end
  local remote, after = text:match('^(%[server%])%s*(.*)$')
  if remote then
    text = after
  end
  result.score, result.server = tonumber(rank), remote ~= nil
  local kind, name = text:match('^(%S+)%s+(.*)$')
  result.kind, result.name = kind or text, name or ''
  return result
end

--- Lay out one result as a row of the list, and keep its place in the
--- table of the list. *entry* is the result as data, which gives its first
--- and last line. *paint* holds the function of each part: `kind`, `dim`,
--- `score`, `server`, and `path`. A part with no function stays plain.
--- Return nil for a line that is no result.
local function row(line, entry, paint, options)
  options = options or {}
  local list = current or new_list()
  local function is_file(path)
    local stat = vim.uv.fs_stat(is_absolute(path) and path or ((list.cwd or vim.uv.cwd()) .. '/' .. path))
    return stat ~= nil and stat.type == 'file'
  end
  local result = parse_result(line, entry, is_file)
  if not result then
    return nil
  end
  -- The fallback reads the output of a program that cannot tell a name
  -- from a line, so it takes no path outside the folder of the search.
  if options.relative and is_absolute(result.path) then
    return nil
  end
  paint = paint or {}
  local function colored(part, text)
    return (paint[part] or identity)(text)
  end
  local span = type(entry) == 'table' and entry.path == result.path and mark.span(entry) or nil
  -- A result of a server is relative to the top of the tree, and any
  -- other result to the folder of the search.
  local base = (result.server and list.tree or list.cwd) or vim.uv.cwd()
  local place_line = bounded(result.line)
  local first = bounded(span and span.first or place_line)
  local place = {
    path = result.path,
    line = place_line,
    column = bounded(result.column),
    first = first,
    last = math.max(first, bounded(span and span.last or first)),
    server = result.server,
    abs = is_absolute(result.path) and result.path or (base .. '/' .. result.path),
    -- A result of a server stays in the tree of the server.
    refused = result.server and (is_absolute(result.path) or leaves(result.path))
      and 'the path of a server leaves the tree' or nil,
    -- The text after the place is what the quickfix list shows.
    text = clean(('%s  %s'):format(result.kind, result.name)),
  }
  local lines = place.last > place.first and ('%d-%d'):format(place.first, place.last) or tostring(place.first)
  local filled = result.score and math.floor(math.max(0, math.min(1, result.score)) * BAR_CELLS + 0.5) or 0
  local bar = result.score
      and (colored('score', string.rep('━', filled)) .. colored('dim', string.rep('━', BAR_CELLS - filled)))
    or string.rep(' ', BAR_CELLS)
  local kind = TAGS[result.kind] or result.kind:sub(1, KIND_CELLS)
  local parts = {
    colored('kind', pad(clean(kind), KIND_CELLS)),
    colored('path', pad(tail(clean(result.path), PATH_CELLS), PATH_CELLS)),
    result.server and colored('server', pad('server', SERVER_CELLS)) or string.rep(' ', SERVER_CELLS),
    pad(shorten(clean(result.name), NAME_LIMIT), NAME_CELLS),
    colored('dim', pad(lines, LINES_CELLS)),
    bar,
  }
  table.insert(list.places, place)
  return table.concat(parts, ' ') .. SEP .. ('%d-%d'):format(list.id, #list.places)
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

-- Return the place of *entry*, a row that the client laid out, or nil.
-- A note, a line that fzf-lua made, and a row of a list that is gone have
-- no place, so no action opens them and no preview reads them.
local function place_of(entry)
  local plain = entry:gsub('\27%[[%d;]*%a', '')
  local list, number = plain:match('^[^\t]*\t(%d+)%-(%d+)$')
  local found = list and LISTS[tonumber(list)]
  return found and found.places[tonumber(number)] or nil
end

-- Return why this machine cannot read the file of *place*, or nil. The
-- file must be a regular file of the disk, and never an address.
local function unreadable(place)
  if place.refused then
    return place.refused
  end
  if is_uri(place.path) then
    return 'the name is an address'
  end
  local stat = vim.uv.fs_stat(place.abs)
  if not stat then
    return place.server and 'the file is on the server, and this machine has no such file' or 'the file is gone'
  end
  if stat.type ~= 'file' then
    return 'the name is no regular file'
  end
end

-- The most bytes that the preview reads.
local PREVIEW_BYTES = 1024 * 1024

-- Return the entry that the preview of fzf-lua shows for *place*, read in
-- the client: from the disk with a bound, and never through `expand`, a
-- shell, or an address. A place that cannot be read gives one line of why.
local function preview_of(place)
  local function say(message)
    return { content = { { { message, 'Comment' } } }, do_not_cache = true }
  end
  if not place then
    return say('A note has no preview.')
  end
  local why = unreadable(place)
  if why then
    return say('No preview: ' .. clean(why) .. '.')
  end
  local fd = vim.uv.fs_open(place.abs, 'r', 438)
  local stat = fd and vim.uv.fs_fstat(fd)
  if not stat then
    if fd then
      vim.uv.fs_close(fd)
    end
    return say('No preview: the file cannot be read.')
  end
  if stat.size > PREVIEW_BYTES then
    vim.uv.fs_close(fd)
    return say(('No preview: the file holds more than %d MB.'):format(PREVIEW_BYTES / (1024 * 1024)))
  end
  local data = vim.uv.fs_read(fd, stat.size, 0) or ''
  vim.uv.fs_close(fd)
  if data:sub(1, 8000):find('\0', 1, true) then
    return say('No preview: a binary file.')
  end
  data = data:gsub('%z', '')
  -- A file with CRLF line ends shows no carriage return.
  local lines = vim.split(data, '\r?\n')
  if lines[#lines] == '' then
    table.remove(lines)
  end
  local ok, filetype = pcall(vim.filetype.match, { filename = place.path, contents = lines })
  return {
    content = lines,
    filetype = ok and filetype or nil,
    line = place.first,
    col = 1,
    title = ' ' .. clean(place.path) .. ' ',
    -- The lines of the result. The previewer of the client marks them.
    ish_span = { first = place.first, last = place.last },
    do_not_cache = true,
  }
end
_internal.preview_of = preview_of

-- Open the file of *place* in this window, or in a new split or tab, and
-- put the cursor on its line. `open_local` of `ish_link` does it, the one
-- function that every opener of the client shares. Return the buffer, or
-- nil with a notice of why not.
local function open_one(place, how)
  local why = unreadable(place)
  local buffer
  if not why then
    buffer, why = require('utils.ish_link').open_local(place.abs, { line = place.line, how = how })
  end
  if why then
    vim.notify('ish: ' .. clean(why) .. ': ' .. tail(clean(place.path), 60), vim.log.levels.WARN)
  end
  return buffer
end

-- Open each result of *entries* the way *how* says: `edit`, `split`,
-- `vsplit`, or `tabedit`. Mark the lines of each result that opened.
local function open_places(entries, how)
  mark.clear()
  for _, entry in ipairs(entries) do
    local place = place_of(entry)
    local buffer = place and open_one(place, how)
    if buffer then
      mark.place(buffer, place.first, place.last)
    end
  end
end

-- Put each result of *entries* in the quickfix list, or in the location
-- list of the window when *window* is true. The entry comes from the
-- table, so its text is the kind and the name.
local function to_list(entries, window)
  local items = {}
  for _, entry in ipairs(entries) do
    local place = place_of(entry)
    if place and not unreadable(place) then
      table.insert(items, { filename = place.abs, lnum = place.line, col = place.column, text = place.text })
    end
  end
  if #items == 0 then
    return
  end
  if window then
    vim.fn.setloclist(0, {}, ' ', { title = 'ish', items = items })
    vim.cmd.lopen()
  else
    vim.fn.setqflist({}, ' ', { title = 'ish', items = items })
    vim.cmd.copen()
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

-- Give *fn* only the results of a selection, and do nothing when the
-- selection holds none. A note has no place, so no action reads it.
local function only_results(fn, desc)
  return {
    fn = function(selected, o)
      local kept = vim.tbl_filter(function(entry)
        return place_of(entry) ~= nil
      end, selected or {})
      if #kept > 0 then
        return fn(kept, o)
      end
    end,
    desc = desc,
  }
end

-- The keys of the list. They are the keys of the file actions of
-- fzf-lua, and each reads the place from the table of the list.
local function list_actions(opts)
  return {
    ['enter'] = only_results(function(kept)
      -- Several results go to the quickfix list, as in fzf-lua.
      if #kept > 1 then
        return to_list(kept, false)
      end
      return open_places(kept, 'edit')
    end, 'open'),
    ['ctrl-s'] = only_results(function(kept) open_places(kept, 'split') end, 'split'),
    ['ctrl-v'] = only_results(function(kept) open_places(kept, 'vsplit') end, 'vsplit'),
    ['ctrl-t'] = only_results(function(kept) open_places(kept, 'tabedit') end, 'tab'),
    ['alt-q'] = only_results(function(kept) to_list(kept, false) end, 'quickfix'),
    ['alt-Q'] = only_results(function(kept) to_list(kept, true) end, 'location list'),
    ['ctrl-y'] = only_results(copy_places, 'copy place'),
    -- The question needs no selection.
    ['alt-enter'] = {
      fn = function(_, o)
        local text = query_text(o and (o.last_query or o.query))
        require('utils.ish_ask').ask(text ~= '' and text or nil, { cwd = opts.cwd })
      end,
      desc = 'ask',
    },
  }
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

-- The namespace of the match in the preview.
local PREVIEW_NS = vim.api.nvim_create_namespace('ish.preview')

-- Mark the lines of *span*, `{ first, last }`, in the preview *buffer*
-- with the line highlight `IshMatch`, and take any earlier mark away.
local function draw_match(buffer, span)
  if not buffer or not vim.api.nvim_buf_is_valid(buffer) then
    return
  end
  vim.api.nvim_buf_clear_namespace(buffer, PREVIEW_NS, 0, -1)
  if not span then
    return
  end
  local count = vim.api.nvim_buf_line_count(buffer)
  for line = span.first, math.min(span.last, count) do
    vim.api.nvim_buf_set_extmark(buffer, PREVIEW_NS, line - 1, 0, { line_hl_group = 'IshMatch' })
  end
end
_internal.draw_match = draw_match
_internal.preview_namespace = PREVIEW_NS

-- Return the previewer class of the list, from the module *builtin* of
-- fzf-lua. It reads nothing through fzf-lua: the entry comes from
-- `preview_of`, from the table of places. fzf-lua only draws it.
local function list_previewer(builtin)
  local Class = builtin.buffer_or_file:extend()
  function Class:parse_entry(entry)
    return preview_of(place_of(entry))
  end
  -- fzf-lua draws the lines, and the client then marks the lines of the
  -- result in its own namespace, which fzf-lua never clears.
  function Class:preview_buf_post(entry, min_winopts)
    Class.super.preview_buf_post(self, entry, min_winopts)
    draw_match(self.preview_bufnr, entry.ish_span)
  end
  return Class
end
_internal.list_previewer = list_previewer

-- Write one note as a line of the list. A note is text of a tree or a
-- server, so it passes through `clean` and holds no tab. Its field after
-- the tab names no place, so no action opens it and no preview reads it.
local function write_note(write_line, note)
  write_line(clean(note) .. SEP .. 'note')
end

-- Run ish itself, for when the server cannot be reached, in the folder
-- of the search with an argument list. Lay the lines out on the main
-- loop, where a row can use the functions of the editor. A run that
-- fails with no result says why in the list.
local function run_ish(text, opts, paint, write_line, write)
  local started, err = pcall(vim.system, argv(text, opts), { text = true, cwd = opts.cwd }, vim.schedule_wrap(function(result)
    local shown = 0
    -- A name with a line break splits into two lines. The line that
    -- follows a line with no place is the end of such a name.
    local broken = false
    for line in (result.stdout or ''):gmatch('[^\n]+') do
      if not line:find(':%d+:%d+:') then
        broken = true
      elseif broken then
        broken = false
      else
        local laid = row(line, nil, paint, { relative = true })
        if laid then
          write_line(laid)
          shown = shown + 1
        end
      end
    end
    if shown == 0 and result.code ~= 0 then
      local said = vim.trim(result.stderr or '')
      write_note(write_line, said ~= '' and said:match('[^\n]*$') or ('ish stopped with code %d'):format(result.code))
    end
    write(nil)
  end))
  if not started then
    write_note(write_line, tostring(err))
    write(nil)
  end
end
_internal.run_ish = run_ish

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
  new_list(opts.cwd, root())
  local fzf = require('fzf-lua')
  local paint = painters()
  local header = header_of(choice, paint)
  fzf.fzf_live(function(query)
    local text = query_text(query)
    if text == '' then
      return nil
    end
    if choice.use_local and not choice.use_remote and not server.ensure() then
      return function(write_line, write)
        run_ish(text, opts, paint, write_line, write)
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
            write_note(write_line, note)
          end
        end
        write(nil)
      end)
    end
  end, {
    prompt = opts.prompt or 'Semantic❯ ',
    query = opts.query,
    header = header,
    previewer = {
      _ctor = function()
        return list_previewer(require('fzf-lua.previewer.builtin'))
      end,
    },
    actions = list_actions(opts),
    winopts = {
      -- The shell of fzf reads these in the bind of Tab. Each time the
      -- window opens sets them, and a list that fzf-lua resumes opens its
      -- window again.
      on_create = function()
        vim.env.NVIM_ISH_COMPLETE_DIR = opts.cwd
        vim.env.NVIM_ISH_HEADER = header
      end,
      on_close = function()
        vim.env.NVIM_ISH_COMPLETE_DIR = nil
        vim.env.NVIM_ISH_HEADER = nil
      end,
    },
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
_internal.parse_result = parse_result
_internal.painters = painters
_internal.new_list = new_list
_internal.place_of = place_of
_internal.unreadable = unreadable
_internal.open_one = open_one
_internal.open_places = open_places
_internal.to_list = to_list
_internal.copy_places = copy_places
_internal.list_actions = list_actions
_internal.header_of = header_of
_internal.watch = watch
_internal.complete_bind = complete_bind
_internal.mark_remote = mark_remote
_internal.search_all = search_all
_internal.noter = noter
_internal.clean = clean
_internal.write_note = write_note
M._internal = _internal

return M
