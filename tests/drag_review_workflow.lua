local root = (arg and arg[1] or ".") .. "/"
local prefs = {}
local factory = setmetatable({}, {__index=function() return function(_, spec) return spec end end})
local sdk = {
  prefsForPlugin=function() return prefs end,
  child=function(a,b) return a.."/"..b end,
  osFactory=function() return factory end,
  bind=function(key) return key end,
  callWithContext=function(_, fn) return fn({}) end,
  makePropertyTable=function() return {addObserver=function() end} end,
  presentModalDialog=function() return "ok" end,
  pcall=pcall,
}
_PLUGIN = {path="."}
function import() return sdk end
function dofile()
  return {record=function() end, summarize=function() return {} end, recent=function() return {} end}
end

local workflow = assert(loadfile(root .. "NegativeCutter-135.lrplugin/RecognitionWorkflow.lua"))().new {
  prefs=prefs, PreviewAgent={},
  ProcessAgent={defaultExpectedFrames=function() return 0 end},
  CropCleaner={availableTypes=function() return {{value="negative"}} end},
}
local entry = io.open(root .. "NegativeCutter-135.lrplugin/DragReview.lua", "r")
assert(entry, "standalone DragReview.lua entry must exist")
entry:close()
local info = io.open(root .. "NegativeCutter-135.lrplugin/Info.lua", "r"):read("*a")
assert(info:find('file = "DragReview.lua"', 1, true), "Info.lua must expose standalone drag review menu item")

local dragCalled, canceledCreations = false, 0
local alignLeft, copyLeft
local fakeProcess = {
  detectPhoto=function() return {fileName="a.tif", photo={}, thumbnailPath="/tmp/t.jpg"} end,
  previewPayload=function() return {frames={{relativeTop=0.1, relativeBottom=0.5, relativeLeft=0.1, relativeRight=0.5}}, sourceWidth=100, sourceHeight=200} end,
  dragReviewFrames=function(req)
    dragCalled = true
    assert(req.frames and req.thumbnailPath=="/tmp/t.jpg" and req.sourceWidth==100)
    return {status="confirmed", frames={{relativeTop=0.1, relativeBottom=0.5, relativeLeft=0.25, relativeRight=0.8}}}
  end,
  alignPreviewFrames=function(detection, frames)
    alignLeft = frames[1].relativeLeft
    return {fileName=detection.fileName, frames=frames}
  end,
  createVirtualCopies=function(_, detection)
    copyLeft = detection.frames[1].relativeLeft
    return {status="success", createdCount=1, attemptedFrames=1, errors={}, warnings={}}
  end,
}
local wf = assert(loadfile(root .. "NegativeCutter-135.lrplugin/RecognitionWorkflow.lua"))().new {
  prefs=prefs, PreviewAgent={}, ProcessAgent=fakeProcess,
  CropCleaner={availableTypes=function() return {{value="negative"}} end},
}
local progress = {setCaption=function() end, setPortionComplete=function() end, isCanceled=function() return false end, done=function() end}
local summary = wf.runRecognition({}, {{}}, {previewMode="drag_review", expectedFrames=0, filmType="negative"},
  nil, {progress=progress})
assert(dragCalled and summary.created==1, "confirmed drag review should create copies")
assert(alignLeft==0.25 and copyLeft==0.25, "per-frame dragged left bound must reach createVirtualCopies")

fakeProcess.dragReviewFrames = function() return {status="canceled", frames={}} end
fakeProcess.createVirtualCopies = function() canceledCreations = canceledCreations + 1 return {status="success", createdCount=0, errors={}} end
local canceled = wf.runRecognition({}, {{}}, {previewMode="drag_review", expectedFrames=0, filmType="negative"},
  nil, {progress=progress})
assert(canceled.canceled==true and canceledCreations==0, "canceled drag review must not create copies")
print("Drag review workflow checks passed")
