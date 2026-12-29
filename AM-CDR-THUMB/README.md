# CorelDRAW 缩略图（AM-CDR-THUMB）

AssetManager 官方**缩略图兼容插件**：为 `.cdr`（CorelDRAW 源文件）在素材库里显示缩略图。
按「一个后缀一个插件」约定，本插件只负责 `cdr`。

## 它怎么出图

宿主 `thumb://` 先走内置解码 / 系统缩略图链路，都失败后按 `bindings.thumb` 找到本插件，通过
hook `thumb` 把源文件路径与临时输出路径传进来（见 AssetManager `docs/plugins.md` §18.3）。
本插件按命中概率依次尝试：

1. **CDR X4+（ZIP 容器）**：挑 `preview.png` / `thumbnail.*` / 根目录预览图等条目；
2. **老版本 CDR（RIFF）**：找 `preview` 数据块；若是 DIB（`BITMAPINFOHEADER…`）自动补 BMP 文件头；
3. **兜底**：在文件字节里找内嵌的 PNG / JPEG（取较大的）。

宿主按内容识别格式（不认后缀），再统一缩放 / 编码成缓存缩略图。

## 支持与限制

- 支持 CDR X4 及更新版本的 ZIP 容器（带预览图）、老版本 RIFF（带 preview / thumbnail 块）；
- 加密或损坏的 CDR、完全不内嵌预览图的文件会失败（宿主显示「无法生成缩略图」）；
- 单文件上限 160 MB（只会扫描前 64 MB 做兜底嗅探）；
- 纯 Python 标准库、零第三方依赖、不联网；只需要读用户打开的那一个文件。

## 自测

```bash
python -m unittest discover -s tests
```
