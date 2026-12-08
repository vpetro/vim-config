local uv = vim.uv

local script = vim.fn.fnamemodify(arg[0], ":p")
local config_root = vim.fn.fnamemodify(script, ":h:h")

local sandbox = vim.fn.tempname() .. "-mdpreview"
vim.fn.mkdir(sandbox .. "/home/notes", "p")
vim.fn.mkdir(sandbox .. "/home/repo/.local/plans/.drafts", "p")
vim.fn.mkdir(sandbox .. "/home/.config/mdpreview", "p")
vim.fn.mkdir(sandbox .. "/elsewhere", "p")
vim.fn.mkdir(sandbox .. "/moved", "p")
vim.fn.mkdir(sandbox .. "/config", "p")
sandbox = uv.fs_realpath(sandbox)
assert(uv.fs_symlink(config_root, sandbox .. "/config/nvim"))

vim.env.HOME = sandbox .. "/home"
vim.env.XDG_CONFIG_HOME = sandbox .. "/config"
vim.env.XDG_CACHE_HOME = sandbox .. "/cache"
vim.env.MDPREVIEW_CONFIG = nil
vim.env.MDPREVIEW_PORT = nil
local cache = vim.fn.stdpath("cache") .. "/mdpreview/"
assert(vim.startswith(cache, sandbox), "cache directory is outside the sandbox: " .. cache)
assert(vim.startswith(vim.fn.stdpath("config"), sandbox), "config directory is outside the sandbox")

local function write(path, lines)
  assert(vim.fn.writefile(lines, path) == 0, "writefile " .. path)
  return path
end

local plan = write(sandbox .. "/home/repo/.local/plans/My Plan #1.md", { "# Plan" })
local note = write(sandbox .. "/home/notes/note.md", { "# Note" })
local draft = write(sandbox .. "/home/repo/.local/plans/.drafts/draft.md", { "# Draft" })
local other = write(sandbox .. "/elsewhere/other.md", { "# Other" })
local moved = write(sandbox .. "/moved/note.md", { "# Moved" })
local remount = write(sandbox .. "/remount.json", { vim.json.encode({ mounts = { notes = sandbox .. "/moved" } }) })
write(sandbox .. "/home/.config/mdpreview/mounts.json", {
  vim.json.encode({ mounts = { plans = { label = "Plans", path = "~/repo/.local/plans" } } }),
})

local source = table.concat(vim.fn.readfile(config_root .. "/init.lua"), "\n")
local block = assert(source:match("\nlocal mdpreview = {}\ndo\n.-\nend\n"), "mdpreview block not found in init.lua")
local mdpreview = assert(loadstring(block .. "\nreturn mdpreview"))()

local opened, messages = {}, {}
vim.ui.open = function(target)
  opened[#opened + 1] = target
end
vim.notify = function(msg)
  messages[#messages + 1] = msg
end

local port
local server = vim.system({ "python3", config_root .. "/pandoc/serve.py", "--port", "0" }, {
  text = true,
  stdout = function(_, data)
    port = port or (data and data:match("^http://127%.0%.0%.1:(%d+)/"))
  end,
})
assert(vim.wait(10000, function() return port ~= nil end), "server did not start")
vim.env.MDPREVIEW_PORT = port

local claimed
local agreeable = uv.new_tcp()
agreeable:bind("127.0.0.1", 0)
agreeable:listen(16, function()
  local client = uv.new_tcp()
  agreeable:accept(client)
  client:read_start(function(_, chunk)
    if chunk then
      local stat = claimed and uv.fs_stat(claimed)
      local field = stat and ("X-Mdpreview-File: %.0f-%.0f\r\n"):format(stat.dev, stat.ino) or ""
      client:write("HTTP/1.0 200 OK\r\n" .. field .. "\r\n")
    elseif not client:is_closing() then
      client:close()
    end
  end)
end)

local function preview(path, edit)
  vim.cmd.edit(vim.fn.fnameescape(path))
  if edit then
    vim.api.nvim_buf_set_lines(0, -1, -1, false, { "unsaved" })
  end
  local count = #opened
  mdpreview.open()
  assert(vim.wait(10000, function() return #opened > count end), "nothing opened for " .. path)
  local saves = vim.api.nvim_get_autocmds({ group = "mdpreview", event = "BufWritePost", buffer = 0 })
  vim.cmd("bwipeout!")
  return opened[#opened], #saves
end

local passed, failures = 0, {}
local function test(name, fn)
  local ok, err = xpcall(fn, debug.traceback)
  if ok then
    passed = passed + 1
  else
    failures[#failures + 1] = name
    io.stdout:write(("FAIL %s\n%s\n"):format(name, err))
  end
end

local function eq(actual, expected, what)
  assert(vim.deep_equal(actual, expected), ("%s: expected %s, got %s"):format(what, vim.inspect(expected), vim.inspect(actual)))
end

local base = "http://127.0.0.1:" .. port

test("files inside a mount open on the server without a save hook", function()
  eq({ preview(plan) }, { base .. "/plans/My%20Plan%20%231.md", 0 }, "configured mount under a hidden directory")
  eq({ preview(note) }, { base .. "/notes/note.md", 0 }, "built-in mount")
  eq(messages, {}, "no notice for a saved buffer")
end)

test("a modified buffer opens the saved file with a notice", function()
  eq({ preview(note, true) }, { base .. "/notes/note.md", 0 }, "modified buffer")
  eq(messages, { "Opened saved file on local preview server; save the buffer to update it." }, "notice")
end)

test("a server that answers for another file keeps the static preview", function()
  vim.env.MDPREVIEW_CONFIG = remount
  local target, saves = preview(moved)
  vim.env.MDPREVIEW_CONFIG = nil
  eq({ vim.startswith(target, cache), saves }, { true, 1 }, "mount root changed after the server started")
  vim.env.MDPREVIEW_PORT = agreeable:getsockname().port
  target, saves = preview(note)
  eq({ vim.startswith(target, cache), saves }, { true, 1 }, "listener that answers 200 without naming the file")
end)

test("hidden paths and files outside the mounts keep the static preview", function()
  vim.env.MDPREVIEW_PORT = agreeable:getsockname().port
  claimed = note
  eq(preview(note), "http://127.0.0.1:" .. vim.env.MDPREVIEW_PORT .. "/notes/note.md", "listener that names the file")
  for _, path in ipairs({ draft, other }) do
    claimed = path
    local target, saves = preview(path)
    eq({ vim.startswith(target, cache), target:match("%.html$"), saves }, { true, ".html", 1 }, path)
    eq(vim.fn.filereadable(target), 1, "rendered " .. path)
  end
end)

test("a stopped server keeps the static preview", function()
  vim.env.MDPREVIEW_PORT = port
  server:kill("sigterm")
  server:wait(5000)
  local target, saves = preview(plan)
  eq({ vim.startswith(target, cache), saves }, { true, 1 }, "server stopped")
end)

server:kill("sigterm")
vim.fn.delete(sandbox, "rf")
io.stdout:write(("\n%d passed, %d failed\n"):format(passed, #failures))
if #failures > 0 then
  vim.cmd("cquit 1")
end
vim.cmd("qa!")
