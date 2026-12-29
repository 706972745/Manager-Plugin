# -*- coding: utf-8 -*-
"""AM-AI-THUMB —— Adobe Illustrator `.ai` 缩略图兼容插件（AssetManager 0.8.6+）。

`.ai` 有两种容器，本插件都尽量从里面把「预览图」挖出来：

  1. **PDF 兼容型**（Illustrator 9+ 默认，文件头 `%PDF-`）：扫描 PDF 里的图片对象
     （`/Subtype /Image`）——`/DCTDecode`（JPEG）直接交回；`/FlateDecode` 的 8 位
     RGB / Gray / CMYK 原始像素解压后转成 PNG 交回。取面积最大的那张。
  2. **EPS 型**（老版本，文件头 `%!PS`）：读 `%%BeginPreview:` … `%%EndPreview`
     的 EPSI 预览（1 位黑白或 8 位灰度），转成 PNG 交回。
  3. 兜底：文件里内嵌的 JPEG / PNG 块（取较大的）。

纯矢量的 AI 文件本身不带位图预览时无法在无渲染器的情况下出图 —— 此时如实回
`ok:false` + 人话原因（宿主显示「无法生成缩略图」，不会再改成占位卡）。

纯 Python 标准库（zlib / struct / re），不联网，只读用户打开的那一个文件。
"""
import json
import re
import struct
import sys
import zlib
from pathlib import Path

VERSION = "1.0.0"
MAX_OUT = 32 * 1024 * 1024
MAX_SRC = 160 * 1024 * 1024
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


def png_from_rows(w, h, rows, gray=False):
    """rows: [bytes]（RGB 为 w*3 字节/行，灰度 w 字节/行）→ PNG 字节。"""
    raw = b"".join(b"\x00" + r for r in rows)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0 if gray else 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b""))


def _num(dict_bytes, key, default=None):
    m = re.search(rb"/" + key + rb"\s+(\d+)", dict_bytes)
    return int(m.group(1)) if m else default


def pdf_image_candidates(data):
    """从 PDF 字节里抽图片对象，产出 (area, tag, image_bytes)。"""
    out = []
    for m in re.finditer(rb"stream\r?\n", data):
        start = m.end()
        end = data.find(b"endstream", start)
        if end < 0:
            continue
        lo = max(0, m.start() - 2000)
        head = data[lo:m.start()]
        if not re.search(rb"/Subtype\s*/Image", head):
            continue
        w = _num(head, b"Width")
        h = _num(head, b"Height")
        if not w or not h or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
            continue
        blob = data[start:end]
        if blob.endswith(b"\r\n"):
            blob = blob[:-2]
        elif blob.endswith((b"\n", b"\r")):
            blob = blob[:-1]
        if b"/DCTDecode" in head:
            i = blob.find(b"\xff\xd8\xff")
            if i >= 0:
                j = blob.rfind(b"\xff\xd9")
                if j > i:
                    j += 2
                    img = blob[i:j]
                    if 100 < len(img) <= MAX_OUT and sniff(img) == "jpg":
                        out.append((w * h, "pdf-jpeg", img))
            continue
        if b"/FlateDecode" in head and b"/DecodeParms" not in head:
            if _num(head, b"BitsPerComponent", 8) != 8:
                continue
            cs = b""
            mcs = re.search(rb"/ColorSpace\s*/(\w+)", head)
            if mcs:
                cs = mcs.group(1)
            if cs == b"DeviceRGB":
                nch = 3
            elif cs == b"DeviceGray":
                nch = 1
            elif cs == b"DeviceCMYK":
                nch = 4
            else:
                continue
            try:
                raw = zlib.decompress(blob)
            except Exception:
                continue
            need = w * h * nch
            if len(raw) < need:
                continue
            raw = raw[:need]
            if nch == 3:
                rows = [raw[y * w * 3:(y + 1) * w * 3] for y in range(h)]
                out.append((w * h, "pdf-flate-rgb", png_from_rows(w, h, rows)))
            elif nch == 1:
                rows = [raw[y * w:(y + 1) * w] for y in range(h)]
                out.append((w * h, "pdf-flate-gray", png_from_rows(w, h, rows, gray=True)))
            else:
                buf = bytearray(w * h * 3)
                k = 0
                for i in range(0, need, 4):
                    c, m_, y_, k_ = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
                    buf[k] = 255 - min(255, c + k_)
                    buf[k + 1] = 255 - min(255, m_ + k_)
                    buf[k + 2] = 255 - min(255, y_ + k_)
                    k += 3
                rows = [bytes(buf[y * w * 3:(y + 1) * w * 3]) for y in range(h)]
                out.append((w * h, "pdf-flate-cmyk", png_from_rows(w, h, rows)))
    return out


def epsi_preview(data):
    """EPS 的 `%%BeginPreview:` 预览块 → PNG（只认 1 位黑白与 8 位灰度）。"""
    m = re.search(rb"%%BeginPreview:\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)[^\n]*\n(.*?)%%EndPreview",
                  data, re.S)
    if not m:
        return None
    w, h, bits, _lines = (int(m.group(i)) for i in range(1, 5))
    if not w or not h or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
        return None
    hexs = re.sub(rb"[^0-9A-Fa-f]", b"", m.group(5))
    if len(hexs) & 1:
        hexs = hexs[:-1]
    try:
        raw = bytes.fromhex(hexs.decode("ascii"))
    except Exception:
        return None
    if bits == 1:
        row_bytes = (w + 7) // 8
        if len(raw) < row_bytes * h:
            return None
        rows = []
        for y in range(h):
            line = raw[y * row_bytes:(y + 1) * row_bytes]
            row = bytearray(w)
            for x in range(w):
                bit = (line[x >> 3] >> (7 - (x & 7))) & 1
                row[x] = 255 if bit else 0
            rows.append(bytes(row))
        return png_from_rows(w, h, rows, gray=True)
    if bits == 8:
        if len(raw) < w * h:
            return None
        rows = [raw[y * w:(y + 1) * w] for y in range(h)]
        return png_from_rows(w, h, rows, gray=True)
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


def build_thumb(path):
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("文件是空的")
    if size > MAX_SRC:
        raise ValueError("文件太大（超过 160 MB），暂不出缩略图")
    data = path.read_bytes()
    cands = pdf_image_candidates(data)
    epsi = epsi_preview(data)
    if epsi:
        cands.append((8 * 8 * 100, "epsi", epsi))
    if not cands:
        png = _embedded_png(data)
        jpg = _embedded_jpeg(data)
        if png or jpg:
            pick = png if (png and (not jpg or len(png) >= len(jpg))) else jpg
            cands.append((0, "embedded", pick))
    if not cands:
        if data[:5] == b"%PDF-" or data[:4] == b"%!PS":
            raise ValueError("这个 AI 文件只有矢量内容，没有内嵌位图预览，暂无法生成缩略图")
        raise ValueError("不是可识别的 AI / PDF / EPS 文件")
    best = max(cands, key=lambda x: (x[0], len(x[2])))
    return best[2], best[1]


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
    log("AI 缩略图已生成（%s，%s，%d 字节）" % (path.name, via, len(data)))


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
            log("AM-AI-THUMB v%s 就绪" % VERSION)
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
            log("AI 缩略图失败：%s" % exc)
            emit({"type": "thumb", "requestId": req, "ok": False, "message": str(exc)})


if __name__ == "__main__":
    main()
