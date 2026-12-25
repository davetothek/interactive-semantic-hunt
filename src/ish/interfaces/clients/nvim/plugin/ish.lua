-- plugin/ish.lua
-- Define `:Ish` and its `<Plug>` mappings when Neovim starts. Only the
-- command module loads here, so the start costs nothing more. The
-- search, the server, and fzf-lua load when a subcommand runs.
if vim.g.loaded_ish then
  return
end

local ok, commands = pcall(require, 'utils.ish_commands')
if not ok then
  vim.notify('ish: cannot load the command :Ish: ' .. tostring(commands), vim.log.levels.ERROR)
  return
end
commands.setup()
vim.g.loaded_ish = true
