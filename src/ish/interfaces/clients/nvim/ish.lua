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
local look = require('utils.ish_look')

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

-- What a query can hold, `SEARCH_PLACEHOLDER` of `interfaces/vocabulary.py`.
-- A test compares the two.
local PLACEHOLDER = 'Search, or narrow with lang:cpp type:doc under:/src/'
-- The end of the row that holds it, which names no place.
local HINT = SEP .. 'hint'

-- The tables of places, by the number of the list. Only the latest
-- lists stay, so a long session does not grow without end.
local LISTS = {}
local MOST_LISTS = 8
local last_list = 0

-- The list that the rows are laid out for now.
local current = nil

-- Start the table of places of a new list. *cwd* is the folder that the
-- paths of this machine are relative to.
local function new_list(cwd)
  last_list = last_list + 1
  current = { id = last_list, places = {}, cwd = cwd }
  LISTS[current.id] = current
  LISTS[current.id - MOST_LISTS] = nil
  return current
end

-- The tag of each kind, `TEXT_TAGS` of `interfaces/results.py`. A test
-- compares the two. Any other kind keeps its first three letters.
local TAGS = {
  ['function'] = 'fn', async_function = 'fn', method = 'mth', async_method = 'mth',
  class = 'cls', struct = 'cls', union = 'cls', interface = 'cls', enum = 'enm',
  module = 'mod', namespace = 'mod', package = 'mod',
  section = 'sec', page = 'sec', paragraph = 'sec',
  table = 'tbl', sheet = 'tbl', slide = 'sld', document = 'doc', file = 'doc',
  program = 'prg', property = 'prp', declaration = 'dcl',
}
_internal.tags = TAGS
local KIND_CELLS, SERVER_CELLS, BAR_CELLS = 3, 6, 5
-- The name gets at most `NAME_SHARE` of a row, and `NAME_CELLS` in a row
-- where that is less. The place keeps `PLACE_LEAST`, the end of the name of a
-- file. The score shows when the place keeps `PLACE_CELLS`. With the column of
-- the server, the name keeps as few as `NAME_LEAST` to make room for the score
-- and for the line of each file.
local NAME_SHARE, NAME_CELLS, NAME_LEAST, PLACE_CELLS, PLACE_LEAST = 2 / 5, 20, 16, 14, 4
-- The width of a list whose window is not known.
local LIST_CELLS = 50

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
  local kept = vim.fn.strcharpart(text, 0, cells - 1)
  while vim.fn.strdisplaywidth(kept) > cells - 1 do
    kept = vim.fn.strcharpart(kept, 0, vim.fn.strchars(kept) - 1)
  end
  return kept .. '…'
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

-- Cut the name of a file from the left, so its end stays.
local function tail(text, cells)
  if vim.fn.strdisplaywidth(text) <= cells then
    return text
  end
  -- Start from the end, so a name of any length costs at most a few steps.
  local count = vim.fn.strchars(text)
  local start = math.max(count - (cells - 1), 0)
  while start < count and vim.fn.strdisplaywidth(vim.fn.strcharpart(text, start)) > cells - 1 do
    start = start + 1
  end
  return '…' .. vim.fn.strcharpart(text, start)
end

-- Return `path:line`, or the path with no line, in at most *cells* cells. A
-- long path loses folders from the left. The name of the file stays whole
-- while it fits, first with the line and then without it.
local function placed(path, line, cells)
  local width, suffix = vim.fn.strdisplaywidth, line and ':' .. line or ''
  if width(path) + #suffix <= cells then
    return path .. suffix
  end
  local turned, cut = path:reverse(), nil
  local slash = turned:find('/', 1, true)
  local file = slash and path:sub(#path - slash + 2) or path
  while slash do
    local kept = '…' .. path:sub(#path - slash + 1) .. suffix
    if width(kept) > cells then
      break
    end
    cut = kept
    slash = turned:find('/', slash + 1, true)
  end
  if cut then
    return cut
  end
  return width(file) + #suffix <= cells and file .. suffix or tail(file, cells)
end
_internal.placed = placed

-- Return the cells of each part of a row in a list of *width* cells. fzf
-- cuts a row on the right, and the name tells two rows of one file apart.
-- So a narrow list drops the score first, and then cuts the place. A list
-- with a row of a server first cuts the name a little, to keep the score and
-- the line of each file.
-- *results* are the results of the list, which share the columns.
local function columns_of(results, width)
  local widest = { name = 0, place = 0, file = 0 }
  local server = false
  for _, result in ipairs(results) do
    widest.name = math.max(widest.name, vim.fn.strdisplaywidth(clean(result.name)))
    local path, suffix = clean(result.path), ':' .. bounded(result.line)
    widest.place = math.max(widest.place, vim.fn.strdisplaywidth(path) + #suffix)
    widest.file = math.max(widest.file, vim.fn.strdisplaywidth(path:match('[^/]*$')) + #suffix)
    server = server or result.server == true
  end
  -- One cell parts two columns, and a second one parts the name from the
  -- place where there is room.
  local rest = width - KIND_CELLS - 1 - (server and SERVER_CELLS + 1 or 0)
  local name = math.min(widest.name, math.max(NAME_CELLS, math.floor(width * NAME_SHARE)))
  -- The cells for the name and the place in a row with a score.
  local room = rest - BAR_CELLS - 1 - 1
  local least = math.min(widest.place, PLACE_CELLS)
  local bar = name <= room - least
  -- A list of a server keeps the cells of the longest file with its line.
  local kept = server and math.max(widest.file, least) or least
  if server and room - least >= NAME_LEAST then
    bar = true
    name = math.min(name, math.max(NAME_LEAST, room - kept))
  end
  rest = rest - (bar and BAR_CELLS + 1 or 0)
  name = math.max(math.min(name, rest - 1 - PLACE_LEAST), 1)
  local gap = rest - name - 2 >= kept and 2 or 1
  return { server = server, bar = bar, name = name, gap = gap, place = math.max(rest - name - gap, 1) }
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

-- Read a result in the grep shape, `path:line:column:[score] kind  symbol`,
-- with the `[server]` mark that `mark_remote` may add. *entry* is the
-- result as data from `_meta.entries`, when the server sent it. Its path
-- wins when the line starts with it, so a file name that holds `:7:3:`
-- stays whole. Return nil for a line that is no result, that holds a line
-- break or a NUL, which no row of fzf can carry, or whose path is an
-- address. *far* says whether the line is one of the server. With nil,
-- the mark says it.
local function parse_result(line, entry, exists, far)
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
  -- The name of a definition of this machine can start with the mark.
  local remote, after = text:match('^(%[server%])%s*(.*)$')
  if remote and far ~= false then
    text = after
  end
  if far == nil then
    far = remote ~= nil
  end
  result.score, result.server = tonumber(rank), far
  local kind, name = text:match('^(%S+)%s+(.*)$')
  result.kind, result.name = kind or text, name or ''
  return result
end

--- Lay out one result as a row of the list, and keep its place in the
--- table of the list. A row holds the kind, the name, `path:line`, and the
--- score, as `result_line()` of `interfaces/tui/rows.py` lays them out. A
--- result of a server has a word of its own before the score. *entry* is the
--- result as data, which gives its first and last line. *paint* holds the
--- function of each part: `kind`, `path`, `server`, `score`, and `dim`, the
--- rest of the bar. A part with no function stays plain.
--- *options* may hold `server`, whether the line is one of the server,
--- `query`, the search that gave the line, `words`, the words of it that
--- mark a hit, and `columns`, the columns that the rows of the list
--- share. The side comes from the caller, because a server writes the text
--- of its line.
--- Return nil for a line that is no result.
local function row(line, entry, paint, options)
  options = options or {}
  local list = current or new_list()
  local function is_file(path)
    local stat = vim.uv.fs_stat(is_absolute(path) and path or ((list.cwd or vim.uv.cwd()) .. '/' .. path))
    return stat ~= nil and stat.type == 'file'
  end
  -- The disk of this machine says nothing about a name of a server.
  local result = parse_result(line, entry, not options.server and is_file or nil, options.server)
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
  local base = list.cwd or vim.uv.cwd()
  local place_line = bounded(result.line)
  local first = bounded(span and span.first or place_line)
  local place = {
    path = result.path,
    line = place_line,
    column = bounded(result.column),
    first = first,
    last = math.max(first, bounded(span and span.last or first)),
    -- An older server gives the first line alone.
    ended = span ~= nil,
    server = result.server,
    query = options.query,
    words = options.words,
    name = result.name,
    -- Whom the text comes from, when its source asks for a credit.
    credit = type(entry) == 'table' and entry.path == result.path and type(entry.credit) == 'string' and entry.credit or nil,
    -- The web page that is the original, which opens in the browser.
    page = type(entry) == 'table' and entry.path == result.path and require('utils.ish_link').page_of(entry.page) or nil,
    -- The file of this machine. The path of a server names no file here.
    abs = not result.server and (is_absolute(result.path) and result.path or (base .. '/' .. result.path)) or nil,
    -- A result of a server stays in the tree of the server.
    refused = result.server and (is_absolute(result.path) or leaves(result.path))
      and 'the path of a server leaves the tree' or nil,
    -- The text after the place is what the quickfix list shows.
    text = clean(('%s  %s'):format(result.kind, result.name)),
  }
  local filled = result.score and math.floor(math.max(0, math.min(1, result.score)) * BAR_CELLS + 0.5) or 0
  local bar = result.score
      and (colored('score', string.rep('━', filled)) .. colored('dim', string.rep('━', BAR_CELLS - filled)))
    or string.rep(' ', BAR_CELLS)
  local kind = TAGS[result.kind] or result.kind:sub(1, KIND_CELLS)
  local columns = options.columns or columns_of({ result }, LIST_CELLS)
  local parts = {
    colored('kind', pad(clean(kind), KIND_CELLS)),
    pad(shorten(clean(result.name), columns.name), columns.name) .. string.rep(' ', columns.gap - 1),
    colored('path', pad(placed(clean(result.path), place_line, columns.place), columns.place)),
  }
  if columns.server then
    table.insert(parts, result.server and colored('server', pad('server', SERVER_CELLS)) or string.rep(' ', SERVER_CELLS))
  end
  if columns.bar then
    table.insert(parts, bar)
  end
  table.insert(list.places, place)
  return table.concat(parts, ' ') .. SEP .. ('%d-%d'):format(list.id, #list.places)
end

-- Lay out the rows of one list in columns that fit its window. *lines* are
-- the lines of the results, *listed* the results as data, and *far* whether
-- each line is one of the server. *options* are the options of `row`.
-- Return the rows, without the lines that are no result.
local function rows_of(lines, listed, far, paint, options)
  local results = {}
  for index, line in ipairs(lines) do
    table.insert(results, parse_result(line, listed[index] or nil, nil, far[index]))
  end
  local ok, window = pcall(function() return require('fzf-lua').utils.fzf_winobj().fzf_winid end)
  local known = ok and window and vim.api.nvim_win_is_valid(window)
  local columns = columns_of(results, known and vim.api.nvim_win_get_width(window) - look.FZF_CELLS or LIST_CELLS)
  local rows = {}
  for index, line in ipairs(lines) do
    table.insert(rows, row(line, listed[index] or nil, paint,
      vim.tbl_extend('force', options, { server = far[index], columns = columns })))
  end
  return rows
end

-- The functions that color the parts of a row, from fzf-lua.
local function painters()
  local utils = require('fzf-lua').utils
  local function hl(group)
    return function(text)
      if utils.ansi_from_hl then
        return (utils.ansi_from_hl(group, text))
      end
      return text
    end
  end
  return {
    kind = hl('IshQuiet'),
    path = hl('IshQuiet'),
    score = hl('IshQuiet'),
    dim = hl('IshTrack'),
    server = hl('IshServer'),
    local_ = hl('IshLocal'),
    quiet = hl('IshQuiet'),
    key = hl('IshKey'),
    good = hl('DiagnosticOk'),
    warn = hl('DiagnosticWarn'),
  }
end

-- Mark a line of the server in its text, after the location, so the
-- actions that read the path out of a line read it as before. The path of
-- *entry*, the result as data, says where the location starts.
local SERVER_MARK = '[server] '
local function mark_remote(line, entry)
  local head, rest
  local known = type(entry) == 'table' and type(entry.path) == 'string' and entry.path or nil
  if known and line:sub(1, #known + 1) == known .. ':' then
    head, rest = line:sub(#known + 2):match('^(%d+:%d+:)(.*)$')
    head = head and (known .. ':' .. head)
  end
  if not head then
    head, rest = line:match('^(.-:%d+:%d+:)(.*)$')
  end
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
-- The fourth holds for each line whether it is one of the server. The
-- fifth holds the words of the query that mark a hit. The sixth says why
-- the list is empty: `reasons`, one for each different text, and `typing`,
-- which is true while the query ends in a filter word half typed.
local function search_all(server, choice, text, opts, done)
  local wanted = (choice.use_local and 1 or 0) + (choice.use_remote and 1 or 0)
  local found = { here = {}, there = {} }
  local said = {}
  local entries = { here = {}, there = {} }
  -- Each server reads the same query, so the words of one serve for both.
  local words = {}
  local why = { here = {}, there = {} }
  -- A failure of a side, or a result of one that knows no such word, is
  -- an answer for the query as it is.
  local function half_typed()
    local typing = false
    for _, side in ipairs({ 'here', 'there' }) do
      typing = typing or why[side].typing == true
      if not why[side].typing and (said[side] or #found[side] > 0) then
        return false
      end
    end
    return typing
  end
  -- Name the side of a reason when the list says something of both sides.
  local function reasons()
    local here, there = why.here.nothing, why.there.nothing
    if here and there and here.text == there.text then
      return { here }
    end
    local both = (here or said.here) and (there or said.there)
    local listed = {}
    for _, side in ipairs({ { look.HERE, here }, { look.SERVER, there } }) do
      local name, nothing = side[1], side[2]
      if nothing then
        local text = both and name:sub(1, 1):upper() .. name:sub(2) .. ': ' .. nothing.text or nothing.text
        table.insert(listed, { text = text, step = nothing.step })
      end
    end
    return listed
  end
  local function answered()
    wanted = wanted - 1
    if wanted > 0 then
      return
    end
    local lines = {}
    local listed = {}
    local far = {}
    for _, side in ipairs({ 'here', 'there' }) do
      -- The entries belong to the lines only when there is one for each.
      local aligned = #entries[side] == #found[side]
      for index, line in ipairs(found[side]) do
        local entry = aligned and entries[side][index] or false
        table.insert(lines, side == 'there' and mark_remote(line, entry) or line)
        table.insert(listed, entry)
        table.insert(far, side == 'there')
      end
    end
    local notes = {}
    for _, side in ipairs({ 'here', 'there' }) do
      if said[side] then
        table.insert(notes, said[side])
      end
    end
    done(lines, notes, listed, far, words, { reasons = reasons(), typing = half_typed() })
  end
  if choice.use_local then
    server.search(text, opts, function(lines, note, listed, given, reason)
      found.here, said.here, entries.here, why.here = lines, note, listed or {}, reason or {}
      words = #words > 0 and words or given or {}
      answered()
    end)
  end
  if choice.use_remote then
    server.remote.search(text, opts, function(lines, note, listed, given, reason)
      found.there, said.there, entries.there, why.there = lines, note, listed or {}, reason or {}
      words = #words > 0 and words or given or {}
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

-- Return the file of this machine that shows *place*, with the line that
-- it opens at and the lines of the result: the file itself, or for a
-- result of a server the private copy that ish wrote. Return nil for a
-- result of a server with no copy yet.
local function file_of(place)
  if place.server then
    return place.copy
  end
  return { file = place.abs, line = place.line, first = place.first, last = place.last, credit = place.credit }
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
  local source = file_of(place)
  if not source then
    return 'the server sent no source'
  end
  local stat = vim.uv.fs_stat(source.file)
  if not stat then
    return 'the file is gone'
  end
  if stat.type ~= 'file' then
    return 'the name is no regular file'
  end
end

-- Return true when *place* needs a call to the server before it shows.
local function on_server(place)
  if not place.server or place.refused or is_uri(place.path) then
    return false
  end
  return not place.copy or vim.uv.fs_stat(place.copy.file) == nil
end

-- The most cells of a reason that a notice shows. A reason can hold the
-- text of a server.
local REASON_CELLS = 200

local function reason_of(text)
  return shorten((clean(text):gsub('%.%s*$', '')), REASON_CELLS)
end

-- The line of *credit*, as every front end of ish writes it. ish bounds
-- the text, so the line stays whole.
local function credit_line(credit)
  return 'Credit: ' .. clean(credit)
end

-- Ask for the source of *place*, a result of a server, and call *done*
-- with nothing when `place.copy` holds it, or with why when it does not.
-- ish on this machine reads the server, writes a private copy, and gives
-- its path. The rule of what the copy holds stays in ish. The client asks
-- for one result at a time, when a person previews or opens it. A failure
-- is not kept, so the next look asks again. With *look* true, the call is
-- for a preview: it waits its turn, and a later preview can drop it. A
-- dropped call never runs *done*.
local function resolve(place, done, look)
  if not on_server(place) then
    return done(place.refused)
  end
  local opener = require('utils.ish_server').opener
  local ask = look and opener.look or opener.want
  if place.request then
    table.insert(place.request.waiting, done)
    return ask(place.request)
  end
  place.copy = nil
  local arguments = { file = place.path, line = place.line }
  if place.ended and place.last >= place.line then
    arguments.last = place.last
  end
  if place.name and place.name ~= '' and place.name ~= '<anonymous>' then
    arguments.symbol = place.name
  end
  if place.query and place.query ~= '' then
    arguments.query = place.query
  end
  local request = { arguments = arguments, waiting = { done } }
  function request.dropped()
    place.request = nil
  end
  function request.answer(text, why)
    local ok, reply = pcall(vim.json.decode, text or '')
    if ok and type(reply) == 'table' and type(reply.file) == 'string' then
      local first = bounded(reply.first)
      place.copy = {
        file = reply.file,
        line = bounded(reply.line),
        first = first,
        last = math.max(first, bounded(reply.last)),
        note = type(reply.note) == 'string' and reply.note or '',
        credit = type(reply.credit) == 'string' and reply.credit or nil,
        document = reply.document == true,
        page = require('utils.ish_link').page_of(reply.page),
      }
      why = nil
    elseif why and why:find('Unknown tool', 1, true) then
      why = 'this ish cannot open a result of a server. Update ish on this machine'
    else
      why = why or 'the answer names no file'
    end
    place.request = nil
    for _, callback in ipairs(request.waiting) do
      callback(why)
    end
  end
  place.request = request
  ask(request)
end

-- The name that gives the filetype of *place*. The copy of a document of a
-- server, such as a PDF, holds plain text under a name that ends in `.txt`.
local function filetype_name(place)
  local copy = place.server and place.copy
  return copy and copy.document and copy.file or place.path
end

-- The most bytes that the preview reads.
local PREVIEW_BYTES = 1024 * 1024

-- Return the entry that the preview of fzf-lua shows for *place*, read in
-- the client: from the disk with a bound, and never through `expand`, a
-- shell, or an address. A place that cannot be read gives one line of why.
local function preview_of(place, failed)
  local function say(message)
    return { content = { { { message, 'Comment' } } }, do_not_cache = true }
  end
  if not place then
    return say('A note has no preview.')
  end
  local why = failed or unreadable(place)
  if why then
    return say('No preview: ' .. reason_of(why) .. '.')
  end
  local source = file_of(place)
  local lines, unread = require('utils.ish_link').read_lines(source.file, PREVIEW_BYTES)
  if not lines then
    return say('No preview: ' .. unread .. '.')
  end
  local note = source.note and source.note ~= '' and ('(%s) '):format(reason_of(source.note)) or ''
  local credit = source.credit and credit_line(source.credit) .. ' ' or ''
  local ok, filetype = pcall(vim.filetype.match, { filename = filetype_name(place), contents = lines })
  return {
    content = lines,
    filetype = ok and filetype or nil,
    line = source.first,
    col = 1,
    title = ' ' .. clean(place.path) .. ' ' .. note .. credit,
    -- The lines of the result. The previewer of the client marks them.
    ish_span = { first = source.first, last = source.last, words = place.words },
    ish_server = place.server,
    do_not_cache = true,
  }
end
_internal.preview_of = preview_of

-- Return what the preview shows for *entry*. The row of an empty field says
-- what to type, so the preview beside it stays empty.
local function preview_row(entry, failed)
  if entry:sub(-#HINT) == HINT then
    return { content = {}, do_not_cache = true }
  end
  return preview_of(place_of(entry), failed)
end

local function warn(message)
  vim.notify('ish: ' .. message, vim.log.levels.WARN)
end

-- Return the address of the web page that is the original of *place*, or nil.
-- The entry of the result names it, or else the reply of `open_source`.
local function page_of(place)
  return place.page or (place.server and place.copy and place.copy.page) or nil
end

-- Open the file of *place* in this window, or in a new split or tab, and
-- put the cursor on its line. `open_local` of `ish_link` does it, the one
-- function that every opener of the client shares. Return the buffer, or
-- nil with a notice of why not. *failed* is why the server gave no source.
local function open_one(place, how, failed)
  local why = failed or unreadable(place)
  local source = file_of(place)
  local buffer
  if not why then
    buffer, why = require('utils.ish_link').open_local(source.file, {
      line = source.line,
      how = how,
      copy = place.server,
      name = filetype_name(place),
    })
  end
  if why then
    warn(reason_of(why) .. ': ' .. placed(clean(place.path), nil, 60))
    return buffer
  end
  if source.note and source.note ~= '' then
    vim.notify('ish: ' .. reason_of(source.note))
  end
  -- A person sees the credit of a file here in the preview, and the copy
  -- of a file of a server opens with no other word on where it comes from.
  if place.server and source.credit then
    vim.notify('ish: ' .. credit_line(source.credit))
  end
  return buffer
end

-- The number of the last action that opens results. A later action ends an
-- earlier one that still waits for the server.
local last_action = 0
-- How long a source of a server takes before the client says that it waits.
local SLOW_MS = 1000

-- Hand each result of *entries* to *each*, in order, with why when the
-- server gave no source, and then call *finish*. The source of a result of
-- a server arrives later, and Neovim takes keys while it waits. A person
-- who goes on to other work keeps the window and the buffer as they are.
-- *read* gets the source of a place, and is `resolve` by default.
local function with_sources(entries, each, finish, read)
  read = read or resolve
  last_action = last_action + 1
  local action = last_action
  local places = {}
  for _, entry in ipairs(entries) do
    table.insert(places, place_of(entry))
  end
  local function here()
    return { vim.api.nvim_get_current_win(), vim.api.nvim_get_current_buf() }
  end
  local start = here()
  local told = false
  local function step(index)
    local place = places[index]
    if not place then
      return finish and finish()
    end
    local waited, answered = false, false
    read(place, function(why)
      answered = true
      if action ~= last_action then
        return
      end
      if waited and (not vim.deep_equal(start, here()) or vim.api.nvim_get_mode().mode:find('^[iR]')) then
        return warn('the source arrived after you went on. Open the result again')
      end
      each(place, why)
      start = here()
      step(index + 1)
    end)
    waited = true
    if not answered and not told then
      vim.defer_fn(function()
        if not answered and not told and action == last_action then
          told = true
          vim.notify('ish: reading the source from the server')
        end
      end, SLOW_MS)
    end
  end
  step(1)
end

-- Open each result of *entries* the way *how* says: `edit`, `split`,
-- `vsplit`, or `tabedit`. Mark the lines of each result that opened. A
-- result whose original is a web page opens that page in the browser, once
-- for each page, with no call to a server when the entry names the page.
local function open_places(entries, how)
  mark.clear()
  local browsed = {}
  with_sources(entries, function(place, why)
    local page = page_of(place)
    if page then
      if not browsed[page] then
        browsed[page] = true
        require('utils.ish_link').open_page(page)
      end
      return
    end
    local buffer = open_one(place, how, why)
    if buffer then
      local source = file_of(place)
      mark.place(buffer, source.first, source.last, place.words, place.server)
    end
  end, nil, function(place, done)
    if place.page then
      return done()
    end
    return resolve(place, done)
  end)
end

-- Put each result of *entries* in the quickfix list, or in the location
-- list of the window when *window* is true. The entry comes from the
-- table, so its text is the kind and the name. An entry of a server names
-- the buffer of its private copy, so no jump reads the file. One notice
-- counts the results that the server gave no source for.
local function to_list(entries, window)
  local items, failed, reason, note = {}, 0, nil, nil
  with_sources(entries, function(place, why)
    why = why or unreadable(place)
    local item = { lnum = place.line, col = place.column, text = place.text }
    if not why and place.server then
      local source = place.copy
      item.bufnr, why = require('utils.ish_link').copy_buffer(source.file, filetype_name(place))
      item.lnum = source.line
      note = note or (source.note ~= '' and source.note or nil)
    elseif not why then
      item.filename = place.abs
    end
    if not why then
      table.insert(items, item)
    elseif place.server then
      failed, reason = failed + 1, reason or why
    end
  end, function()
    if failed > 0 then
      warn(('%d of the results of the server did not open. %s'):format(failed, reason_of(reason)))
    end
    if note then
      vim.notify('ish: ' .. reason_of(note))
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
  end)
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
  -- The question needs no selection.
  local function ask()
    return {
      fn = function(_, o)
        local text = query_text(o and (o.last_query or o.query))
        require('utils.ish_ask').ask(text ~= '' and text or nil, { cwd = opts.cwd })
      end,
      desc = 'ask',
    }
  end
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
    -- A copy keeps the list open.
    ['ctrl-y'] = vim.tbl_extend('force', only_results(copy_places, 'copy place'), { exec_silent = true }),
    ['ctrl-l'] = ask(),
    ['alt-enter'] = ask(),
  }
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

-- Return *state* with no word of a refresh, for a header that stops asking.
local function unsaid(state)
  return { chunks = state.chunks }
end

-- Tell *header* what *asked* says of the index of *path*. While the answer
-- says that it refreshes and the window of the list is open, ask again.
local function ask_state(header, asked, path)
  local shown, waited = header.shown(), 0
  local function ask()
    asked.status(path, function(state)
      if header.shown() ~= shown then
        return
      end
      local again = shown and state.refreshing
      if again and waited >= WATCH_LIMIT_MS then
        again, state = false, unsaid(state)
      end
      header.know(state)
      if again then
        waited = waited + WATCH_MS
        vim.defer_fn(function()
          if header.shown() == shown then
            ask()
          end
        end, WATCH_MS)
      end
    end)
  end
  ask()
end

-- Follow a refresh until it finishes, publishing what it is doing.
--
-- The index is brought up to date when the picker opens, not on every
-- keystroke, and the results improve while it runs. Say so: a picker
-- that quietly answers from yesterday's index is worse than a slow one.
-- *said* gets each answer of the server.
local function watch(server, path, said)
  local timer = vim.uv.new_timer()
  local waited, told, heard = 0, false, {}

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
      if said and heard.refreshing then
        said(unsaid(heard))
      end
      return finish(false)
    end
    server.status(path, function(state)
      -- An answer can arrive after the end of the watch. No later answer
      -- would take away what it shows.
      if timer:is_closing() then
        return
      end
      heard = state
      if said then
        said(state)
      end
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
-- written into a bind can end the action and add another. The file that
-- `NVIM_ISH_HEADER_FILE` names holds the header as it is now, in two lines,
-- and may hold choices below them. The file that `NVIM_ISH_TAB_FILE` names
-- gets the query of the last Tab and its choices, so that the client can keep
-- them in the header. The names do not start with `ISH_`, which ish reads as
-- the name of an option.
local COMPLETE_BIND = 'transform-query(ish-complete {q} "$NVIM_ISH_COMPLETE_DIR")'
  .. '+transform-header(printf \'%s\\n\' {q} > "$NVIM_ISH_TAB_FILE"; '
  .. 'head -n 2 "$NVIM_ISH_HEADER_FILE" 2>/dev/null || printf \'%s\\n\' "$NVIM_ISH_HEADER"; '
  .. 'ish-complete --candidates {q} "$NVIM_ISH_COMPLETE_DIR" | tee -a "$NVIM_ISH_TAB_FILE")'

local function complete_bind()
  return COMPLETE_BIND
end

-- What a machine with no fzf-lua is told.
local NO_FZF = 'ish: the list needs the plugin fzf-lua, which is not on the runtime path'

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
    vim.notify(NO_FZF, vim.log.levels.ERROR)
    return
  end
  local server = require('utils.ish_server')

  -- Choose this tree, the server, or both, before the picker opens. With
  -- no index and no server, the choice asks before it builds an index.
  server.choose_aloud(opts.cwd, opts.source, function(choice)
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

-- Mark the lines of *span*, `{ first, last, words }`, in the preview *buffer*
-- as an opened result marks them, and take any earlier mark away. With
-- *server* true, the result is one of a server. No line gets a background.
local function draw_match(buffer, span, server)
  if not buffer or not vim.api.nvim_buf_is_valid(buffer) then
    return
  end
  vim.api.nvim_buf_clear_namespace(buffer, PREVIEW_NS, 0, -1)
  if not span then
    return
  end
  for index, line in ipairs(vim.api.nvim_buf_get_lines(buffer, span.first - 1, span.last, false)) do
    vim.api.nvim_buf_set_extmark(buffer, PREVIEW_NS, span.first + index - 2, 0, {
      number_hl_group = mark.group(line, span.words, server),
    })
  end
end
_internal.draw_match = draw_match
_internal.preview_namespace = PREVIEW_NS

-- How long a result of a server stays selected before the preview asks for
-- its source. A person who runs down the list asks for nothing on the way.
local REST_MS = 120
local READING = 'Reading the source from the server...'

-- Return the previewer class of the list, from the module *builtin* of
-- fzf-lua. It reads nothing through fzf-lua: the entry comes from
-- `preview_of`, from the table of places. fzf-lua only draws it. The
-- source of a result of a server arrives later. The preview shows one line
-- at once, asks when the selection rests, and draws again on the answer.
local function list_previewer(builtin)
  local Class = builtin.buffer_or_file:extend()
  function Class:parse_entry(entry)
    -- Each preview ends the wait of the one before it, so a late answer for
    -- a row that is no longer selected draws nothing.
    local turn = {}
    self.ish_turn = turn
    local place = place_of(entry)
    local failed = self.ish_failed
    self.ish_failed = nil
    failed = failed and failed.entry == entry and failed.why or nil
    if not place or failed or not on_server(place) then
      return preview_row(entry, failed)
    end
    local function selected()
      return self.ish_turn == turn and self.last_entry == entry
    end
    vim.defer_fn(function()
      if not selected() then
        return
      end
      resolve(place, function(why)
        if selected() then
          self.ish_failed = why and { entry = entry, why = why }
          self:display_entry(entry)
        end
      end, true)
    end, REST_MS)
    return { content = { { { READING, 'Comment' } } }, do_not_cache = true }
  end
  -- fzf-lua draws the lines, and the client then marks the lines of the
  -- result in its own namespace, which fzf-lua never clears.
  function Class:preview_buf_post(entry, min_winopts)
    Class.super.preview_buf_post(self, entry, min_winopts)
    draw_match(self.preview_bufnr, entry.ish_span, entry.ish_server)
    -- The number column carries the mark, so the preview shows it.
    local window = self.win and self.win.preview_winid
    if window and vim.api.nvim_win_is_valid(window) then
      vim.wo[window].number = true
    end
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

-- Write why a search shows no result: each of *reasons* with the step that
-- helps, then each of *notes*. With none of them, as from an older server,
-- write that nothing matches *text*. An empty list looks like a search that
-- did not run.
local function write_nothing(write_line, text, notes, reasons)
  if #notes == 0 and #(reasons or {}) == 0 then
    reasons = { { text = ('No results for %s.'):format(text), step = '' } }
  end
  for _, reason in ipairs(reasons or {}) do
    write_note(write_line, reason.text)
    if reason.step ~= '' then
      write_note(write_line, reason.step)
    end
  end
  for _, note in ipairs(notes) do
    write_note(write_line, note)
  end
end

-- Run ish itself, for when the server cannot be reached, in the folder
-- of the search with an argument list. Lay the lines out on the main
-- loop, where a row can use the functions of the editor. A run that
-- fails with no result says why in the list.
local function run_ish(text, opts, paint, write_line, write)
  local started, err = pcall(vim.system, argv(text, opts), { text = true, cwd = opts.cwd }, vim.schedule_wrap(function(result)
    local lines = {}
    -- A name with a line break splits into two lines. The line that
    -- follows a line with no place is the end of such a name.
    local broken = false
    for line in (result.stdout or ''):gmatch('[^\n]+') do
      if not line:find(':%d+:%d+:') then
        broken = true
      elseif broken then
        broken = false
      else
        table.insert(lines, line)
      end
    end
    local rows = rows_of(lines, {}, {}, paint, { relative = true })
    vim.tbl_map(write_line, rows)
    if #rows == 0 then
      local said = vim.trim(result.stderr or '')
      write_nothing(write_line, text, result.code ~= 0
        and { said ~= '' and said:match('[^\n]*$') or ('ish stopped with code %d'):format(result.code) } or {})
    end
    write(nil)
  end))
  if not started then
    write_note(write_line, tostring(err))
    write(nil)
  end
end
_internal.run_ish = run_ish

-- The list that opened last: `id`, `choice`, `opts`, and its `query`.
local last = nil

-- Open the picker on the servers that *choice* names.
function M._pick(server, choice, opts)
  local paint, taken = painters(), look.taken()
  local header = look.follow(choice, paint, taken)
  local follow = nil
  -- Look for changes now, once, rather than on every keystroke. The
  -- search runs against whatever is already stored and improves as the
  -- refresh lands. Only this tree is refreshed: a remote server has its
  -- own daemon.
  if choice.use_local and server.ensure() then
    server.refresh(opts.cwd)
    follow = watch(server, opts.cwd, header.know)
  end

  local tell = noter()
  local list = new_list(opts.cwd)
  last = { id = list.id, choice = choice, opts = opts, query = opts.query }
  local this = last
  local actions = {}
  for key, action in pairs(list_actions(opts)) do
    actions[key] = not taken[key] and action or nil
  end
  local copy = actions['ctrl-y'] and actions['ctrl-y'].fn
  if copy then
    actions['ctrl-y'].fn = only_results(function(kept, o)
      copy(kept, o)
      header.say(function(cells)
        local place = place_of(kept[1])
        return 'copied ' .. (#kept > 1 and #kept .. ' places' or placed(clean(place.path), place.line, cells - #'copied '))
      end)
    end).fn
  end
  local own = look.options(choice, ('ish%s❯ '):format(opts.scope and ' ' .. opts.scope or ''))
  -- Tab finishes a filter word the way a shell does, and names the
  -- choices when it cannot finish one. The values are not guessable:
  -- `lang:` takes a parser name or an alias, `under:` takes a path.
  -- With Tab taken, shift-Tab marks a row and goes to the next one.
  local binds = {}
  for key, bind in pairs({ ['tab'] = complete_bind(), ['shift-tab'] = 'toggle+down', [look.HEADER_KEY] = look.HEADER_BIND }) do
    binds[key] = not taken[key] and bind or nil
  end
  -- fzf clears its list for each query. So the client keeps the rows that
  -- the list shows, and writes them again while a filter word is half typed.
  local shown = {}
  local function show(text, rows, write_line, write)
    -- An answer for an older query draws nothing that a person sees.
    if this.query == text then
      shown = rows
    end
    vim.tbl_map(write_line, rows)
    write(nil)
  end
  local fzf = require('fzf-lua')
  fzf.fzf_live(function(query)
    local text = query_text(query)
    this.query = text
    header.typed(text)
    if text == '' then
      return function(write_line, write)
        show(text, { paint.quiet(PLACEHOLDER) .. HINT }, write_line, write)
      end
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
      search_all(server, choice, text, opts, function(lines, notes, listed, far, words, why)
        tell(notes)
        if why.typing and #shown > 0 then
          return show(text, shown, write_line, write)
        end
        local rows = rows_of(lines, listed, far, paint, { query = text, words = words })
        if #rows == 0 then
          write_nothing(function(line) table.insert(rows, line) end, text, notes, why.reasons)
        end
        show(text, rows, write_line, write)
      end)
    end
  end, {
    prompt = opts.prompt or own.prompt,
    query = opts.query,
    header = header.text,
    -- `M.resume` finds the list by this number.
    ish_list = list.id,
    previewer = {
      _ctor = function()
        return list_previewer(require('fzf-lua.previewer.builtin'))
      end,
    },
    actions = actions,
    fzf_colors = own.fzf_colors,
    hls = own.hls,
    winopts = {
      preview = own.preview,
      -- The shell of fzf reads the folder in the bind of Tab. Each time the
      -- window opens sets it, and a list that fzf-lua resumes opens its
      -- window again.
      on_create = function(event)
        vim.env.NVIM_ISH_COMPLETE_DIR = opts.cwd
        header.open(event)
        if event and event.bufnr then
          if not taken.f1 then
            vim.keymap.set('t', '<F1>', function() look.show_keys(taken) end, { buffer = event.bufnr, nowait = true, desc = 'Show the keys' })
          end
          -- The watch of a refresh tells the state of a new list. Any other
          -- list asks for itself.
          local asked = choice.use_local and server or server.remote
          if follow then
            follow = nil
          elseif not (choice.use_local and choice.use_remote) then
            ask_state(header, asked, choice.use_local and opts.cwd or nil)
          end
        end
        look.hook('on_create')(event)
      end,
      on_close = function()
        vim.env.NVIM_ISH_COMPLETE_DIR = nil
        header.close()
        look.hook('on_close')()
      end,
    },
    -- Several rows can be marked, and Enter sends them to the quickfix list.
    fzf_opts = vim.tbl_extend('force', own.fzf_opts, { ['--delimiter'] = '\\t', ['--with-nth'] = '1', ['--multi'] = true }),
    -- fzf-lua shows a help of its own on F1.
    keymap = { fzf = binds, builtin = not taken.f1 and { ['<F1>'] = false } or nil },
  })
end

--- Open the last list again, with its query. fzf-lua keeps the list until
--- another list of fzf-lua opens. After that, the client searches again.
function M.resume()
  local ok, fzf = pcall(require, 'fzf-lua')
  if not ok then
    vim.notify(NO_FZF, vim.log.levels.ERROR)
    return
  end
  if not last then
    vim.notify('ish: no list to open again. ":Ish search" opens one.', vim.log.levels.WARN)
    return
  end
  local found, config = pcall(require, 'fzf-lua.config')
  local held = found and type(config) == 'table' and config.__resume_data
  if held and held.opts and held.opts.ish_list == last.id and fzf.resume then
    return fzf.resume()
  end
  return M._pick(require('utils.ish_server'), last.choice, vim.tbl_extend('force', last.opts, { query = last.query }))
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
--- is the way to build one after a no, and a save refreshes the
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
  opts = vim.tbl_extend('force', opts or {}, { lang = languages, scope = table.concat(languages, ',') })
  return M.search(opts)
end

--- Search only the kinds given: code, doc, test, or config.
function M.search_type(types, opts)
  opts = vim.tbl_extend('force', opts or {}, { type = types, scope = table.concat(types, ',') })
  return M.search(opts)
end

--- Search below the current file's directory.
function M.search_here(opts)
  local dir = vim.fs.dirname(vim.api.nvim_buf_get_name(0))
  opts = vim.tbl_extend('force', opts or {}, { cwd = dir ~= '' and dir or nil, scope = 'here' })
  return M.search(opts)
end

-- Ask for a refresh after a save. The next round of the ish daemon comes
-- up to `refresh_seconds` later, and the editor is the one place that
-- knows of the save. Only a tree somebody has searched has a server, so a save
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
_internal.rows_of = rows_of
_internal.parse_result = parse_result
_internal.painters = painters
_internal.new_list = new_list
_internal.place_of = place_of
_internal.unreadable = unreadable
_internal.resolve = resolve
_internal.open_one = open_one
_internal.open_places = open_places
_internal.to_list = to_list
_internal.copy_places = copy_places
_internal.list_actions = list_actions
_internal.header_of = look.header
_internal.watch = watch
_internal.complete_bind = complete_bind
_internal.mark_remote = mark_remote
_internal.search_all = search_all
_internal.noter = noter
_internal.clean = clean
_internal.write_note = write_note
_internal.preview_row = preview_row
M._internal = _internal

return M
