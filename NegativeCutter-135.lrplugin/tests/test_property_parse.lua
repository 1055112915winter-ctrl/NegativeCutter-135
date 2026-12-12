-- Property test for isHorizontal lifting in ProcessAgent.parseJSON (94ecddb).
-- Covers debug.isHorizontal boolean/missing x W>=H / W<H through the real
-- Lua parse path with the bundled pure-Lua json decoder.
local thisDir = debug.getinfo(1).source:match("@?(.*/)") or "./"
local pluginDir = thisDir .. "../"

_G._PLUGIN = { path = pluginDir }
_G.import = function(name)
  if name == "LrLogger" then
    return function()
      return { enable = function() end, trace = function() end, error = function() end }
    end
  elseif name == "LrPathUtils" then
    return {
      child = function(a, b) return a .. "/" .. b end,
      getStandardFilePath = function() return "/tmp" end,
    }
  elseif name == "LrFileUtils" then
    return { exists = function() return false end, createAllDirectories = function() end }
  elseif name == "LrTasks" then
    return { sleep = function() end, execute = function() return 0 end, pcall = pcall }
  elseif name == "LrPrefs" then
    return { prefsForPlugin = function() return {} end }
  end
  error("unexpected Lightroom import: " .. tostring(name))
end

local realDofile = dofile
_G.dofile = function(path)
  if path:match("ThumbnailAgent%.lua$") then return {} end
  if path:match("ApplierAgent%.lua$") then return {} end
  if path:match("CropCleaner%.lua$") then return {} end
  if path:match("ErrorCenter%.lua$") then return {} end
  return realDofile(path)
end

local ProcessAgent = realDofile(pluginDir .. "ProcessAgent.lua")

-- Deterministic sweep mirroring the Python hypothesis generators:
-- debug values {true, false, missing, non-boolean} x dimensions.
local debugCases = {
  { value = true, present = true },
  { value = false, present = true },
  { present = false },
  { value = "yes", present = true, nonBool = true },
  { value = 1, present = true, nonBool = true },
}
local dims = {
  { w = 4000, h = 3000 }, -- W > H
  { w = 3000, h = 4000 }, -- W < H
  { w = 3000, h = 3000 }, -- W == H
  { w = 0, h = 0 },
  { w = 1, h = 10000 },
  { w = 10000, h = 1 },
}

local failures = 0
local total = 0
for _, d in ipairs(debugCases) do
  for _, dim in ipairs(dims) do
    total = total + 1
    local debugField = ""
    if d.present then
      if type(d.value) == "boolean" then
        debugField = string.format(',"debug":{"isHorizontal":%s}', tostring(d.value))
      elseif type(d.value) == "string" then
        debugField = string.format(',"debug":{"isHorizontal":"%s"}', d.value)
      else
        debugField = string.format(',"debug":{"isHorizontal":%s}', tostring(d.value))
      end
    end
    local payload = string.format(
      '{"frameCount":0,"sourceWidth":%d,"sourceHeight":%d%s,"frames":[]}',
      dim.w, dim.h, debugField)
    local result = ProcessAgent.parseJSON(payload)
    local expected
    if d.present and not d.nonBool and type(d.value) == "boolean" then
      expected = d.value
    else
      expected = dim.w >= dim.h
    end
    if result.isHorizontal ~= expected then
      failures = failures + 1
      print(string.format(
        "FAIL debug=%s W=%d H=%d expected %s got %s",
        tostring(d.value), dim.w, dim.h, tostring(expected),
        tostring(result.isHorizontal)))
    end
    -- isHorizontal must never be nil (the 94ecddb bogus-swap precondition)
    if result.isHorizontal == nil then
      failures = failures + 1
      print("FAIL isHorizontal is nil")
    end
  end
end

if failures > 0 then
  error(string.format("test_property_parse: %d/%d failures", failures, total))
end
print(string.format("test_property_parse: %d cases passed", total))
