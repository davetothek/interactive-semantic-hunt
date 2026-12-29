-- lua/utils/ish_server.lua
-- One resident ish-mcp process per Neovim session, and one for a server.
--
-- Spawning ish for every keystroke pays interpreter and library startup
-- each time, which costs about half a second. A resident server pays it
-- once and answers in about a fifth of that.
--
-- Starting is idempotent: the server is spawned on first use and reused
-- afterwards, so nothing runs until something asks a question.
--
-- The functions of this module act on the server of the local tree,
-- `ish-mcp`. `M.remote` is a second one, `ish remote mcp`, for the tree
-- of the server that `ISH_REMOTE` or the user config names. It starts
-- only when a server is set, so `M.available` tells whether there is one.
-- `M.opener` reads the sources of that server through a process of its
-- own, because a process answers one call at a time and a source can take
-- many seconds.

local M = {}

-- Whether *line* is a result in the grep shape, `path:line:column:text`.
-- The path runs to the first `:line:column:`, so a drive letter, such as
-- `C:\a.py` or `C:/a.py`, a colon in a file name, and a space all stay in
-- it. Prose, such as "No results for ..." or a note, has no such place.
-- The picker and the reply of the server both judge a line here.
function M.is_result(line)
  return line:match('^.-[^:]:%d+:%d+:') ~= nil
end

-- Make a client of the server that *argv* starts. With *paths* false, a
-- call names no path, because a server searches its own tree.
local function new(argv, paths)
  local server = {
    argv = argv,
    paths = paths,
    job = nil,
    next_id = 0,
    pending = {},
    ready = false,
    -- The run of the process that answers now. A stopped process still
    -- reports its last output and its end, and neither may reach a later
    -- run.
    run = nil,
    -- What to do when the process ends or `stop` runs.
    stopped = function() end,
    -- The last line the process of this run wrote on stderr, or why it gave
    -- no answer. Each run starts with none.
    last_error = '',
    -- Callbacks that wait for `ready`, or for the process to stop.
    waiting = {},
    -- How long a command waits for the process, in milliseconds. A process
    -- that gives no answer in this time hangs.
    patience = 10000,
  }

  -- What to do about a process that another start can cure.
  local AGAIN = '. The next command starts it again.'

  -- Why a command got nothing from a process that hangs.
  local function silence()
    return ('%s gave no answer in %d s'):format(table.concat(argv, ' '), math.ceil(server.patience / 1000)) .. AGAIN
  end

  -- Why a command got nothing from the process of *run*, which ended. The
  -- last line of a process that ended by itself names its fault, and such a
  -- fault can stay, so the text promises nothing then.
  local function ending(run)
    local text = ('%s stopped before it answered'):format(table.concat(argv, ' '))
    if run.said and not run.stopped then
      return text .. ': ' .. run.said
    end
    return text .. AGAIN
  end

  local function handle(line)
    if line == '' then
      return
    end
    local ok, message = pcall(vim.json.decode, line)
    if not ok or type(message) ~= 'table' or message.id == nil then
      return
    end
    local callback = server.pending[message.id]
    if not callback then
      return
    end
    server.pending[message.id] = nil
    callback(message.result, message.error)
  end

  -- Return the reader of the output of *run*.
  local function reader(run)
    return function(_, data)
      if not data or #data == 0 or server.run ~= run then
        return
      end
      -- Neovim splits a chunk on newlines: the first element continues the
      -- previous partial line, and every element after it starts a new one.
      run.partial = run.partial .. data[1]
      for index = 2, #data do
        handle(run.partial)
        run.partial = data[index]
      end
    end
  end

  -- Return the reader of what *run* writes on stderr.
  local function listener(run)
    return function(_, data)
      for _, line in ipairs(data or {}) do
        if vim.trim(line) ~= '' then
          -- Drop the time and the level that the log of ish starts with.
          run.said = vim.trim(line):gsub('^.-%[%u+%]%s*', '')
          if server.run == run then
            server.last_error = run.said
          end
        end
      end
    end
  end

  local function settle(up, why)
    local waiting = server.waiting
    server.waiting = {}
    for _, callback in ipairs(waiting) do
      pcall(callback, up, why)
    end
  end

  -- Write one message, unless the server has gone. A job that exits
  -- leaves callbacks in flight, and writing to it raises.
  local function write(message)
    if not server.job then
      return false
    end
    local ok = pcall(vim.fn.chansend, server.job, vim.json.encode(message) .. '\n')
    if not ok then
      server.job = nil
    end
    return ok
  end

  local function send(method, params, callback)
    server.next_id = server.next_id + 1
    local id = server.next_id
    local message = { jsonrpc = '2.0', id = id, method = method }
    if params then
      message.params = params
    end
    if not write(message) then
      -- Nothing will answer, so let the caller stop waiting.
      if callback then
        callback(nil, 'the server has gone')
      end
      return
    end
    if callback then
      server.pending[id] = callback
    end
  end

  --- Report whether the server is up, without starting it.
  function server.running()
    return server.job ~= nil and vim.fn.jobwait({ server.job }, 0)[1] == -1
  end

  --- Start the server if it is not already running. Safe to call repeatedly.
  function server.ensure()
    if server.job and vim.fn.jobwait({ server.job }, 0)[1] == -1 then
      return true
    end

    local run = { partial = '', pending = {} }
    server.job, server.ready, server.run, server.pending = nil, false, run, run.pending
    server.last_error = ''
    if vim.fn.executable(argv[1]) ~= 1 then
      server.last_error = argv[1] .. ' is not on PATH'
      vim.notify(server.last_error, vim.log.levels.WARN)
      settle(false)
      return false
    end

    server.job = vim.fn.jobstart(argv, {
      on_stdout = reader(run),
      on_stderr = listener(run),
      on_exit = function()
        local last = server.run == run
        if last then
          server.job, server.ready, server.pending = nil, false, {}
        end
        for _, callback in pairs(run.pending) do
          pcall(callback, nil, 'the server stopped')
        end
        if last then
          settle(false)
          server.stopped()
        end
      end,
      stderr_buffered = false,
    })
    if server.job <= 0 then
      server.last_error = 'could not start ' .. table.concat(argv, ' ')
      vim.notify(server.last_error, vim.log.levels.ERROR)
      server.job = nil
      settle(false)
      return false
    end

    send('initialize', { protocolVersion = '2025-06-18', capabilities = {} }, function(result)
      if not result then
        return
      end
      server.ready = true
      write({ jsonrpc = '2.0', method = 'notifications/initialized' })
      settle(true)
    end)
    return true
  end

  --- Call back with true once the server answers, or false when it stops
  --- first. `ish remote mcp` stops at once when no server is set. A process
  --- that hangs is stopped, and gives false, and why and what to do.
  function server.available(callback)
    if server.ready and server.running() then
      return callback(true)
    end
    table.insert(server.waiting, callback)
    if not server.ensure() then
      return settle(false)
    end
    local run = server.run
    vim.defer_fn(function()
      if server.run == run and server.job and not server.ready then
        server.stop()
        server.last_error = silence()
        settle(false, server.last_error)
      end
    end, server.patience)
  end

  -- The entries of `_meta`, each result as data, or an empty list.
  local function entries_of(meta)
    if type(meta.entries) ~= 'table' then
      return {}
    end
    return vim.tbl_filter(function(entry) return type(entry) == 'table' end, meta.entries)
  end

  -- The words of `_meta`, or an empty list.
  local function words_of(meta)
    if type(meta.words) ~= 'table' then
      return {}
    end
    return vim.tbl_filter(function(word) return type(word) == 'string' and word ~= '' end, meta.words)
  end

  -- Why the search found nothing, as `nothing` of `_meta`: its `text`, and
  -- its `step`, which is empty when none helps. `typing` says that the query
  -- ends in a filter word half typed. An older server sends neither.
  local function why_of(meta)
    local said = type(meta.nothing) == 'table' and meta.nothing or {}
    local known = type(said.text) == 'string' and said.text ~= ''
    return {
      nothing = known and { text = said.text, step = type(said.step) == 'string' and said.step or '' } or nil,
      typing = meta.typing == true,
    }
  end

  -- The arguments of a call, with the path only where the server takes one.
  local function located(arguments, path)
    if server.paths and path then
      arguments.path = path
    end
    return arguments
  end

  --- Ask the server for results. Calls back with a list of grep-shaped
  --- lines, and a note when there is one: the text of a partial answer,
  --- from `_meta.note`, or why the call failed, with no lines. The
  --- lines come from `_meta.results`. A server older than that part, or
  --- `ish remote mcp` with results, sends none, and the lines of the
  --- text that look like a result stand in. Such a server, or
  --- `ish remote mcp`, gives no note for a partial answer. The third
  --- value is the list of `_meta.entries`, each result as data, empty
  --- when the server sends none. The fourth is the list of `_meta.words`,
  --- the words of the query that mark a hit, empty for an older server.
  --- The fifth is what `why_of` returns, or nil for a call that failed.
  function server.search(query, opts, callback)
    if not server.ensure() then
      return callback({}, server.last_error)
    end

    local arguments = located({
      query = query,
      limit = opts.limit or 40,
      format = 'grep',
    }, opts.cwd)
    if opts.lang and #opts.lang > 0 then
      arguments.lang = opts.lang
    end
    if opts.under and opts.under ~= '' then
      arguments.under = opts.under
    end
    if opts.type and #opts.type > 0 then
      arguments.type = opts.type
    end

    send('tools/call', { name = 'search_code', arguments = arguments }, function(result, err)
      if err or not result then
        local why = type(err) == 'table' and err.message or err
        return callback({}, 'the search got no answer: ' .. (type(why) == 'string' and why or 'the server gave none'))
      end
      local text = result.content and result.content[1] and result.content[1].text or ''
      if result.isError then
        -- A tree that reaches no index fails the call with the shared text.
        return callback({}, text ~= '' and text or nil)
      end
      local meta = type(result._meta) == 'table' and result._meta or {}
      local lines = {}
      if type(meta.results) == 'table' then
        for _, entry in ipairs(meta.results) do
          if type(entry) == 'string' then
            table.insert(lines, entry)
          end
        end
      else
        for line in text:gmatch('[^\n]+') do
          -- "No results for ..." and the note are prose, not results.
          if M.is_result(line) then
            table.insert(lines, line)
          end
        end
      end
      callback(lines, type(meta.note) == 'string' and meta.note or nil, entries_of(meta), words_of(meta), why_of(meta))
    end)
  end

  --- Call one tool and hand the reply text to *callback*. A call that
  --- fails gives nil, and why as one text.
  function server.call(name, arguments, callback)
    if not server.ensure() then
      return callback(nil, server.last_error ~= '' and server.last_error or 'the server did not start')
    end
    send('tools/call', { name = name, arguments = arguments }, function(result, err)
      local text = result and result.content and result.content[1] and result.content[1].text or ''
      if err or not result or result.isError then
        local why = type(err) == 'table' and err.message or err or text
        return callback(nil, type(why) == 'string' and why ~= '' and why or 'the server gave no answer')
      end
      callback(text)
    end)
  end

  -- Call one tool as `call` does, for a command that shows nothing until the
  -- answer comes. When the process ends first, or hangs, start a new one and
  -- ask it once more. When that one fails too, the third value is true. A
  -- call that the process refuses is an answer.
  local function insist(name, arguments, callback, again)
    if not server.ensure() then
      return callback(nil, server.last_error)
    end
    local run, open = server.run, true
    local function lost(why)
      open = false
      if again then
        return callback(nil, why, true)
      end
      insist(name, arguments, callback, true)
    end
    server.call(name, arguments, function(text, why)
      if not open then
        return
      end
      if text == nil and (server.run ~= run or not server.running()) then
        open = false
        -- The end of the process is still being told to its other callers.
        return vim.schedule(function()
          lost(ending(run))
        end)
      end
      open = false
      callback(text, why)
    end)
    vim.defer_fn(function()
      if open then
        open = false
        if server.run == run then
          server.stop()
        end
        lost(silence())
      end
    end, server.patience)
  end

  --- Ask the ish daemon, through the server, for a refresh. Return at once.
  --- Searching keeps working while it runs, and answers improve as it goes.
  function server.refresh(path, callback)
    server.call('refresh_index', located({}, path), callback or function() end)
  end

  --- Report what the index holds, and whether a refresh is running.
  --- Calls back with { refreshing = string|nil, chunks = number|nil,
  --- current = true|nil, missing = true|nil }. `current` says that the index is
  --- up to date, and `missing` that the tree has none. Each is nil when the
  --- reply does not say it for certain.
  function server.status(path, callback)
    server.call('index_status', located({}, path), function(text)
      if not text then
        return callback({})
      end
      local doing = text:match('refreshing%s*:%s*([^\n]+)')
      if doing == 'no' then
        doing = nil
      end
      -- One line of the reply holds one field, as `  checked  : 40 s ago`.
      local function field(name)
        return ('\n' .. text):match('\n%s*' .. name .. '%s*:%s*([^\n]+)')
      end
      local chunks = tonumber(text:match('chunks%s*:%s*(%d+)'))
      local left_out, missing = field('left out'), field('index') ~= nil or nil
      -- A server writes a span in seconds only for a check that ended less
      -- than 90 seconds ago. Every front end calls an index up to date for
      -- at least `BEHIND_SECONDS` of `application/freshness.py`, 120 seconds.
      local checked = (field('checked') or ''):find('^%d+ s ago') ~= nil
      callback({
        refreshing = doing,
        -- An index that this server cannot read counts no chunk.
        chunks = not (left_out and chunks == 0) and chunks or nil,
        current = checked and not (doing or missing or left_out or field('problem')) or nil,
        missing = missing,
      })
    end)
  end

  --- Call back with true when a stored index reaches *path*.
  --- Asking starts no index and no refresh. When no process answers, the
  --- second value says why and what to do, and nobody knows whether there
  --- is an index.
  function server.exists(path, callback)
    insist('index_exists', located({}, path), function(text, why, unknown)
      local ok, reply = pcall(vim.json.decode, text or '')
      callback(ok and type(reply) == 'table' and reply.exists == true, unknown and why or nil)
    end)
  end

  --- Ask, and wait for the answer.
  ---
  --- This stops Neovim redrawing for the length of a round trip, so it
  --- must not be used where a person is typing: it cost 160 ms a
  --- keystroke in the picker, which is what made the field feel heavy.
  --- Use `search` there, which hands the answer back when it arrives.
  --- Kept for scripts and measurements, where blocking is what is wanted.
  --- @return string[] lines
  function server.search_now(query, opts)
    local answer, done = {}, false
    server.search(query, opts, function(lines)
      answer, done = lines, true
    end)
    vim.wait(opts.timeout or 4000, function()
      return done
    end, 10)
    return answer
  end

  --- Stop the server. Starting again is a call to ensure().
  function server.stop()
    if server.job then
      server.run.stopped = true
      vim.fn.jobstop(server.job)
      server.job, server.ready = nil, false
    end
    server.stopped()
  end

  return server
end

M.new = new
M.local_server = new({ 'ish-mcp' }, true)
M.remote = new({ 'ish', 'remote', 'mcp' }, false)

-- Make the opener that reads the sources of a server through *process*,
-- with one call at a time. *process* starts at the first source.
--
-- A request is a table with the `arguments` of `open_source`, `answer`,
-- which takes the text of the reply or nil and why, and `dropped`, which
-- runs in place of `answer` when no person waits for the source any more.
local function new_opener(process)
  local opener = {
    process = process,
    -- The request that the process answers now.
    flight = nil,
    -- The source that a person opens, and the newest preview. Each waits
    -- for the process.
    open = nil,
    preview = nil,
  }

  local function drop(request)
    if request then
      request.dropped()
    end
  end

  local function pump()
    if opener.flight then
      return
    end
    local request = opener.open or opener.preview
    if not request then
      return
    end
    opener[opener.open and 'open' or 'preview'] = nil
    opener.flight = request
    process.call('open_source', request.arguments, function(text, why)
      if opener.flight ~= request then
        return
      end
      opener.flight = nil
      request.answer(text, why)
      pump()
    end)
  end

  --- Ask for the source of *request* as a preview. It waits for the call
  --- in flight, and it takes the place of an earlier preview that waits.
  function opener.look(request)
    if request == opener.flight or request == opener.open or request == opener.preview then
      return
    end
    drop(opener.preview)
    opener.preview = request
    pump()
  end

  --- Ask for the source of *request* to open it now. A call in flight for
  --- another source ends with its process, because it can take many
  --- seconds. The next process starts in less than one.
  function opener.want(request)
    if request == opener.flight or request == opener.open then
      return
    end
    if request == opener.preview then
      opener.preview = nil
    end
    drop(opener.open)
    opener.open = request
    local left = opener.flight
    if left then
      opener.flight = nil
      process.stop()
      drop(left)
    end
    pump()
  end

  --- Stop the process and ask for nothing more. The request in flight
  --- fails with the end of the process.
  function opener.stop()
    local waiting = { opener.open, opener.preview }
    opener.open, opener.preview = nil, nil
    for _, request in pairs(waiting) do
      drop(request)
    end
    process.stop()
  end

  return opener
end

M.new_opener = new_opener
M.opener = new_opener(new({ 'ish', 'remote', 'mcp' }, false))
M.remote.stopped = M.opener.stop

-- The trees this session chose to search locally. A save refreshes only
-- these, so a tree the person chose not to index never gets one.
M.indexed = {}

-- The answer for each tree to the question whether to build its index.
-- A question at each search would soon be noise: after a yes the index is
-- under way, and a no stands until Neovim starts again.
M.build_answers = {}

-- The choice that a command waits for, for each tree: `line` tells the person
-- what it waits for, and `shown` whether the screen has that line.
local waits = {}
local LOOKING = 'ish: looking for an index of this tree.'
local QUESTION = 'ish: answer the question about the index of this tree first.'
-- How long a choice takes before its line shows, in milliseconds. A resident
-- process answers in less, and a line would then only flash.
local LOOKING_MS = 300

--- Ask *question*, which has the answers yes and no, and call *after* with
--- the answer. The person types a whole word, so no letter of it reaches the
--- buffer as a command. An empty Enter gives *default*. Esc and any other
--- text are a no. The answer can come after this call returns.
---
--- An input UI can show the prompt in one short line, so *question* is one
--- line. A longer *explanation* is a notice before it. The built-in message
--- area shows a notice of several lines until a key, and a letter typed there
--- is the first one of the answer.
--- @param question string
--- @param default boolean
--- @param after fun(yes: boolean)
--- @param explanation string|nil
function M.confirm(question, default, after, explanation)
  -- The person judges by what the windows hold now, and the built-in input
  -- draws none of them. A redraw clears the messages, so it comes first.
  vim.cmd.redraw()
  if explanation then
    vim.notify(explanation)
  end
  local answers = default and '[Y]es, [N]o' or '[y]es, [N]o'
  vim.ui.input({ prompt = ('%s %s: '):format(question, answers) }, function(typed)
    local word = typed and vim.trim(typed):lower()
    if word == '' then
      return after(default)
    end
    after(word == 'y' or word == 'yes')
  end)
end

--- Ask before an index is built, because a large tree takes hours.
--- @param after fun(build: boolean)
local function agree_to_build(cwd, after)
  -- The last part of the path keeps the question short. The root has none.
  local name = vim.fs.basename((cwd:gsub('(.)/+$', '%1')))
  M.confirm(
    ('Build an index of %s?'):format(name ~= '' and name or cwd),
    false,
    after,
    ('ish has no index of %s.\n'
      .. 'It embeds about one chunk a second, so a large tree takes hours.\n'
      .. 'ish asks once for each tree until Neovim starts again.'):format(cwd)
  )
end
M._agree_to_build = agree_to_build

-- Call *after* with the answer for *cwd*, asked the first time only. An
-- answer that arrives while the question waits, as from `:Ish index`, stands.
local function agreed(cwd, after)
  if M.build_answers[cwd] ~= nil then
    return after(M.build_answers[cwd])
  end
  if waits[cwd] then
    waits[cwd].line = QUESTION
  end
  M._agree_to_build(cwd, function(build)
    if M.build_answers[cwd] == nil then
      M.build_answers[cwd] = build
    end
    after(M.build_answers[cwd])
  end)
end

-- Whether a server is set and answers, asked once a session. With no
-- server set, `ish remote mcp` stops at once, and asking at each search
-- would start that process each time. A process that hangs is no answer, so
-- the next command asks again, and the callback gets why.
M.server_up = nil

function M.remote_up(callback)
  if M.server_up ~= nil then
    return callback(M.server_up)
  end
  M.remote.available(function(up, why)
    if not why then
      M.server_up = up
    end
    callback(up, why)
  end)
end

--- Choose where to search *cwd*, and call back with
--- { use_local = boolean, use_remote = boolean }, or nil for nowhere.
---
--- *mode* is `vim.g.ish_source` when nil: 'auto' (the default), 'local',
--- or 'remote'. With 'auto', search the local index when there is one,
--- the server when one is set, and both when both are. With neither,
--- or with 'local' and no index, ask before an index is built. When a
--- process does not answer, the second value says why and what to do, and no
--- index is offered, because the tree can have one.
function M.choose(cwd, mode, callback)
  mode = mode or vim.g.ish_source or 'auto'
  local lost
  local function chosen(use_local, use_remote)
    if use_local then
      M.indexed[cwd] = true
    end
    callback({ use_local = use_local, use_remote = use_remote }, lost)
  end
  local function build_or_stop()
    if lost then
      return callback(nil, lost)
    end
    agreed(cwd, function(build)
      if build then
        return chosen(true, false)
      end
      callback(nil)
    end)
  end

  if mode == 'remote' then
    return M.remote_up(function(up)
      if up then
        return chosen(false, true)
      end
      vim.notify('ish: ' .. (M.remote.last_error ~= '' and M.remote.last_error or 'no server'), vim.log.levels.WARN)
      callback(nil)
    end)
  end
  M.local_server.exists(cwd, function(has, silent)
    lost = silent
    if mode == 'local' then
      if has then
        return chosen(true, false)
      end
      return build_or_stop()
    end
    M.remote_up(function(up, why)
      lost = lost or why
      if has or up then
        return chosen(has, up)
      end
      build_or_stop()
    end)
  end)
end

--- Choose as `choose` does, for a command that a person ran. Say in one line
--- why the choice is nowhere, or why a process gave no answer, and what to do.
--- A no that the person gives now needs no word. A kept no does, because the
--- command then shows nothing.
---
--- A choice that takes a moment says so, because a command that shows nothing
--- looks dead. While it waits, another command for the same tree repeats that
--- line and does nothing more, so no window and no answer comes twice. Its
--- *callback* never runs.
function M.choose_aloud(cwd, mode, callback)
  local function show(wait)
    wait.shown = true
    vim.api.nvim_echo({ { wait.line } }, false, {})
  end
  if waits[cwd] then
    return show(waits[cwd])
  end
  local wait = { line = LOOKING, shown = false }
  waits[cwd] = wait
  vim.defer_fn(function()
    -- The question to the person needs no line, and a line would cover it.
    if waits[cwd] == wait and wait.line == LOOKING and not wait.shown then
      show(wait)
    end
  end, LOOKING_MS)
  -- An index does not help a command that goes to the server alone.
  local refused = M.build_answers[cwd] == false and (mode or vim.g.ish_source) ~= 'remote'
  M.choose(cwd, mode, function(choice, lost)
    waits[cwd] = nil
    if wait.shown then
      vim.api.nvim_echo({ { '' } }, false, {})
    end
    if lost then
      vim.notify('ish: ' .. lost, vim.log.levels.WARN)
    elseif not choice and refused then
      vim.notify('ish: this tree has no index. :Ish index builds one.', vim.log.levels.WARN)
    end
    callback(choice)
  end)
end

-- The functions of the module are those of the local server, so a caller
-- written for one server keeps working.
for _, name in ipairs({
  'running',
  'ensure',
  'available',
  'search',
  'call',
  'refresh',
  'status',
  'exists',
  'search_now',
  'stop',
}) do
  M[name] = M.local_server[name]
end

return M
