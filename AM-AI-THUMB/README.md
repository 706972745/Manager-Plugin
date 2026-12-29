# Illustrator 缩略图（AM-AI-THUMB）

AssetManager 官方**缩略图兼容插件**：为 `.ai`（Adobe Illustrator 源文件）显示缩略图。
按「一个后缀一个插件」约定，本插件只负责 `ai`。

## 它怎么出图

宿主在内置 / 系统链路失败后按 `bindings.thumb` 调本插件（hook `thumb`，见 AssetManager
`docs/plugins.md` §18.3）。`.ai` 有两种容器：

1. **PDF 兼容型**（Illustrator 9+ 默认保存，文件头 `%PDF-`）
   - 扫描 `/Subtype /Image` 的图片对象，取面积最大的一张：
     - `/DCTDecode`（JPEG）：原样交回；
     - `/FlateDecode`（8 位 DeviceRGB / DeviceGray / DeviceCMYK，且无 PNG 预测器）：解压为原始像素后转 PNG。
2. **EPS 型**（老版本，文件头 `%!PS`）
   - 读 `%%BeginPreview:` … `%%EndPreview` 的 EPSI 预览（1 位黑白或 8 位灰度）→ PNG。
3. 兜底：扫描文件里内嵌的 JPEG / PNG 块（取较大的）。

## 支持与限制

- 只有矢量路径、没有内嵌位图的 AI（很常见）无法在无渲染器的情况下出图 → 插件回
  `ok:false` + 人话原因（宿主显示「无法生成缩略图」，不会伪造图）；
- 内置预览如果是 4 位 / 16 位、Indexed 色彩空间或带 PNG Predictor 的 Flate 流也会跳过；
- 单文件上限 160 MB，解压后像素上限 3000 万、单边 9000 px；
- 纯 Python 标准库、零第三方依赖、不联网。

## 自测

```bash
python -m unittest discover -s tests
```
