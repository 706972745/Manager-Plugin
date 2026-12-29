# Photoshop 缩略图（AM-PSD-THUMB）

AssetManager 官方**缩略图兼容插件**：为 `.psd`（Photoshop 源文件，常说的「PS 文件」）显示缩略图。
按「一个后缀一个插件」约定，本插件只负责 `psd`。

## 它怎么出图

宿主在内置 / 系统链路失败后按 `bindings.thumb` 调本插件（hook `thumb`，见 AssetManager
`docs/plugins.md` §18.3）。PSD 的「图像资源（Image Resources）」里自带一张缩略图，本插件直接读它：

- 资源 ID **1036**（Photoshop 5+ 缩略图）与 **1033**（老版）；
- 28 字节头之后：`format=1` 为 JPEG（原样交回宿主），`format=0` 为原始 RGB 像素（转 PNG）；
- 兜底：文件里内嵌的 JPEG 块（取较大的，> 1 KB）。

不解码整张合成图，几毫秒出结果。

## 支持与限制

- 支持 PSD（8BPS version 1）；**PSB（大文档，version 2）暂不支持**；
- 文件里没有缩略图资源（某些软件导出 / 关闭了缩略图）会失败并提示；
- 单文件上限 320 MB（只读不整图解码），像素上限 3000 万；
- 纯 Python 标准库、零第三方依赖、不联网。

## 自测

```bash
python -m unittest discover -s tests
```
