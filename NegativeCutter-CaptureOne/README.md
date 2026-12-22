# NegativeCutter for Capture One

Capture One 0.1.1 开发预览。它复用仓库唯一的
`src/negativecutter_core` 检测实现，不复制 135/120 算法。

当前实现链路：

```text
Capture One 23 AppleScript
  -> 读取选中 variant 的原图路径与像素尺寸
  -> NegativeCutter JSON 检测引擎
  -> Capture One 像素裁切计划
  -> clone variant + crop + 安全 rotation
```

## 当前已实现

- 单张或多选批量处理；
- 菜单入口一键自动判断 35mm 与单排 120 画幅及帧数；
- 每帧创建一个 Capture One clone variant，不改原图；
- 写入 Capture One 像素 crop 矩形；
- TIFF / DNG / JPEG EXIF 1–8 方向换算（JPEG EXIF 2–8 已实机验收）；
- 与 Lightroom 相同的旋转熔断：仅写入 `0.5° < |angle| <= 3°`；
- 检测可疑、尺寸不一致或方向不明确时停止该图，不写危险裁切；
- 本机 Capture One 23（16.1.0.126）Scripting Dictionary 编译契约。

## 真实宿主基线

- 已在 Capture One 23 / 16.1.0.126 临时 Session 完成菜单入口验收；
- 支持的 DNG 样片保留原 variant，并创建 6 个带非零 crop 的克隆 variant；
- Capture One 自身无法解码的 TIFF 样片会安全失败，不创建变体；
- JPEG 的 EXIF 2–8（含 5 / 7）已在 Capture One 16.1 真实查看器完成裁切与导出像素验收
  （导出克隆与 C1 显示画布对应区域相关性 0.989–0.998，方向与帧序一一对应）；
- bridge 的方向读取支持 TIFF / DNG IFD 与 JPEG APP1 EXIF；原 EXIF 5 / 7 TIFF 测试夹具
  因宿主自身不支持解码仍未做查看器验收（bridge 烟测通过）。

## 框位拖拽微调（独立菜单）

安装后 `Scripts` 菜单会多出一个独立入口 `NegativeCutter - 框位拖拽微调`（不影响原一键自动批量入口）：

- 点击后先跑检测，再弹出与 Lightroom 版共用的原生 AppKit 小窗 `NegativeCutterReview`；
- 可逐帧拖动位置、拖动边角调整大小或修改右侧边界像素值；预览图由检测引擎导出（DNG 走 rawpy，避免 RAW 直抽全黑）；
- 支持在右栏切换正片查看（纯反相预览，非去色罩校色）、增删框、选择画幅/预期帧数后 `重测`；重测不会改动已安装的其它组件；
- `取消` / `Esc` 不创建任何变体；选中未裁切原图时，`确认框位` 按调整后的框位换算 C1 crop 并为每帧创建克隆变体；
- 若选中的是**同一原图的一组已裁切变体**，则自动进入就地调整：小窗显示这些变体当前的 crop，确认后直接更新原变体的 crop（不新建克隆，也不改旋转设置），跨原图选择仍走新建克隆流程。

C1 的 `adjustments.rotation` 正数为顺时针方向，且与 Lightroom 的 `CropAngle`（裁剪框旋转）模型不同；非零旋转角下还会开启 `crop outside image` 防止 C1 自动内缩框尺寸，但中心像素位置与纯原图旋转框存在少量模型偏差。

## 仍未宣称完成

- C1 查看器内没有 Lightroom 式实时框线 overlay（复核在独立原生小窗中完成）；
- Capture One 16.1 的 variant `name` 是只读，当前不自动命名帧 variant；
- 当前是官方 Scripts 菜单集成，不是需要 Capture One 原生 SDK 的 `.coplugin`；
- 当前安装器是开发预览；bridge 已打包为独立可执行文件，不再依赖本机
  `/usr/bin/python3` 或 Command Line Tools。发布候选没有 Developer ID 签名，
  只有 ad-hoc 完整性签名；公开分发前仍需 Developer ID 签名、公证和独立目标机验证。

## 开发验证

```bash
NegativeCutter-CaptureOne/run_tests.sh
```

该命令运行纯 Python 坐标/协议/引擎测试，并使用本机 Capture One 23
字典编译 AppleScript。它不会打开 Capture One、导入图像或修改 catalog。

也可直接检查一张已在 Capture One 中显示为 `WIDTH × HEIGHT` 的扫描图（仅开发环境使用源码；安装后的包已自带 bridge，不需要本机 Python）：

```bash
PYTHONPATH=NegativeCutter-CaptureOne \
  /usr/bin/python3 -m negativecutter_captureone detect \
  --image '/path/to/scan.tif' \
  --c1-width WIDTH --c1-height HEIGHT \
  --frames 0 --format auto --protocol json
```

## 安装开发预览

安装器会先运行共享引擎自检，再复制引擎和 bridge，并编译 Capture One
菜单脚本。若目标已存在，会重命名为带时间戳的备份，不会直接删除。

```bash
NegativeCutter-CaptureOne/install.sh
```

然后在 Capture One 中选择 `Scripts -> Update Scripts`，运行
`NegativeCutter - 自动检测与批量处理`。

Capture One 23 的 Scripts 菜单会在脚本等待模态输入时触发 AppleEvent
超时，因此菜单入口固定为一键自动模式，并用系统通知返回摘要。
开发 bridge 仍保留 `--frames` 与 `--format` 参数，便于诊断和后续界面集成。

默认安装位置：

- bridge 和引擎：`~/Library/Application Support/NegativeCutter Capture One/`
- 菜单脚本：`~/Library/Scripts/Capture One Scripts/`

## 兼容边界

首个真实基线是 macOS 上的 Capture One 23 / 16.1。适配器只使用该版本
字典已经存在的 `selected variants`、`parent image.path/dimensions`、
`clone variant`、`crop` 与 `adjustments.rotation`。

新版 Capture One 的 crop ratio、film negative mode 等 AppleScript 增强暂不作为
最低依赖。详细对照见 [HOST_CAPABILITIES.md](HOST_CAPABILITIES.md)。

0.1.1 新增结构化错误归类与本地反馈包导出：运行 `bin/negativecutter-captureone feedback`。诊断信息不会自动上传。
