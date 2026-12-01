local function indent_comments(lines)
  local fence
  local i = 1
  while i <= #lines do
    local line = lines[i]
    local run = line:match("^%s*(```+)[^`]*$") or line:match("^%s*(~~~+)")
    local indent = line:match("^(%s*)<!%-%-")
    if fence then
      if run and run:sub(1, #fence) == fence and line:match("^%s*[`~]+%s*$") then
        fence = nil
      end
    elseif run then
      fence = run
    elseif indent and not line:find("-->", 1, true) then
      local close = i + 1
      while close <= #lines and not lines[close]:find("-->", 1, true) do
        close = close + 1
      end
      if close <= #lines then
        local min = #indent
        for k = i + 1, close do
          if lines[k]:match("%S") then
            min = math.min(min, #lines[k]:match("^%s*"))
          end
        end
        local pad = indent:sub(1, #indent - min)
        for k = i + 1, close do
          if lines[k]:match("%S") then
            lines[k] = pad .. lines[k]
          end
        end
        i = close
      end
    end
    i = i + 1
  end
  return lines
end

function Reader(input)
  local lines = {}
  for line in (tostring(input) .. "\n"):gmatch("(.-)\n") do
    lines[#lines + 1] = line
  end
  return pandoc.read(table.concat(indent_comments(lines), "\n"), "gfm")
end
