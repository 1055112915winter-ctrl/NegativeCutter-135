--[[
  PluginInfoProvider.lua
  提供插件信息到Lightroom
]]--

local LrView = import 'LrView'
local LrPrefs = import 'LrPrefs'
local LrPathUtils = import 'LrPathUtils'
local LrFileUtils = import 'LrFileUtils'

local prefs = LrPrefs.prefsForPlugin()
local ErrorCenter = dofile(LrPathUtils.child(_PLUGIN.path, 'ErrorCenter.lua'))

-- 引擎自检的执行与错因判定统一由 ErrorCenter 承担（--self-test 结构化 JSON）。
local function engineSelfTestStatus()
  local check = ErrorCenter.runEngineSelfTest()
  if check.ok then
    return string.format('✓ 引擎自检通过 (%s, macOS %s)',
      tostring(check.payload and check.payload.architecture or '?'),
      tostring(check.payload and check.payload.macOSVersion or '?'))
  end
  local info = ErrorCenter.classify(check.code)
  local detail = (check.payload and check.payload.error)
    or (check.output or ''):gsub('%s+', ' ')
  if detail == '' then detail = info.hint end
  return string.format('✗ 引擎自检失败 [%s]（%s）%s',
    info.code, info.categoryLabel, detail:sub(1, 240))
end

return {
  sectionsForTopOfDialog = function(f, propertyTable)
    -- 确保默认值
    if not prefs.expectedFrames then
      prefs.expectedFrames = 6
    end

    -- 可靠的存在性检查：LrFileUtils.exists 对无后缀二进制文件可能返回 false
    local function fileExists(path)
      if LrFileUtils.exists(path) then return true end
      -- 二进制模式 + pcall：避免文本模式对 Mach-O 可执行文件异常，也避免 open 抛错
      local ok, f = pcall(io.open, path, "rb")
      if ok and f then f:close(); return true end
      return false
    end

    local detectorScript = LrPathUtils.child(_PLUGIN.path, 'detect_thumb.py')
    local bundledExeDir = LrPathUtils.child(_PLUGIN.path, 'NegativeCutter')
    local bundledExe = LrPathUtils.child(bundledExeDir, 'NegativeCutter')
    if not fileExists(bundledExe) then
      bundledExe = LrPathUtils.child(_PLUGIN.path, 'NegativeCutter')
    end
    local hasScript = fileExists(detectorScript)
    local hasExe = fileExists(bundledExe)
    local scriptStatus
    if hasExe then
      scriptStatus = engineSelfTestStatus()
    elseif hasScript then
      scriptStatus = "✗ 只有开发脚本，未找到可运行的打包引擎（不会回退系统 Python）"
    else
      scriptStatus = "✗ 未找到检测引擎"
    end

    return {
      {
        title = "NegativeCutter 负片裁切插件",
        synopsis = "自动识别135胶片帧并创建虚拟副本",

        f:row {
          f:static_text {
            title = "版本: 2.4.7",
          },
        },

        f:row {
          f:static_text {
            title = "检测脚本状态: " .. scriptStatus,
          },
        },

        f:row {
          f:static_text {
            title = "使用方法:",
            font = "<system/bold>",
          },
        },

        f:static_text {
          title = "1. 在图库中选择DNG/TIFF格式的胶片扫描文件\n" ..
                  "2. 使用菜单: 文件 > 增效工具额外命令 > NegativeCutter > 检测胶片帧\n" ..
                  "3. 插件将自动检测帧边界并创建虚拟副本\n" ..
                  "4. 每个虚拟副本将应用对应的裁剪",
          height_in_lines = 4,
        },
      },
    }
  end,
}
