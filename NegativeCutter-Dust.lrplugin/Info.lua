--[[
  NegativeCutter-Dust.lrplugin
  Lightroom 除尘插件：为选中照片生成修复 TIFF 副本

  功能: 检测并修补尘点与竖条纹，输出 _NC除尘.tif，不覆盖原图
  版本: 2.5.0
]]--

return {
  LrSdkVersion = 6.0,
  LrSdkMinimumVersion = 5.0,
  LrToolkitIdentifier = 'com.negativecutter.dust',
  LrPluginName = LOC "$$$/NegativeCutterDust/PluginName=NegativeCutter 除尘",
  LrPluginDescription = "为选中的扫描图生成去尘点 / 去竖条纹的修复 TIFF 副本。作者：李冬天（小红书号：李冬天 SimplyWinter）",
  LrPluginInfoUrl = "https://github.com/1055112915winter-ctrl/NegativeCutter-135",
  LrPluginInfoProvider = 'PluginInfoProvider.lua',

  LrExportMenuItems = {
    {
      title = LOC "$$$/NegativeCutterDust/Menu/Repair=除尘与竖条纹修复",
      file = "DustWorkflow.lua",
    },
  },

  LrLibraryMenuItems = {
    {
      title = LOC "$$$/NegativeCutterDust/Menu/Repair=除尘与竖条纹修复",
      file = "DustWorkflow.lua",
    },
  },

  LrPluginInMenu = "Library",
  LrPluginInMonitor = true,
  LrInitPlugin = "Init.lua",
  LrForceInitPlugin = true,

  VERSION = {
    major = 2,
    minor = 5,
    revision = 0,
  },
}
