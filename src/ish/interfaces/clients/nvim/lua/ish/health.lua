-- lua/ish/health.lua
-- `:checkhealth ish`: what the client needs on this machine. Neovim finds this
-- file by its place on the runtime path.
--
-- It asks each program for its version alone, so it starts no daemon and no
-- index run. `ish doctor` checks the rest.

local M = {}

-- The versions that `docs/clients.md` names.
local OLDEST_NEOVIM = '0.10'
local OLDEST_FZF = '0.40'

-- How long a program has to name its version, in milliseconds.
local PATIENCE_MS = 5000

-- Return where *name* is, or nil when it is not on PATH, and the version that
-- it names, or nil.
local function program(name)
  if vim.fn.executable(name) ~= 1 then
    return nil
  end
  local ran, process = pcall(vim.system, { name, '--version' }, { text = true })
  local result = ran and process:wait(PATIENCE_MS) or {}
  local number = result.code == 0 and (result.stdout or ''):match('%d+%.%d+[%d%.]*') or nil
  return vim.fn.exepath(name), number and vim.version.parse(number, { strict = false }) or nil
end

local function check_ish(health)
  local place, version = program('ish')
  if not place then
    health.error('ish is not on PATH', { 'Install ish, and start Neovim from a shell that finds it.' })
  else
    health.ok(('ish %s (%s)'):format(version and tostring(version) or 'names no version', place))
  end
  local server, own = program('ish-mcp')
  if not server then
    health.warn('ish-mcp is not on PATH, so each search starts ish and is slower',
      { 'Install ish again. ish-mcp comes with it.' })
  elseif own and version and own ~= version then
    health.warn(('ish-mcp %s (%s) is not the version of ish'):format(tostring(own), server),
      { 'Install one version of ish, and take the other one off PATH.' })
  else
    health.ok(('ish-mcp %s (%s)'):format(own and tostring(own) or 'names no version', server))
  end
end

local function check_list(health)
  if pcall(require, 'fzf-lua') then
    health.ok('fzf-lua is present')
  else
    health.error('fzf-lua is not present, so the list of results cannot open',
      { 'Install the plugin fzf-lua (ibhagwan/fzf-lua).' })
  end
  local known, config = pcall(require, 'fzf-lua.config')
  local other = known and type(config) == 'table' and type(config.setup_opts) == 'table' and config.setup_opts.fzf_bin
  if type(other) == 'string' and vim.fs.basename(other) ~= 'fzf' and vim.fn.executable(other) == 1 then
    return health.ok(('fzf-lua uses %s (%s)'):format(other, vim.fn.exepath(other)))
  end
  local advice = { ('Install fzf %s or later.'):format(OLDEST_FZF) }
  local place, version = program('fzf')
  if not place then
    health.error('fzf is not on PATH', advice)
  elseif version and version < vim.version.parse(OLDEST_FZF, { strict = false }) then
    health.error(('fzf %s (%s) is too old'):format(tostring(version), place), advice)
  else
    health.ok(('fzf %s (%s)'):format(version and tostring(version) or 'names no version', place))
  end
end

--- Check the setup of the client. Neovim calls this for `:checkhealth ish`.
function M.check()
  local health = vim.health
  health.start('ish')
  local version = vim.version()
  local neovim = ('Neovim %d.%d.%d'):format(version.major, version.minor, version.patch)
  if vim.fn.has('nvim-' .. OLDEST_NEOVIM) == 1 then
    health.ok(neovim)
    check_ish(health)
    check_list(health)
  else
    health.error(neovim .. ' is too old', { ('Install Neovim %s or later.'):format(OLDEST_NEOVIM) })
  end
  health.info('Run `ish doctor` in a shell to check the index, the daemon, and the models.')
end

return M
