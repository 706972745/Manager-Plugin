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


CUBE = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION((''),'2;1');
FILE_NAME('cube.stp','2026-12-29',(''),(''),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));
ENDSEC;
DATA;
#1=CARTESIAN_POINT('P1',(0.,0.,0.));
#2=CARTESIAN_POINT('P2',(10.,0.,0.));
#3=CARTESIAN_POINT('P3',(10.,10.,0.));
#4=CARTESIAN_POINT('P4',(0.,10.,0.));
#5=CARTESIAN_POINT('P5',(0.,0.,10.));
#6=CARTESIAN_POINT('P6',(10.,0.,10.));
#7=CARTESIAN_POINT('P7',(10.,10.,10.));
#8=CARTESIAN_POINT('P8',(0.,10.,10.));
#11=VERTEX_POINT('',#1);
#12=VERTEX_POINT('',#2);
#13=VERTEX_POINT('',#3);
#14=VERTEX_POINT('',#4);
#15=VERTEX_POINT('',#5);
#16=VERTEX_POINT('',#6);
#17=VERTEX_POINT('',#7);
#18=VERTEX_POINT('',#8);
#20=DIRECTION('',(1.,0.,0.));
#21=LINE('',#1,#20);
#31=EDGE_CURVE('',#11,#12,#21,.T.);
#32=EDGE_CURVE('',#12,#13,#21,.T.);
#33=EDGE_CURVE('',#13,#14,#21,.T.);
#34=EDGE_CURVE('',#14,#11,#21,.T.);
#35=EDGE_CURVE('',#15,#16,#21,.T.);
#36=EDGE_CURVE('',#16,#17,#21,.T.);
#37=EDGE_CURVE('',#17,#18,#21,.T.);
#38=EDGE_CURVE('',#18,#15,#21,.T.);
#39=EDGE_CURVE('',#11,#15,#21,.T.);
#40=EDGE_CURVE('',#12,#16,#21,.T.);
#41=EDGE_CURVE('',#13,#17,#21,.T.);
#42=EDGE_CURVE('',#14,#18,#21,.T.);
ENDSEC;
END-ISO-10303-21;
"""

CIRCLE = """ISO-10303-21;
HEADER;
ENDSEC;
DATA;
#1=CARTESIAN_POINT('',(0.,0.,0.));
#2=CARTESIAN_POINT('',(5.,0.,0.));
#3=VERTEX_POINT('',#1);
#4=VERTEX_POINT('',#2);
#5=DIRECTION('',(0.,0.,1.));
#6=DIRECTION('',(1.,0.,0.));
#7=AXIS2_PLACEMENT_3D('',#1,#5,#6);
#8=CIRCLE('',#7,5.);
#9=EDGE_CURVE('',#3,#4,#8,.T.);
ENDSEC;
END-ISO-10303-21;
"""


class StpThumbTest(unittest.TestCase):
    def test_cube_wireframe(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "cube.stp"
            src.write_text(CUBE, encoding="utf-8")
            reply, got, logs = run_thumb("stp", src, px=256)
            self.assertTrue(reply["ok"], (reply, logs))
            w, h, depth, ctype = png_info(got)
            self.assertEqual((w, h), (256, 256))
            self.assertEqual(ctype, 2)
            raw = zlib.decompress(got[33 + 8:got.rfind(b"IEND") - 8][:0] or b"") if False else None
            self.assertGreater(len(got), 500)

    def test_circle_arc(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "circle.stp"
            src.write_text(CIRCLE, encoding="utf-8")
            reply, got, logs = run_thumb("stp", src, px=200)
            self.assertTrue(reply["ok"], (reply, logs))
            self.assertEqual(png_info(got)[:2], (200, 200))

    def test_empty_step_fails(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "empty.stp"
            src.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
            reply, got, _ = run_thumb("stp", src)
            self.assertFalse(reply["ok"])
            self.assertIn("几何", reply["message"])


if __name__ == "__main__":
    unittest.main()
