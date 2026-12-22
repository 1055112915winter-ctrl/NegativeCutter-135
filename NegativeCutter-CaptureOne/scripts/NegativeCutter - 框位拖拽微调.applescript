use AppleScript version "2.7"
use scripting additions

set userHome to system attribute "HOME"
set workerPath to userHome & "/Library/Application Support/NegativeCutter Capture One/worker.scpt"

try
    do shell script "/bin/test -f " & quoted form of workerPath
on error
    display notification "请重新运行 install.sh。" with title "NegativeCutter worker 未安装"
    return
end try

-- Delay worker AppleEvents until Capture One's menu runner has returned.
set workerCommand to "/bin/sleep 2; exec /usr/bin/osascript " & quoted form of workerPath & " --review"
do shell script "/usr/bin/nohup /bin/sh -c " & quoted form of workerCommand & " >/tmp/negativecutter-captureone-worker.log 2>&1 </dev/null &"
