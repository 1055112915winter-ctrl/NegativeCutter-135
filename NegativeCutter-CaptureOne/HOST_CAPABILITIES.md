# Capture One 宿主能力对照

基线：本机 `/Applications/Capture One 23.app`，版本 16.1.0.126；事实来源为
App 自带 `CaptureOne.sdef` 和只读解析的真实 `.coplugin` bundle。

| Lightroom 版能力 | Capture One 16.1 接口 | 当前状态 |
|---|---|---|
| 读取选中扫描图 | `selected variants` + `parent image.path` | 已实现 |
| 获取宿主尺寸 | `parent image.dimensions` | 已实现 |
| 135/120 检测 | 复用共享 JSON 引擎 | 已实现 |
| 虚拟副本 | `clone variant` | 已实现 |
| 四边裁切 | `variant.crop = {centerX, centerY, width, height}` | 已实机验收（左下原点，导出像素相关性核对） |
| 原生框位拖拽复核 | `NegativeCutterReview`（AppKit）独立菜单入口 | 已实机验收确认、取消、增删帧/重测与同图变体就地更新 |
| EXIF 2–8 JPEG 方向 | APP1 EXIF 读取 + `transform_rect` | 已实机验收（导出像素与 C1 画布相关性 0.989–0.998） |
| 小角度旋转 | `adjustments.rotation` | 已实测正数=顺时针；非零角时开启 `crop outside image` 防内缩 |
| 批量处理 | 选中 variant 快照循环 | 已实现 |
| 帧副本命名 | `variant.name` 在 16.1 只读 | 当前不可对等 |
| 原生进度 UI | 普通 AppleScript 无 Lightroom `LrProgressScope` 对等面 | 仅最终汇总 |
| 实时框线预览 | 无已证实的脚本 canvas/overlay API | 未实现 |
| 负片处理模式 | 16.7.4 才加入 `film negative` AppleScript | 不作为 16.1 基线 |
| 原生 `.coplugin` | Cocoa `BNDL` + `NSPrincipalClass`，需 SDK/头文件 | 后续可选壳层 |

## 坐标契约

NegativeCutter 输出左上原点的相对四边：`top/bottom/left/right`。Capture One
16.1 的 SDEF 明确 `crop centerY` 使用左下原点，因此 bridge 先处理 EXIF 方向，
再换算为像素 `{centerX, centerY, width, height}`。

当 detector 尺寸与 Capture One 尺寸相同，保持原坐标。当两者宽高互换时，
只有 TIFF/DNG orientation 明确为 5/6/7/8 才允许变换；缺失或冲突时 fail closed。

## 验收边界

源码测试和 `osacompile` 只能证明数据契约和脚本语法，不证明 Capture One
实际写入后的画面正确。首次宿主验收必须使用临时 session/测试素材，逐项核对：

1. clone 数量与帧数一致；
2. 原 variant 未改变；
3. 横向、纵向、EXIF 5/7 的裁切方向和帧序；
4. `+/-` 小角度在 Capture One 中与检测预期一致；
5. 可疑结果不创建任何 variant；
6. 多选批量中单图失败不会阻断其余图。
