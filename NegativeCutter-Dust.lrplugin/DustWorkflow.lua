--[[
  DustWorkflow: choose options, generate repaired TIFFs for the selected photos,
  import them, and report a summary.
]]

local LrApplication = import 'LrApplication'
local LrBinding = import 'LrBinding'
local LrDialogs = import 'LrDialogs'
local LrFunctionContext = import 'LrFunctionContext'
local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'
local LrView = import 'LrView'

local DustAgent = dofile(LrPathUtils.child(_PLUGIN.path, "DustAgent.lua"))

local SENSITIVITY = {
  { title = "低", value = 15 },
  { title = "标准", value = 30 },
  { title = "高", value = 45 },
}

local function validSensitivity(value)
  for _, option in ipairs(SENSITIVITY) do
    if option.value == value then return value end
  end
end

local function chooseOptions(photoCount)
  return LrFunctionContext.callWithContext("NegativeCutterDust.chooseOptions", function(context)
    local f, bind = LrView.osFactory(), LrView.bind
    local props = LrBinding.makePropertyTable(context)
    props.removeDust = true
    props.removeStripes = false
    local prefs = LrPrefs.prefsForPlugin()
    local initialSensitivity = validSensitivity(prefs.sensitivity) or SENSITIVITY[2].value
    props.sensitivity = initialSensitivity

    local result = LrDialogs.presentModalDialog {
      title = "NegativeCutter - 除尘与竖条纹修复",
      actionVerb = "开始修复",
      cancelVerb = "取消",
      contents = f:column {
        bind_to_object = props,
        spacing = f:control_spacing(),
        f:row {
          f:static_text { title = "检测范围", width = 70 },
          f:checkbox { title = "去除尘点", value = bind "removeDust" },
          f:checkbox { title = "去除竖条纹", value = bind "removeStripes" },
        },
        f:row {
          f:static_text { title = "灵敏度", width = 70 },
          f:popup_menu { value = bind "sensitivity", items = SENSITIVITY, width_in_chars = 12 },
        },
        f:static_text {
          title = string.format("已选 %d 张 · 在原图旁生成 _NC除尘.tif 副本，同名自动编号", photoCount),
          font = "<system/small>",
        },
      },
    }
    if result ~= "ok" then return nil end
    if not props.removeDust and not props.removeStripes then
      LrDialogs.message("NegativeCutter", "请至少选择一项修复。", "info")
      return nil
    end
    local sensitivity = validSensitivity(props.sensitivity) or initialSensitivity
    prefs.sensitivity = sensitivity
    return {
      removeDust = props.removeDust == true,
      removeStripes = props.removeStripes == true,
      sensitivity = sensitivity,
    }
  end)
end

local function runRepair(catalog, photos, options)
  local progress = LrProgressScope { title = "NegativeCutter - 除尘修复", caption = "准备处理" }
  progress:setCancelable(true)

  local copies, warnings = {}, {}
  local stats = { total = #photos, repaired = 0, spotCount = 0, stripeBands = 0, errors = {}, canceled = false }
  for index, photo in ipairs(photos) do
    if progress:isCanceled() then stats.canceled = true; break end
    local name = photo.getFormattedMetadata and photo:getFormattedMetadata("fileName") or "scan"
    progress:setCaption(string.format("%d/%d · 修复 · %s", index, #photos, name))

    local repair, repairError = DustAgent.repairPhoto(photo, options)
    if not repair then
      stats.errors[#stats.errors + 1] = name .. ": " .. tostring(repairError)
    else
      progress:setCaption(string.format("%d/%d · 导入修复 TIFF · %s", index, #photos, name))
      local imported, importError = DustAgent.importRepaired(catalog, repair)
      if not imported then
        stats.errors[#stats.errors + 1] = name .. ": " .. tostring(importError)
      else
        copies[#copies + 1] = imported
        if repair.dateWarning then warnings[#warnings + 1] = name .. ": " .. repair.dateWarning end
        stats.repaired = stats.repaired + 1
        stats.spotCount = stats.spotCount + repair.spotCount
        stats.stripeBands = stats.stripeBands + repair.stripeBands
      end
    end
    progress:setPortionComplete(index, #photos)
  end
  progress:done()
  if #copies > 0 then
    local ok, selected = LrTasks.pcall(function()
      catalog:setSelectedPhotos(copies[1], copies)
      LrTasks.yield()
      return catalog:getTargetPhoto() == copies[1]
    end)
    if not ok or not selected then warnings[#warnings + 1] = "未能选中副本，请展开原图堆叠查看。" end
  end
  stats.warnings = warnings
  return stats
end

local function present(stats)
  local body = string.format("已导入 %d 个修复 TIFF：检出尘点 %d 处，竖条纹 %d 条",
    stats.repaired, stats.spotCount, stats.stripeBands)
  if #stats.warnings > 0 then body = body .. "\n" .. table.concat(stats.warnings, "\n") end
  if stats.canceled then
    body = body .. "\n已取消后续处理，已生成的副本会保留。"
  end
  if #stats.errors > 0 then
    body = body .. "\n失败 " .. #stats.errors .. " 张：\n• " .. table.concat(stats.errors, "\n• ")
  end
  local style = (#stats.errors > 0 and stats.repaired == 0) and "critical" or "info"
  local outcome = "修复完成"
  if stats.canceled then
    outcome = "已取消"
  elseif #stats.errors > 0 then
    outcome = stats.repaired == 0 and "修复失败" or "部分失败"
  end
  LrDialogs.message("NegativeCutter - " .. outcome, body, style)
end

LrTasks.startAsyncTask(function()
  local catalog = LrApplication.activeCatalog()
  local photos = catalog:getTargetPhotos()
  if not photos or #photos == 0 then
    LrDialogs.message("NegativeCutter", "请先选择要修复的扫描照片。", "info")
    return
  end

  local options = chooseOptions(#photos)
  if not options then return end

  local stats = runRepair(catalog, photos, options)
  present(stats)
end)
