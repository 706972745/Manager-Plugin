# -*- coding: utf-8 -*-
"""AM-KSP-THUMB —— KeyShot `.ksp` 缩略图兼容插件（AssetManager 0.8.6+）。

KeyShot 的 `.ksp` 是「场景包」（ZIP 容器：场景 / 材质 / 环境贴图 / 渲染输出等）。
本插件在其中找预览图：

  1. ZIP 条目里名字带 `thumbnail` / `preview` / `snapshot` 的图片（PNG / JPEG / WebP / BMP / GIF）；
  2. 没有命名预览时，取 `Images/` 或根目录下最大的小图（跳过 `Textures/`、`Environments/`、
     `Materials/` 里的材质贴图，免得把一张 4K 贴图当缩略图）；
  3. 非 ZIP 的 `.ksp`（少见）：扫描文件里内嵌的 JPEG / PNG 块（取较大的）。

纯 Python 标准库，不联网，只读用户打开的那一个文件；写出的预览字节直接交回宿主
（宿主按内容识别格式，不认后缀）。
"""
import json
import re
import sys
import zipfile
from pathlib import Path

VERSION = "1.0.0"
MAX_OUT = 32 * 1024 * 1024
MAX_SRC = 320 * 1024 * 1024
MAX_SCAN = 64 * 1024 * 1024
IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
PREVIEW_NAME = re.compile(r"(thumb|preview|snapshot|poster|cover)", re.I)
NOISE_DIR = re.compile(r"(^|/)(textures?|environments?|hdr|materials?|assets?)/", re.I)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg):
    emit({"type": "log", "message": str(msg)})


def sniff(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:2] == b"BM" and len(b) > 26:
        return "bmp"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def from_zip(path):
    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return None
    best = None  # (score, name, bytes)
    try:
        for info in z.infolist():
            if info.is_dir():
                continue
            low = info.filename.lower()
            if not low.endswith(IMG_EXTS):
                continue
            if info.file_size <= 0 or info.file_size > MAX_OUT:
                continue
            base = low.rsplit("/", 1)[-1]
            named = bool(PREVIEW_NAME.search(base)) or bool(PREVIEW_NAME.search(low))
            if not named and NOISE_DIR.search(low):
                continue
            score = min(info.file_size // 4096, 60)
            if named:
                score += 160
            if "/" not in low:
                score += 15
            if best is not None and score <= best[0]:
                continue
            try:
                data = z.read(info)
            except Exception:
                continue
            if sniff(data):
                best = (score, info.filename, data)
    finally:
        try:
            z.close()
        except Exception:
            pass
    return best[2] if best else None


def _embedded_png(data):
    best = None
    start = 0
    while True:
        i = data.find(b"\x89PNG\r\n\x1a\n", start)
        if i < 0:
            break
        j = data.find(b"IEND", i + 8)
        if j > 0:
            end = j + 8
            size = end - i
            if 20 < size <= MAX_OUT and (best is None or size > len(best)):
                best = data[i:end]
        start = i + 1
    return best


def _embedded_jpeg(data):
    best = None
    start = 0
    while True:
        i = data.find(b"\xff\xd8\xff", start)
        if i < 0:
            break
        j = data.find(b"\xff\xd9", i + 3)
        if j > 0:
            end = j + 2
            size = end - i
            if 100 < size <= MAX_OUT and (best is None or size > len(best)):
                best = data[i:end]
        start = i + 1
    return best


def from_scan(path):
    with open(path, "rb") as fh:
        data = fh.read(MAX_SCAN)
    png = _embedded_png(data)
    jpg = _embedded_jpeg(data)
    if png and jpg:
        return png if len(png) >= len(jpg) else jpg
    return png or jpg


def build_thumb(path):
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("文件是空的")
    if size > MAX_SRC:
        raise ValueError("文件太大（超过 320 MB），暂不出缩略图")
    if zipfile.is_zipfile(path):
        got = from_zip(path)
        if got and sniff(got):
            return got, "zip"
        # 是合法 ZIP 但没找到可用的预览图：不退回裸字节扫描（那会把材质贴图当预览）
        raise ValueError("这个 KSP 包里没有找到可用的预览图（只有材质贴图或没有图片）")
    got = from_scan(path)
    if got and sniff(got):
        return got, "scan"
    raise ValueError("这个 KSP 包里没有找到预览图")


def handle_thumb(payload):
    asset = payload.get("asset") or {}
    raw_path = str(asset.get("path") or "").strip()
    out_path = str(payload.get("out") or "").strip()
    if not raw_path or not out_path:
        raise ValueError("参数缺失（asset.path / out）")
    path = Path(raw_path)
    if not path.is_file():
        raise ValueError("源文件不存在：%s" % path.name)
    data, via = build_thumb(path)
    if len(data) > MAX_OUT:
        raise ValueError("预览图超过 32 MB 上限")
    Path(out_path).write_bytes(data)
    log("KSP 缩略图已生成（%s，%s，%d 字节）" % (path.name, via, len(data)))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        t = msg.get("type")
        if t == "init":
            log("AM-KSP-THUMB v%s 就绪" % VERSION)
            continue
        if t != "invoke":
            continue
        if msg.get("hook") != "thumb":
            continue
        payload = msg.get("payload") or {}
        req = str(payload.get("requestId") or "")
        try:
            handle_thumb(payload)
            emit({"type": "thumb", "requestId": req, "ok": True})
        except Exception as exc:
            log("KSP 缩略图失败：%s" % exc)
            emit({"type": "thumb", "requestId": req, "ok": False, "message": str(exc)})


if __name__ == "__main__":
    main()
