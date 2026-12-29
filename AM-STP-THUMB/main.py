# -*- coding: utf-8 -*-
"""AM-STP-THUMB —— STEP `.stp` 三维模型缩略图兼容插件（AssetManager 0.8.6+）。

STEP（ISO 10303-21）是文本格式。本插件不依赖任何 CAD 内核 / 第三方库，直接从 BREP 几何里
把线框画成一张等轴测 PNG：

  1. 解析实体：`CARTESIAN_POINT`（点）、`VERTEX_POINT`（顶点→点）、`EDGE_CURVE`（边→两顶点
     + 曲线）、`CIRCLE` / `AXIS2_PLACEMENT_3D` / `DIRECTION`（圆弧边按真实圆弧采样，不再是
     一根弦）；直线边直接连两端点。
  2. 等轴测投影（绕 Z 轴 45°、俯视 30°）：u = (x−y)·cos30°，v = (x+y)·sin30° − z。
  3. 2 倍超采样画线 → 盒式下采样抗锯齿 → 浅底深线 PNG（正方形，长边 = 宿主 px）。

没有 EDGE_CURVE 时退回把顶点画成点；完全没有几何则如实回 `ok:false`。
纯 Python 标准库（re / math / zlib / struct），不联网，只读该文件。
"""
import json
import math
import re
import struct
import sys
import zlib
from pathlib import Path

VERSION = "1.0.0"
MAX_SRC = 160 * 1024 * 1024
NUM_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[EeDd][+-]?\d+)?")
ENT_RE = re.compile(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\(([^;]*)\)\s*;", re.S)
STR_RE = re.compile(r"'[^']*'")
BG = (247, 248, 250)
INK = (31, 41, 55)
COS30 = math.cos(math.radians(30.0))
SIN30 = 0.5


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg):
    emit({"type": "log", "message": str(msg)})


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_rgb(w, h, raw_rows):
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw_rows, 6)) + _chunk(b"IEND", b""))


def _nums(args):
    s = STR_RE.sub("''", args)
    out = []
    for tok in NUM_RE.findall(s):
        try:
            out.append(float(tok.replace("D", "E").replace("d", "e")))
        except Exception:
            pass
    return out


def _refs(args):
    s = STR_RE.sub("''", args)
    return [int(x) for x in re.findall(r"#(\d+)", s)]


def parse_entities(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    ents = {}
    for m in ENT_RE.finditer(text):
        ents[int(m.group(1))] = (m.group(2).upper(), m.group(3))
    return ents


def _norm(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-12:
        return None
    return (v[0] / n, v[1] / n, v[2] / n)


def _dir_of(ents, pid):
    """`DIRECTION` 或 `VECTOR` → 单位方向向量。"""
    if pid not in ents:
        return None
    typ, args = ents[pid]
    if typ == "DIRECTION":
        n = _nums(args)
        return _norm((n[0], n[1], n[2])) if len(n) >= 3 else None
    if typ == "VECTOR":
        r = _refs(args)
        return _dir_of(ents, r[0]) if r else None
    return None


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _circle_geom(ents, pts, cid):
    """返回 (center, u, v, r)；解析不了返回 None。"""
    if cid not in ents:
        return None
    typ, args = ents[cid]
    if typ != "CIRCLE":
        return None
    refs = _refs(args)
    nums = _nums(args)
    if not refs or not nums:
        return None
    radius = abs(nums[-1])
    if radius <= 1e-12:
        return None
    ax = ents.get(refs[0])
    if not ax or ax[0] != "AXIS2_PLACEMENT_3D":
        return None
    a2 = _refs(ax[1])
    if not a2 or a2[0] not in pts:
        return None
    center = pts[a2[0]]
    axis = _dir_of(ents, a2[1]) if len(a2) > 1 else None
    if axis is None:
        axis = (0.0, 0.0, 1.0)
    ref = _dir_of(ents, a2[2]) if len(a2) > 2 else None
    u = None
    if ref is not None:
        d = _dot(ref, axis)
        u = _norm((ref[0] - axis[0] * d, ref[1] - axis[1] * d, ref[2] - axis[2] * d))
    if u is None:
        base = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.9 else (0.0, 1.0, 0.0)
        u = _norm(_cross(axis, base))
        if u is None:
            return None
    v = _cross(axis, u)
    return center, u, v, radius


def _arc_points(geom, p1, p2, same_sense, steps=28):
    center, u, v, r = geom
    def ang(p):
        w = (p[0] - center[0], p[1] - center[1], p[2] - center[2])
        return math.atan2(_dot(w, v), _dot(w, u))
    a1 = ang(p1)
    if p1 == p2:
        delta = 2 * math.pi if same_sense else -2 * math.pi
    else:
        a2 = ang(p2)
        if same_sense:
            delta = (a2 - a1) % (2 * math.pi)
            if delta < 1e-9:
                delta = 2 * math.pi
        else:
            delta = -((a1 - a2) % (2 * math.pi))
            if abs(delta) < 1e-9:
                delta = -2 * math.pi
    n = max(4, min(steps, int(abs(delta) / (2 * math.pi) * 40) + 2))
    out = []
    for i in range(n + 1):
        t = a1 + delta * i / n
        c, s = math.cos(t), math.sin(t)
        out.append((center[0] + r * (c * u[0] + s * v[0]),
                    center[1] + r * (c * u[1] + s * v[1]),
                    center[2] + r * (c * u[2] + s * v[2])))
    return out


def extract_geometry(ents):
    """产出 (polylines, dots)：polylines 是三维点列表的列表；dots 是散点。"""
    pts = {}
    for eid, (typ, args) in ents.items():
        if typ == "CARTESIAN_POINT":
            n = _nums(args)
            if len(n) >= 3:
                pts[eid] = (n[-3], n[-2], n[-1])
    verts = {}   # vertex id -> cartesian point id
    for eid, (typ, args) in ents.items():
        if typ == "VERTEX_POINT":
            r = _refs(args)
            if r and r[0] in pts:
                verts[eid] = r[0]
    polylines = []
    edge_ids = []
    for eid, (typ, args) in ents.items():
        if typ == "EDGE_CURVE":
            edge_ids.append(eid)
    for eid in sorted(edge_ids):
        typ, args = ents[eid]
        r = _refs(args)
        if len(r) < 3:
            continue
        cp1 = verts.get(r[0])
        cp2 = verts.get(r[1])
        if cp1 is None or cp2 is None:
            continue
        p1, p2 = pts[cp1], pts[cp2]
        same_sense = ".F." not in args.upper()
        geom = _circle_geom(ents, pts, r[2])
        if geom is not None:
            polylines.append(_arc_points(geom, p1, p2, same_sense))
        else:
            polylines.append([p1, p2])
    dots = [pts[v] for v in verts.values()] if not polylines else []
    if not polylines and not dots:
        # 没顶点也没边：退而求其次，把全部 CARTESIAN_POINT 当散点
        dots = list(pts.values())
    return polylines, dots


def project(p):
    x, y, z = p
    return ((x - y) * COS30, (x + y) * SIN30 - z)


def _draw_seg(buf, n, x0, y0, x1, y1, ink):
    """Bresenham 画线（2 像素粗，超采样后下采样成 1px 抗锯齿线）。"""
    x0 = int(round(x0)); y0 = int(round(y0)); x1 = int(round(x1)); y1 = int(round(y1))
    dx = abs(x1 - x0); dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    r = ink[0]; g = ink[1]; b = ink[2]
    limit = n - 1
    while True:
        if 0 <= x0 <= limit and 0 <= y0 <= limit:
            # 2×2 像素块：下采样后正好是 1 个不透明的线像素
            i = (y0 * n + x0) * 3
            buf[i] = r; buf[i + 1] = g; buf[i + 2] = b
            if x0 + 1 <= limit:
                buf[i + 3] = r; buf[i + 4] = g; buf[i + 5] = b
            if y0 + 1 <= limit:
                j = i + n * 3
                buf[j] = r; buf[j + 1] = g; buf[j + 2] = b
                if x0 + 1 <= limit:
                    buf[j + 3] = r; buf[j + 4] = g; buf[j + 5] = b
        if x0 == x1 and y0 == y1:
            break
        e2 = err * 2
        if e2 > -dy:
            err -= dy
            x0 += sx
        if e2 < dx:
            err += dx
            y0 += sy


def render(polylines, dots, size):
    s = max(128, min(640, int(size or 512)))
    ss = 2
    n = s * ss
    segs = []
    for pl in polylines:
        if len(pl) < 2:
            continue
        prev = project(pl[0])
        for p in pl[1:]:
            cur = project(p)
            if abs(cur[0] - prev[0]) > 1e-12 or abs(cur[1] - prev[1]) > 1e-12:
                segs.append((prev, cur))
            prev = cur
    dot2 = [project(p) for p in dots]
    all_pts = [a for seg in segs for a in seg] + dot2
    if not all_pts:
        raise ValueError("没有可绘制的几何")
    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    w = maxx - minx
    h = maxy - miny
    pad = s * 0.08
    span = max(w, h, 1e-9)
    scale = (s - 2 * pad) / span * ss
    cx = (minx + maxx) / 2.0
    cy = (miny + maxy) / 2.0
    mid = n / 2.0

    def to_px(p):
        return ((p[0] - cx) * scale + mid, -(p[1] - cy) * scale + mid)

    buf = bytearray(bytes(BG) * (n * n))
    # 边太多时均匀抽样（保证 12 秒内画完）
    cap = 30000
    if len(segs) > cap:
        step = len(segs) / cap
        segs = [segs[int(i * step)] for i in range(cap)]
    for a, b in segs:
        x0, y0 = to_px(a)
        x1, y1 = to_px(b)
        _draw_seg(buf, n, x0, y0, x1, y1, INK)
    for p in dot2[:40000]:
        x, y = to_px(p)
        xi = int(round(x)); yi = int(round(y))
        for oy in (0, 1):
            yy = yi + oy
            if 0 <= yy < n:
                for ox in (0, 1):
                    xx = xi + ox
                    if 0 <= xx < n:
                        i = (yy * n + xx) * 3
                        buf[i] = INK[0]; buf[i + 1] = INK[1]; buf[i + 2] = INK[2]
    # 2× 盒式下采样
    out = bytearray(s * s * 3)
    row_len = n * 3
    for y in range(s):
        r0 = (y * 2) * row_len
        r1 = r0 + row_len
        o = y * s * 3
        for x in range(s):
            a = r0 + x * 6
            b = r1 + x * 6
            out[o] = (buf[a] + buf[a + 3] + buf[b] + buf[b + 3] + 2) >> 2
            out[o + 1] = (buf[a + 1] + buf[a + 4] + buf[b + 1] + buf[b + 4] + 2) >> 2
            out[o + 2] = (buf[a + 2] + buf[a + 5] + buf[b + 2] + buf[b + 5] + 2) >> 2
            o += 3
    rows = b"".join(b"\x00" + bytes(out[y * s * 3:(y + 1) * s * 3]) for y in range(s))
    return png_rgb(s, s, rows)


def build_thumb(path, px):
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("文件是空的")
    if size > MAX_SRC:
        raise ValueError("文件太大（超过 160 MB），暂不出缩略图")
    text = path.read_text(encoding="utf-8", errors="replace")
    if "ISO-10303-21" not in text[:4096] and "CARTESIAN_POINT" not in text:
        raise ValueError("不是 STEP（ISO 10303-21）文件")
    ents = parse_entities(text)
    polylines, dots = extract_geometry(ents)
    if not polylines and not dots:
        raise ValueError("STEP 文件里没有可绘制的几何（没有 EDGE_CURVE / VERTEX_POINT）")
    return render(polylines, dots, px), "wireframe"


def handle_thumb(payload):
    asset = payload.get("asset") or {}
    raw_path = str(asset.get("path") or "").strip()
    out_path = str(payload.get("out") or "").strip()
    if not raw_path or not out_path:
        raise ValueError("参数缺失（asset.path / out）")
    path = Path(raw_path)
    if not path.is_file():
        raise ValueError("源文件不存在：%s" % path.name)
    data, via = build_thumb(path, payload.get("px") or 512)
    Path(out_path).write_bytes(data)
    log("STP 缩略图已生成（%s，%s，%d 字节）" % (path.name, via, len(data)))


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
            log("AM-STP-THUMB v%s 就绪" % VERSION)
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
            log("STP 缩略图失败：%s" % exc)
            emit({"type": "thumb", "requestId": req, "ok": False, "message": str(exc)})


if __name__ == "__main__":
    main()
