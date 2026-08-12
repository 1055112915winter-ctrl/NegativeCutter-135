# NegativeCutter for Capture One

Capture One 版本的开发预览。它复用仓库唯一的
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
- 自动判断，或显式选择 35mm、645、6×6、6×7、6×8、6×9；
- 自动帧数，或整批指定帧数；
- 每帧创建一个 Capture One clone variant，不改原图；
- 写入 Capture One 像素 crop 矩形；
- TIFF / DNG EXIF 1–8 方向换算；
- 与 Lightroom 相同的旋转熔断：仅写入 `0.5° < |angle| <= 3°`；
- 检测可疑、尺寸不一致或方向不明确时停止该图，不写危险裁切；
- 本机 Capture One 23（16.1.0.126）Scripting Dictionary 编译契约。

## 仍未宣称完成

- 尚未在真实 Capture One catalog/session 中完成端到端验收；
- 尚未提供 Lightroom 式实时裁切预览和四边拖动 UI；
- Capture One 16.1 的 variant `name` 是只读，当前不自动命名帧 variant；
- 当前是官方 Scripts 菜单集成，不是需要 Capture One 原生 SDK 的 `.coplugin`；
- 当前安装器是开发预览，bridge 依赖本机 `/usr/bin/python3`。正式发布前需打包、签名、公证并完成目标机验证。

## 开发验证

```bash
NegativeCutter-CaptureOne/run_tests.sh
```

该命令运行纯 Python 坐标/协议/引擎测试，并使用本机 Capture One 23
字典编译 AppleScript。它不会打开 Capture One、导入图像或修改 catalog。

也可直接检查一张已在 Capture One 中显示为 `WIDTH × HEIGHT` 的扫描图：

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
`NegativeCutter - 检测与批量处理`。

默认安装位置：

- bridge 和引擎：`~/Library/Application Support/NegativeCutter Capture One/`
- 菜单脚本：`~/Library/Scripts/Capture One Scripts/`

## 兼容边界

首个真实基线是 macOS 上的 Capture One 23 / 16.1。适配器只使用该版本
字典已经存在的 `selected variants`、`parent image.path/dimensions`、
`clone variant`、`crop` 与 `adjustments.rotation`。

新版 Capture One 的 crop ratio、film negative mode 等 AppleScript 增强暂不作为
最低依赖。详细对照见 [HOST_CAPABILITIES.md](HOST_CAPABILITIES.md)。
