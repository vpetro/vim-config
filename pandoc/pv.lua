local srcdir
local served = PANDOC_WRITER_OPTIONS.variables.mounts
local mounts = served and pandoc.json.decode(tostring(served))
local who = {}
local who_count = 0

local markers = {
  TODO = true, NOTE = true, FIXME = true, HACK = true, XXX = true,
  BUG = true, TBD = true, WIP = true, NB = true, PS = true,
}

local function tag_of(line)
  local tag, rest = line:match("^%s*(%u+):%s?(.*)$")
  if tag and #tag <= 8 and not markers[tag] then
    return tag, rest
  end
end

local function unquote(line)
  local depth, rest = 0, line
  while true do
    local more = rest:match("^%s*>(.*)$")
    if not more then
      break
    end
    depth, rest = depth + 1, more
  end
  if depth > 0 then
    rest = rest:gsub("^ ", "", 1)
  end
  return depth, rest
end

local function split_lines(s)
  local lines = {}
  for line in (s .. "\n"):gmatch("(.-)\n") do
    lines[#lines + 1] = line
  end
  return lines
end

local function parse_thread(raw)
  local text = raw:match("^%s*<!%-%-(.-)%-%->%s*$")
  if not text then
    return nil
  end
  local lines = split_lines(text)
  local first = 1
  while lines[first] and lines[first]:match("^%s*$") do
    first = first + 1
  end
  local _, head = unquote(lines[first] or "")
  local tag, rest = tag_of(head)
  if not tag then
    return nil
  end
  local root = { tag = tag, lines = { rest }, replies = {}, depth = 0 }
  local stack = { root }
  for i = first + 1, #lines do
    local depth, line = unquote(lines[i])
    local t, r = tag_of(line)
    if t then
      while #stack > 1 and stack[#stack].depth >= depth do
        stack[#stack] = nil
      end
      local node = { tag = t, lines = { r }, replies = {}, depth = depth }
      local parent = stack[#stack]
      parent.replies[#parent.replies + 1] = node
      stack[#stack + 1] = node
    else
      local node = stack[#stack]
      node.lines[#node.lines + 1] = line
    end
  end
  return root
end

local function body_of(node)
  local min
  for i = 2, #node.lines do
    if not node.lines[i]:match("^%s*$") then
      local n = #node.lines[i]:match("^(%s*)")
      if not min or n < min then
        min = n
      end
    end
  end
  local out = { node.lines[1] }
  for i = 2, #node.lines do
    out[#out + 1] = node.lines[i]:sub((min or 0) + 1)
  end
  return (table.concat(out, "\n"):gsub("^%s+", ""):gsub("%s+$", ""))
end

local function note_attrs(node)
  if not who[node.tag] then
    who[node.tag] = tostring(who_count % 4)
    who_count = who_count + 1
  end
  return { class = "pv", ["data-tag"] = node.tag, ["data-who"] = who[node.tag] }
end

local function note_heading(el)
  el.identifier = ""
  el.attributes.role = "none"
  return el
end

local function note_div(node)
  local attrs = note_attrs(node)
  local blocks = pandoc.read(body_of(node), "gfm").blocks:walk({ Header = note_heading })
  for _, reply in ipairs(node.replies) do
    blocks:insert(note_div(reply))
  end
  return pandoc.Div(blocks, attrs)
end

local function note_span(node)
  local attrs = note_attrs(node)
  local inlines = pandoc.utils.blocks_to_inlines(pandoc.read(body_of(node), "gfm").blocks)
  for _, reply in ipairs(node.replies) do
    inlines:insert(pandoc.Space())
    inlines:insert(note_span(reply))
  end
  return pandoc.Span(inlines, attrs)
end

local function escape_html(s)
  return (s:gsub("[&<>]", { ["&"] = "&amp;", ["<"] = "&lt;", [">"] = "&gt;" }))
end

local function is_relative(src)
  return not src:match("^%a[%w+.-]*:") and not src:match("^/") and not src:match("^#")
end

local function mounted(target)
  local path = target:gsub("^file://", "")
  local depth, url = -1, nil
  for _, mount in ipairs(mounts) do
    local prefix, root = mount[1], mount[2]
    if #root > depth and (path == root or path:sub(1, #root + 1) == root .. "/") then
      depth, url = #root, prefix .. path:sub(#root + 1)
    end
  end
  return url
end

local function raw_block(el)
  if not el.format:match("html") then
    return nil
  end
  local thread = parse_thread(el.text)
  if thread then
    return note_div(thread)
  end
  if mounts then
    return el.text:match("^%s*<!%-%-") and {} or pandoc.CodeBlock(el.text)
  end
end

local function raw_inline(el)
  if not el.format:match("html") then
    return nil
  end
  local thread = parse_thread(el.text)
  if thread then
    return note_span(thread)
  end
  if mounts then
    if el.text:match("^<!%-%-") then
      return {}
    end
    return el.text:lower():match("^<br%s*/?>$") and pandoc.LineBreak() or pandoc.Str(el.text)
  end
end

local function code_block(el)
  if el.classes:includes("mermaid") then
    return pandoc.RawBlock("html", '<pre class="mermaid">' .. escape_html(el.text) .. "</pre>")
  end
end

local function image(el)
  if mounts then
    el.src = mounted(el.src) or el.src
    return el
  end
  if srcdir and is_relative(el.src) then
    el.src = "file://" .. srcdir .. "/" .. el.src
    return el
  end
end

local function google_docs(path)
  if path:match("^/spreadsheets") then
    return "googlesheets"
  elseif path:match("^/presentation") then
    return "googleslides"
  end
  return "googledocs"
end

local function atlassian(path)
  return path:match("^/wiki") and "confluence" or "jira"
end

local services = {
  { "github.com", "github" },
  { "linear.app", "linear" },
  { "docs.google.com", google_docs },
  { "drive.google.com", "googledrive" },
  { "meet.google.com", "googlemeet" },
  { "calendar.google.com", "googlecalendar" },
  { "mail.google.com", "gmail" },
  { "cloud.google.com", "googlecloud" },
  { "google.com", "google" },
  { "slack.com", "slack" },
  { "atlassian.net", atlassian },
  { "datadoghq.com", "datadog" },
  { "figma.com", "figma" },
  { "youtube.com", "youtube" },
  { "youtu.be", "youtube" },
  { "arxiv.org", "arxiv" },
  { "reddit.com", "reddit" },
  { "wikipedia.org", "wikipedia" },
  { "x.com", "x" },
  { "twitter.com", "x" },
  { "npmjs.com", "npm" },
  { "pypi.org", "pypi" },
  { "stackoverflow.com", "stackoverflow" },
  { "notion.so", "notion" },
  { "chromatic.com", "chromatic" },
  { "storybook.js.org", "storybook" },
  { "yahoo.com", "yahoo" },
  { "yahooinc.com", "yahoo" },
}

local function service_for(target)
  local host, path = target:match("^%a[%w+.-]*://([^/?#]+)([^?#]*)")
  if not host then
    return nil
  end
  host = host:lower():gsub("^.*@", ""):gsub(":%d+$", "")
  for _, entry in ipairs(services) do
    local domain, svc = entry[1], entry[2]
    if host == domain or host:sub(-#domain - 1) == "." .. domain then
      return type(svc) == "function" and svc(path) or svc
    end
  end
end

local function link(el)
  if mounts then
    el.target = mounted(el.target) or el.target
  end
  local svc = service_for(el.target)
  if svc then
    el.attributes["data-svc"] = svc
  end
  return el
end

local function is_note(b)
  return b.t == "Div" and b.classes:includes("pv")
end

local function skip_note(el)
  if is_note(el) then
    return el, false
  end
end

local function annotate(blocks)
  local out = pandoc.List()
  local i = 1
  while i <= #blocks do
    local block = blocks[i]
    local j = i + 1
    if not is_note(block) then
      while j <= #blocks and is_note(blocks[j]) do
        j = j + 1
      end
    end
    if j > i + 1 then
      local notes = pandoc.Div({ table.unpack(blocks, i + 1, j - 1) }, { class = "notes" })
      local wrapped = block.t == "Header" and { pandoc.Plain({}), block, notes } or { block, notes }
      out:insert(pandoc.Div(wrapped, { class = "annotated" }))
    else
      out:insert(block)
    end
    i = j
  end
  return out
end

local function heading_of(block)
  if block.t == "Header" then
    return block
  end
  if block.t == "Div" and block.classes:includes("annotated") then
    for _, child in ipairs(block.content) do
      if child.t == "Header" then
        return child
      end
    end
  end
end

local entry_text = {
  Span = function(el)
    if el.classes:includes("pv") then
      return {}
    end
  end,
  Note = function()
    return {}
  end,
  RawInline = function()
    return {}
  end,
  Link = function(el)
    return el.content
  end,
  Image = function(el)
    return el.caption
  end,
}

local function entries_of(blocks)
  local entries = pandoc.List()
  local leading = true
  for i, block in ipairs(blocks) do
    local heading = heading_of(block)
    if heading and heading.identifier ~= "" then
      local text = heading.content:walk(entry_text)
      if pandoc.utils.stringify(text):match("%S") then
        entries:insert({ level = heading.level, id = heading.identifier, text = text, index = leading and i or nil })
      end
    end
    leading = leading and (block.t == "RawBlock" or is_note(block))
  end
  return entries
end

local function is_title(entries)
  local first = entries[1]
  if not first or not first.index or first.level ~= 1 then
    return false
  end
  for i = 2, #entries do
    if entries[i].level == 1 then
      return false
    end
  end
  return true
end

local function depth_limit(entries)
  local seen, levels = {}, {}
  for _, entry in ipairs(entries) do
    if not seen[entry.level] then
      seen[entry.level] = true
      levels[#levels + 1] = entry.level
    end
  end
  table.sort(levels)
  return math.max(3, levels[2] or levels[1] or 0)
end

local function entry_tree(entries)
  local root = { level = 0, children = {} }
  local stack = { root }
  for _, entry in ipairs(entries) do
    while stack[#stack].level >= entry.level do
      stack[#stack] = nil
    end
    local node = { level = entry.level, entry = entry, children = {} }
    local parent = stack[#stack]
    parent.children[#parent.children + 1] = node
    stack[#stack + 1] = node
  end
  return root.children
end

local function entry_list(nodes)
  local items = pandoc.List()
  for _, node in ipairs(nodes) do
    local link = pandoc.Link({ pandoc.Span(node.entry.text) }, "#" .. node.entry.id)
    local item = pandoc.List({ pandoc.Plain({ link }) })
    if #node.children > 0 then
      item:insert(entry_list(node.children))
    end
    items:insert(item)
  end
  return pandoc.BulletList(items)
end

local shown = { pagetitle = true, title = true, id = true, status = true, date = true }

local function contents(doc)
  if mounts then
    for key in pairs(doc.meta) do
      if not shown[key] then
        doc.meta[key] = nil
      end
    end
  end
  local entries = entries_of(doc.blocks)
  local title
  if not doc.meta.title and is_title(entries) then
    title = entries:remove(1)
  end
  local limit = depth_limit(entries)
  entries = entries:filter(function(entry)
    return entry.level <= limit
  end)
  doc.meta.contents = nil
  doc.meta.lead = nil
  if #entries > 0 then
    doc.meta.contents = pandoc.MetaBlocks({ entry_list(entry_tree(entries)) })
    if title then
      local lead = pandoc.List()
      for _ = 1, title.index do
        lead:insert(doc.blocks:remove(1))
      end
      doc.meta.lead = pandoc.MetaBlocks(lead)
    end
  end
  return doc
end

return {
  {
    Meta = function(m)
      if m.srcdir then
        srcdir = pandoc.utils.stringify(m.srcdir)
      end
    end,
  },
  {
    traverse = "topdown",
    RawBlock = raw_block,
    RawInline = raw_inline,
    CodeBlock = code_block,
    Image = image,
    Link = link,
  },
  {
    traverse = "topdown",
    Div = skip_note,
    Blocks = annotate,
  },
  {
    Pandoc = contents,
  },
}
