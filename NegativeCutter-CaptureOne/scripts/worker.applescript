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

on parseBridgeOutput(outputText)
    set sawHeader to false
    set reviewCanceled to false
    set rotationAngle to 0.0
    set frameCrops to {}
    repeat with outputLine in paragraphs of outputText
        if (contents of outputLine) is not "" then
            set fields to my splitText(contents of outputLine, tab)
            set recordType to item 1 of fields
            if recordType is "ERROR" then
                if (count of fields) ≥ 3 then error (item 3 of fields)
                error "检测桥返回未知错误"
            else if recordType is "CANCELED" then
                set reviewCanceled to true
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
    if reviewCanceled then return {0.0, {}, true}
    if not sawHeader then error "检测桥未返回协议头"
    if (count of frameCrops) is 0 then error "没有可应用的安全帧"
    return {rotationAngle, frameCrops, false}
end parseBridgeOutput

on run argv
    set reviewMode to (argv contains "--review")
    set applicationSupportPath to POSIX path of (path to application support folder from user domain)
    set lockPath to applicationSupportPath & "NegativeCutter Capture One/worker.lock"
    try
        do shell script "/bin/mkdir " & quoted form of lockPath
    on error
        display notification "已有一个 NegativeCutter 任务正在运行，请等待完成或关闭复核窗口。" with title "NegativeCutter 正在运行"
        return
    end try
    try
        runWorker(reviewMode)
    on error errorMessage number errorNumber
        do shell script "/bin/rmdir " & quoted form of lockPath
        error errorMessage number errorNumber
    end try
    do shell script "/bin/rmdir " & quoted form of lockPath
end run

on runWorker(reviewMode)
    set applicationSupportPath to POSIX path of (path to application support folder from user domain)
    set helperPath to applicationSupportPath & "NegativeCutter Capture One/bin/negativecutter-captureone"
    set logPath to applicationSupportPath & "NegativeCutter Capture One/last-run.log"
    do shell script "/usr/bin/printf 'START\\n' > " & quoted form of logPath

    try
        do shell script "/bin/test -x " & quoted form of helperPath
    on error
        display notification "请先运行 NegativeCutter-CaptureOne/install.sh。" with title "NegativeCutter 尚未安装"
        return
    end try

    -- Capture One's Scripts menu applies a short AppleEvent timeout while a script
    -- waits on modal UI. Keep the menu action non-blocking by running this worker detached.
    set formatCode to "auto"
    set expectedFrames to 0

    tell application "Capture One 23"
        if not (exists current document) then
            display notification "请先打开一个 Catalog 或 Session。" with title "NegativeCutter 没有可处理文档"
            return
        end if
        set documentLocation to path of current document
        set documentName to name of current document
        set sourceVariants to selected variants
    end tell
    set documentParent to POSIX path of documentLocation
    set sessionFolderName to do shell script "/usr/bin/basename " & quoted form of documentName & " .cosessiondb"
    set sessionRoot to documentParent & "/" & sessionFolderName
    do shell script "/usr/bin/printf 'SESSION\\t%s\\n' " & quoted form of sessionRoot & " >> " & quoted form of logPath
    do shell script "/usr/bin/printf 'SELECTED\\t%s\\n' " & quoted form of ((count of sourceVariants) as text) & " >> " & quoted form of logPath

    if (count of sourceVariants) is 0 then
        display notification "请先在浏览器中选择一张或多张胶片扫描图。" with title "NegativeCutter 没有选中照片"
        return
    end if

    -- When all selected variants are cropped variants of the same source image,
    -- review their current crops together and update them in place without cloning.
    set inPlaceMode to false
    set inPlaceImagePath to ""
    set inPlaceWidth to 0
    set inPlaceHeight to 0
    try
        set checkInPlace to true
        tell application "Capture One 23"
            set firstImage to parent image of (item 1 of sourceVariants)
            set inPlaceImagePath to path of firstImage
            set firstDims to dimensions of firstImage
            set inPlaceWidth to item 1 of firstDims
            set inPlaceHeight to item 2 of firstDims
            repeat with candidateRef in sourceVariants
                set candidateVariant to contents of candidateRef
                set candidateImage to parent image of candidateVariant
                if (path of candidateImage) is not inPlaceImagePath then set checkInPlace to false
                set candidateCrop to crop of candidateVariant
                set candidateDims to dimensions of candidateImage
                if ((item 3 of candidateCrop) ≥ ((item 1 of candidateDims) - 4) and (item 4 of candidateCrop) ≥ ((item 2 of candidateDims) - 4)) then set checkInPlace to false
            end repeat
        end tell
        set inPlaceMode to checkInPlace
    on error
        set inPlaceMode to false
    end try

    if inPlaceMode then
        try
            do shell script "/bin/test -f " & quoted form of inPlaceImagePath
        on error
            set imageBasename to do shell script "/usr/bin/basename " & quoted form of inPlaceImagePath
            set inPlaceImagePath to sessionRoot & "/" & imageBasename
        end try
        set cropArgsText to ""
        repeat with candidateRef in sourceVariants
            tell application "Capture One 23" to set candidateCrop to crop of (contents of candidateRef)
            set cropSpec to ((item 1 of candidateCrop) as text) & "," & ((item 2 of candidateCrop) as text) & "," & ((item 3 of candidateCrop) as text) & "," & ((item 4 of candidateCrop) as text)
            set cropArgsText to cropArgsText & " --crop " & quoted form of cropSpec
        end repeat
        set inPlaceCommand to quoted form of helperPath & " edit-crops --image " & quoted form of inPlaceImagePath & " --c1-width " & (inPlaceWidth as text) & " --c1-height " & (inPlaceHeight as text) & cropArgsText
        set inPlaceBridgeOutput to do shell script inPlaceCommand
        set inPlacePlan to my parseBridgeOutput(inPlaceBridgeOutput)
        if item 3 of inPlacePlan then
            set summaryText to "已取消框位微调，未修改变体"
        else
            set inPlaceCrops to item 2 of inPlacePlan
            set updatedCount to 0
            repeat with cropIndex from 1 to (count of inPlaceCrops)
                set frameCrop to item cropIndex of inPlaceCrops
                set targetVariant to item cropIndex of sourceVariants
                set centerX to item 2 of frameCrop
                set centerY to item 3 of frameCrop
                set cropWidth to item 4 of frameCrop
                set cropHeight to item 5 of frameCrop
                tell application "Capture One 23" to set crop of targetVariant to {centerX, centerY, cropWidth, cropHeight}
                set updatedCount to updatedCount + 1
            end repeat
            set summaryText to "已更新 " & updatedCount & " 个变体的框位"
        end if
        do shell script "/usr/bin/printf 'SUMMARY\\t%s\\n' " & quoted form of summaryText & " >> " & quoted form of logPath
        display notification summaryText with title "NegativeCutter"
        return
    end if

    set createdCount to 0
    set processedCount to 0
    set canceledCount to 0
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

            -- Capture One 16.1 can retain a stale rawPath for images copied into a
            -- Session root. Resolve that specific case without searching elsewhere.
            try
                do shell script "/bin/test -f " & quoted form of imagePath
            on error
                set imageBasename to do shell script "/usr/bin/basename " & quoted form of imagePath
                set sessionCandidate to sessionRoot & "/" & imageBasename
                do shell script "/usr/bin/printf 'FALLBACK\\t%s\\t%s\\n' " & quoted form of imagePath & " " & quoted form of sessionCandidate & " >> " & quoted form of logPath
                do shell script "/bin/test -f " & quoted form of sessionCandidate
                set imagePath to sessionCandidate
            end try

            set commandText to quoted form of helperPath & " detect --image " & quoted form of imagePath & " --c1-width " & (captureOneWidth as text) & " --c1-height " & (captureOneHeight as text) & " --frames " & (expectedFrames as text) & " --format " & quoted form of formatCode & " --protocol tsv"
            if reviewMode then set commandText to commandText & " --review"
            set bridgeOutput to do shell script commandText
            set detectionPlan to my parseBridgeOutput(bridgeOutput)
            if item 3 of detectionPlan then
                set canceledCount to canceledCount + 1
            else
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
                                set crop outside image of newVariant to true
                            end if
                            set crop of newVariant to {centerX, centerY, cropWidth, cropHeight}
                            set createdCount to createdCount + 1
                        end repeat
                    end timeout
                end tell
                set processedCount to processedCount + 1
            end if
        on error errorMessage number errorNumber
            set end of failures to sourceName & "：" & errorMessage
            do shell script "/usr/bin/printf 'ERROR\\t%s\\n' " & quoted form of (sourceName & "：" & errorMessage) & " >> " & quoted form of logPath
        end try
    end repeat

    set summaryText to "已创建 " & createdCount & " 个变体 · 已处理 " & processedCount & " 张"
    if canceledCount > 0 then set summaryText to summaryText & " · 取消 " & canceledCount & " 张"
    set logSummary to summaryText
    if (count of failures) > 0 then
        set summaryText to "失败 " & (count of failures) & " 张 · " & summaryText
        set logSummary to summaryText & return
        repeat with failureText in failures
            set logSummary to logSummary & "• " & (contents of failureText) & return
        end repeat
        set summaryText to summaryText & return & (item 1 of failures)
    end if

    do shell script "/usr/bin/printf 'SUMMARY\\t%s\\n' " & quoted form of logSummary & " >> " & quoted form of logPath
    display notification summaryText with title "NegativeCutter"
end runWorker
