# -*- coding: utf-8 -*-
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

MAIN = Path(__file__).resolve().parent.parent / "main.py"


def png(w, h, rgb=(200, 60, 60)):
    rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def png_info(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not PNG"
    w, h, depth, ctype = struct.unpack_from(">IIBB", data, 16)
    return w, h, depth, ctype


def run_thumb(ext, src, px=256):
    """真正按宿主协议跑一遍插件进程，返回 (thumb_reply, out_bytes_or_None, logs)。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "t.png"
        msgs = [
            {"type": "init", "pluginId": "TEST", "apiLevel": 1},
            {"type": "invoke", "hook": "thumb", "payload": {
                "asset": {"path": str(src), "name": Path(src).name}, "ext": ext,
                "px": px, "out": str(out), "requestId": "t-1"}},
        ]
        proc = subprocess.run([sys.executable, str(MAIN)],
                              input="\n".join(json.dumps(m, ensure_ascii=False) for m in msgs) + "\n",
                              capture_output=True, text=True, encoding="utf-8", timeout=30)
        replies = [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]
        thumb = [r for r in replies if r.get("type") == "thumb"]
        logs = [r.get("message", "") for r in replies if r.get("type") == "log"]
        got = out.read_bytes() if out.is_file() else None
        assert thumb, "插件没有回 thumb 消息；stdout=%r stderr=%r" % (proc.stdout[:300], proc.stderr[:300])
        return thumb[0], got, logs


JPG = __import__("base64").b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCAAoAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDn6KK1NE0SXVp8nKWyH95J6+w9/wCX5Z+rxGIpYak6tV2ijx6dOVSSjFamYiNI6oilmY4CgZJPpWhD4f1adC6WUgAOPnIQ/kxFd5Z2FrYRmO1gWIHqR1P1PU9asV8PieL5t2w9NW7y/wAla33s9mnlUbfvJfceey+HdXhjMjWTEDsjKx/IHNZ8sUkEhjmjaN16q4wR+FepVFc2sF5CYbiJZUPZh07ZHoeetTh+L6ql+/ppryuvzv8AoOplUbe5L7zy+itzxB4fbTXNzbAtaMfqYz6H29D+H1w6+4wmLo4uiq1F3T/DyfmeNVpSpScJrUK7zwosS6FGY8bmdjJg5+bOOfTgCuDra8Pa7/Zcht5xm1kbJIHKHpn3HHI/L38riHB1sXgnCjq007d7X0/X5HTgKsaVa89nod3RTIpY54xJDIsiN0ZDkH8afX5M007M+oTuFFFNd1jRndgqqMlicAD1oSvogKWuLE+iXYmxt8okZOPmHK/rivOa6TxL4gW7DWFoQ0Of3knXeQc4Htnv3+nXm6/UuGsFWwuEbq6OTul2Vvzf+R83mNaFSr7vQKKKK+lPOJ7a9urJ99tPJEcgna2AcdMjv+NasPi7VIkKv5Mxznc6YI9vlIoorjxGAwuJd61NN97a/fuawr1afwyaFl8YanJGVVYIif40Q5H5kj9Ky7vUr2/JN1cySDIO0nCg4xkAcCiilQy7CYd3pU0n3tr9+4516tTSUmytRRRXaYn/2Q==")


def make_psd(resources):
    """resources: [(id, bytes)]。"""
    hdr = b"8BPS" + struct.pack(">H", 1) + b"\x00" * 6 + struct.pack(">HIIHH", 3, 40, 64, 8, 3)
    out = hdr + struct.pack(">I", 0)
    res = b""
    for rid, blob in resources:
        pad = blob + (b"\x00" if len(blob) & 1 else b"")
        res += b"8BIM" + struct.pack(">H", rid) + b"\x00\x00" + struct.pack(">I", len(blob)) + pad
    out += struct.pack(">I", len(res)) + res
    out += struct.pack(">I", 0)  # layer & mask
    return out


def thumb_blob_jpeg(jpg, w, h):
    return struct.pack(">IIIIIIHH", 1, w, h, w * 3, 0, len(jpg), 24, 1) + jpg


class PsdThumbTest(unittest.TestCase):
    def test_resource_1036_jpeg(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "a.psd"
            src.write_bytes(make_psd([(1036, thumb_blob_jpeg(JPG, 64, 40))]))
            reply, got, _ = run_thumb("psd", src)
            self.assertTrue(reply["ok"], reply)
            self.assertTrue(got.startswith(b"\xff\xd8\xff"))
            self.assertEqual(len(got), len(JPG))

    def test_resource_1033_raw_rgb(self):
        w, h = 4, 2
        raw = bytes([255, 0, 0, 0, 255, 0]) * w * h
        blob = struct.pack(">IIIIIIHH", 0, w, h, w * 3, 0, len(raw), 24, 1) + raw
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "b.psd"
            src.write_bytes(make_psd([(1033, blob)]))
            reply, got, _ = run_thumb("psd", src)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(png_info(got)[:2], (w, h))

    def test_no_thumbnail_fails(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "c.psd"
            src.write_bytes(make_psd([]))
            reply, got, _ = run_thumb("psd", src)
            self.assertFalse(reply["ok"])
            self.assertIn("缩略图", reply["message"])

    def test_psb_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "big.psb"
            src.write_bytes(b"8BPS" + struct.pack(">H", 2) + b"\x00" * 30)
            reply, got, _ = run_thumb("psd", src)
            self.assertFalse(reply["ok"])
            self.assertIn("PSB", reply["message"])


if __name__ == "__main__":
    unittest.main()
