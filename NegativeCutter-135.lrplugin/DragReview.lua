-- Standalone menu entry: open native drag-review window directly for selected scans.
local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'

local pluginPath = _PLUGIN.path
local ProcessAgent = dofile(LrPathUtils.child(pluginPath, "ProcessAgent.lua"))
local CropCleaner = dofile(LrPathUtils.child(pluginPath, "CropCleaner.lua"))
local RecognitionWorkflow = dofile(LrPathUtils.child(pluginPath, "RecognitionWorkflow.lua"))
local PreviewAgent = require 'PreviewAgent'
local prefs = LrPrefs.prefsForPlugin()

local workflow = RecognitionWorkflow.new {
  ProcessAgent = ProcessAgent,
  CropCleaner = CropCleaner,
  PreviewAgent = PreviewAgent,
  prefs = prefs,
}

LrTasks.startAsyncTask(function()
  local catalog = LrApplication.activeCatalog()
  local photos = catalog:getTargetPhotos()
  if not photos or #photos == 0 then
    LrDialogs.message("NegativeCutter", "请先选择要处理的胶片扫描文件", "info")
    return
  end

  local progress = LrProgressScope { title = "NegativeCutter - 框位拖拽微调", caption = "准备处理" }
  progress:setCancelable(true)
  local formatHint = (type(prefs.formatHint) == "string" and prefs.formatHint ~= "") and prefs.formatHint or nil
  local isWindows
  if WIN_ENV ~= nil or MAC_ENV ~= nil then
    isWindows = WIN_ENV == true
  else
    isWindows = type(package) == "table" and type(package.config) == "string"
      and package.config:sub(1, 1) == "\\"
  end
  if isWindows then
    LrDialogs.message("NegativeCutter - 框位拖拽微调",
      "Windows 预览版暂不支持原生拖拽复核窗，本次已切换为逐张预览复核。", "info")
  end
  local settings = {
    expectedFrames = tonumber(prefs.expectedFrames)
      or ProcessAgent.defaultExpectedFrames(formatHint or ""),
    formatHint = formatHint,
    filmType = prefs.filmType or "negative",
    previewMode = isWindows and "per_photo" or "drag_review",
  }
  local stats = workflow.runRecognition(catalog, photos, settings, nil, { progress = progress })
  workflow.presentOutcome(stats, false)
end)

return {}
