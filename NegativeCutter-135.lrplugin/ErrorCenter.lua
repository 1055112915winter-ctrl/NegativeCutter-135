--[[
  ErrorCenter.lua — 统一错误监测与错因归类

  职责:
    1. 错误分类表（与 src/negativecutter_core/errors.py 的 ERROR_REGISTRY
       逐字同步，由 tests/test_lua_adapter_contracts.py 契约测试保证）
    2. 引擎执行失败 / 引擎 JSON 错误 → 结构化错误码
    3. 错误记录: 内存环形缓冲 + JSONL 持久化（NegativeCutter.errors.jsonl）
    4. 引擎自检（--self-test）的结构化执行
    5. 面向用户的错因文案（类别 + 建议）

  本模块加载时不 import 任何 Lightroom SDK——所有 SDK 访问都在函数内
  惰性进行并有 pcall 保护，保证 dofile 永远安全、错误监测自身绝不抛错。
]]--

local IS_WINDOWS = (WIN_ENV ~= nil or MAC_ENV ~= nil) and WIN_ENV == true
  or ((WIN_ENV == nil and MAC_ENV == nil and type(package) == "table"
    and type(package.config) == "string" and package.config:sub(1, 1) == "\\") and true or false)
local ErrorCenter = {}

ErrorCenter.CATEGORY_LABELS = {
  system = "系统不兼容",
  software = "软件或安装不兼容",
  security = "权限与安全策略",
  file = "文件与照片问题",
  host = "宿主应用问题",
  detection = "检测未匹配",
  unexpected = "未知异常",
}

-- 与 src/negativecutter_core/errors.py 的 ERROR_REGISTRY 保持一致。
-- 每条单独成行以便契约测试按行提取。
ErrorCenter.TAXONOMY = {
  UNSUPPORTED_PLATFORM = { category = "system", hint = "当前仅支持 macOS 与 Windows x64，请在受支持的系统上运行。" },
  UNSUPPORTED_ARCHITECTURE = { category = "system", hint = "引擎与这台 Mac 的 CPU 架构不匹配，请安装对应芯片（Intel / Apple 芯片）版本的插件。" },
  UNSUPPORTED_MACOS_VERSION = { category = "system", hint = "macOS 版本低于引擎最低要求，请升级系统。" },
  DEPENDENCY_LOAD_FAILED = { category = "software", hint = "引擎依赖库加载失败，请重新安装插件。" },
  ENGINE_LOAD_FAILED = { category = "software", hint = "检测引擎启动失败，请重新安装插件；若仍失败请生成反馈包联系作者。" },
  ENGINE_NOT_STARTABLE = { category = "software", hint = "检测引擎进程未能启动，请重新安装插件；若仍失败请生成反馈包联系作者。" },
  ENGINE_MISSING = { category = "software", hint = "未找到检测引擎文件，插件安装不完整，请重新安装插件。" },
  ENGINE_NO_OUTPUT = { category = "software", hint = "检测引擎没有返回结果，请重试；若反复出现请生成反馈包联系作者。" },
  INVALID_ENGINE_OUTPUT = { category = "software", hint = "检测引擎返回了无法解析的结果，请生成反馈包联系作者。" },
  SIGNATURE_OR_GATEKEEPER_BLOCKED = { category = "security", hint = "macOS 安全策略阻止了引擎启动。请按包内 READ-ME-FIRST.txt 解除引擎的隔离属性后重启宿主应用；仍失败请重新安装。" },
  EXECUTION_PERMISSION_DENIED = { category = "security", hint = "检测引擎没有执行权限，请重新安装插件。" },
  QUARANTINE_BLOCKED = { category = "security", hint = "文件带有隔离属性被系统拦截。请按包内 READ-ME-FIRST.txt 对插件目录执行一次 xattr -dr com.apple.quarantine，然后重启宿主应用；不要对整台 Mac 执行。" },
  IMAGE_DECODE_FAILED = { category = "file", hint = "照片文件无法解码，请确认文件未损坏且为受支持的格式（DNG / TIFF / JPEG）。" },
  FILE_NOT_FOUND = { category = "file", hint = "找不到照片文件，请确认文件未被移动或删除。" },
  THUMBNAIL_UNAVAILABLE = { category = "file", hint = "Lightroom 无法生成该照片的预览，请在图库中重建预览后重试。" },
  CATALOG_WRITE_FAILED = { category = "host", hint = "Lightroom 目录写入失败，请确认目录未被锁定且有写入权限。" },
  HOST_SCRIPT_REJECTED = { category = "host", hint = "宿主应用拒绝了脚本操作，请检查宿主应用版本与 系统设置 > 隐私与安全性 中的自动化权限。" },
  PREVIEW_RUNTIME_UNAVAILABLE = { category = "host", hint = "预览运行时不可用，请重启宿主应用后重试。" },
  NO_FRAMES_DETECTED = { category = "detection", hint = "未检测到帧：请确认扫描件包含完整胶片条带，或调整预期帧数 / 胶片格式后重试。" },
  DETECTION_FAILED = { category = "detection", hint = "检测未能给出安全的分帧结果。请确认扫描件包含完整胶片条带，或手动指定胶片格式和帧数后重试。" },
  LOW_CONFIDENCE = { category = "detection", hint = "检测结果置信度低，请逐张预览确认后再应用裁剪。" },
  UNEXPECTED = { category = "unexpected", hint = "未预期的错误，请生成反馈包并联系作者。" },
}

ErrorCenter.maxBuffered = 50    -- 本会话内存缓冲条数上限
ErrorCenter.maxPersisted = 200  -- JSONL 文件保留条数上限

local buffer = {}

-- ------------------------------------------------------------------
-- 分类
-- ------------------------------------------------------------------
function ErrorCenter.classify(code)
  if type(code) ~= "string" or code == "" then code = "UNEXPECTED" end
  code = code:gsub("^%s+", ""):gsub("%s+$", ""):upper()
  local entry = ErrorCenter.TAXONOMY[code] or ErrorCenter.TAXONOMY.UNEXPECTED
  return {
    code = code,
    category = entry.category,
    categoryLabel = ErrorCenter.CATEGORY_LABELS[entry.category] or ErrorCenter.CATEGORY_LABELS.unexpected,
    hint = entry.hint,
  }
end

-- 进程级执行失败（exitCode + stderr/stdout 关键字）→ 错误码。
-- 与 Python 端 detect_thumb.py 的 _error_code 关键字保持一致。
function ErrorCenter.classifyEngineFailure(exitCode, output)
  local text = type(output) == "string" and output:lower() or ""
  if text:find("bad cpu type") or text:find("exec format") then
    return "UNSUPPORTED_ARCHITECTURE"
  end
  if text:find("dyld") or text:find("library not loaded") or text:find("no module named") then
    return "DEPENDENCY_LOAD_FAILED"
  end
  if text:find("code signing") or text:find("operation not permitted") or text:find("killed") then
    return "SIGNATURE_OR_GATEKEEPER_BLOCKED"
  end
  if text:find("permission denied") or text:find("cannot execute") then
    return "EXECUTION_PERMISSION_DENIED"
  end
  if text:find("quarantine") then
    return "QUARANTINE_BLOCKED"
  end
  return "ENGINE_LOAD_FAILED"
end

-- 引擎 JSON 错误载荷 → 错误码（引擎已自带 errorCode 时直接使用）。
function ErrorCenter.classifyEnginePayload(payload)
  if type(payload) == "table" and type(payload.errorCode) == "string" and payload.errorCode ~= "" then
    return payload.errorCode:upper()
  end
  return "UNEXPECTED"
end

-- ------------------------------------------------------------------
-- 最小 JSON 编码（扁平记录 + 可选扁平 context），不依赖 json.lua，
-- 保证 record() 在任何环境（含单元测试）可用。
-- ------------------------------------------------------------------
local function encodeJsonString(value)
  return '"' .. tostring(value)
    :gsub('\\', '\\\\'):gsub('"', '\\"')
    :gsub('\n', '\\n'):gsub('\r', '\\r'):gsub('\t', '\\t') .. '"'
end

local function encodeJson(value)
  local tv = type(value)
  if tv == "string" then return encodeJsonString(value) end
  if tv == "number" then return tostring(value) end
  if tv == "boolean" then return value and "true" or "false" end
  if tv == "table" then
    local parts = {}
    if #value > 0 then
      for _, item in ipairs(value) do parts[#parts + 1] = encodeJson(item) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    for k, v in pairs(value) do
      local kv = type(v)
      if type(k) == "string" and (kv == "string" or kv == "number" or kv == "boolean") then
        parts[#parts + 1] = encodeJsonString(k) .. ":" .. encodeJson(v)
      end
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  return "null"
end

-- ------------------------------------------------------------------
-- 记录持久化
-- ------------------------------------------------------------------
-- 日志目录解析（可被子测试替换）。找不到 Lightroom 日志目录时退回临时目录。
function ErrorCenter._logDir()
  local ok, LrPathUtils = pcall(import, "LrPathUtils")
  if not ok or type(LrPathUtils) ~= "table" then return nil end
  local okUtils, LrFileUtils = pcall(import, "LrFileUtils")

  local homeOk, home = pcall(function() return LrPathUtils.getStandardFilePath("home") end)
  if homeOk and type(home) == "string" then
    local candidates = {}
    if MAC_ENV then
      candidates = {
        "Library/Logs/Adobe/Lightroom/LrClassicLogs",
        "Library/Logs/Adobe/Lightroom",
      }
    elseif WIN_ENV then
      candidates = {
        "AppData/Roaming/Adobe/Lightroom/Logs",
        "AppData/Local/Adobe/Lightroom/Logs",
      }
    end
    for _, rel in ipairs(candidates) do
      local dir = LrPathUtils.child(home, rel)
      local existsOk, exists = pcall(function()
        return okUtils and LrFileUtils.exists(dir)
      end)
      if existsOk and exists then return dir end
    end
  end

  local tempOk, temp = pcall(function() return LrPathUtils.getStandardFilePath("temp") end)
  if tempOk and type(temp) == "string" then return temp end
  return nil
end

function ErrorCenter._storePath()
  local dir = ErrorCenter._logDir()
  if not dir then return nil end
  local ok, LrPathUtils = pcall(import, "LrPathUtils")
  if ok and type(LrPathUtils) == "table" and LrPathUtils.child then
    return LrPathUtils.child(dir, "NegativeCutter.errors.jsonl")
  end
  return dir .. "/NegativeCutter.errors.jsonl"
end

-- 记录一条错误。返回规范化后的记录表；任何持久化失败静默降级为仅内存。
function ErrorCenter.record(entry)
  if type(entry) ~= "table" then return nil end
  local info = ErrorCenter.classify(entry.code)
  local record = {
    ts = os.date("%Y-%m-%d %H:%M:%S"),
    source = tostring(entry.source or "plugin"),
    code = info.code,
    category = info.category,
    categoryLabel = info.categoryLabel,
    message = tostring(entry.message or ""),
    hint = info.hint,
  }
  if type(entry.context) == "table" then record.context = entry.context end

  buffer[#buffer + 1] = record
  while #buffer > ErrorCenter.maxBuffered do table.remove(buffer, 1) end

  pcall(function()
    local path = ErrorCenter._storePath()
    if not path then return end
    local lines = {}
    local f = io.open(path, "r")
    if f then
      for line in f:lines() do
        if line ~= "" then lines[#lines + 1] = line end
      end
      f:close()
    end
    lines[#lines + 1] = encodeJson(record)
    while #lines > ErrorCenter.maxPersisted do table.remove(lines, 1) end
    local out = io.open(path, "w")
    if out then
      out:write(table.concat(lines, "\n") .. "\n")
      out:close()
    end
  end)
  return record
end

-- 最近 n 条（新→旧）。
function ErrorCenter.recent(n)
  n = n or 20
  local result = {}
  for i = #buffer, math.max(1, #buffer - n + 1), -1 do
    result[#result + 1] = buffer[i]
  end
  return result
end

-- 供测试与打包复用：直接从 JSONL 读取历史记录（旧→新）。
function ErrorCenter.readPersisted()
  local records = {}
  local ok, path = pcall(ErrorCenter._storePath)
  if not ok or not path then return records end
  local f = io.open(path, "r")
  if not f then return records end
  for line in f:lines() do
    if line ~= "" then records[#records + 1] = line end
  end
  f:close()
  return records
end

-- ------------------------------------------------------------------
-- 摘要与文案
-- ------------------------------------------------------------------
function ErrorCenter.summarize(records)
  local order, counts, firstHint = {}, {}, {}
  for _, record in ipairs(records or {}) do
    local label = record.categoryLabel or ErrorCenter.CATEGORY_LABELS.unexpected
    if not counts[label] then
      counts[label] = 0
      firstHint[label] = record.hint or ""
      order[#order + 1] = label
    end
    counts[label] = counts[label] + 1
  end
  local lines = {}
  for _, label in ipairs(order) do
    local line = string.format("%s ×%d", label, counts[label])
    if firstHint[label] and firstHint[label] ~= "" then
      line = line .. " — 建议: " .. firstHint[label]
    end
    lines[#lines + 1] = line
  end
  return lines
end

function ErrorCenter.userMessage(code, detail)
  local info = ErrorCenter.classify(code)
  local lines = { string.format("错因: %s [%s]", info.categoryLabel, info.code) }
  if detail and detail ~= "" then lines[#lines + 1] = tostring(detail) end
  lines[#lines + 1] = "建议: " .. info.hint
  return table.concat(lines, "\n")
end

-- ------------------------------------------------------------------
-- 引擎自检（--self-test）
-- ------------------------------------------------------------------
local function fileExists(path)
  local ok, f = pcall(io.open, path, "rb")
  if ok and f then f:close(); return true end
  local okUtils, LrFileUtils = pcall(import, "LrFileUtils")
  if okUtils and LrFileUtils and LrFileUtils.exists then
    local okExists, exists = pcall(function() return LrFileUtils.exists(path) end)
    if okExists and exists then return true end
  end
  return false
end

local function shellEscape(value)
  if type(value) ~= "string" then return '""' end
  if IS_WINDOWS then
    local escaped = value:gsub('"', '\\"'):gsub('\\+$', function(slashes) return slashes .. slashes end)
    return '"' .. escaped .. '"'
  end
  return '"' .. value:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('%$', '\\$')
    :gsub('`', '\\`'):gsub('\n', '\\n') .. '"'
end

function ErrorCenter.enginePath()
  if not (_PLUGIN and _PLUGIN.path) then return nil end
  local ok, LrPathUtils = pcall(import, "LrPathUtils")
  if not ok or type(LrPathUtils) ~= "table" then return nil end
  local exeName = IS_WINDOWS and "NegativeCutter.exe" or "NegativeCutter"
  local onedir = LrPathUtils.child(_PLUGIN.path, "NegativeCutter")
  local executable = LrPathUtils.child(onedir, exeName)
  if fileExists(executable) then return executable end
  executable = LrPathUtils.child(_PLUGIN.path, exeName)
  if fileExists(executable) then return executable end
  return nil
end

-- 返回 { ok=bool, code=string, payload=table|nil, output=string, enginePath=string|nil }
function ErrorCenter.runEngineSelfTest()
  local path = ErrorCenter.enginePath()
  if not path then
    return { ok = false, code = "ENGINE_MISSING", payload = nil, output = "", enginePath = nil }
  end
  local okP, LrPathUtils = pcall(import, "LrPathUtils")
  local okT, LrTasks = pcall(import, "LrTasks")
  if not (okP and okT and type(LrTasks) == "table" and LrTasks.execute) then
    return { ok = false, code = "ENGINE_NOT_STARTABLE", payload = nil, output = "", enginePath = path }
  end

  local outputPath = LrPathUtils.child(
    LrPathUtils.getStandardFilePath("temp"),
    "negativecutter-plugin-self-test.json"
  )
  local command = shellEscape(path) .. " --self-test > " .. shellEscape(outputPath) .. " 2>&1"
  local exitCode = LrTasks.execute(command)
  local file = io.open(outputPath, "r")
  local output = file and (file:read("*a") or "") or ""
  if file then file:close() end
  pcall(function()
    local LrFileUtils = import("LrFileUtils")
    if LrFileUtils and LrFileUtils.delete then LrFileUtils.delete(outputPath) end
  end)

  local payload
  local firstBrace = output:find("{")
  if firstBrace then
    local okJson, json = pcall(dofile, LrPathUtils.child(_PLUGIN.path, "json.lua"))
    if okJson and type(json) == "table" and json.decode then
      local okDecode, decoded = pcall(function() return json.decode(output:sub(firstBrace)) end)
      if okDecode and type(decoded) == "table" then payload = decoded end
    end
  end

  if exitCode == 0 and payload and payload.ok == true then
    return { ok = true, code = "OK", payload = payload, output = output, enginePath = path }
  end

  local code
  if payload and payload.errorCode then
    code = payload.errorCode
  else
    code = ErrorCenter.classifyEngineFailure(exitCode, output)
    if code == "ENGINE_LOAD_FAILED" then
      -- 无诊断 JSON 且无已知系统关键字：进程根本没起来
      code = "ENGINE_NOT_STARTABLE"
    end
  end
  return { ok = false, code = code, payload = payload, output = output, enginePath = path }
end

return ErrorCenter
