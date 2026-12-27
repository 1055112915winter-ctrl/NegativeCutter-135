--[[
  DustAgent: generate a repaired TIFF beside the source photo.

  Render the selected Lightroom edit before running the repair engine.
]]

local LrExportSession = import 'LrExportSession'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrTasks = import 'LrTasks'
local json = dofile(LrPathUtils.child(_PLUGIN.path, "json.lua"))

local DustAgent = {}

local IS_WINDOWS = (WIN_ENV ~= nil or MAC_ENV ~= nil) and WIN_ENV == true
  or ((WIN_ENV == nil and MAC_ENV == nil and type(package) == "table"
    and type(package.config) == "string" and package.config:sub(1, 1) == "\\") and true or false)

local function shellEscape(value)
  value = tostring(value)
  if IS_WINDOWS then
    local escaped = value:gsub('"', '\\"'):gsub('\\+$', function(slashes) return slashes .. slashes end)
    return '"' .. escaped .. '"'
  end
  return "'" .. value:gsub("'", "'\\''") .. "'"
end

local function fileExists(path)
  return type(path) == "string" and LrFileUtils.exists(path) == "file"
end

local function finiteNumber(value, fallback)
  value = tonumber(value)
  if value == nil or value ~= value or value == math.huge or value == -math.huge then
    return fallback
  end
  return value
end

local function enginePath()
  local onedir = LrPathUtils.child(_PLUGIN.path, "NegativeCutter")
  local exeName = IS_WINDOWS and "NegativeCutter.exe" or "NegativeCutter"
  local candidate = LrPathUtils.child(onedir, exeName)
  if fileExists(candidate) then return candidate end
  candidate = LrPathUtils.child(_PLUGIN.path, exeName)
  if fileExists(candidate) then return candidate end
  return nil
end

local function workDir()
  local temp = LrPathUtils.getStandardFilePath("temp") or "/tmp"
  local dir = LrPathUtils.child(temp, "NegativeCutterDust")
  if not LrFileUtils.exists(dir) then LrFileUtils.createAllDirectories(dir) end
  return dir
end

local function allocateOutput(sourcePath)
  local directory = LrPathUtils.parent(sourcePath)
  local leaf = LrPathUtils.leafName(sourcePath)
  local base = tostring(leaf or "scan"):gsub("%..+$", "")
  local output = LrPathUtils.child(directory, base .. "_NC除尘.tif")
  local suffix = 1
  while fileExists(output) do
    suffix = suffix + 1
    if suffix > 10000 then return nil, "无法分配修复 TIFF 输出路径" end
    output = LrPathUtils.child(directory, string.format("%s_NC除尘_%d.tif", base, suffix))
  end
  return output
end

-- Let Lightroom handle crop, orientation, virtual copies and negative inversion.
-- The engine drops ICC metadata, so render in sRGB rather than a wide gamut.
local function renderFrame(photo)
  local session = LrExportSession {
    photosToExport = { photo },
    exportSettings = {
      LR_export_destinationType = "specificFolder",
      LR_export_destinationPathPrefix = workDir(),
      LR_export_useSubfolder = false,
      LR_collisionHandling = "rename",
      LR_format = "TIFF",
      LR_tiff_bitDepth = 16,
      LR_tiff_compressionMethod = "compressionMethod_None",
      LR_export_colorSpace = "sRGB",
      LR_size_doConstrain = false,
      LR_outputSharpeningOn = false,
      LR_useWatermark = false,
      LR_reimportExportedPhoto = false,
    },
  }
  for _, rendition in session:renditions() do
    local success, path = rendition:waitForRender()
    if not success then return nil, tostring(path) end
    if fileExists(path) and LrPathUtils.parent(path) == workDir() then return path end
  end
  return nil, "Lightroom 未生成当前画面的临时 TIFF"
end

function DustAgent.repairPhoto(photo, options)
  options = options or {}
  if not options.removeDust and not options.removeStripes then
    return nil, "未选择尘点或竖条纹修复"
  end
  local executable = enginePath()
  if not executable then
    return nil, "检测引擎不存在：请重新安装插件（缺少 NegativeCutter/NegativeCutter）"
  end
  local sourcePath = photo and photo:getRawMetadata("path")
  if type(sourcePath) ~= "string" or sourcePath == "" or not fileExists(sourcePath) then
    return nil, "找不到待修复的原始照片"
  end

  local outputPath, allocateError = allocateOutput(sourcePath)
  if not outputPath then return nil, allocateError end

  local resultPath = LrPathUtils.child(workDir(),
    "repair_" .. tostring(math.random(100000, 999999)) .. ".json")
  local sensitivity = math.max(1, math.floor(finiteNumber(options.sensitivity, 30)))
  local ok, rendered, reason = LrTasks.pcall(function() return renderFrame(photo) end)
  if not ok or not rendered then
    return nil, "导出当前画面失败：" .. tostring(reason or rendered)
  end
  local command = string.format('%s --dust-remove --input %s --output %s --sensitivity %d',
    shellEscape(executable), shellEscape(rendered), shellEscape(outputPath), sensitivity)
  if options.removeStripes then command = command .. ' --stripes' end
  if not options.removeDust then command = command .. ' --no-dust' end
  command = command .. ' > ' .. shellEscape(resultPath) .. ' 2>&1'

  local ran, exitCode = LrTasks.pcall(function() return LrTasks.execute(command) end)
  LrFileUtils.delete(rendered)
  if not ran then return nil, tostring(exitCode) end
  local handle = io.open(resultPath, "r")
  local output = handle and (handle:read("*a") or "") or ""
  if handle then handle:close() end
  LrFileUtils.delete(resultPath)

  -- Engine stdout and stderr share the captured file; scan every line so a
  -- warning emitted before the JSON object cannot mask a successful repair.
  local payload
  for line in output:gmatch("[^\r\n]+") do
    local decodedOk, candidate = pcall(json.decode, line)
    if decodedOk and type(candidate) == "table" then
      payload = candidate
      break
    end
  end
  if exitCode ~= 0 or (type(payload) == "table" and payload.error) then
    local detail = type(payload) == "table" and payload.error
      or (output ~= "" and output or "修复引擎执行失败")
    return nil, tostring(detail)
  end
  if type(payload) ~= "table" or payload.ok ~= true
    or payload.outputPath ~= outputPath or not fileExists(outputPath) then
    return nil, "修复引擎返回了无效结果"
  end
  -- Untagged engine TIFFs are dated by file modification time on import.
  local dateWarning
  if IS_WINDOWS then
    local function psQuote(p) return "'" .. tostring(p):gsub("'", "''") .. "'" end
    local psCmd = string.format(
      'powershell -NoProfile -NonInteractive -Command "$t=(Get-Item -LiteralPath %s).LastWriteTime; (Get-Item -LiteralPath %s).LastWriteTime=$t"',
      psQuote(sourcePath), psQuote(outputPath))
    if LrTasks.execute(psCmd) ~= 0 then dateWarning = "无法同步拍摄时间" end
  elseif LrTasks.execute("/usr/bin/touch -m -r " .. shellEscape(sourcePath) .. " " .. shellEscape(outputPath)) ~= 0 then
    dateWarning = "无法同步拍摄时间"
  end
  return {
    sourcePhoto = photo,
    dateWarning = dateWarning,
    outputPath = outputPath,
    spotCount = math.max(0, math.floor(finiteNumber(payload.spotCount, 0))),
    stripeBands = math.max(0, math.floor(finiteNumber(payload.stripeBands, 0))),
    maskedPixels = math.max(0, math.floor(finiteNumber(payload.maskedPixels, 0))),
    stripePixels = math.max(0, math.floor(finiteNumber(payload.stripePixels, 0))),
    elapsedSec = finiteNumber(payload.elapsedSec, 0),
  }, nil
end

function DustAgent.importRepaired(catalog, repair)
  if type(repair) ~= "table" or type(repair.outputPath) ~= "string"
    or not fileExists(repair.outputPath) then
    return nil, "修复 TIFF 不存在，无法导入 Lightroom"
  end
  local imported, importError
  local ok, unexpected = LrTasks.pcall(function()
    catalog:withWriteAccessDo("导入修复 TIFF", function()
      imported = catalog:addPhoto(repair.outputPath, repair.sourcePhoto, "below")
    end)
  end)
  if not ok then importError = tostring(unexpected) end
  if not imported then
    return nil, "修复 TIFF 导入 Lightroom 失败" .. (importError and (": " .. importError) or "")
  end
  return imported, nil
end

return DustAgent
