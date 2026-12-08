# NegativeCutter 除尘（Lightroom 插件）

为选中的扫描图生成去尘点 / 去竖条纹的修复 TIFF 副本。原图不会被覆盖，输出文件名带 `_NC除尘`。

这是与 NegativeCutter 裁切插件分开的独立入口，共用 `negativecutter_core` 的除尘算法和同一套视觉规范。

## 安装

1. 解压发布 ZIP。
2. 在解压目录运行：

```bash
./install.sh
```

脚本会先校验引擎与插件文件，再安装到
`~/Library/Application Support/Adobe/Lightroom/Modules/NegativeCutter-Dust.lrplugin`，旧版本自动备份，失败时回滚。

3. 重启 Lightroom Classic，在「文件 → 增效工具管理器」确认 NegativeCutter 除尘已加载。

## 使用

1. 在图库或修改照片模块选中一张或多张扫描图。
2. 菜单：`图库（或文件）→ 增效工具额外信息 → 除尘与竖条纹修复`。
3. 选择「去除尘点」「去除竖条纹」和灵敏度，点「开始修复」。
4. 修复完成后，插件把 `_NC除尘.tif` 导入当前目录，并在结果对话框里给出检出数量。

## 说明

- 只做缺陷修复，不做裁切；裁切请用 NegativeCutter 裁切插件。
- 引擎是仓库里同一份 `negativecutter_core`，接口为 `--dust-remove`。
- 本包是无 Developer ID 签名、未公证的开发预览（只有 ad-hoc 完整性签名），首次使用可能需要按包内 `READ-ME-FIRST.txt` 放行。
