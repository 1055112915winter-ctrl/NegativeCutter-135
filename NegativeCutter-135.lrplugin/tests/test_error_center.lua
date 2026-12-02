--[[
  ErrorCenter 单元测试（独立运行，无需 Lightroom）

  用法: python3 scripts/run_lua_test.py NegativeCutter-135.lrplugin/tests/test_error_center.lua

  ErrorCenter.lua 模块级不 import 任何 SDK，可直接 dofile；
  持久化路径通过替换 ErrorCenter._logDir 指向临时目录隔离。
]]--

local plugin = (debug.getinfo(1).source:match("@?(.*/)") or "./") .. "../"
local ErrorCenter = dofile(plugin .. "ErrorCenter.lua")

local passCount, failCount = 0, 0
local function check(condition, message)
  if condition then
    passCount = passCount + 1
  else
    failCount = failCount + 1
    print("FAIL: " .. message)
  end
end

-- 分类：已知码、大小写归一、未知码回退
do
  local info = ErrorCenter.classify("UNSUPPORTED_ARCHITECTURE")
  check(info.category == "system" and info.categoryLabel == "系统不兼容", "arch code must be system category")
  check(info.hint:find("CPU 架构") ~= nil, "arch hint should mention CPU architecture")
  check(ErrorCenter.classify(" no_frames_detected ").code == "NO_FRAMES_DETECTED", "classify must normalize case/space")
  local fallback = ErrorCenter.classify("TOTALLY_UNKNOWN")
  check(fallback.category == "unexpected" and fallback.categoryLabel == "未知异常", "unknown code must fall back to unexpected")
  check(ErrorCenter.classify(nil).code == "UNEXPECTED" and ErrorCenter.classify("").code == "UNEXPECTED", "empty code must be UNEXPECTED")
end

-- 引擎进程级失败关键字判定
do
  check(ErrorCenter.classifyEngineFailure(32512, "dyld: Library not loaded: /usr/local/lib/libpng.dylib") == "DEPENDENCY_LOAD_FAILED", "dyld must map to dependency load")
  check(ErrorCenter.classifyEngineFailure(32512, "Bad CPU type in executable") == "UNSUPPORTED_ARCHITECTURE", "bad cpu type must map to architecture")
  check(ErrorCenter.classifyEngineFailure(9, "killed: 9") == "SIGNATURE_OR_GATEKEEPER_BLOCKED", "killed must map to gatekeeper")
  check(ErrorCenter.classifyEngineFailure(1, "Operation not permitted") == "SIGNATURE_OR_GATEKEEPER_BLOCKED", "not permitted must map to gatekeeper")
  check(ErrorCenter.classifyEngineFailure(1, "posix_spawn: Permission denied") == "EXECUTION_PERMISSION_DENIED", "permission denied must map to permission")
  check(ErrorCenter.classifyEngineFailure(1, "cannot execute binary file") == "EXECUTION_PERMISSION_DENIED", "cannot execute must map to permission")
  check(ErrorCenter.classifyEngineFailure(1, "Traceback (most recent call last)...") == "ENGINE_LOAD_FAILED", "generic failure must map to engine load")
  check(ErrorCenter.classifyEngineFailure(127, nil) == "ENGINE_LOAD_FAILED", "nil output must not crash classification")
end

-- 引擎 JSON 载荷判定
do
  check(ErrorCenter.classifyEnginePayload({ errorCode = "image_decode_failed" }) == "IMAGE_DECODE_FAILED", "payload errorCode must normalize to upper")
  check(ErrorCenter.classifyEnginePayload({ error = "boom" }) == "UNEXPECTED", "payload without code must be UNEXPECTED")
  check(ErrorCenter.classifyEnginePayload(nil) == "UNEXPECTED", "nil payload must be UNEXPECTED")
end

-- 记录：内存缓冲 + recent 顺序 + 持久化 JSONL + 截断
do
  local tmpDir = os.tmpname()
  os.remove(tmpDir)
  tmpDir = tmpDir .. ".d"
  -- 只用纯 io 建目录：测试环境无 LrFileUtils
  os.execute('mkdir -p "' .. tmpDir .. '"')
  local storePath = tmpDir .. "/NegativeCutter.errors.jsonl"
  ErrorCenter._logDir = function() return tmpDir end
  -- import 在纯 Lua 下不存在，_storePath 的 pcall 捕获后回落到字符串拼接分支

  ErrorCenter.maxPersisted = 5

  local rec = ErrorCenter.record({ code = "NO_FRAMES_DETECTED", source = "engine", message = "未检测到帧",
    context = { expectedFrames = 6 } })
  check(rec ~= nil and rec.code == "NO_FRAMES_DETECTED" and rec.category == "detection", "record must normalize via classify")
  check(rec.ts:match("^%d%d%d%d%-%d%d%-%d%d") ~= nil, "record must carry timestamp")

  ErrorCenter.record({ code = "IMAGE_DECODE_FAILED", source = "engine", message = "解码失败" })
  local recent = ErrorCenter.recent(10)
  check(#recent >= 2 and recent[1].code == "IMAGE_DECODE_FAILED" and recent[2].code == "NO_FRAMES_DETECTED",
    "recent must return newest first")

  -- 持久化 + 截断
  for i = 1, 7 do
    ErrorCenter.record({ code = "ENGINE_LOAD_FAILED", message = "fail " .. i })
  end
  local f = assert(io.open(storePath, "r"))
  local lines = {}
  for line in f:lines() do lines[#lines + 1] = line end
  f:close()
  check(#lines == ErrorCenter.maxPersisted, "store must be truncated to maxPersisted, got " .. #lines)
  check(lines[#lines]:find("fail 7") ~= nil, "store must keep the newest records")
  check(lines[1]:find('"code":"ENGINE_LOAD_FAILED"') ~= nil, "jsonl line must carry code")
  check(lines[1]:find('"categoryLabel":"软件或安装不兼容"') ~= nil, "jsonl line must carry category label")

  -- readPersisted
  local persisted = ErrorCenter.readPersisted()
  check(#persisted == ErrorCenter.maxPersisted, "readPersisted must return all stored lines")

  os.remove(storePath)
  os.remove(tmpDir)
end

-- 持久化失败静默降级：_logDir 指向不存在路径时 record 不抛错
do
  ErrorCenter._logDir = function() return nil end
  local ok = pcall(ErrorCenter.record, { code = "UNEXPECTED", message = "no store" })
  check(ok, "record must never raise when persistence unavailable")
end

-- summarize 聚合
do
  local lines = ErrorCenter.summarize({
    { categoryLabel = "系统不兼容", hint = "升级系统" },
    { categoryLabel = "系统不兼容", hint = "升级系统" },
    { categoryLabel = "检测未匹配", hint = "调整帧数" },
  })
  check(#lines == 2, "summarize must group by label")
  check(lines[1]:find("系统不兼容 ×2") ~= nil and lines[1]:find("升级系统") ~= nil, "first group must aggregate count and hint")
  check(lines[2]:find("检测未匹配 ×1") ~= nil, "second group must aggregate")
  check(#ErrorCenter.summarize({}) == 0 and #ErrorCenter.summarize(nil) == 0, "empty summarize must be empty")
end

-- userMessage 文案
do
  local text = ErrorCenter.userMessage("UNSUPPORTED_MACOS_VERSION", "macOS 12.0")
  check(text:find("错因: 系统不兼容 [UNSUPPORTED_MACOS_VERSION]", 1, true) ~= nil, "userMessage must lead with cause")
  check(text:find("macOS 12.0", 1, true) ~= nil and text:find("建议: ", 1, true) ~= nil, "userMessage must include detail and hint")
end

print(string.format("test_error_center: %d passed, %d failed", passCount, failCount))
if failCount > 0 then os.exit(1) end
