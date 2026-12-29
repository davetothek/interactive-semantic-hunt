-- lua/utils/ish_mark.lua
-- Mark the lines of a result that opened in a buffer.
--
-- One extmark on each line of the result, from its first line to its
-- last, highlights its line number. The weight and the color of a number
-- each say one thing. Bold says that the line is in the result. The accent of
-- the side says that the line holds a word of the query. No line gets a
-- background, and no sign. The mark stays until the next result opens, the
-- buffer is wiped, or `clear()` runs. An extmark in the namespace `ish`
-- moves with the text and leaves no state in the file. Each mark hides when
-- its own line is deleted, so the marks that stay are the lines of the
-- result that stay. A mark of one line, with no range and `invalidate`,
-- hides the same way on Neovim 0.10 and later.

local M = {}

M.ns = vim.api.nvim_create_namespace('ish')

-- The accent of each side, for a light and a dark background, with the
-- nearest color of a terminal of 256 colors. They are `primary` and
-- `secondary` of the palettes Paper and Ink in `interfaces/palettes.py`. A test
-- compares the two.
local ACCENTS = {
  IshLocal = { light = { '#b4460a', 130 }, dark = { '#f0894a', 209 } },
  IshServer = { light = { '#0b6e7f', 24 }, dark = { '#4fb8c9', 74 } },
}

-- The groups that take the text color of another group, and whether each is
-- bold. An accent comes before the groups that take its color.
local BORROWED = {
  { 'IshMatchNumber', 'Normal', true },
  { 'IshHitNumber', 'IshLocal', true },
  { 'IshServerHitNumber', 'IshServer', true },
  { 'IshKey', 'IshLocal', true },
  { 'IshQuiet', 'Comment', false },
  { 'IshTrack', 'NonText', false },
}

-- What the client set for each group. A group that holds something else
-- belongs to the color scheme or to the user.
local ours = {}

-- Define the group *name* as a default, unless somebody else defined it.
-- Neovim keeps the first default of a group, so a new color needs an empty
-- group first.
local function define(name, value)
  local held = vim.api.nvim_get_hl(0, { name = name })
  held.default = nil
  if not vim.tbl_isempty(held) then
    if not vim.deep_equal(held, ours[name]) then
      return
    end
    vim.api.nvim_set_hl(0, name, {})
  end
  vim.api.nvim_set_hl(0, name, vim.tbl_extend('force', value, { default = true }))
  ours[name] = vim.api.nvim_get_hl(0, { name = name })
  ours[name].default = nil
end

--- Define each highlight group as a default, in the colors that fit the
--- background now. A color scheme that sets a group, or a user who did,
--- keeps it.
function M.highlights()
  for name, accent in pairs(ACCENTS) do
    local color = accent[vim.o.background]
    define(name, { fg = color[1], ctermfg = color[2] })
  end
  for _, group in ipairs(BORROWED) do
    local name, source, bold = unpack(group)
    local color = vim.api.nvim_get_hl(0, { name = source, link = false })
    define(name, { fg = color.fg, ctermfg = color.ctermfg, bold = bold, cterm = { bold = bold } })
  end
end

M.highlights()
do
  local group = vim.api.nvim_create_augroup('IshHighlights', { clear = true })
  -- A color scheme clears the groups it does not name, so define them again.
  vim.api.nvim_create_autocmd('ColorScheme', { group = group, callback = M.highlights })
  -- With no color scheme, a new background gives no such event.
  vim.api.nvim_create_autocmd('OptionSet', { group = group, pattern = 'background', callback = M.highlights })
end

-- The buffers that hold a mark.
local marked = {}

--- Remove every mark of ish, in every buffer.
function M.clear()
  for buffer in pairs(marked) do
    if vim.api.nvim_buf_is_valid(buffer) then
      vim.api.nvim_buf_clear_namespace(buffer, M.ns, 0, -1)
    end
  end
  marked = {}
end

-- Whether a word can start at byte *at* of *text*: after a character that
-- is no letter and no digit. An underscore starts a word too.
local function starts(text, at)
  if at == 1 then
    return true
  end
  local from = at - 1
  if text:byte(from) < 0x80 then
    return not text:sub(from, from):match('%w')
  end
  while from > 1 and text:byte(from) >= 0x80 and text:byte(from) < 0xC0 do
    from = from - 1
  end
  -- 0 is a space, 1 a punctuation mark, and 3 an emoji.
  local class = vim.fn.charclass(text:sub(from, at - 1))
  return class < 2 or class == 3
end

--- Return whether *line* holds one of *words* at the start of a word. Case
--- does not count. *words* come from `_meta.words` of `search_code`, so
--- the server decides which words of a query count.
function M.hit(line, words)
  local text = vim.fn.tolower(line)
  for _, word in ipairs(words or {}) do
    local at = text:find(word, 1, true)
    while at do
      if starts(text, at) then
        return true
      end
      at = text:find(word, at + 1, true)
    end
  end
  return false
end

--- Return the group of the number of *line*, a line of a result of a search
--- for *words*. With *server* true, the result is one of a server.
function M.group(line, words, server)
  if not M.hit(line, words) then
    return 'IshMatchNumber'
  end
  return server and 'IshServerHitNumber' or 'IshHitNumber'
end

--- Mark lines *first* to *last* of *buffer*, 1-based and inclusive, the
--- result of a search for *words*. With *server* true, a hit has the accent of
--- a server. A range outside the buffer is cut to it.
--- Return the number of lines marked, 0 when the range is empty or the
--- buffer is not loaded. An earlier mark stays, so call `clear()` first.
function M.place(buffer, first, last, words, server)
  if not vim.api.nvim_buf_is_loaded(buffer) then
    return 0
  end
  local count = vim.api.nvim_buf_line_count(buffer)
  first = math.max(math.floor(tonumber(first) or 1), 1)
  last = math.min(math.floor(tonumber(last) or first), count)
  if first > count or last < first then
    return 0
  end
  for index, line in ipairs(vim.api.nvim_buf_get_lines(buffer, first - 1, last, false)) do
    vim.api.nvim_buf_set_extmark(buffer, M.ns, first + index - 2, 0, {
      number_hl_group = M.group(line, words, server),
      invalidate = true,
      undo_restore = false,
    })
  end
  marked[buffer] = true
  return last - first + 1
end

-- The absolute form of *path*, as a buffer name spells it.
local function absolute(path, cwd)
  local joined = path
  if not path:match('^/') and not path:match('^%a:[/\\]') then
    joined = (cwd or vim.uv.cwd()) .. '/' .. path
  end
  return vim.fs.normalize(vim.uv.fs_realpath(joined) or joined)
end

--- Return the loaded buffer that holds *path*, read from *cwd* when it
--- is relative, or nil. The names compare as text, so no character of a
--- file name acts as a pattern.
function M.buffer_of(path, cwd)
  local want = absolute(path, cwd)
  for _, buffer in ipairs(vim.api.nvim_list_bufs()) do
    if vim.api.nvim_buf_is_loaded(buffer) then
      local name = vim.api.nvim_buf_get_name(buffer)
      if name ~= '' and absolute(name) == want then
        return buffer
      end
    end
  end
end

--- Clear the earlier mark, then mark lines *first* to *last* of the
--- buffer that holds *path*. Do nothing when no loaded buffer holds it,
--- as when the result went to the quickfix list. Return the buffer, or nil.
function M.here(path, cwd, first, last)
  local buffer = M.buffer_of(path, cwd)
  M.clear()
  if buffer and M.place(buffer, first, last) > 0 then
    return buffer
  end
end

--- Read the first and the last line of one entry of `_meta.entries` of
--- `search_code`, as { first, last }. An entry with no lines, such as a
--- page or a slide, has no span. An entry whose lines are no lines, such
--- as a negative first line, has none either, and so has anything that is
--- not an entry.
function M.span(entry)
  local place = type(entry) == 'table' and entry.location
  if type(place) == 'table' and place.kind == 'lines' and type(place.start) == 'number'
    and type(place['end']) == 'number' and place.start >= 1 and place['end'] >= place.start
  then
    return { first = math.floor(place.start), last = math.floor(place['end']) }
  end
end

return M
