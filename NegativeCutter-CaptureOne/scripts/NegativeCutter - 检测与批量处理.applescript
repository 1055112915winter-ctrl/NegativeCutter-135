use AppleScript version "2.7"
use scripting additions

property bridgeProtocolVersion : "1"

on splitText(sourceText, delimiterText)
    set savedDelimiters to AppleScript's text item delimiters
    try
        set AppleScript's text item delimiters to delimiterText
        set pieces to every text item of sourceText
        set AppleScript's text item delimiters to savedDelimiters
        return pieces
    on error errorMessage number errorNumber
        set AppleScript's text item delimiters to savedDelimiters
        error errorMessage number errorNumber
    end try
end splitText

on formatCodeFor(displayName)
    if displayName is "自动" then return "auto"
    if displayName is "35mm" then return "35mm"
    if displayName is "120 645" then return "645"
    if displayName is "120 6×6" then return "6x6"
    if displayName is "120 6×7" then return "6x7"
    if displayName is "120 6×8" then return "6x8"
    if displayName is "120 6×9" then return "6x9"
    error "未知胶片画幅：" & displayName
end formatCodeFor

on parseBridgeOutput(outputText)
    set sawHeader to false
    set rotationAngle to 0.0
    set frameCrops to {}
    repeat with outputLine in paragraphs of outputText
        if (contents of outputLine) is not "" then
            set fields to my splitText(contents of outputLine, tab)
            set recordType to item 1 of fields
            if recordType is "ERROR" then
                if (count of fields) ≥ 3 then error (item 3 of fields)
                error "检测桥返回未知错误"
            else if recordType is "NEGATIVECUTTER" then
                if (count of fields) is not 2 or item 2 of fields is not bridgeProtocolVersion then
                    error "检测桥协议版本不兼容"
                end if
                set sawHeader to true
            else if recordType is "SUMMARY" then
                if (count of fields) < 3 then error "检测桥摘要损坏"
                set rotationAngle to (item 3 of fields) as real
            else if recordType is "FRAME" then
                if (count of fields) is not 6 then error "检测桥帧记录损坏"
                set frameIndex to (item 2 of fields) as integer
                set centerX to (item 3 of fields) as integer
                set centerY to (item 4 of fields) as integer
                set cropWidth to (item 5 of fields) as integer
                set cropHeight to (item 6 of fields) as integer
                set end of frameCrops to {frameIndex, centerX, centerY, cropWidth, cropHeight}
            end if
        end if
    end repeat
    if not sawHeader then error "检测桥未返回协议头"
    if (count of frameCrops) is 0 then error "没有可应用的安全帧"
    return {rotationAngle, frameCrops}
end parseBridgeOutput

on appendFailure(theFailures, theSourceName, theErrorMessage)
    return theFailures & {(theSourceName & "：" & theErrorMessage)}
end appendFailure

set applicationSupportPath to POSIX path of (path to application support from user domain)
set helperPath to applicationSupportPath & "NegativeCutter Capture One/bin/negativecutter-captureone"

try
    do shell script "/usr/bin/test -x " & quoted form of helperPath
on error
    display alert "NegativeCutter 尚未安装" message "请先运行 NegativeCutter-CaptureOne/install.sh。" as critical
    return
end try

set formatChoices to {"自动", "35mm", "120 645", "120 6×6", "120 6×7", "120 6×8", "120 6×9"}
set formatSelection to choose from list formatChoices with title "NegativeCutter" with prompt "选择胶片画幅。自动模式会同时判断 135 / 单排 120。" default items {"自动"} without multiple selections allowed and empty selection allowed
if formatSelection is false then return
set formatCode to my formatCodeFor(item 1 of formatSelection)

set frameDialog to display dialog "输入每张扫描的预期帧数。输入 0 自动判断。" default answer "0" with title "NegativeCutter" buttons {"取消", "继续"} default button "继续" cancel button "取消"
try
    set expectedFrames to (text returned of frameDialog) as integer
on error
    display alert "帧数无效" message "请输入 0 或正整数。" as critical
    return
end try
if expectedFrames < 0 then
    display alert "帧数无效" message "请输入 0 或正整数。" as critical
    return
end if

tell application "Capture One 23"
    if not (exists document 1) then
        display alert "没有打开的 Capture One 文档" as critical
        return
    end if
    set sourceVariants to selected variants
end tell

if (count of sourceVariants) is 0 then
    display alert "没有选中照片" message "请先在浏览器中选择一张或多张胶片扫描图。" as critical
    return
end if

set createdCount to 0
set processedCount to 0
set failures to {}

repeat with sourceVariantReference in sourceVariants
    set sourceVariant to contents of sourceVariantReference
    set sourceName to "未命名图像"
    try
        tell application "Capture One 23"
            set sourceImage to parent image of sourceVariant
            set sourceName to name of sourceVariant
            set imagePath to path of sourceImage
            set imageDimensions to dimensions of sourceImage
            set captureOneWidth to item 1 of imageDimensions
            set captureOneHeight to item 2 of imageDimensions
            set baseRotation to rotation of adjustments of sourceVariant
        end tell

        set commandText to quoted form of helperPath & " detect --image " & quoted form of imagePath & " --c1-width " & (captureOneWidth as text) & " --c1-height " & (captureOneHeight as text) & " --frames " & (expectedFrames as text) & " --format " & quoted form of formatCode & " --protocol tsv"
        set bridgeOutput to do shell script commandText
        set detectionPlan to my parseBridgeOutput(bridgeOutput)
        set rotationAngle to item 1 of detectionPlan
        set frameCrops to item 2 of detectionPlan

        tell application "Capture One 23"
            with timeout of 3600 seconds
                repeat with frameCropReference in frameCrops
                    set frameCrop to contents of frameCropReference
                    set centerX to item 2 of frameCrop
                    set centerY to item 3 of frameCrop
                    set cropWidth to item 4 of frameCrop
                    set cropHeight to item 5 of frameCrop
                    set newVariant to clone variant sourceVariant additive select false
                    if rotationAngle is not 0 then
                        set rotation of adjustments of newVariant to baseRotation + rotationAngle
                    end if
                    set crop of newVariant to {centerX, centerY, cropWidth, cropHeight}
                    set createdCount to createdCount + 1
                end repeat
            end timeout
        end tell
        set processedCount to processedCount + 1
    on error errorMessage number errorNumber
        set failures to my appendFailure(failures, sourceName, errorMessage)
    end try
end repeat

set summaryText to "已处理 " & processedCount & " 张扫描，创建 " & createdCount & " 个裁切变体。"
if (count of failures) > 0 then
    set summaryText to summaryText & return & return & "失败 " & (count of failures) & " 张：" & return
    repeat with failureText in failures
        set summaryText to summaryText & "• " & (contents of failureText) & return
    end repeat
end if

display dialog summaryText with title "NegativeCutter" buttons {"完成"} default button "完成"
