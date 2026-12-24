-- lua/utils/ish_mark.lua
-- Mark the lines of a result that opened in a buffer.
--
-- One sign in the sign column and one line highlight cover each line of
-- the result, from its first line to its last. The mark stays until the
-- next result opens, the buffer is wiped, or `clear()` runs. Extmarks in
-- the namespace `ish` hold it, so they move with the text and leave no
-- state in the file.
--
-- The highlight groups link to groups of the color scheme, so a theme
-- stays in charge. Each definition is a default, so a user wins.

local M = {}

M.ns = vim.api.nvim_create_namespace('ish')

-- The text of the sign. One cell, so it fits any `signcolumn` width.
M.sign = '▎'

-- The most lines one mark covers. A chunk that the size cap split is far
-- below it, and a runaway range must not make thousands of extmarks.
M.max_lines = 2000

-- The groups and the groups they link to.
local GROUPS = {
  IshMatch = 'Visual',
  IshMatchSign = 'DiagnosticSignWarn',
  IshLocal = 'DiagnosticOk',
  IshServer = 'DiagnosticInfo',
}

--- Define each highlight group as a default link. A color scheme that
--- sets a group, or a user who did, keeps it.
function M.highlights()
  for name, target in pairs(GROUPS) do
    vim.api.nvim_set_hl(0, name, { link = target, default = true })
  end
end

M.highlights()
-- A color scheme clears the groups it does not name, so define them again.
vim.api.nvim_create_autocmd('ColorScheme', {
  group = vim.api.nvim_create_augroup('IshHighlights', { clear = true }),
  callback = M.highlights,
})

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

--- Mark lines *first* to *last* of *buffer*, 1-based and inclusive. A
--- range outside the buffer is cut to it. Return the number of lines
--- marked, 0 when the range is empty or the buffer is not loaded.
--- Place no mark of an earlier result: call `clear()` first.
function M.place(buffer, first, last)
  if not vim.api.nvim_buf_is_loaded(buffer) then
    return 0
  end
  local count = vim.api.nvim_buf_line_count(buffer)
  first = math.max(math.floor(tonumber(first) or 1), 1)
  last = math.min(math.floor(tonumber(last) or first), count, first + M.max_lines - 1)
  if first > count or last < first then
    return 0
  end
  for line = first, last do
    vim.api.nvim_buf_set_extmark(buffer, M.ns, line - 1, 0, {
      sign_text = M.sign,
      sign_hl_group = 'IshMatchSign',
      line_hl_group = 'IshMatch',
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

--- Read `_meta.entries` of `search_code` into a table that gives the
--- first and the last line of a result by its place, `path:line`. An
--- entry with no lines, such as a page or a slide, has no range and is
--- left out. Anything that is not an entry is left out too.
function M.ranges(entries)
  local found = {}
  for _, entry in ipairs(type(entries) == 'table' and entries or {}) do
    local place = type(entry) == 'table' and entry.location
    if type(entry) == 'table' and type(entry.path) == 'string' and type(place) == 'table'
      and place.kind == 'lines' and type(place.start) == 'number' and type(place['end']) == 'number'
    then
      found[('%s:%d'):format(entry.path, place.start)] = { first = place.start, last = place['end'] }
    end
  end
  return found
end

return M
