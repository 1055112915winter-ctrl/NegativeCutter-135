--[[
  Bundled minimal JSON decoder for NegativeCutter plugin.

  Lightroom Classic ships JSON.lua (uppercase, method-call API) but does
  NOT register a `json` toolkit script — `require("json")` fails with
  "Could not load toolkit script: json". Plugin code loads this file via
  `dofile(LrPathUtils.child(pluginPath, "json.lua"))` (see ProcessAgent.lua
  module-level loader) instead of require().

  Scope: covers the JSON shapes produced by detect_thumb.py and the
  filmcrop_e2e.json watch sidecar — objects, arrays, numbers (int/float/
  negative), booleans, double-quoted strings.
  Strings decode standard escapes (\" \\ \/ \b \f \n \r \t) and \uXXXX,
  including surrogate pairs; non-ASCII paths from the engine arrive as
  \uXXXX and must decode back to UTF-8 for path comparisons.
  Does not support: null in nested positions (returned as nil → key removed).

  A copy lives at tests/mock_sdk/json.lua for vanilla-lua test runs.
]]--

local M = {}

local function skip_ws(s, i)
  while i <= #s do
    local c = s:byte(i)
    if c ~= 32 and c ~= 9 and c ~= 10 and c ~= 13 then return i end
    i = i + 1
  end
  return i
end

local parse_value

local SIMPLE_ESCAPES = {
  ['"'] = '"', ['\\'] = '\\', ['/'] = '/',
  b = '\b', f = '\f', n = '\n', r = '\r', t = '\t',
}

local function utf8_encode(cp)
  if cp <= 0x7F then
    return string.char(cp)
  elseif cp <= 0x7FF then
    return string.char(0xC0 + math.floor(cp / 0x40), 0x80 + cp % 0x40)
  elseif cp <= 0xFFFF then
    return string.char(
      0xE0 + math.floor(cp / 0x1000),
      0x80 + math.floor(cp / 0x40) % 0x40,
      0x80 + cp % 0x40
    )
  end
  return string.char(
    0xF0 + math.floor(cp / 0x40000),
    0x80 + math.floor(cp / 0x1000) % 0x40,
    0x80 + math.floor(cp / 0x40) % 0x40,
    0x80 + cp % 0x40
  )
end

local function parse_string(s, i)
  -- assumes s:sub(i,i) == '"'
  local out = {}
  local j = i + 1
  while j <= #s do
    local c = s:sub(j, j)
    if c == '\\' then
      local esc = s:sub(j + 1, j + 1)
      if esc == 'u' then
        local hex = s:sub(j + 2, j + 5)
        if not hex:match('^%x%x%x%x$') then
          error("bad unicode escape at " .. j)
        end
        local cp = tonumber(hex, 16)
        j = j + 6
        if cp >= 0xD800 and cp <= 0xDBFF then
          local low = s:sub(j, j + 5):match('^\\u(%x%x%x%x)$')
          if low then
            low = tonumber(low, 16)
            if low >= 0xDC00 and low <= 0xDFFF then
              cp = 0x10000 + (cp - 0xD800) * 0x400 + (low - 0xDC00)
              j = j + 6
            end
          end
        end
        out[#out + 1] = utf8_encode(cp)
      elseif SIMPLE_ESCAPES[esc] then
        out[#out + 1] = SIMPLE_ESCAPES[esc]
        j = j + 2
      else
        out[#out + 1] = esc
        j = j + 2
      end
    elseif c == '"' then
      return table.concat(out), j + 1
    else
      out[#out + 1] = c
      j = j + 1
    end
  end
  error("unterminated string at " .. i)
end

local function parse_number(s, i)
  local _, ne = s:find("^[%-%+]?[%d%.]+[eE]?[%-%+]?%d*", i)
  if not ne then error("bad number at " .. i) end
  return tonumber(s:sub(i, ne)), ne + 1
end

local function parse_object(s, i)
  -- assumes s:sub(i,i) == '{'
  local t = {}
  i = skip_ws(s, i + 1)
  if s:sub(i, i) == '}' then return t, i + 1 end
  while i <= #s do
    i = skip_ws(s, i)
    if s:sub(i, i) ~= '"' then error("expected string key at " .. i) end
    local key, ni = parse_string(s, i)
    i = skip_ws(s, ni)
    if s:sub(i, i) ~= ':' then error("expected ':' at " .. i) end
    i = skip_ws(s, i + 1)
    local val, vi = parse_value(s, i)
    if val ~= nil then t[key] = val end
    i = skip_ws(s, vi)
    local c = s:sub(i, i)
    if c == ',' then i = skip_ws(s, i + 1)
    elseif c == '}' then return t, i + 1
    else error("expected ',' or '}' at " .. i) end
  end
  error("unterminated object")
end

local function parse_array(s, i)
  -- assumes s:sub(i,i) == '['
  local t = {}
  i = skip_ws(s, i + 1)
  if s:sub(i, i) == ']' then return t, i + 1 end
  while i <= #s do
    i = skip_ws(s, i)
    local val, ni = parse_value(s, i)
    t[#t + 1] = val
    i = skip_ws(s, ni)
    local c = s:sub(i, i)
    if c == ',' then i = skip_ws(s, i + 1)
    elseif c == ']' then return t, i + 1
    else error("expected ',' or ']' at " .. i) end
  end
  error("unterminated array")
end

parse_value = function(s, i)
  i = skip_ws(s, i)
  local c = s:sub(i, i)
  if c == '{' then return parse_object(s, i)
  elseif c == '[' then return parse_array(s, i)
  elseif c == '"' then return parse_string(s, i)
  elseif c == 't' and s:sub(i, i + 3) == 'true' then return true, i + 4
  elseif c == 'f' and s:sub(i, i + 4) == 'false' then return false, i + 5
  elseif c == 'n' and s:sub(i, i + 3) == 'null' then return nil, i + 4
  elseif c == '-' or c:match("%d") then return parse_number(s, i)
  else error("unexpected char '" .. c .. "' at " .. i) end
end

function M.decode(s)
  if type(s) ~= "string" then error("json.decode: string expected") end
  local val = parse_value(s, 1)
  return val
end

-- Minimal encode for engine request payloads (e.g. ProcessAgent.renderPreview).
-- Supports: nil, boolean, number, string (no \uXXXX), table (array if 1..#t
-- contiguous numeric keys, object otherwise). Strings are escaped for ", \,
-- and control chars 0x00-0x1F per JSON spec; everything else passes through.
local encode_value
local function encode_string(s)
  local r = s:gsub('[\\"%z\1-\31]', function(c)
    if c == '\\' then return '\\\\' end
    if c == '"' then return '\\"' end
    if c == '\n' then return '\\n' end
    if c == '\r' then return '\\r' end
    if c == '\t' then return '\\t' end
    if c == '\b' then return '\\b' end
    if c == '\f' then return '\\f' end
    return string.format('\\u%04x', c:byte())
  end)
  return '"' .. r .. '"'
end

local function is_array(t)
  local n = 0
  for k in pairs(t) do
    if type(k) ~= "number" then return false end
    n = n + 1
  end
  for i = 1, n do
    if t[i] == nil then return false end
  end
  return n
end

encode_value = function(v)
  local tv = type(v)
  if v == nil then return "null"
  elseif tv == "boolean" then return v and "true" or "false"
  elseif tv == "number" then
    if v ~= v or v == math.huge or v == -math.huge then
      error("json.encode: NaN/Inf not allowed")
    end
    return tostring(v)
  elseif tv == "string" then return encode_string(v)
  elseif tv == "table" then
    local n = is_array(v)
    if n then
      local parts = {}
      for i = 1, n do parts[i] = encode_value(v[i]) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    local parts = {}
    for k, vv in pairs(v) do
      if type(k) ~= "string" then error("json.encode: object keys must be strings") end
      parts[#parts + 1] = encode_string(k) .. ":" .. encode_value(vv)
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  error("json.encode: unsupported type " .. tv)
end

function M.encode(v) return encode_value(v) end

return M
