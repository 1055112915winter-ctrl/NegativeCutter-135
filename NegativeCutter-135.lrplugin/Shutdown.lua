--[[
  Shutdown.lua
  插件关闭时的清理
]]--

local LrLogger = import 'LrLogger'
local LrPrefs = import 'LrPrefs'
local PreviewAgent = require 'PreviewAgent'

local logger = LrLogger('NegativeCutter')
logger:enable("logfile")
local prefs = LrPrefs.prefsForPlugin()

pcall(function() PreviewAgent.closeAll() end)
logger:trace("NegativeCutter 插件已关闭")
