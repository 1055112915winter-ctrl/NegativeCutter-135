--[[
  FeedbackPack.lua — 反馈包构建（无 UI）

  由 Feedback.lua（菜单入口）、RecognitionWorkflow.presentOutcome（失败弹窗）
  和 Init.lua（启动自检失败）共用。run() 返回 zipPath 或 nil, err。

  包内容:
    diagnostic.txt       环境信息 + 检测参数 + 照片信息 + 【错误归类】
    engine-self-test.json 引擎 --self-test 结构化结果
    errors.jsonl         近期错误记录（ErrorCenter 持久化）
    logs/                Lightroom 插件日志
]]--

local FeedbackPack = {}

-- 惰性 import：本模块在启动自检等早期时机也可能被加载。
local function sdk(name)
  return import(name)
end

local function pluginPath()
  return _PLUGIN.path
end

-- 单行命令输出（最佳 effort，任何失败返回 nil）
local function commandOutput(cmd)
  local ok, handle = pcall(io.popen, cmd)
  if not ok or not handle then return nil end
  local result = handle:read("*l")
  handle:close()
  if result and #result > 0 then return result end
  return nil
end

-- ------------------------------------------------------------------
-- 环境信息
-- ------------------------------------------------------------------
local function getLightroomVersion()
  local LrPathUtils = sdk('LrPathUtils')
  local LrFileUtils = sdk('LrFileUtils')
  local version = "未知"

  -- 尝试从 macOS Info.plist 读取
  if MAC_ENV then
    local appPaths = {
      "/Applications/Adobe Lightroom Classic.app",
      "/Applications/Adobe Lightroom.app",
    }
    for _, appPath in ipairs(appPaths) do
      local infoPlist = LrPathUtils.child(appPath, "Contents/Info.plist")
      if LrFileUtils.exists(infoPlist) then
        local found = commandOutput('defaults read "' .. appPath .. '/Contents/Info" CFBundleShortVersionString 2>/dev/null')
        if found then
          version = found
          break
        end
      end
    end
  end

  -- 尝试从 Lightroom 安装目录的版本文件读取（Windows / macOS 通用 fallback）
  if version == "未知" then
    local lrRoot = LrPathUtils.getStandardFilePath("home")
    if MAC_ENV then
      lrRoot = LrPathUtils.child(lrRoot, "Library/Application Support/Adobe/Lightroom")
    else
      lrRoot = LrPathUtils.child(lrRoot, "AppData/Roaming/Adobe/Lightroom")
    end
    if LrFileUtils.exists(lrRoot) then
      version = "请手动补充（目录: " .. lrRoot .. "）"
    end
  end

  return version
end

local function getSystemInfo()
  local info = {
    osName = MAC_ENV and "macOS" or (WIN_ENV and "Windows" or "未知"),
    osVersion = "未知",
    arch = "未知",
  }
  if MAC_ENV then
    info.osVersion = commandOutput("sw_vers -productVersion 2>/dev/null") or "未知"
    info.arch = commandOutput("uname -m 2>/dev/null") or "未知"
  elseif WIN_ENV then
    info.arch = commandOutput("echo %PROCESSOR_ARCHITECTURE% 2>nul") or "未知"
  end
  return info
end

local function getPluginVersion()
  local LrPathUtils = sdk('LrPathUtils')
  local info = dofile(LrPathUtils.child(pluginPath(), "Info.lua"))
  return string.format("%d.%d.%d",
    info.VERSION.major, info.VERSION.minor, info.VERSION.revision)
end

-- ------------------------------------------------------------------
-- 诊断信息收集
-- ------------------------------------------------------------------
local function collectDiagnostics()
  local LrApplication = sdk('LrApplication')
  local LrPrefs = sdk('LrPrefs')
  local prefs = LrPrefs.prefsForPlugin()

  local photoLines = {}
  local ok, err = pcall(function()
    local catalog = LrApplication.activeCatalog()
    local selectedPhotos = catalog:getTargetPhotos()
    if selectedPhotos and #selectedPhotos > 0 then
      for i, photo in ipairs(selectedPhotos) do
        if i > 3 then
          table.insert(photoLines, "... 等 " .. #selectedPhotos .. " 张")
          break
        end
        local name = photo:getFormattedMetadata("fileName") or "未知"
        local fullPath = photo:getRawMetadata("path") or "未知"
        local fmt = photo:getRawMetadata("fileFormat") or "未知"
        local dims = photo:getRawMetadata("dimensions")
        local dimStr = dims and (dims.width .. "x" .. dims.height) or "未知"
        local orientation = "未知"
        pcall(function()
          orientation = photo:getRawMetadata("orientation") or "无"
        end)
        table.insert(photoLines, "• " .. name)
        table.insert(photoLines, "  路径: " .. fullPath)
        table.insert(photoLines, "  格式: " .. fmt .. " | 尺寸: " .. dimStr .. " | 方向: " .. orientation)
      end
    else
      table.insert(photoLines, "未选择照片")
    end
  end)
  if not ok then
    photoLines = { "（照片信息收集失败: " .. tostring(err) .. "）" }
  end

  return {
    lrVersion = getLightroomVersion(),
    system = getSystemInfo(),
    pluginVersion = getPluginVersion(),
    photos = table.concat(photoLines, "\n"),
    lastFrames = tostring(prefs.expectedFrames or "未设置"),
    lastFormat = tostring(prefs.filmFormat or "自动"),
    date = os.date("%Y-%m-%d %H:%M:%S"),
  }
end

-- ------------------------------------------------------------------
-- 诊断文本
-- ------------------------------------------------------------------
local REASON_LABELS = {
  manual = "用户手动反馈",
  error_dialog = "检测失败后生成",
  startup = "启动自检失败后生成",
}

local function buildBody(diag, errorRecords, reason)
  local LrPathUtils = sdk('LrPathUtils')
  local ErrorCenter = dofile(LrPathUtils.child(pluginPath(), "ErrorCenter.lua"))

  local lines = {}
  table.insert(lines, "【问题描述】")
  table.insert(lines, "（请在此补充你遇到的问题，可附上截图）")
  table.insert(lines, "")
  table.insert(lines, "---------- 以下信息由插件自动收集 ----------")
  table.insert(lines, "")
  table.insert(lines, "插件版本: " .. diag.pluginVersion)
  table.insert(lines, "Lightroom: " .. diag.lrVersion)
  table.insert(lines, "操作系统: " .. diag.system.osName .. " " .. diag.system.osVersion .. " (" .. diag.system.arch .. ")")
  table.insert(lines, "反馈时间: " .. diag.date)
  table.insert(lines, "触发方式: " .. (REASON_LABELS[reason] or tostring(reason)))
  table.insert(lines, "")
  table.insert(lines, "【检测参数】")
  table.insert(lines, "预期帧数: " .. diag.lastFrames)
  table.insert(lines, "胶片格式: " .. diag.lastFormat)
  table.insert(lines, "")
  table.insert(lines, "【照片信息】")
  table.insert(lines, diag.photos)
  table.insert(lines, "")
  table.insert(lines, "【错误归类】")
  if errorRecords and #errorRecords > 0 then
    for _, summaryLine in ipairs(ErrorCenter.summarize(errorRecords)) do
      table.insert(lines, "• " .. summaryLine)
    end
    table.insert(lines, "")
    for _, record in ipairs(errorRecords) do
      table.insert(lines, string.format("%s  [%s] %s",
        tostring(record.ts or "-"), tostring(record.categoryLabel or "-"), tostring(record.code or "-")))
      table.insert(lines, "  消息: " .. tostring(record.message or "-"))
      table.insert(lines, "  建议: " .. tostring(record.hint or "-"))
    end
  else
    table.insert(lines, "本次会话未记录到错误。")
  end
  table.insert(lines, "")
  table.insert(lines, "【附件说明】")
  table.insert(lines, "本反馈包附带插件日志（logs/）、引擎自检结果（engine-self-test.json）")
  table.insert(lines, "和错误记录（errors.jsonl），是排查问题的核心依据。")
  table.insert(lines, "")
  table.insert(lines, "【联系方式】")
  table.insert(lines, "小红书：李冬天 SimplyWinter")
  table.insert(lines, "")
  return table.concat(lines, "\n")
end

-- ------------------------------------------------------------------
-- Lightroom 插件日志目录
-- ------------------------------------------------------------------
local function findLogDir()
  local LrPathUtils = sdk('LrPathUtils')
  local LrFileUtils = sdk('LrFileUtils')
  local home = LrPathUtils.getStandardFilePath("home")
  local candidates = {}

  if MAC_ENV then
    table.insert(candidates, LrPathUtils.child(home, "Library/Logs/Adobe/Lightroom/LrClassicLogs"))
    table.insert(candidates, LrPathUtils.child(home, "Library/Logs/Adobe/Lightroom"))
  elseif WIN_ENV then
    table.insert(candidates, LrPathUtils.child(home, "AppData/Roaming/Adobe/Lightroom/Logs"))
    table.insert(candidates, LrPathUtils.child(home, "AppData/Local/Adobe/Lightroom/Logs"))
  end

  for _, dir in ipairs(candidates) do
    if LrFileUtils.exists(dir) then
      return dir
    end
  end
  return nil
end

-- ------------------------------------------------------------------
-- 打包
-- ------------------------------------------------------------------
local function writeFile(path, content)
  local f = io.open(path, "w")
  if f then
    f:write(content)
    f:close()
    return true
  end
  return false
end

function FeedbackPack.run(options)
  options = options or {}
  local reason = options.reason or "manual"

  local LrPathUtils = sdk('LrPathUtils')
  local LrFileUtils = sdk('LrFileUtils')
  local LrTasks = sdk('LrTasks')
  local ErrorCenter = dofile(LrPathUtils.child(pluginPath(), "ErrorCenter.lua"))

  local diag = collectDiagnostics()
  local logDir = findLogDir()
  local selfTest = ErrorCenter.runEngineSelfTest()

  local timestamp = os.date("%Y%m%d_%H%M%S")
  local tempDir = LrPathUtils.child(LrPathUtils.getStandardFilePath("temp"), "NC_Feedback_" .. timestamp)
  LrFileUtils.createDirectory(tempDir)

  -- 诊断文本
  writeFile(LrPathUtils.child(tempDir, "diagnostic.txt"),
    buildBody(diag, ErrorCenter.recent(20), reason))

  -- 引擎自检结构化结果
  local selfTestText
  local okJson, json = pcall(dofile, LrPathUtils.child(pluginPath(), "json.lua"))
  if okJson and type(json) == "table" and json.encode then
    local okEncode, encoded = pcall(json.encode, {
      ok = selfTest.ok, code = selfTest.code,
      payload = selfTest.payload, enginePath = selfTest.enginePath,
    })
    if okEncode then selfTestText = encoded end
  end
  if not selfTestText then
    selfTestText = "ok=" .. tostring(selfTest.ok) .. " code=" .. tostring(selfTest.code)
      .. "\n" .. tostring(selfTest.output or "")
  end
  writeFile(LrPathUtils.child(tempDir, "engine-self-test.json"), selfTestText)

  -- 错误记录
  local persisted = ErrorCenter.readPersisted()
  if #persisted > 0 then
    writeFile(LrPathUtils.child(tempDir, "errors.jsonl"),
      table.concat(persisted, "\n") .. "\n")
  end

  -- 复制所有日志到 logs/ 子目录
  if logDir then
    local logsDest = LrPathUtils.child(tempDir, "logs")
    LrFileUtils.createDirectory(logsDest)

    local copyCmd
    if MAC_ENV then
      copyCmd = string.format(
        'sh -c \'for f in "%s"/NegativeCutter*.log; do [ -f "$f" ] && cp "$f" "%s/"; done\'',
        logDir, logsDest
      )
    else
      copyCmd = string.format(
        'powershell -Command "Get-ChildItem -Path \'%s\' -Filter \'NegativeCutter*.log\' | Copy-Item -Destination \'%s\'"',
        logDir, logsDest
      )
    end
    LrTasks.execute(copyCmd)
  end

  -- 打包成 zip
  local desktop = LrPathUtils.getStandardFilePath("desktop")
  local zipPath = LrPathUtils.child(desktop, "NegativeCutter_反馈_" .. timestamp .. ".zip")

  local packCmd
  if MAC_ENV then
    packCmd = string.format('cd "%s" && zip -q -r "%s" .', tempDir, zipPath)
  else
    packCmd = string.format('powershell -Command "Compress-Archive -Path \'%s\\*\' -DestinationPath \'%s\' -Force"', tempDir, zipPath)
  end
  local packExit = LrTasks.execute(packCmd)

  if packExit ~= 0 then
    return nil, "zip 打包命令执行失败 (退出码: " .. tostring(packExit) .. ")"
  end
  local check = io.open(zipPath, "rb")
  if not check then
    return nil, "反馈包未生成: " .. zipPath
  end
  check:close()
  return zipPath, nil
end

return FeedbackPack
