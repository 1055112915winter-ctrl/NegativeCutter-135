-- Windows command-line and path contracts for Lightroom plugins.
-- Simulates Windows by overriding package.config before loading modules.

local originalConfig = package.config
package.config = "\\\n;\n?\n!\n-\n"

local function joinWin(a, b)
  return a .. "\\" .. b
end

local function assertTrue(cond, msg)
  if not cond then error(msg or "assertTrue failed", 2) end
end

local realDofile = dofile
local realLoadfile = loadfile

-- ------------------------------------------------------------------
-- ProcessAgent on Windows: .exe engine, cmd-safe quoting, no POSIX fallback
-- ------------------------------------------------------------------
do
  local pluginDir = "C:\\Plugins\\NegativeCutter-135.lrplugin"
  local exePath = pluginDir .. "\\NegativeCutter\\NegativeCutter.exe"
  local thumbPath = "C:\\Temp\\thumb $1.tif"
  local origPath = "C:\\Temp\\orig.tif"
  local files = { [exePath] = true, [thumbPath] = true, [origPath] = true }
  local commands = {}
  local outputText = "operation not permitted"

  _G._PLUGIN = { path = pluginDir }
  _G.import = function(name)
    if name == "LrLogger" then
      return function()
        return { enable = function() end, trace = function() end, error = function() end }
      end
    elseif name == "LrPathUtils" then
      return { child = joinWin, getStandardFilePath = function() return "C:\\Temp" end }
    elseif name == "LrFileUtils" then
      return {
        exists = function(p) return files[p] and "file" or false end,
        createAllDirectories = function() end,
        delete = function(p) files[p] = nil end,
      }
    elseif name == "LrTasks" then
      return {
        sleep = function() end,
        pcall = pcall,
        execute = function(cmd)
          commands[#commands + 1] = cmd
          if #commands == 1 then
            io.open = function(path, mode)
              if tostring(path):find("output_", 1, true) then
                return { read = function() return outputText end, close = function() end }
              end
              return nil
            end
          end
          return 1
        end,
      }
    elseif name == "LrPrefs" then
      return { prefsForPlugin = function() return {} end }
    end
    error("unexpected import: " .. tostring(name))
  end
  _G.dofile = function(path)
    if tostring(path):match("json%.lua$") then
      return { decode = function() return {} end, encode = function() return "{}" end }
    end
    if tostring(path):match("ErrorCenter%.lua$") then
      return { record = function() end, classify = function() return { hint = "" } end,
        classifyEngineFailure = function() return "ENGINE_LOAD_FAILED" end }
    end
    if tostring(path):match("ThumbnailAgent%.lua$")
      or tostring(path):match("ApplierAgent%.lua$")
      or tostring(path):match("CropCleaner%.lua$") then
      return {}
    end
    return realDofile(path)
  end

  local ProcessAgent = realDofile("NegativeCutter-135.lrplugin/ProcessAgent.lua")
  local ErrorCenterMod = realDofile("NegativeCutter-135.lrplugin/ErrorCenter.lua")
  assertTrue(ErrorCenterMod.enginePath() == exePath,
    "ErrorCenter.enginePath must resolve NegativeCutter.exe on Windows, got " .. tostring(ErrorCenterMod.enginePath()))
  local result = ProcessAgent.analyzeWithPython(thumbPath, 6, origPath, "35mm")
  assertTrue(result == nil, "expected failure result")
  assertTrue(#commands == 1, "Windows engine failure must NOT trigger POSIX cp/chmod retry, got " .. #commands .. " commands")
  local cmd = commands[1]
  assertTrue(cmd:find("NegativeCutter.exe", 1, true), "Windows command must invoke NegativeCutter.exe: " .. cmd)
  assertTrue(not cmd:find("\\$", 1, true), "cmd quoting must not escape $ with backslash: " .. cmd)
  assertTrue(not cmd:find("'", 1, true), "cmd quoting must not rely on POSIX single quotes: " .. cmd)

  -- Windows trailing backslash inside a directory argument must not escape closing quote
  local dirOnly = ProcessAgent._shellEscape and ProcessAgent._shellEscape("C:\\dir with space\\") or nil
  if dirOnly then
    assertTrue(dirOnly:sub(-3) == '\\\\"', "trailing backslash must be doubled before closing quote: " .. dirOnly)
  end

  -- DragReview entry falls back to per_photo preview on Windows
  local dragMessages, capturedSettings = {}, nil
  _G.import = function(name)
    if name == "LrApplication" then
      return { activeCatalog = function() return { getTargetPhotos = function() return { {} } end } end }
    elseif name == "LrDialogs" then
      return { message = function(_, text) dragMessages[#dragMessages + 1] = text end }
    elseif name == "LrProgressScope" then
      return setmetatable({}, { __call = function() return { setCancelable = function() end } end })
    elseif name == "LrTasks" then
      return { startAsyncTask = function(fn) fn() end }
    elseif name == "LrPrefs" then
      return { prefsForPlugin = function() return {} end }
    else
      return { child = joinWin }
    end
  end
  _G.dofile = function(path)
    path = tostring(path)
    if path:find("ProcessAgent%.lua") then
      return { defaultExpectedFrames = function() return 0 end }
    elseif path:find("RecognitionWorkflow%.lua") then
      return { new = function()
        return {
          runRecognition = function(_, _, settings) capturedSettings = settings return {} end,
          presentOutcome = function() end,
        }
      end }
    end
    return {}
  end
  _G.require = function() return {} end
  realDofile("NegativeCutter-135.lrplugin/DragReview.lua")
  assertTrue(capturedSettings ~= nil and capturedSettings.previewMode == "per_photo",
    "DragReview on Windows must fall back to per_photo preview")
  assertTrue(#dragMessages >= 1, "DragReview on Windows should inform user about preview fallback")
end

-- ------------------------------------------------------------------
-- DustAgent on Windows: .exe lookup, cmd quoting, PowerShell date sync
-- ------------------------------------------------------------------
do
  local pluginDir = "C:\\Plugins\\Dust.lrplugin"
  local exePath = pluginDir .. "\\NegativeCutter\\NegativeCutter.exe"
  local source = "C:\\Scans\\图 1.tif"
  local rendered = "C:\\Temp\\NegativeCutterDust\\当前帧.tif"
  local output = "C:\\Scans\\图 1_NC除尘.tif"
  local files = { [exePath] = true, [source] = true }
  local commands = {}

  _G._PLUGIN = { path = pluginDir }
  _G.import = function(name)
    if name == "LrExportSession" then
      return function()
        return { renditions = function()
          return ipairs({ { waitForRender = function()
            files[rendered] = true
            return true, rendered
          end } })
        end }
      end
    elseif name == "LrPathUtils" then
      return {
        child = joinWin,
        parent = function(p) return p:match("^(.*)\\[^\\]+$") end,
        leafName = function(p) return p:match("([^\\]+)$") end,
        getStandardFilePath = function() return "C:\\Temp" end,
      }
    elseif name == "LrFileUtils" then
      return {
        exists = function(p) return files[p] and "file" or false end,
        createAllDirectories = function() end,
        delete = function(p) files[p] = nil end,
      }
    elseif name == "LrTasks" then
      return {
        pcall = pcall,
        execute = function(cmd)
          commands[#commands + 1] = cmd
          if #commands == 1 then files[output] = true end
          return 0
        end,
      }
    end
    error("unexpected import: " .. tostring(name))
  end
  _G.dofile = function()
    return { decode = function() return { ok = true, outputPath = output } end }
  end
  io.open = function() return { read = function() return "{}" end, close = function() end } end

  local DustAgent = realDofile("NegativeCutter-Dust.lrplugin/DustAgent.lua")
  local repair, err = DustAgent.repairPhoto({ getRawMetadata = function(_, k) if k == "path" then return source end end },
    { removeDust = true })
  assertTrue(repair ~= nil, "DustAgent repair failed: " .. tostring(err))
  assertTrue(#commands == 2, "expected engine command + date sync command, got " .. #commands)
  assertTrue(commands[1]:find("NegativeCutter.exe", 1, true), "dust engine must be NegativeCutter.exe: " .. commands[1])
  assertTrue(commands[1]:sub(1, 1) == '"', "dust engine path must be double-quoted on Windows: " .. commands[1])
  assertTrue(commands[2]:lower():find("powershell", 1, true), "Windows date sync must use PowerShell: " .. commands[2])
  assertTrue(not commands[2]:find("/usr/bin/touch", 1, true), "POSIX touch must not be used on Windows")
end

package.config = originalConfig

-- ------------------------------------------------------------------
-- Real Lightroom sandbox has no global `package`; uses WIN_ENV / MAC_ENV.
-- ------------------------------------------------------------------
do
  local savedPackage = _G.package
  local savedWin, savedMac = _G.WIN_ENV, _G.MAC_ENV
  _G.package = nil
  _G.WIN_ENV = true
  _G.MAC_ENV = false

  local plugDir = "C:\\Plugins\\NC.lrplugin"
  local exe = plugDir .. "\\NegativeCutter\\NegativeCutter.exe"
  _G._PLUGIN = { path = plugDir }
  _G.import = function(name)
    if name == "LrLogger" then
      return function() return { enable = function() end, trace = function() end, error = function() end } end
    elseif name == "LrPathUtils" then
      return { child = joinWin, getStandardFilePath = function() return "C:\\Temp" end }
    elseif name == "LrFileUtils" then
      return { exists = function(p) return p == exe and "file" or false end,
        createAllDirectories = function() end, delete = function() end }
    elseif name == "LrTasks" then
      return { execute = function() return 0 end, pcall = pcall, sleep = function() end }
    elseif name == "LrPrefs" then
      return { prefsForPlugin = function() return {} end }
    end
    error("unexpected import: " .. tostring(name))
  end
  _G.dofile = function(p)
    p = tostring(p)
    if p:match("ErrorCenter%.lua$") then return realDofile("NegativeCutter-135.lrplugin/ErrorCenter.lua") end
    return {}
  end
  _G.io_open_pkg_backup = io.open

  local paOk, ProcessAgent = pcall(realDofile, "NegativeCutter-135.lrplugin/ProcessAgent.lua")
  assertTrue(paOk, "ProcessAgent must load in LR sandbox without global package: " .. tostring(ProcessAgent))
  assertTrue(ProcessAgent._shellEscape("C:\\a b\\x.tif") == '"C:\\a b\\x.tif"', "LR Windows shellEscape check")

  local ecOk, EC = pcall(realDofile, "NegativeCutter-135.lrplugin/ErrorCenter.lua")
  assertTrue(ecOk and EC.enginePath() == exe, "ErrorCenter in LR Windows sandbox must find exe")

  _G.package = nil
  _G.WIN_ENV = false
  _G.MAC_ENV = true
  local macPaOk, MacPA = pcall(realDofile, "NegativeCutter-135.lrplugin/ProcessAgent.lua")
  assertTrue(macPaOk and MacPA._shellEscape("a$b") == '"a\\$b"', "LR Mac sandbox must use POSIX escaping")

  _G.package = savedPackage
  _G.WIN_ENV, _G.MAC_ENV = savedWin, savedMac
end

print("Windows adapter contract checks passed")
