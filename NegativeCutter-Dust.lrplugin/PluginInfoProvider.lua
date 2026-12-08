--[[
  PluginInfoProvider.lua
  在 Lightroom 增效工具管理器中显示除尘插件的状态。
]]--

local LrPathUtils = import 'LrPathUtils'
local LrView = import 'LrView'

local function fileExists(path)
  local ok, handle = pcall(io.open, path, "rb")
  if ok and handle then handle:close(); return true end
  return false
end

return {
  sectionsForTopOfDialog = function(f, propertyTable)
    local version = _PLUGIN:getVersion()
    local engine = LrPathUtils.child(_PLUGIN.path, "NegativeCutter/NegativeCutter")
    local engineStatus = fileExists(engine)
      and "已安装（除尘与竖条纹修复可用）"
      or "缺少检测引擎，请重新安装插件"

    return {
      {
        title = "NegativeCutter 除尘",
        f:row {
          f:static_text { title = "版本:", width = 80 },
          f:static_text { title = string.format("%d.%d.%d", version.major, version.minor, version.revision) },
        },
        f:row {
          f:static_text { title = "引擎:", width = 80 },
          f:static_text { title = engineStatus },
        },
        f:static_text {
          title = "选择照片后，从「图库（或文件）→ 增效工具额外信息」运行「除尘与竖条纹修复」。",
          font = "<system/small>",
        },
      },
    }
  end,
}
