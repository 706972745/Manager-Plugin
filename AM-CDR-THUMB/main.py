# -*- coding: utf-8 -*-
"""AM-CDR-THUMB —— CorelDRAW `.cdr` 缩略图兼容插件（AssetManager 0.8.6+）。

宿主 `thumb://` 在内置 / 系统缩略图链路都出不了图时，通过 hook `thumb` 调本插件：

    payload = {"asset": {"path": "…/a.cdr", …}, "ext": "cdr", "px": 512,
               "out": "<临时目录>/t-….png", "requestId": "t-…"}

本插件按命中概率从高到低尝试三种来源，把找到的预览字节写到 `out`（宿主按内容识别
PNG / JPEG / BMP，不认后缀）：

  1. **CDR X4+（ZIP 容器）**：找 `preview.png` / `thumbnail.*` 等预览图，直接交回；
  2. **老版本 CDR（RIFF）**：找 `prev` / `prvw` / `thmb` 预览块；若是 DIB（BITMAPINFOHEADER…）就补一个
     14 字节 BMP 文件头交回；
  3. **兜底**：在文件字节里找内嵌的 PNG / JPEG 块（取较大的那个）。

成功回 `{"type": "thumb", "requestId": …, "ok": true}`；失败回 `ok: false` + 人话 `message`
（宿主记为 THUMB_FAILED，不会崩）。纯 Python 标准库，不联网，只读用户打开的那一个文件。
"""
import json
import re
import struct
import sys
import zipfile
from pathlib import Path

VERSION = "1.0.0"
MAX_OUT = 32 * 1024 * 1024      # 宿主硬上限 32 MB
MAX_SRC = 160 * 1024 * 1024     # 不读更大的文件（CDR 很少超过这个量级）
MAX_SCAN = 64 * 1024 * 1024     # 原样扫描只扫前 64 MB
IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
PREVIEW_NAME = re.compile(r"(preview|thumbnail|thumb|snapshot|page\s*_?1)", re.I)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg):
    emit({"type": "log", "message": str(msg)})


def sniff(b):
    """按魔数认图片容器（返回格式名或 None）。"""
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
    """CDR X4+ 是 ZIP 容器：挑最像预览图的条目。"""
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
            score = min(info.file_size // 4096, 40)
            if PREVIEW_NAME.search(base):
                score += 120
            if base.startswith("preview"):
                score += 40
            # 根目录的 preview.png 优先于 content/ 里的大素材
            if "/" not in low:
                score += 10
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


def _walk_riff(data, off, end, depth=0):
    """遍历 RIFF/LIST 块，产出 (chunk_id, body_off, size)。"""
    if depth > 8:
        return
    while off + 8 <= end:
        cid = data[off:off + 4]
        size = struct.unpack_from("<I", data, off + 4)[0]
        body = off + 8
        if size > end - body + 4:
            size = max(0, end - body)
        if cid in (b"RIFF", b"LIST"):
            yield from _walk_riff(data, body + 4, min(body + size, end), depth + 1)
        else:
            yield cid, body, size
        off = body + size + (size & 1)


def _dib_to_bmp(dib):
    """给 DIB（BITMAPINFOHEADER + 调色板 + 像素）套 14 字节 BMP 文件头。"""
    if len(dib) < 40:
        return None
    bisize = struct.unpack_from("<I", dib, 0)[0]
    if bisize < 40 or bisize > len(dib):
        return None
    bpp = struct.unpack_from("<H", dib, 14)[0]
    comp = struct.unpack_from("<I", dib, 16)[0]
    if comp not in (0, 3):  # 只认 BI_RGB / BI_BITFIELDS，压缩 DIB 不猜
        return None
    palette = 0
    if bpp <= 8:
        used = struct.unpack_from("<I", dib, 32)[0]
        palette = (used or (1 << bpp)) * 4
    off = 14 + bisize + palette
    if off >= 14 + len(dib):
        return None
    head = b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, off)
    return head + dib


def from_riff(data):
    """老版本 CDR（RIFF）：找 preview 块。"""
    if data[:4] != b"RIFF":
        return None
    for cid, body, size in _walk_riff(data, 0, len(data)):
        if cid not in (b"prev", b"prvw", b"thmb"):
            continue
        blob = data[body:body + size]
        if not blob or len(blob) > MAX_OUT:
            continue
        if sniff(blob):
            return blob
        bmp = _dib_to_bmp(blob)
        if bmp and len(bmp) <= MAX_OUT:
            return bmp
    return None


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


def from_scan(data):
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
        raise ValueError("文件太大（超过 160 MB），暂不出缩略图")
    for name, fn in (("zip", from_zip), ("riff", lambda p: from_riff(p.read_bytes()[:MAX_SCAN])),
                     ("scan", lambda p: from_scan(p.read_bytes()[:MAX_SCAN]))):
        try:
            got = fn(path)
        except Exception as exc:  # 单个来源失败继续试下一个
            log("CDR %s 来源失败：%s" % (name, exc))
            got = None
        if got and sniff(got):
            return got, name
    raise ValueError("没在 CDR 里找到可用的预览图（旧版 CDR 或加密 / 损坏文件不支持）")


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
    log("CDR 缩略图已生成（%s，%s，%d 字节）" % (path.name, via, len(data)))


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
            log("AM-CDR-THUMB v%s 就绪" % VERSION)
            continue
        if t != "invoke":
            continue
        hook = msg.get("hook")
        payload = msg.get("payload") or {}
        if hook != "thumb":
            continue
        req = str(payload.get("requestId") or "")
        try:
            handle_thumb(payload)
            emit({"type": "thumb", "requestId": req, "ok": True})
        except Exception as exc:
            log("CDR 缩略图失败：%s" % exc)
            emit({"type": "thumb", "requestId": req, "ok": False, "message": str(exc)})


if __name__ == "__main__":
    main()
