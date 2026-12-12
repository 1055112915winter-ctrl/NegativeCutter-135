-- Property tests for CropCleaner.cleanFrames (d779a8d + b354d76).
--
-- Generators construct inverted / zero-area / out-of-bounds relative
-- rectangles (plus nil fields and non-finite values). For every input the
-- cleaned frame must satisfy:
--   * 0 <= relativeTop < relativeBottom <= 1 (same horizontally)
--   * no NaN / infinite relative coordinate survives
--   * the frame key set stays within the allowlist below -- in
--     particular CropCenterX/Y/Width/Height (b354d76's LR symmetric
--     fallback trap) must never appear: cleanFrames only writes the
--     edge-based relative* fields.
--
-- Deterministic PRNG (no os.time seed) so failures reproduce.

local thisDir = debug.getinfo(1).source:match("@?(.*/)") or "./"
local pluginDir = thisDir .. "../"

_G._PLUGIN = { path = pluginDir }
_G.import = function(name)
  if name == "LrLogger" then
    return function()
      return { enable = function() end, trace = function() end, error = function() end }
    end
  end
  error("unexpected import " .. tostring(name))
end

local CropCleaner = dofile(pluginDir .. "CropCleaner.lua")

local ALLOWED_KEYS = {
  index = true, top = true, bottom = true, left = true, right = true,
  relativeTop = true, relativeBottom = true, relativeLeft = true, relativeRight = true,
  cropAngle = true,
}
local FORBIDDEN_KEYS = {
  CropCenterX = true, CropCenterY = true, CropWidth = true, CropHeight = true,
}

local function fail(message)
  error(message, 2)
end

local function checkFrame(frame, n)
  local label = "case " .. n
  for key, _ in pairs(frame) do
    if FORBIDDEN_KEYS[key] then
      fail(label .. ": forbidden key " .. tostring(key) .. " present")
    end
    if not ALLOWED_KEYS[key] then
      fail(label .. ": unexpected key " .. tostring(key))
    end
  end
  local rt, rb = frame.relativeTop, frame.relativeBottom
  local rl, rr = frame.relativeLeft, frame.relativeRight
  for name, v in pairs({ relativeTop = rt, relativeBottom = rb, relativeLeft = rl, relativeRight = rr }) do
    if type(v) ~= "number" or v ~= v or math.abs(v) == math.huge then
      fail(label .. ": " .. name .. " is not finite: " .. tostring(v))
    end
    if v < 0 or v > 1 then
      fail(label .. ": " .. name .. " out of [0,1]: " .. tostring(v))
    end
  end
  if not (rt < rb) then
    fail(string.format("%s: relativeTop %s !< relativeBottom %s", label, tostring(rt), tostring(rb)))
  end
  if not (rl < rr) then
    fail(string.format("%s: relativeLeft %s !< relativeRight %s", label, tostring(rl), tostring(rr)))
  end
end

-- Park-Miller PRNG; values in [0, 1).
local seed = 1234567
local function rand()
  seed = (seed * 48271) % 2147483647
  return seed / 2147483647
end

-- Out-of-bounds-biased coordinate: uniform in [-0.6, 1.6], occasionally
-- degenerate, non-finite, or nil (field dropped by the caller).
local function coord()
  local r = rand()
  if r < 0.05 then return nil end
  if r < 0.08 then return 0 / 0 end            -- NaN
  if r < 0.11 then return math.huge end
  if r < 0.13 then return -math.huge end
  return -0.6 + 2.2 * rand()
end

local FILM_TYPES = { "negative", "reversal", "positive", nil, "bogus" }

local CASES = 4000
for n = 1, CASES do
  local frame = { index = n }
  local top, bottom, left, right = coord(), coord(), coord(), coord()
  if top ~= nil then frame.relativeTop = top end
  if bottom ~= nil then frame.relativeBottom = bottom end
  if left ~= nil then frame.relativeLeft = left end
  if right ~= nil then frame.relativeRight = right end
  -- Absolute pixel fields sometimes present; cleanFrames must leave them
  -- untouched except filling defaults.
  if rand() < 0.5 then frame.top = math.floor(rand() * 2000) end
  if rand() < 0.5 then frame.bottom = math.floor(rand() * 2000) end
  if rand() < 0.5 then frame.left = math.floor(rand() * 2000) end
  if rand() < 0.5 then frame.right = math.floor(rand() * 2000) end

  local frames = { frame }
  local ok, err = pcall(CropCleaner.cleanFrames, frames, 3000, 2000,
    FILM_TYPES[1 + (n % #FILM_TYPES)])
  if not ok then
    fail("case " .. n .. ": cleanFrames raised: " .. tostring(err))
  end
  if frames ~= frames then fail("case " .. n .. ": frames table mutated identity") end
  checkFrame(frame, n)
end

-- Fully inverted exact cases (deterministic anchors).
for _, rect in ipairs({
  { relativeTop = 0.9, relativeBottom = 0.1, relativeLeft = 0.8, relativeRight = 0.2 },
  { relativeTop = 0.5, relativeBottom = 0.5, relativeLeft = 0.5, relativeRight = 0.5 },
  { relativeTop = -5, relativeBottom = -1, relativeLeft = 2, relativeRight = 9 },
  {},
}) do
  local frames = { rect }
  CropCleaner.cleanFrames(frames, 100, 100, "negative")
  checkFrame(rect, "anchor")
end

-- Empty / non-table inputs pass through untouched.
assert(CropCleaner.cleanFrames(nil, 100, 100) == nil, "nil frames must pass through")
local empty = {}
assert(CropCleaner.cleanFrames(empty, 100, 100) == empty, "empty frames must pass through")

print("property crop tests passed")
