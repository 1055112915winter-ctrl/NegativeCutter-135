-- Run from the repository root with Lua 5.1. Pass an optional Modules directory.
local root = (arg and arg[1] or ".") .. "/"
local prefs, interact = {}, nil
local factory = setmetatable({}, {__index=function()
  return function(_, spec) return spec end
end})
local sdk = {
  prefsForPlugin=function() return prefs end,
  child=function() return nil end,
  osFactory=function() return factory end,
  bind=function(key) return key end,
  callWithContext=function(_, fn) return fn({}) end,
  makePropertyTable=function()
    return {addObserver=function(self, _, fn) self.changed=fn end}
  end,
  presentModalDialog=function(dialog)
    local props = dialog.contents.bind_to_object
    for _, row in ipairs(dialog.contents) do
      for _, control in ipairs(row) do
        if control.items then
          local selected = false
          for _, item in ipairs(control.items) do
            if item.value == props[control.value] then selected=true end
          end
          assert(selected, control.value .. " has no selection")
        end
      end
    end
    return interact(props) or "ok"
  end,
}
_PLUGIN = {}
function import() return sdk end
function dofile() return {} end
local file = assert(io.open(root .. "NegativeCutter-Dust.lrplugin/DustWorkflow.lua"))
local dust = assert(loadstring(file:read("*a"):match("^(.-)local function runRepair") .. "return chooseOptions"))()
file:close()
interact=function() end
assert(dust(1).sensitivity == 30)
interact=function(p) p.sensitivity=45 end
assert(dust(1).sensitivity == 45)
interact=function(p) p.sensitivity=15 return "cancel" end
assert(not dust(1))
interact=function() end
assert(dust(1).sensitivity == 45)
prefs.sensitivity=99
assert(dust(1).sensitivity == 30)
local workflow = assert(loadfile(root .. "NegativeCutter-135.lrplugin/RecognitionWorkflow.lua"))().new {
  prefs=prefs, PreviewAgent={},
  ProcessAgent={defaultExpectedFrames=function(h) return h=="35mm" and 36 or 0 end},
  CropCleaner={availableTypes=function() return {{value="negative"},{value="positive"}} end},
}
local function choose(key, mode)
  return workflow.chooseSettings{introFormat="%d",photoCount=1,
    previewPreferenceKey=key or "single",defaultPreviewMode=mode or "per_photo"}
end
local initial=choose()
assert(not initial.formatHint and initial.filmType=="negative" and initial.previewMode=="per_photo")
interact=function(p)
  p.formatIndex,p.filmTypeIndex,p.previewModeIndex=2,2,3
  p.changed()
end
assert(choose().expectedFrames==36)
interact=function(p) p.formatIndex=1 return "cancel" end
assert(not choose())
interact=function() end
local saved=choose()
assert(saved.formatHint=="35mm" and saved.expectedFrames==36 and saved.filmType=="positive" and saved.previewMode=="none")
prefs.batch="obsolete"
assert(choose("batch","batch_uniform").previewMode=="batch_uniform")
interact=function(p) p.formatIndex,p.filmTypeIndex,p.previewModeIndex=nil,99,nil end
assert(choose().previewMode=="none")
print("Dropdown checks passed",root)
