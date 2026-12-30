-- Open the link under the cursor in a buffer, at the lines it names.
--
-- An answer of `ish ask` lists each source as a link with its lines in
-- the fragment, such as `file:///src/app.py#L12-27`, or with `link_base`
-- set on the server, `https://docs.example.com/tree/app.py#L12-27`. The
-- prose cites a source with a marker such as `[^1]`, and the opener
-- follows a marker to its source.
--
-- A file link opens a regular file of this machine, and nothing else.
-- `open_local` is the one function that opens a name that a link, a model,
-- or a server gave. It refuses an address, such as `term://` or `man://`,
-- which Neovim opens in its own way, a name with a NUL, and a name that
-- is no regular file. It opens through `bufadd` and `nvim_win_set_buf`,
-- so no character of a name is a command. A private copy of a source of a
-- server is a text, which opens in a buffer that takes no change. For any
-- other file the suffix decides whether the system opener gets it: only a
-- document that is not text, such as
-- a PDF, a deck, or a workbook, goes there. A place in the fragment, such
-- as `page=4`, never sends another kind of file to the opener.
--
-- An http or https link is read with curl into a buffer named after the
-- link, so the filetype and the jump work as for a file on disk, and `:w`
-- keeps a copy. With a place that names a document, the browser gets it.
-- A link with the title "web page" is a source whose original is that page.
-- `open_page` gives it to the browser, and is the one function that does.
-- curl reads ~/.netrc, so a tree behind basic authentication needs one
-- line there. Any other scheme goes to the system opener.
--
-- A tree behind the bearer token of the server gets `ISH_MCP_TOKEN` in an
-- Authorization header. The token goes only to the origin of `ISH_REMOTE`
-- and to the origins in `token_origins`, so a link to any other host
-- never sees it. curl reads the header from stdin, so the token is not
-- on its command line.
--
-- The fetch runs in the background. Neovim keeps drawing while it waits,
-- and the buffer opens when the text arrives. Only a failure is reported
-- through vim.notify: with `cmdheight = 0` a message draws over the
-- statusline, so a fetch that works says nothing.
--
-- `follow()` is the opener for `gf`. It leaves the name of a file, and a
-- line with no link, to the built-in command.
--
--   vim.keymap.set('n', 'gf', function() require('utils.ish_link').follow() end,
--     { desc = 'Open the ish link, or the file under the cursor' })

local M = {}

-- Origins besides the one of `ISH_REMOTE` that get the token, such as
-- { "https://docs.example.com" }.
M.token_origins = {}

local URL = "%a[%w+.-]*://[^%s%)%]>\"'`]+"

-- What follows the address of a link to a web page. `format.py` of ish writes
-- this title, and `PAGE_TITLE` there names it.
local PAGE_TITLE = ' "web page")'

-- Return the next link of *line* from *from*, whether its title says that it
-- is a web page, and where the link starts and stops. Return nil for none.
local function next_link(line, from)
  local start, stop = line:find(URL, from)
  if not start then
    return nil
  end
  return line:sub(start, stop), line:sub(stop + 1, stop + #PAGE_TITLE) == PAGE_TITLE, start, stop
end

-- Return the marker of a source, such as `1` for `[^1]`, when the cursor
-- is on one in *line*.
local function marker_at(line, column)
  local from = 1
  while true do
    local start, stop, label = line:find("%[%^([^%]]+)%]", from)
    if not start then
      return nil
    end
    if column >= start and column <= stop then
      return label
    end
    from = stop + 1
  end
end

-- Return the link of the source that *label* marks in the current buffer, as
-- `next_link` gives it.
local function source_of(label)
  local head = "[^" .. label .. "]:"
  for _, line in ipairs(vim.api.nvim_buf_get_lines(0, 0, -1, false)) do
    if vim.startswith(line, head) then
      return next_link(line, 1)
    end
  end
  return nil
end

-- Return the link of the source that the indented line at *row* describes.
-- An answer puts the kind and the directory of a source on indented lines
-- below its link, so the link is on the first line above that starts at
-- the margin.
local function source_above(row)
  for above = row - 1, 1, -1 do
    local line = vim.api.nvim_buf_get_lines(0, above - 1, above, false)[1]
    if not line:match("^%s+%S") then
      return next_link(line, 1)
    end
  end
  return nil
end

-- Return the link the cursor points at, or nil, and whether it is the link of
-- a web page. In order: the link under
-- the cursor, the source of the marker under the cursor, the first link
-- on the line, and the source that an indented line describes. The cursor
-- often sits on the label of a Markdown link or on a marker in the prose,
-- not on the target.
local function link_at_cursor()
  local line = vim.api.nvim_get_current_line()
  local row, column = unpack(vim.api.nvim_win_get_cursor(0))
  column = column + 1
  local first, first_is_page
  local from = 1
  while true do
    local found, page, start, stop = next_link(line, from)
    if not found then
      break
    end
    if column >= start and column <= stop then
      return found, page
    end
    if not first then
      first, first_is_page = found, page
    end
    from = stop + 1
  end
  local label = marker_at(line, column)
  if label then
    local marked, page = source_of(label)
    if marked then
      return marked, page
    end
  end
  if first then
    return first, first_is_page
  end
  if line:match("^%s+%S") then
    local above, page = source_above(row)
    return above, page
  end
  return nil
end

local function decode(text)
  return (text:gsub("%%(%x%x)", function(hex)
    return string.char(tonumber(hex, 16))
  end))
end

-- Return the link without its fragment, the first line the fragment
-- names, or nil when it names no line, and whether the fragment names a
-- document: a fragment that is there and names no line.
local function split(link)
  local base, fragment = link:match("^([^#]*)#?(.*)$")
  local line = tonumber(fragment:match("^L(%d+)"))
  return base, line, fragment ~= "" and not line
end

local function origin(link)
  return link:lower():match("^(https?://[^/?#]+)")
end

-- Return the token when *base* is on an origin that may receive it.
local function token_for(base)
  local token = vim.env.ISH_MCP_TOKEN
  if not token or token == "" then
    return nil
  end
  local wanted = origin(base)
  local allowed = vim.list_extend({ vim.env.ISH_REMOTE or "" }, M.token_origins)
  for _, candidate in ipairs(allowed) do
    if wanted and origin(candidate) == wanted then
      return token
    end
  end
  return nil
end

-- The rows that stay in view above the first line of a result.
local ABOVE = 3

local function press(keys)
  vim.cmd.normal({ args = { keys }, bang = true })
end

-- Put the cursor on *line* of this window, a few lines below the top, so the
-- result shows from its first line. The end of a file leaves no empty rows. A
-- closed fold at the line opens.
local function reveal(line)
  local last = vim.api.nvim_buf_line_count(0)
  local here = { scope = "local", win = 0 }
  local margin = vim.api.nvim_get_option_value("scrolloff", here)
  line = math.max(1, math.min(math.floor(tonumber(line) or 1), last))
  pcall(vim.api.nvim_win_set_cursor, 0, { line, 0 })
  press("zv")
  -- `zt` keeps `scrolloff` rows above the cursor.
  vim.api.nvim_set_option_value("scrolloff", ABOVE, here)
  press("zt")
  local view = vim.fn.winsaveview()
  -- Neovim measures the last screen of the file, so a fold and a line that
  -- wraps count as the rows they take.
  pcall(vim.api.nvim_win_set_cursor, 0, { last, 0 })
  press("zb")
  local lowest = vim.fn.line("w0")
  if view.topline > lowest then
    view.topline, view.topfill, view.skipcol = lowest, 0, 0
  end
  vim.fn.winrestview(view)
  vim.api.nvim_set_option_value("scrolloff", margin, here)
end

local function show(base, line, text)
  local buffer = vim.fn.bufnr(base)
  if buffer == -1 then
    buffer = vim.api.nvim_create_buf(true, false)
    vim.api.nvim_buf_set_name(buffer, base)
  end
  local lines = vim.split(text, "\n", { plain = true })
  if lines[#lines] == "" then
    table.remove(lines)
  end
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, lines)
  vim.bo[buffer].buftype = "nofile"
  vim.bo[buffer].modified = false
  local name = decode(base:match("([^/]+)$") or "")
  local filetype = vim.filetype.match({ filename = name, buf = buffer })
  if filetype then
    vim.bo[buffer].filetype = filetype
  end
  vim.api.nvim_set_current_buf(buffer)
  if line then
    reveal(line)
  end
end

--- Return the link the cursor points at, or nil when it points at none.
--- A mapping that shares its key uses this to decide what the key does.
--- The second value says whether the link is the one of a web page, which
--- `open` takes too.
function M.link()
  local link, page = link_at_cursor()
  return link, page
end

--- Return *address* when it is the address of a web page, or nil.
function M.page_of(address)
  if type(address) == "string" and address:match("^https?://[^%s%c/][^%s%c]*$") then
    return address
  end
  return nil
end

-- Whether a browser of this machine can show a page to the person. On Linux, a
-- program finds the screen through `DISPLAY` or `WAYLAND_DISPLAY`. On macOS and
-- Windows, a session over ssh would open the page on a screen far from the
-- person. `has_desktop()` of `editor.py` holds the same rule but for WSL. There,
-- `vim.ui.open` can find `wslview` or `explorer.exe`, which open a page on the
-- screen of Windows. ish knows only `xdg-open`, which needs a screen of Linux.
local function has_desktop()
  local near = (vim.env.SSH_CONNECTION or "") == ""
  if vim.fn.has("mac") == 1 or vim.fn.has("win32") == 1 then
    return near
  end
  local screen = (vim.env.DISPLAY or "") ~= "" or (vim.env.WAYLAND_DISPLAY or "") ~= ""
  return screen or (near and vim.fn.has("wsl") == 1)
end

-- Give *link* to the program of the system that opens it, and return what
-- `vim.ui.open` returns. On Windows, Neovim gives a link to `cmd.exe`, which
-- runs the text after a `&` as a command. A server can write the link, so name
-- a program there that is no shell.
local function to_system(link)
  if vim.fn.has("win32") == 1 then
    return vim.ui.open(link, { cmd = { "rundll32", "url.dll,FileProtocolHandler" } })
  end
  return vim.ui.open(link)
end

-- How long an opener has to fail before it counts as started, in milliseconds.
-- `SETTLE_SECONDS` of `editor.py` is the same time.
local SETTLE_MS = 1500

-- Return why *opener*, which `vim.ui.open` returned, failed, or nil when it did
-- not. An object of `vim.system` holds the result of a program that ended. Its
-- `wait` would kill a program that still runs, such as a browser, so read the
-- result alone. `explorer.exe` ends with code 1 after it opened a page too.
local function failure_of(opener)
  local state = type(opener) == "table" and opener._state
  local result = type(state) == "table" and state.result
  local program = result and vim.fs.basename(state.cmd[1])
  if not result or program == "explorer.exe" then
    return nil
  end
  local code = result.code ~= 0 and result.code or -result.signal
  return code ~= 0 and ("%s ended with code %d"):format(program, code) or nil
end

--- Open the web page at *address* in the browser of the desktop. When none
--- opens, or the opener fails soon after its start, show the address, so that
--- the person can use it. No browser of the text terminal starts, because it
--- would take the terminal of Neovim.
function M.open_page(address)
  local function tell(why)
    vim.notify("ish: " .. why .. ". Open the page yourself: " .. address, vim.log.levels.WARN)
  end
  if not has_desktop() then
    return tell("This session has no desktop with a browser")
  end
  local opener, failure = to_system(address)
  if failure then
    failure = failure:gsub("%c+", " "):gsub("%.%s*$", "")
    return tell(failure:sub(1, 1):upper() .. failure:sub(2))
  end
  vim.defer_fn(function()
    local why = failure_of(opener)
    if why then
      tell(why)
    end
  end, SETTLE_MS)
end

-- Return true when the cursor is on the name of a file that the built-in
-- `gf` finds. `findfile` returns a link as it is, so a link is not a file
-- here.
local function on_file()
  local name = vim.fn.expand("<cfile>")
  return not name:find("://", 1, true) and vim.fn.findfile(name) ~= ""
end

--- Open the link the cursor points at, as `gf`. The name of a file under
--- the cursor, and a line with no link, go to the built-in `gf`.
function M.follow()
  local link, page
  if not on_file() then
    link, page = link_at_cursor()
  end
  if link then
    M.open(link, page)
  else
    vim.api.nvim_feedkeys("gf", "n", false)
  end
end

-- The suffixes of the files that the parsers of ish read as documents
-- that are not text: PDF, Word, PowerPoint, and Excel.
local DOCUMENT_SUFFIXES = {
  pdf = true,
  docx = true, docm = true, dotx = true, dotm = true,
  pptx = true, pptm = true, potx = true, potm = true, ppsx = true, ppsm = true,
  xlsx = true, xlsm = true, xltx = true, xltm = true,
}

--- Return true when *path* names a document that is not text.
function M.is_document(path)
  local suffix = path:match("%.([^./\\]+)$")
  return suffix ~= nil and DOCUMENT_SUFFIXES[suffix:lower()] == true
end

-- Whether *path* names an address, such as `term://ls` or `man://ls(1)`,
-- which Neovim opens in its own way and which may start a program.
local function is_address(path)
  return path:match("^%a[%w+.%-]*://") ~= nil
end

-- Whether *path* is absolute. Outside Windows only a leading slash is.
-- A name such as `c:/a.py` is a folder of the tree there.
local function is_absolute(path)
  if path:sub(1, 1) == "/" then
    return true
  end
  return vim.fn.has("win32") == 1 and path:match("^%a:[/\\]") ~= nil
end

-- The name that Neovim shows for the buffer of *path*: the name below the
-- working directory, as `:edit` gives it, when that name is the file; or
-- the whole path. A name such as `~/a.py` below the directory would mean
-- another file, so its full name decides.
local function buffer_name(path)
  local cwd = vim.uv.cwd()
  if cwd and vim.startswith(path, cwd .. "/") then
    local short = path:sub(#cwd + 2)
    local same = vim.fs.normalize(vim.fn.fnamemodify(short, ":p"), { expand_env = false })
      == vim.fs.normalize(path, { expand_env = false })
    if same then
      return short
    end
  end
  return path
end

-- The most bytes of a private copy that a buffer takes. The copy of a
-- whole file holds at most 4 MB.
local COPY_BYTES = 16 * 1024 * 1024

--- Return the text of the regular file at *path* as lines, or nil and a
--- reason. Read at most *most* bytes, and only through the system, so no
--- autocommand and no modeline of Neovim sees the file.
function M.read_lines(path, most)
  local fd = vim.uv.fs_open(path, "r", 438)
  local stat = fd and vim.uv.fs_fstat(fd)
  if not stat then
    if fd then
      vim.uv.fs_close(fd)
    end
    return nil, "the file cannot be read"
  end
  if stat.size > most then
    vim.uv.fs_close(fd)
    return nil, ("the file holds more than %d MB"):format(most / (1024 * 1024))
  end
  local data = vim.uv.fs_read(fd, stat.size, 0) or ""
  vim.uv.fs_close(fd)
  if data:sub(1, 8000):find("\0", 1, true) then
    return nil, "a binary file"
  end
  data = data:gsub("%z", "")
  -- A file with CRLF line ends shows no carriage return.
  local lines = vim.split(data, "\r?\n")
  if lines[#lines] == "" then
    table.remove(lines)
  end
  return lines
end

-- Each private copy that a buffer showed, by the name of the buffer: `file`,
-- the path of the copy, and `source`, the name of its source.
local COPIES = {}

-- Put *lines*, the text of a private copy, in *buffer*. The buffer has no
-- file to write and takes no change, and no modeline sets an option in it.
local function show_copy(buffer, lines)
  local options = vim.bo[buffer]
  options.buftype = "nowrite"
  options.bufhidden = "hide"
  options.swapfile = false
  options.modeline = false
  if not vim.deep_equal(vim.api.nvim_buf_get_lines(buffer, 0, -1, false), lines) then
    -- Neovim warns about a change of a buffer that is read only.
    options.readonly = false
    options.modifiable = true
    vim.api.nvim_buf_set_lines(buffer, 0, -1, false, lines)
  end
  options.modified = false
  options.modifiable = false
  options.readonly = true
  local name = vim.api.nvim_buf_get_name(buffer)
  local source = COPIES[name] and COPIES[name].source or name
  local ok, filetype = pcall(vim.filetype.match, { filename = source, contents = lines })
  if ok and filetype and options.filetype ~= filetype then
    options.filetype = filetype
  end
end

-- The group of the autocommand of `guard_folder`.
local COPY_GROUP = "IshCopies"

-- Return whether a plugin reads a file named *name* itself, as the one for
-- zip files does. It can hand the text back to Neovim, with its modelines.
local function claimed(name)
  for _, command in ipairs(vim.api.nvim_get_autocmds({ event = "BufReadCmd" })) do
    if command.group_name ~= COPY_GROUP and vim.fn.match(name, vim.fn.glob2regpat(command.pattern)) >= 0 then
      return true
    end
  end
  return false
end

-- The folders of private copies that `guard_folder` knows.
local guarded = {}

-- Make each load of a file of *folder* show a private copy. Neovim loads
-- one by itself after `:bdelete`, for a jump of the quickfix list or of the
-- jump list, and on `:edit`. The autocommand then takes the place of the
-- read, so no other autocommand and no modeline sees the text.
local function guard_folder(folder)
  if guarded[folder] then
    return
  end
  guarded[folder] = true
  -- `?` stands for each character that a pattern reads in its own way.
  local pattern = folder:gsub("[%*%?%[%]{},\\$~]", "?") .. "/*"
  vim.api.nvim_create_autocmd("BufReadCmd", {
    group = vim.api.nvim_create_augroup(COPY_GROUP, { clear = false }),
    pattern = pattern,
    nested = true,
    callback = function(event)
      local name = vim.api.nvim_buf_get_name(event.buf)
      local lines, reason = M.read_lines(COPIES[name] and COPIES[name].file or name, COPY_BYTES)
      show_copy(event.buf, lines or {})
      if not lines then
        vim.notify("ish: " .. reason .. ". Open the result again.", vim.log.levels.WARN)
      end
    end,
  })
end

--- Return the buffer that shows the private copy at *path*, or nil and a
--- reason. A server wrote the text, so Neovim never reads the file itself:
--- no autocommand unpacks it, and no modeline in it sets an option. The
--- buffer has no file to write and takes no change. *name* is the name of
--- the source, which gives the filetype. The buffer has the name of the
--- copy, with `.txt` after it when a plugin claims the name of the copy.
function M.copy_buffer(path, name)
  local lines, reason = M.read_lines(path, COPY_BYTES)
  if not lines then
    return nil, reason
  end
  local shown = claimed(path) and not claimed(path .. ".txt") and path .. ".txt" or path
  COPIES[shown] = { file = path, source = name or path }
  guard_folder(vim.fs.dirname(path))
  local buffer
  for _, held in ipairs(vim.api.nvim_list_bufs()) do
    if vim.api.nvim_buf_get_name(held) == shown then
      buffer = held
    end
  end
  if not buffer then
    buffer = vim.api.nvim_create_buf(true, false)
    vim.api.nvim_buf_set_name(buffer, shown)
  end
  if not vim.api.nvim_buf_is_loaded(buffer) then
    vim.fn.bufload(buffer)
  end
  show_copy(buffer, lines)
  return buffer
end

--- Open the regular file at *path* in this window, or in a split or a
--- tab, and show it from a line, which gets the cursor. This is the one
--- function that opens a name that a link, a model, or a server gave, for the
--- links and for the list. *opts* may hold `line` and `how`: `edit`, `split`,
--- `vsplit`, or `tabedit`. With `copy` set, *path* is a private copy that
--- ish wrote of a source of a server, and `name` is the name of that
--- source. A copy opens in the buffer of `copy_buffer`, and never in
--- another program. Return the buffer. Return nil and a reason when
--- the name is refused or the file cannot be opened, and nil alone when
--- the system opener got a document.
function M.open_local(path, opts)
  opts = opts or {}
  if type(path) ~= "string" or path == "" or path:find("\0", 1, true) then
    return nil, "the name is no file name"
  end
  if is_address(path) then
    return nil, "the name is an address"
  end
  if not is_absolute(path) then
    path = (vim.uv.cwd() or "") .. "/" .. path
  end
  local stat = vim.uv.fs_stat(path)
  if not stat then
    return nil, "the file is gone"
  end
  if stat.type ~= "file" then
    return nil, "the name is no regular file"
  end
  if not opts.copy and M.is_document(path) then
    vim.ui.open(path)
    return nil
  end
  local how = opts.how or "edit"
  if how == "edit" and vim.bo.modified and not vim.o.hidden then
    return nil, "the buffer has changes. Write it, or set hidden"
  end
  local copy
  if opts.copy then
    local reason
    copy, reason = M.copy_buffer(path, opts.name)
    if not copy then
      return nil, reason
    end
  end
  -- The jump list keeps the place that the person leaves.
  vim.cmd.normal({ args = { "m'" }, bang = true })
  local temporary
  if how == "split" then
    vim.cmd.split()
  elseif how == "vsplit" then
    vim.cmd.vsplit()
  elseif how == "tabedit" then
    vim.cmd.tabnew()
    temporary = vim.api.nvim_get_current_buf()
  end
  local buffer = copy or vim.fn.bufadd(buffer_name(path))
  vim.bo[buffer].buflisted = true
  local ok, err = pcall(vim.api.nvim_win_set_buf, 0, buffer)
  if not ok then
    return nil, tostring(err)
  end
  if temporary and temporary ~= buffer and vim.api.nvim_buf_is_valid(temporary)
    and vim.api.nvim_buf_get_name(temporary) == "" and not vim.bo[temporary].modified
  then
    pcall(vim.api.nvim_buf_delete, temporary, {})
  end
  reveal(opts.line)
  return buffer
end

--- Open the file at *path* at *line*, by `open_local`. The suffix alone
--- decides whether a file goes to the system opener. *document* is kept
--- for a caller that passes it, and is not read. Say why when the name is
--- refused.
function M.open_file(path, line, document)
  local buffer, reason = M.open_local(path, { line = line })
  if not buffer and reason then
    vim.notify("ish: " .. reason, vim.log.levels.WARN)
  end
  return buffer
end

-- Open *link*, or the link under the cursor when none is given. *page* says
-- that *link* is the one of a web page, as `link()` gives it.
function M.open(link, page)
  if not link then
    link, page = link_at_cursor()
  end
  if not link then
    vim.notify("ish: no link under the cursor", vim.log.levels.WARN)
    return
  end
  if page and M.page_of(link) then
    return M.open_page(link)
  end
  local base, line, document = split(link)
  local file = base:match("^file://")
  local path = file and decode((base:gsub("^file://", "")))
  if file then
    M.open_file(path, line)
    return
  end
  if document then
    -- A browser reads the place, such as `#page=4` of a PDF.
    to_system(link)
    return
  end
  if not base:match("^https?://") then
    to_system(link)
    return
  end
  local command = { "curl", "--fail", "--silent", "--show-error", "--location", "--netrc-optional" }
  local token = token_for(base)
  local stdin
  if token then
    vim.list_extend(command, { "--header", "@-" })
    stdin = "Authorization: Bearer " .. token .. "\n"
  end
  table.insert(command, base)
  vim.system(
    command,
    { text = true, stdin = stdin },
    function(result)
      vim.schedule(function()
        if result.code ~= 0 then
          local reason = vim.trim(result.stderr or "")
          vim.notify("ish: cannot fetch " .. base .. ": " .. reason, vim.log.levels.ERROR)
          return
        end
        show(base, line, result.stdout or "")
      end)
    end
  )
end

M._internal = {
  link_at_cursor = link_at_cursor,
  split = split,
  decode = decode,
  token_for = token_for,
  buffer_name = buffer_name,
}

return M
