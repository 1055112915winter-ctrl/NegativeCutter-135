--[[
  Feedback.lua
  一键问题反馈 — 菜单薄入口，打包逻辑在 FeedbackPack.lua
]]--

local LrDialogs = import 'LrDialogs'
local LrPathUtils = import 'LrPathUtils'
local LrTasks = import 'LrTasks'
local LrView = import 'LrView'

LrTasks.startAsyncTask(function()
  local FeedbackPack = dofile(LrPathUtils.child(_PLUGIN.path, "FeedbackPack.lua"))
  local zipPath, packError = FeedbackPack.run({ reason = "manual" })

  if not zipPath then
    LrDialogs.message("NegativeCutter - 反馈包生成失败",
      tostring(packError or "未知错误"), "critical")
    return
  end

  local f = LrView.osFactory()

  local contents = f:column {
    spacing = f:control_spacing(),
    f:static_text {
      title = "✅  反馈包已准备好",
      font = "<system/bold>",
      height_in_lines = 1,
    },
    f:separator {},
    f:static_text {
      title = "反馈包已保存到桌面，包含诊断信息、错误归类、引擎自检结果和插件日志。\n请将 zip 文件发给作者。",
      height_in_lines = 2,
    },
    f:separator {},
    f:static_text {
      title = zipPath,
      font = "<system/small>",
      selectable = true,
      height_in_lines = 2,
    },
    f:static_text {
      title = "\n小红书：李冬天 SimplyWinter",
      font = "<system/small>",
      height_in_lines = 1,
    },
  }

  LrDialogs.presentModalDialog {
    title = "NegativeCutter - 反馈已就绪",
    contents = contents,
    actionVerb = "关闭",
  }
end)
