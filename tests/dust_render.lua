-- Lua 5.1 SDK simulation. No user files are modified.
local root = (arg and arg[1] or "NegativeCutter-Dust.lrplugin") .. "/"
local source = "/照片/未标题(1).tif"
local rendered = "/tmp/NegativeCutterDust/当前帧.tif"
local output = "/照片/未标题(1)_NC除尘.tif"
local photo = {getRawMetadata=function(_,key)
  if key=="path" then return source end
end}
local files = {[source]=true,["./NegativeCutter/NegativeCutter"]=true}
local commands, fail = {}, false
_PLUGIN={path="."}
local sdk={
  child=function(a,b) return a.."/"..b end,
  parent=function(p) return p:match("^(.*)/") end, leafName=function() return "未标题(1).tif" end,
  getStandardFilePath=function() return "/tmp" end,
  createAllDirectories=function() end, exists=function(p) if files[p] then return "file" end end,
  delete=function(p) files[p]=nil end, pcall=pcall,
  execute=function(cmd)
    commands[#commands+1]=cmd
    files[output]=true
    return 0
  end,
}
function import(name)
  if name~="LrExportSession" then return sdk end
  return function(spec)
    local s=spec.exportSettings
    assert(spec.photosToExport[1]==photo and s.LR_format=="TIFF" and s.LR_tiff_bitDepth==16)
    assert(not s.LR_size_doConstrain and not s.LR_reimportExportedPhoto)
    return {renditions=function() return ipairs({{waitForRender=function()
      if fail then return false,"render failed" end
      files[rendered]=true
      return true,rendered
    end}}) end}
  end
end
function dofile() return {decode=function() return {ok=true,outputPath=output} end} end
io.open=function() return {read=function() return "{}" end,close=function() end} end
local agent=assert(loadfile(root.."DustAgent.lua"))()
local result=assert(agent.repairPhoto(photo,{removeDust=true}))
assert(commands[1]:find(rendered,1,true),"engine did not receive Lightroom rendering")
assert(not files[rendered] and files[source])
assert(commands[2]:find("-r",1,true) and commands[2]:find(source,1,true), commands[2])
local catalog={
  withWriteAccessDo=function(_,_,fn) fn() end,
  addPhoto=function(_,path,original,position)
    assert(path==output and original==photo and position=="below")
    return "copy"
  end,
}
assert(agent.importRepaired(catalog,result)=="copy")
files[output]=nil
fail=true
assert(not agent.repairPhoto(photo,{removeDust=true}))
assert(#commands==2)
local origExecute = sdk.execute
sdk.execute = function(cmd)
  if cmd:find("/usr/bin/touch",1,true) then return 1 end
  return origExecute(cmd)
end
files[output]=nil
fail=false
local badTouch = assert(agent.repairPhoto(photo,{removeDust=true}))
assert(badTouch.dateWarning=="无法同步拍摄时间")
sdk.execute = origExecute
print("Dust render checks passed",root)
