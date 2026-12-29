# KeyShot 缩略图（AM-KSP-THUMB）

AssetManager 官方**缩略图兼容插件**：为 `.ksp`（KeyShot 场景包）显示缩略图。
按「一个后缀一个插件」约定，本插件只负责 `ksp`。

## 它怎么出图

宿主在内置 / 系统链路失败后按 `bindings.thumb` 调本插件（hook `thumb`，见 AssetManager
`docs/plugins.md` §18.3）。`.ksp` 是 ZIP 场景包：

1. 条目名带 `thumb` / `preview` / `snapshot` / `poster` / `cover` 的图片优先（PNG / JPEG / WebP / BMP / GIF）；
2. 没有命名预览时，取根目录或非材质目录里最大的图片（跳过 `Textures/`、`Environments/`、`HDR/`、
   `Materials/` 里的贴图，避免把 4K 贴图当缩略图）；
3. 非 ZIP 的 `.ksp`：扫描文件里内嵌的 PNG / JPEG 块（取较大的）。

## 支持与限制

- 只在包里确实有可用图片时才能出图；纯数据包 / 没有预览图会失败并说明；
- 单文件上限 320 MB；ZIP 条目单张图上限 32 MB；
- 纯 Python 标准库、零第三方依赖、不联网。

## 自测

```bash
python -m unittest discover -s tests
```
