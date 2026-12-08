--[[ NegativeCutter 除尘插件初始化 ]]

local LrLogger = import 'LrLogger'

local logger = LrLogger('NegativeCutterDust')
logger:enable("logfile")
logger:trace("=== NegativeCutter Dust Init.lua 已加载 ===")

return {
  logger = logger,
}
