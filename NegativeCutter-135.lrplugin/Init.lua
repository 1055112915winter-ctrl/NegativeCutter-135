--[[
  NegativeCutter 插件初始化
  在插件加载时执行
]]--

local LrLogger = import 'LrLogger'
local LrPathUtils = import 'LrPathUtils'
local LrTasks = import 'LrTasks'
local PreviewRuntime = require 'PreviewRuntime'
local ProcessAgent = require 'ProcessAgent'

local logger = LrLogger('NegativeCutterInit')
logger:enable("logfile")

logger:trace("=== NegativeCutter Init.lua 已加载 ===")

-- Mark this session and remove only directories belonging to an older session.
local previewRoot = (LrPathUtils and LrPathUtils.getStandardFilePath and
    LrPathUtils.getStandardFilePath('temp')) or "/tmp"
previewRoot = previewRoot .. "/NegativeCutterPreview"
local previewOk, previewError = pcall(function()
  PreviewRuntime.current(ProcessAgent, { previewRoot = previewRoot })
end)
if not previewOk then logger:error("Preview runtime initialization failed: " .. tostring(previewError)) end

-- 验证：写临时日志文件
pcall(function()
    local f = io.open("/tmp/negativecutter_init_loaded.log", "a")
    if f then
        f:write("Init.lua loaded: " .. os.date("%Y-%m-%d %H:%M:%S") .. "\n")
        f:close()
    end
end)

-- 启动时引擎自检：系统/环境不兼容在第一次检测前就被监测出来并主动报错。
-- 健康环境完全无感知（只写一条 trace 日志）。
LrTasks.startAsyncTask(function()
  local ErrorCenter = dofile(LrPathUtils.child(_PLUGIN.path, "ErrorCenter.lua"))
  local check = ErrorCenter.runEngineSelfTest()
  if check and check.ok then
    logger:trace("引擎自检通过")
    return
  end

  local code = (check and check.code) or "ENGINE_LOAD_FAILED"
  local detail = (check and check.payload and check.payload.error)
    or (check and check.output and check.output:gsub("%s+", " "):sub(1, 300))
    or ""
  logger:error("引擎自检失败 [" .. tostring(code) .. "]: " .. detail)
  ErrorCenter.record({ code = code, source = "startup", message = detail })

  local LrDialogs = import 'LrDialogs'
  local choice = LrDialogs.confirm(
    "NegativeCutter - 引擎自检失败",
    ErrorCenter.userMessage(code, detail),
    "生成反馈包", "忽略"
  )
  if choice == "ok" then
    local FeedbackPack = dofile(LrPathUtils.child(_PLUGIN.path, "FeedbackPack.lua"))
    local zipPath, packError = FeedbackPack.run({ reason = "startup" })
    if zipPath then
      LrDialogs.message("NegativeCutter - 反馈已就绪",
        "反馈包已保存到桌面：\n" .. zipPath .. "\n\n请将 zip 文件发给作者。\n小红书：李冬天 SimplyWinter", "info")
    else
      LrDialogs.message("NegativeCutter - 反馈包生成失败",
        tostring(packError or "未知错误"), "critical")
    end
  end
end)
