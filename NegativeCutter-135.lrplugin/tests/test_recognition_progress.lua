local thisDir = debug.getinfo(1).source:match("@?(.*/)") or "./"
local pluginDir = thisDir .. "../"
local realDofile, asyncBody = dofile, nil
local ProcessAgent, PreviewAgent = {}, {}

_G._PLUGIN = { path = pluginDir }
_G.__mock_prefs = {}
_G.import = function(name)
  if name == "LrLogger" then return function() return { enable = function() end, trace = function() end, error = function() end } end end
  if name == "LrPathUtils" then return { child = function(a, b) return a .. "/" .. b end } end
  if name == "LrPrefs" then return { prefsForPlugin = function() return _G.__mock_prefs end } end
  if name == "LrTasks" then return { startAsyncTask = function(fn) asyncBody = fn end, pcall = pcall } end
  if name == "LrApplication" or name == "LrDialogs" or name == "LrView" or name == "LrProgressScope" then return {} end
  if name == "LrBinding" or name == "LrFunctionContext" then return {} end
  error("unexpected import " .. tostring(name))
end
_G.dofile = function(path)
  if path:match("ProcessAgent%.lua$") then return ProcessAgent end
  if path:match("CropCleaner%.lua$") then return { availableTypes = function() return {{ value = "negative", display = "负片" }} end } end
  return realDofile(path)
end
_G.require = function(name)
  if name == "PreviewAgent" then return PreviewAgent end
  if name == "PreviewRuntime" then return { current = function() return {} end } end
  error("unexpected require " .. tostring(name))
end

local Entry = realDofile(pluginDir .. "DetectFrames.lua")
assert(type(Entry) == "table" and type(Entry.runRecognition) == "function", "recognition runner must be injectable")
local BatchEntry = realDofile(pluginDir .. "BatchProcess.lua")
assert(type(BatchEntry) == "table" and type(BatchEntry.runRecognition) == "function", "batch runner must be injectable")
assert(type(BatchEntry.outcomePresentation) == "function", "batch outcome presentation must be testable")

local function progress()
  local value = { doneCalls = 0, portions = {}, captions = {}, canceled = false }
  function value:isCanceled() return self.canceled end
  function value:setCaption(caption) self.captions[#self.captions + 1] = caption end
  function value:setPortionComplete(done, total) self.portions[#self.portions + 1] = { done, total } end
  function value:done() self.doneCalls = self.doneCalls + 1 end
  return value
end

local photos = {{ name = "a" }, { name = "b" }}
local catalog = {}

-- Terminal photos alone advance the fixed denominator, and done is exactly once.
do
  local p = progress()
  ProcessAgent.detectPhoto = function(photo, options)
    options.onStage("thumbnail"); options.onStage("recognition")
    return { photo = photo, fileName = photo.name, thumbnailPath = "/thumb.jpg", sourceWidth = 100, sourceHeight = 60, frames = {{}} }
  end
  ProcessAgent.createVirtualCopies = function(_, _, options)
    options.onStage("frame", 1, 1); return { status = "success", createdCount = 1, attemptedFrames = 1, errors = {} }
  end
  ProcessAgent.adjustDetection = function(detection) return detection end
  PreviewAgent.review = function() error("no-preview mode must not open dialog") end
  local stats = Entry.runRecognition(catalog, photos, { previewMode = "none" }, {}, { progress = p })
  assert(stats.processedPhotos == 2 and stats.unprocessedPhotos == 0 and stats.created == 2, "terminal accounting failed")
  assert(#p.portions == 2 and p.portions[1][1] == 1 and p.portions[2][1] == 2 and p.portions[2][2] == 2, "progress denominator changed")
  assert(p.doneCalls == 1 and not stats.canceled and not stats.unexpectedError, "success finalization failed")
end

-- An initial detection failure is terminal for that photo but must not stop a later success.
do
  local p = progress(); local calls = {}
  local orderedPhotos = {{ name = "bad-first" }, { name = "good-second" }}
  ProcessAgent.detectPhoto = function(photo, options)
    calls[#calls + 1] = photo.name
    if photo.name == "bad-first" then return nil, "stable detection failure" end
    options.onStage("thumbnail"); options.onStage("recognition")
    return { photo = photo, fileName = photo.name, thumbnailPath = "/thumb.jpg", sourceWidth = 100, sourceHeight = 60, frames = {{}} }
  end
  ProcessAgent.createVirtualCopies = function(_, _, options)
    options.onStage("frame", 1, 1)
    return { status = "success", createdCount = 1, attemptedFrames = 1, errors = {} }
  end
  local stats = BatchEntry.runRecognition(catalog, orderedPhotos, { previewMode = "none" }, {}, { progress = p })
  assert(calls[1] == "bad-first" and calls[2] == "good-second", "later photo was not attempted after initial failure")
  assert(stats.processedPhotos == 2 and stats.unprocessedPhotos == 0 and stats.created == 1 and #stats.errors == 1,
    "failure-then-success accounting mismatch")
  assert(#p.portions == 2 and p.portions[1][1] == 1 and p.portions[2][1] == 2 and p.portions[2][2] == 2,
    "failure-then-success denominator changed")
  assert(p.doneCalls == 1 and not stats.canceled and not stats.unexpectedError, "failure-then-success finalization failed")
  local title, _, severity = BatchEntry.outcomePresentation(stats)
  assert(title == "NegativeCutter - 部分完成" and severity == "warning", "mixed outcome classification changed")
end

-- A click during synchronous recognition takes effect immediately after recognition returns.
do
  local p = progress(); local copies = 0
  ProcessAgent.detectPhoto = function(photo, options)
    options.onStage("recognition"); p.canceled = true
    return { photo = photo, fileName = photo.name, frames = {{}}, sourceWidth = 1, sourceHeight = 1 }
  end
  ProcessAgent.createVirtualCopies = function() copies = copies + 1 end
  local stats = Entry.runRecognition(catalog, photos, { previewMode = "none" }, {}, { progress = p })
  assert(stats.canceled and stats.processedPhotos == 0 and stats.unprocessedPhotos == 2 and copies == 0, "post-recognition cancel boundary failed")
  assert(p.doneCalls == 1, "cancel must finalize progress once")
end

-- Mid-photo cancellation preserves successful partial copies without making the photo terminal.
do
  local p = progress()
  ProcessAgent.detectPhoto = function(photo) return { photo = photo, fileName = photo.name, frames = {{}, {}}, sourceWidth = 1, sourceHeight = 1 } end
  ProcessAgent.createVirtualCopies = function(_, _, options)
    options.onStage("frame", 1, 2); p.canceled = true
    return { status = "canceled", createdCount = 1, attemptedFrames = 1, errors = {} }
  end
  local stats = Entry.runRecognition(catalog, photos, { previewMode = "none" }, {}, { progress = p })
  assert(stats.canceled and stats.partialCurrent and stats.created == 1, "partial cancel copies were lost")
  assert(stats.processedPhotos == 0 and stats.unprocessedPhotos == 2 and #p.portions == 0, "partial photo became terminal")
end

-- Unexpected errors still finalize progress and are distinct from cancellation.
do
  local p = progress()
  ProcessAgent.detectPhoto = function() error("unexpected boom") end
  local stats = Entry.runRecognition(catalog, photos, { previewMode = "none" }, {}, { progress = p })
  assert(type(stats.unexpectedError) == "string" and not stats.canceled and p.doneCalls == 1, "unexpected error finalization failed")
end

-- A batch with errors and zero successful copies is a failure, not partial completion.
do
  local title, body, severity = BatchEntry.outcomePresentation {
    processedPhotos = 1, unprocessedPhotos = 0, created = 0,
    errors = { "bad detection" }, canceled = false, partialCurrent = false,
  }
  assert(title == "NegativeCutter - 失败" and severity == "critical", "zero-success batch must be classified as failure")
  assert(body:match("创建 0 个虚拟副本") and body:match("错误 1 个"), "failure summary counts changed")
end

-- Per-photo preview seeds initialOffsets from prefs and persists confirmed offsets for the next photo.
do
  local p = progress(); local reviews = {}
  _G.__mock_prefs.previewOffsetTopPx = 3
  _G.__mock_prefs.previewOffsetLeftPx = -2
  -- previewOffsetBottomPx / previewOffsetRightPx 故意缺省，应按 0 处理
  ProcessAgent.detectPhoto = function(photo, options)
    options.onStage("thumbnail"); options.onStage("recognition")
    return { photo = photo, fileName = photo.name, thumbnailPath = "/thumb.jpg", sourceWidth = 100, sourceHeight = 60, frames = {{}} }
  end
  ProcessAgent.previewPayload = function(detection)
    return { frames = detection.frames, sourceWidth = detection.sourceWidth, sourceHeight = detection.sourceHeight }
  end
  ProcessAgent.alignPreviewFrames = function(detection, frames) detection.frames = frames; return detection end
  ProcessAgent.createVirtualCopies = function(_, _, options)
    options.onStage("frame", 1, 1)
    return { status = "success", createdCount = 1, attemptedFrames = 1, errors = {} }
  end
  PreviewAgent.review = function(_, request)
    reviews[#reviews + 1] = request
    return { status = "confirmed", offsets = { topPx = 5, bottomPx = -1, leftPx = 0, rightPx = 2 }, frames = request.frames }
  end
  local stats = Entry.runRecognition(catalog, photos, { previewMode = "per_photo" }, {}, { progress = p })
  assert(#reviews == 2, "per-photo mode must review every photo")
  local first = reviews[1].initialOffsets
  assert(first.topPx == 3 and first.leftPx == -2 and first.bottomPx == 0 and first.rightPx == 0,
    "initialOffsets must come from prefs with invalid values coerced to 0")
  assert(_G.__mock_prefs.previewOffsetTopPx == 5 and _G.__mock_prefs.previewOffsetBottomPx == -1
    and _G.__mock_prefs.previewOffsetLeftPx == 0 and _G.__mock_prefs.previewOffsetRightPx == 2,
    "confirmed offsets must be persisted back to prefs")
  local second = reviews[2].initialOffsets
  assert(second.topPx == 5 and second.bottomPx == -1 and second.leftPx == 0 and second.rightPx == 2,
    "second photo must start from the offsets confirmed on the first photo")
  assert(stats.created == 2 and not stats.canceled and p.doneCalls == 1, "per-photo preview run accounting failed")
  _G.__mock_prefs.previewOffsetTopPx = nil
  _G.__mock_prefs.previewOffsetBottomPx = nil
  _G.__mock_prefs.previewOffsetLeftPx = nil
  _G.__mock_prefs.previewOffsetRightPx = nil
end

print("recognition progress tests passed")
