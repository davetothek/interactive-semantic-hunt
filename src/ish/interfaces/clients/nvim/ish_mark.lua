-- lua/utils/ish_mark.lua
-- Mark the lines of a result that opened in a buffer.
--
-- One extmark on each line of the result, from its first line to its
-- last, holds a sign in the sign column and a line highlight. The mark
-- stays until the next result opens, the buffer is wiped, or `clear()`
-- runs. An extmark in the namespace `ish` moves with the text and leaves
-- no state in the file. Each mark hides when its own line is deleted, so
-- the marks that stay are the lines of the result that stay. A mark of
-- one line, with no range and `invalidate`, hides the same way on
-- Neovim 0.10 and later.

local M = {}

M.ns = vim.api.nvim_create_namespace('ish')

-- The text of the sign. One cell, so it fits any `signcolumn` width.
M.sign = '▎'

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
  last = math.min(math.floor(tonumber(last) or first), count)
  if first > count or last < first then
    return 0
  end
  for line = first, last do
    vim.api.nvim_buf_set_extmark(buffer, M.ns, line - 1, 0, {
      sign_text = M.sign,
      sign_hl_group = 'IshMatchSign',
      line_hl_group = 'IshMatch',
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
