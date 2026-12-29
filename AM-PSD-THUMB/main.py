# -*- coding: utf-8 -*-
"""AM-PSD-THUMB —— Adobe Photoshop `.psd` 缩略图兼容插件（AssetManager 0.8.6+）。

PSD 的「图像资源（Image Resources）」里自带一张预览缩略图，不用解码整个合成图：

  - 资源 ID **1036**（Photoshop 5+ 缩略图，`ThumbnailResource`）与 **1033**（老版）：
    28 字节头（format / width / height / widthbytes / totalSize / compressedSize /
    bitsPerPixel / planes）+ 数据。format=1 是 JPEG（原样交回宿主）；
    format=0 是原始 RGB 像素（转 PNG 交回）。
  - 兜底：文件里内嵌的 JPEG 块（有些工具只写 JPEG 预览）。

成功回 `{"type":"thumb","requestId":…,"ok":true}`，宿主按内容识别格式。写文件上限
32 MB、像素上限 3000 万（与宿主一致）。纯 Python 标准库，不联网，只读该文件。
"""
import json
import re
import struct
import sys
import zlib
from pathlib import Path

VERSION = "1.0.0"
MAX_OUT = 32 * 1024 * 1024
MAX_SRC = 320 * 1024 * 1024
MAX_PIXELS = 30_000_000
MAX_DIM = 9000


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


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_rgb(w, h, raw):
    rows = b"".join(b"\x00" + raw[y * w * 3:(y + 1) * w * 3] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(rows, 6)) + _chunk(b"IEND", b""))


def _thumb_blob(blob):
    """解析 1036 / 1033 缩略图块 → 图片字节或 None。"""
    if len(blob) < 28:
        return None
    fmt, w, h, _wb, _total, _csize, bpp, planes = struct.unpack_from(">IIIIIIHH", blob, 0)
    body = blob[28:]
    if fmt == 1:
        i = body.find(b"\xff\xd8\xff")
        if i < 0:
            return None
        j = body.rfind(b"\xff\xd9")
        end = (j + 2) if j > i else len(body)
        img = body[i:end]
        if 100 < len(img) <= MAX_OUT and sniff(img) == "jpg":
            return img
        return None
    if fmt == 0:
        if not w or not h or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
            return None
        nch = 3 if bpp == 24 else (4 if bpp == 32 else 0)
        if nch == 0 or planes != 1:
            return None
        need = w * h * nch
        if len(body) < need:
            return None
        if nch == 4:
            buf = bytearray(w * h * 3)
            k = 0
            for i in range(0, need, 4):
                buf[k] = body[i]
                buf[k + 1] = body[i + 1]
                buf[k + 2] = body[i + 2]
                k += 3
            raw = bytes(buf)
        else:
            raw = body[:need]
        return png_rgb(w, h, raw)
    return None


def from_resources(data):
    if len(data) < 26 or data[:4] != b"8BPS":
        return None
    version = struct.unpack_from(">H", data, 4)[0]
    if version != 1:
        raise ValueError("PSB（大文档格式）暂不支持")
    _ch, _h, _w, _depth, _mode = struct.unpack_from(">HIIHH", data, 12)
    off = 26
    # 颜色模式数据段
    if off + 4 > len(data):
        return None
    cm_len = struct.unpack_from(">I", data, off)[0]
    off += 4 + cm_len
    # 图像资源段
    if off + 4 > len(data):
        return None
    res_len = struct.unpack_from(">I", data, off)[0]
    res_end = min(len(data), off + 4 + res_len)
    off += 4
    while off + 12 <= res_end:
        if data[off:off + 4] != b"8BIM":
            break
        rid = struct.unpack_from(">H", data, off + 4)[0]
        off += 6
        if off >= res_end:
            break
        nlen = data[off]
        total = 1 + nlen
        if total & 1:
            total += 1
        off += total
        if off + 4 > res_end:
            break
        size = struct.unpack_from(">I", data, off)[0]
        dstart = off + 4
        dend = dstart + size
        if rid in (1033, 1036) and dend <= len(data):
            got = _thumb_blob(data[dstart:dend])
            if got:
                return got
        off = dend + (size & 1)
    return None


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
            if 1000 < size <= MAX_OUT and (best is None or size > len(best)):
                best = data[i:end]
        start = i + 1
    return best


def build_thumb(path):
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("文件是空的")
    if size > MAX_SRC:
        raise ValueError("文件太大（超过 320 MB），暂不出缩略图")
    with open(path, "rb") as fh:
        data = fh.read()
    got = from_resources(data)
    if got:
        return got, "resource"
    jpg = _embedded_jpeg(data)
    if jpg:
        return jpg, "embedded-jpeg"
    raise ValueError("这个 PSD 没有内嵌缩略图（可在 Photoshop 里「文件 → 文件简介」或保存时启用缩略图）")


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
    log("PSD 缩略图已生成（%s，%s，%d 字节）" % (path.name, via, len(data)))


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
            log("AM-PSD-THUMB v%s 就绪" % VERSION)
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
            log("PSD 缩略图失败：%s" % exc)
            emit({"type": "thumb", "requestId": req, "ok": False, "message": str(exc)})


if __name__ == "__main__":
    main()
