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


class KspThumbTest(unittest.TestCase):
    def test_zip_named_thumbnail_wins(self):
        import zipfile
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "a.ksp"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("Textures/wood.png", png(500, 500))
                z.writestr("Thumbnail.png", png(96, 60))
            reply, got, _ = run_thumb("ksp", src)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(png_info(got)[:2], (96, 60))

    def test_zip_root_image_without_name(self):
        import zipfile
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "b.ksp"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("Textures/wood.png", png(500, 500))
                z.writestr("preview_cube.png", png(120, 80))
            reply, got, _ = run_thumb("ksp", src)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(png_info(got)[:2], (120, 80))

    def test_only_texture_dir_fails(self):
        import zipfile
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "c.ksp"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("Textures/wood.png", png(500, 500))
                z.writestr("Materials/steel.bin", b"\x00" * 100)
            reply, got, _ = run_thumb("ksp", src)
            self.assertFalse(reply["ok"])

    def test_raw_scan(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "d.ksp"
            src.write_bytes(b"KSPDATA" + png(40, 30) + b"trailing")
            reply, got, _ = run_thumb("ksp", src)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(png_info(got)[:2], (40, 30))


if __name__ == "__main__":
    unittest.main()
