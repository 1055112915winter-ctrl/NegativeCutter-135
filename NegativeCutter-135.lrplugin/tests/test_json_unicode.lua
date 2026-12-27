--[[
  json.lua Unicode escape regression.

  The packaged engine prints non-ASCII paths as \uXXXX (Python json.dumps
  defaults to ASCII). The dust plugin compares the decoded outputPath with
  its own path; before this regression the decoder left escapes as raw
  bytes, so every Chinese source path failed with "修复引擎返回了无效结果".

  Run: python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_json_unicode.lua
]]--

local base = (debug.getinfo(1).source:match("@?(.*/)") or "./") .. "../"
local copies = {
  ["crop"] = base .. "json.lua",
  ["dust"] = base .. "../NegativeCutter-Dust.lrplugin/json.lua",
}

local passCount, failCount = 0, 0
local function check(condition, message)
  if condition then
    passCount = passCount + 1
  else
    failCount = failCount + 1
    print("FAIL: " .. message)
  end
end

local expectedPath = "/tmp/飞牛-成品/Image 11_NC除尘.tif"
local engineLine = '{"ok":true,"outputPath":"/tmp/\\u98de\\u725b-\\u6210\\u54c1/Image 11_NC\\u9664\\u5c18.tif","spotCount":87472}'

for name, path in pairs(copies) do
  local json = dofile(path)

  local payload = json.decode(engineLine)
  check(type(payload) == "table" and payload.ok == true, name .. ": payload must decode")
  check(payload.outputPath == expectedPath, name .. ": \\uXXXX path must decode to UTF-8")
  check(payload.spotCount == 87472, name .. ": numbers must survive decoding")

  local escapes = json.decode('{"s":"a\\nb\\t\\"c\\"\\\\d\\/e"}')
  check(escapes.s == 'a\nb\t"c"\\d/e', name .. ": standard escapes must decode")

  local emoji = json.decode('{"s":"\\ud83d\\ude00"}')
  check(emoji.s == "😀", name .. ": surrogate pairs must decode")

  local plain = json.decode('{"s":"文件"}')
  check(plain.s == "文件", name .. ": raw UTF-8 must pass through")
end

print(string.format("test_json_unicode: %d passed, %d failed", passCount, failCount))
if failCount > 0 then os.exit(1) end
