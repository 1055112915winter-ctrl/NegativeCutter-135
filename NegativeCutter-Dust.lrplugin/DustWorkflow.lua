--[[
  DustWorkflow: choose options, generate repaired TIFFs for the selected photos,
  import them, and report a summary.
]]

local LrApplication = import 'LrApplication'
local LrBinding = import 'LrBinding'
local LrDialogs = import 'LrDialogs'
local LrFunctionContext = import 'LrFunctionContext'
local LrPathUtils = import 'LrPathUtils'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'
local LrView = import 'LrView'

local DustAgent = dofile(LrPathUtils.child(_PLUGIN.path, "DustAgent.lua"))

local SENSITIVITY = {
  { title = "保守", value = 15 },
  { title = "标准", value = 30 },
  { title = "强力", value = 45 },
}

local function chooseOptions(photoCount)
  return LrFunctionContext.callWithContext("NegativeCutterDust.chooseOptions", function(context)
    local f, bind = LrView.osFactory(), LrView.bind
    local props = LrBinding.makePropertyTable(context)
    props.removeDust = true
    props.removeStripes = false
    props.sensitivityIndex = 2

    local items = {}
    for _, entry in ipairs(SENSITIVITY) do items[#items + 1] = entry.title end

    local result = LrDialogs.presentModalDialog {
      title = "NegativeCutter - 除尘与竖条纹修复",
      actionVerb = "开始修复",
      cancelVerb = "取消",
      contents = f:column {
        bind_to_object = props,
        spacing = f:control_spacing(),
        f:static_text { title = string.format("将为 %d 张照片生成修复 TIFF 副本（原图不变）", photoCount) },
        f:checkbox { title = "去除尘点", value = bind "removeDust" },
        f:checkbox { title = "去除竖条纹", value = bind "removeStripes" },
        f:row {
          f:static_text { title = "灵敏度:", width = 70 },
          f:popup_menu { value = bind "sensitivityIndex", items = items, width_in_chars = 12 },
        },
        f:static_text {
          title = "输出为原图旁的 _NC除尘.tif；同名文件已存在时会追加序号。",
          font = "<system/small>",
        },
        f:static_text {
          title = "本插件按上面的选项批量修复；需要逐点预览、点击排除误检时，请用 NegativeCutter Dust 独立 App。",
          font = "<system/small>",
        },
      },
    }
    if result ~= "ok" then return nil end
    if not props.removeDust and not props.removeStripes then
      LrDialogs.message("NegativeCutter", "请至少选择一项修复。", "info")
      return nil
    end
    return {
      removeDust = props.removeDust == true,
      removeStripes = props.removeStripes == true,
      sensitivity = SENSITIVITY[props.sensitivityIndex].value,
    }
  end)
end

local function runRepair(catalog, photos, options)
  local progress = LrProgressScope { title = "NegativeCutter - 除尘修复", caption = "准备处理" }
  progress:setCancelable(true)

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
        stats.repaired = stats.repaired + 1
        stats.spotCount = stats.spotCount + repair.spotCount
        stats.stripeBands = stats.stripeBands + repair.stripeBands
      end
    end
    progress:setPortionComplete(index, #photos)
  end
  progress:done()
  return stats
end

local function present(stats)
  local body = string.format("已导入 %d 个修复 TIFF：检出尘点 %d 处，竖条纹 %d 条",
    stats.repaired, stats.spotCount, stats.stripeBands)
  if stats.canceled then
    body = body .. "\n已在处理下一张前取消，已完成的修复 TIFF 不会回滚。"
  end
  if #stats.errors > 0 then
    body = body .. "\n失败 " .. #stats.errors .. " 张：\n• " .. table.concat(stats.errors, "\n• ")
  end
  local style = (#stats.errors > 0 and stats.repaired == 0) and "critical" or "info"
  LrDialogs.message("NegativeCutter - 除尘完成", body, style)
end

LrTasks.startAsyncTask(function()
  local catalog = LrApplication.activeCatalog()
  local photos = catalog:getTargetPhotos()
  if not photos or #photos == 0 then
    LrDialogs.message("NegativeCutter", "请先选择要处理扫描照片。", "info")
    return
  end

  local options = chooseOptions(#photos)
  if not options then return end

  local stats = runRepair(catalog, photos, options)
  present(stats)
end)
