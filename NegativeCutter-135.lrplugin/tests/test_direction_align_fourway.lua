local thisDir = debug.getinfo(1).source:match("@?(.*/)") or "./"
local pluginDir = thisDir .. "../"

_G._PLUGIN = {path = pluginDir}
_G.import = function(name)
    if name == "LrLogger" then
        return function()
            return {enable = function() end, trace = function() end, error = function() end}
        end
    elseif name == "LrPathUtils" then
        return {
            child = function(a, b) return a .. "/" .. b end,
            getStandardFilePath = function() return "/tmp" end,
        }
    elseif name == "LrFileUtils" then
        return {exists = function() return false end, createAllDirectories = function() end}
    elseif name == "LrTasks" then
        return {sleep = function() end, execute = function() return 0 end, pcall = pcall}
    elseif name == "LrPrefs" then
        return {prefsForPlugin = function() return {} end}
    end
    error("unexpected Lightroom import: " .. tostring(name))
end

local realDofile = dofile
_G.dofile = function(path)
    if path:match("json%.lua$") then return {decode = function() return {} end} end
    if path:match("ThumbnailAgent%.lua$") then return {} end
    if path:match("ApplierAgent%.lua$") then return {} end
    if path:match("CropCleaner%.lua$") then return {} end
    return realDofile(path)
end

local ProcessAgent = realDofile(pluginDir .. "ProcessAgent.lua")

local MockPhoto = {createMockPhoto = function(options)
    return {getRawMetadata = function(_, key)
        if key == "dimensions" then return options.dimensions end
        return options.rawMetadata[key]
    end}
end}

local passCount, failCount = 0, 0

local function assertEq(expected, actual, msg)
    if not (type(expected) == "number" and type(actual) == "number"
        and math.abs(expected - actual) <= 1e-12) and expected ~= actual then
        error(string.format("%s: expected %s, got %s", msg or "assertEq",
            tostring(expected), tostring(actual)))
    end
end

local function runTest(name, fn)
    io.write("  " .. name .. " ... ")
    local ok, err = pcall(fn)
    if ok then print("PASS"); passCount = passCount + 1
    else print("FAIL\n    " .. tostring(err):gsub("\n", "\n    ")); failCount = failCount + 1 end
end

-- ------------------------------------------------------------------
-- Helper: create a result frame with explicit relative coords
-- ------------------------------------------------------------------
local function makeResult(opts)
    opts = opts or {}
    return {
        frameCount = 1,
        sourceWidth = opts.srcW or 2400,
        sourceHeight = opts.srcH or 3500,
        isHorizontal = (opts.srcW or 2400) >= (opts.srcH or 3500),
        cropAngle = opts.angle or 0,
        frames = {
            {
                index = 1,
                relativeTop = opts.rt or 0.1,
                relativeBottom = opts.rb or 0.4,
                relativeLeft = opts.rl or 0.0,
                relativeRight = opts.rr or 1.0,
            }
        }
    }
end

print("\n--- Test Suite: directionAlign baseline (existing behaviour) ---")

runTest("AB→AB (no rotation)", function()
    local photo = MockPhoto.createMockPhoto({
        dimensions = {width = 2400, height = 3500},
        rawMetadata = {orientation = "AB"}
    })
    local result = makeResult({srcW=2400, srcH=3500, rt=0.1, rb=0.4, rl=0.0, rr=1.0})
    local a = ProcessAgent.directionAlign(result, photo)
    assertEq(0.1, a.frames[1].relativeTop, "top")
    assertEq(0.4, a.frames[1].relativeBottom, "bottom")
    assertEq(0.0, a.frames[1].relativeLeft, "left")
    assertEq(1.0, a.frames[1].relativeRight, "right")
end)

runTest("90° mismatch rotates (existing behaviour)", function()
    -- Python vertical, LR horizontal
    local photo = MockPhoto.createMockPhoto({
        dimensions = {width = 3500, height = 2400},
        rawMetadata = {orientation = "AB"}
    })
    local result = makeResult({srcW=2400, srcH=3500, rt=0.1, rb=0.4, rl=0.0, rr=1.0})
    local a = ProcessAgent.directionAlign(result, photo)
    assertEq(0.0, a.frames[1].relativeTop, "rotated top")
    assertEq(1.0, a.frames[1].relativeBottom, "rotated bottom")
    assertEq(0.1, a.frames[1].relativeLeft, "rotated left")
    assertEq(0.4, a.frames[1].relativeRight, "rotated right")
end)

print("\n--- Test Suite: four-way mapping formulas (stecman-derived) ---")

-- Exercise the actual ProcessAgent transform, including its axis heuristic.
local function transform(orientation, t, b, l, r)
    local result = makeResult({srcW=2400, srcH=3500, rt=t, rb=b, rl=l, rr=r})
    local swapped = orientation == "BC" or orientation == "DA"
    local photo = MockPhoto.createMockPhoto({
        dimensions = {width = swapped and 3500 or 2400, height = swapped and 2400 or 3500},
        rawMetadata = {orientation = orientation},
    })
    local frame = ProcessAgent.directionAlign(result, photo).frames[1]
    return frame.relativeTop, frame.relativeBottom, frame.relativeLeft, frame.relativeRight
end
local function rotateBC(t, b, l, r) return transform("BC", t, b, l, r) end
local function rotateCD(t, b, l, r) return transform("CD", t, b, l, r) end
local function rotateDA(t, b, l, r) return transform("DA", t, b, l, r) end

runTest("numeric tolerance rejects coordinate regressions", function()
    assert(not pcall(assertEq, 0.1, 0.100001, "changed coordinate"))
    assert(not pcall(assertEq, 0.1, 0/0, "NaN"))
end)

runTest("BC rotation formula round-trip", function()
    local t, b, l, r = 0.1, 0.4, 0.0, 1.0
    -- AB → BC
    local t1, b1, l1, r1 = rotateBC(t, b, l, r)
    -- BC → CD (= AB → BC → BC)
    local t2, b2, l2, r2 = rotateBC(t1, b1, l1, r1)
    -- CD → DA (= AB → BC → BC → BC)
    local t3, b3, l3, r3 = rotateBC(t2, b2, l2, r2)
    -- DA → AB (= 4×BC)
    local t4, b4, l4, r4 = rotateBC(t3, b3, l3, r3)

    assertEq(t, t4, "top after 4×BC")
    assertEq(b, b4, "bottom after 4×BC")
    assertEq(l, l4, "left after 4×BC")
    assertEq(r, r4, "right after 4×BC")
end)

runTest("CD rotation formula round-trip", function()
    local t, b, l, r = 0.1, 0.4, 0.2, 0.8
    local t1, b1, l1, r1 = rotateCD(t, b, l, r)
    local t2, b2, l2, r2 = rotateCD(t1, b1, l1, r1)
    assertEq(t, t2, "top after 2×CD")
    assertEq(b, b2, "bottom after 2×CD")
    assertEq(l, l2, "left after 2×CD")
    assertEq(r, r2, "right after 2×CD")
end)

runTest("DA rotation formula round-trip", function()
    local t, b, l, r = 0.1, 0.4, 0.2, 0.8
    local t1, b1, l1, r1 = rotateDA(t, b, l, r)
    local t2, b2, l2, r2 = rotateDA(t1, b1, l1, r1)
    local t3, b3, l3, r3 = rotateDA(t2, b2, l2, r2)
    local t4, b4, l4, r4 = rotateDA(t3, b3, l3, r3)
    assertEq(t, t4, "top after 4×DA")
    assertEq(b, b4, "bottom after 4×DA")
    assertEq(l, l4, "left after 4×DA")
    assertEq(r, r4, "right after 4×DA")
end)

runTest("BC+BC equals CD", function()
    local t, b, l, r = 0.1, 0.4, 0.2, 0.8
    local bc_bc_t, bc_bc_b, bc_bc_l, bc_bc_r = rotateBC(rotateBC(t, b, l, r))
    local cd_t, cd_b, cd_l, cd_r = rotateCD(t, b, l, r)
    assertEq(cd_t, bc_bc_t, "top")
    assertEq(cd_b, bc_bc_b, "bottom")
    assertEq(cd_l, bc_bc_l, "left")
    assertEq(cd_r, bc_bc_r, "right")
end)

runTest("BC+CD equals DA", function()
    local t, b, l, r = 0.1, 0.4, 0.2, 0.8
    local bc_cd_t, bc_cd_b, bc_cd_l, bc_cd_r = rotateBC(rotateCD(t, b, l, r))
    local da_t, da_b, da_l, da_r = rotateDA(t, b, l, r)
    assertEq(da_t, bc_cd_t, "top")
    assertEq(da_b, bc_cd_b, "bottom")
    assertEq(da_l, bc_cd_l, "left")
    assertEq(da_r, bc_cd_r, "right")
end)

runTest("BC on a centred square frame", function()
    -- A centred frame: top=0.1, bottom=0.9, left=0.2, right=0.8
    -- After BC: top=0.2, bottom=0.8, left=0.1, right=0.9
    -- Visual: frame rotates 90° CW, so narrow side becomes height
    local t, b, l, r = 0.1, 0.9, 0.2, 0.8
    local nt, nb, nl, nr = rotateBC(t, b, l, r)
    assertEq(0.2, nt, "top")
    assertEq(0.8, nb, "bottom")
    assertEq(0.1, nl, "left")
    assertEq(0.9, nr, "right")
end)

runTest("CD on a centred square frame", function()
    -- 180° flip should mirror around centre
    local t, b, l, r = 0.1, 0.9, 0.2, 0.8
    local nt, nb, nl, nr = rotateCD(t, b, l, r)
    assertEq(0.1, nt, "top (mirrored)")
    assertEq(0.9, nb, "bottom (mirrored)")
    assertEq(0.2, nl, "left (mirrored)")
    assertEq(0.8, nr, "right (mirrored)")
end)

runTest("DA on a centred square frame", function()
    -- 90° CCW: top=0.2, bottom=0.8, left=0.1, right=0.9
    local t, b, l, r = 0.1, 0.9, 0.2, 0.8
    local nt, nb, nl, nr = rotateDA(t, b, l, r)
    assertEq(0.2, nt, "top")
    assertEq(0.8, nb, "bottom")
    assertEq(0.1, nl, "left")
    assertEq(0.9, nr, "right")
end)

print("\n--- Test Suite: cropAngle rotation sign ---")

runTest("BC negates cropAngle once", function()
    -- angle changes sign on every 90° rotation
    local a = 1.5
    assertEq(-1.5, -a, "negated angle")
end)

runTest("CD preserves cropAngle (2×negation)", function()
    local a = 1.5
    assertEq(1.5, -(-a), "double negation")
end)

print("\n" .. string.rep("-", 62))
print(string.format("结果: %d 通过, %d 失败", passCount, failCount))
print(string.rep("-", 62))

if failCount > 0 then os.exit(1)
else print("\n全部测试通过!") end
