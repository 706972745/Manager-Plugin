# -*- coding: utf-8 -*-
"""AM-MD-EDITOR · 文本查看与编辑（AssetManager 官方插件）。

协议（与 AssetManager 插件运行时约定，见 AssetManager 仓 docs/plugins.md）：
  stdin  每行一条 JSON：{"type":"init",...} / {"type":"invoke","hook":"context-menu"|"open"|"hotkey","payload":{...}}
  stdout 每行一条 JSON：{"type":"log"|"toast"|"open-url"|"panel", ...}（绝不裸 print）

工作方式：
  1. 素材右键 →「插件 › 查看 / 编辑文本」→ 读 payload.asset.path；
  2. 判定文本（宽扩展名名单 + 二进制启发式 + 编码探测 UTF-8 / UTF-8 BOM / UTF-16 LE/BE / GBK）；
  3. 起一个只监听 127.0.0.1 随机端口的本地 HTTP 服务（整个进程单例，新打开轮换 token + 换文件）；
  4. 右键菜单：emit("open-url", url="http://127.0.0.1:<port>/?token=<32hex>") 让宿主开独立面板窗；
     双击（host hook `open`，带 requestId）：emit("panel", requestId=..., url=...) 由宿主在
     主窗的查看窗口（灯箱形态）里内嵌显示（AM-0055，AssetManager 0.8.6+）；
  5. 窗口里的 ui.html 用 token 调 GET /api/file 与 PUT /api/file（只操作本次打开的那一个文件）。

本插件 permissions 为空：不调任何主程序 API，不联网，只用标准库。
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

VERSION = "1.1.0"
FALLBACK_PLUGIN_ID = "AM-MD-EDITOR"
PANEL_TITLE = "文本查看与编辑"

# 菜单标题（必须与 plugin.json 的 menus 一致）
MENU_OPEN = "查看 / 编辑文本"
MENU_FORMATS = "支持的格式"
MENU_ABOUT = "关于文本查看与编辑"

MAX_FILE_BYTES = 8 * 1024 * 1024        # 超过 8 MB 的文本不进面板
MAX_BODY_BYTES = 32 * 1024 * 1024        # PUT 请求体上限（防误发超大 body）
BINARY_SNIFF_BYTES = 8192               # 二进制探测只看前 8 KB

UTF8_BOM = b"\xef\xbb\xbf"
UTF16_LE_BOM = b"\xff\xfe"
UTF16_BE_BOM = b"\xfe\xff"

ENCODING_LABELS = {
    "utf-8": "UTF-8",
    "utf-8-bom": "UTF-8 BOM",
    "utf-16-le": "UTF-16 LE",
    "utf-16-be": "UTF-16 BE",
    "gbk": "GBK",
}

MARKDOWN_EXTENSIONS = {"md", "markdown", "mdown", "mkd", "mkdn", "mdx"}

# 文本文件的宽扩展名名单（不带点、小写）。未知扩展名仍会走二进制探测 + 编码探测。
TEXT_EXTENSIONS = {
    "md", "markdown", "mdown", "mkd", "mkdn", "mdx", "rst", "txt", "text", "log", "nfo",
    "json", "jsonc", "json5", "js", "mjs", "cjs", "jsx", "ts", "tsx", "css", "scss", "sass",
    "less", "styl", "html", "htm", "xhtml", "xml", "xsl", "xslt", "svg", "vue", "svelte",
    "yml", "yaml", "ini", "cfg", "conf", "toml", "properties", "env", "csv", "tsv",
    "py", "pyw", "pyi", "rs", "go", "java", "kt", "kts", "scala", "c", "cc", "cpp", "cxx",
    "h", "hh", "hpp", "hxx", "cs", "fs", "vb", "rb", "php", "lua", "pl", "pm", "r", "swift",
    "dart", "gradle", "groovy", "proto", "graphql", "gql", "sql", "sh", "bash", "zsh",
    "fish", "bat", "cmd", "ps1", "psm1", "bat", "vim", "diff", "patch", "srt", "ass", "vtt",
    "tex", "bib", "adoc", "org", "gitignore", "gitattributes", "editorconfig", "dockerignore",
}

# 没有扩展名但基本是文本的文件名（小写）
TEXT_FILENAMES = {
    "makefile", "dockerfile", "license", "licence", "readme", "changelog", "authors",
    ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore", ".env", ".npmrc",
}

# ── stdout 协议出口（线程安全，一行一条 JSON） ─────────────────────────────

_OUT_LOCK = threading.Lock()
_SERVER_LOCK = threading.Lock()

_STATE: Dict[str, Any] = {
    "pluginId": FALLBACK_PLUGIN_ID,
    "server": None,        # ThreadingHTTPServer | None
    "port": 0,
    "token": "",           # 当前有效 token（一次性，重新打开轮换）
    "session": None,       # 本次打开的文件会话（唯一样本路径来源）
}

_UI_CACHE: Dict[str, Optional[str]] = {"html": None}


def emit(kind: str, **fields: Any) -> None:
    """往 stdout 写一行 JSON。主程序按 type 分派：log / toast / open-url / progress。"""
    line = json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n"
    with _OUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def log(message: str) -> None:
    emit("log", message=str(message))


def toast(message: str) -> None:
    emit("toast", message=str(message))


def _fail(message: str, request_id: str = "") -> None:
    """失败统一出口：人话 toast；若是双击查看（带 requestId）再回一条 panel 错误，
    让宿主的查看窗口立刻显示失败（否则要等 12 秒超时）。"""
    toast(message)
    if request_id:
        emit("panel", requestId=request_id, error=str(message))


# ── 文本判定与编码 ──────────────────────────────────────────────────────────

def looks_binary(raw: bytes) -> bool:
    """启发式：前 8 KB 里有 NUL（且不是 UTF-16 BOM）或控制字符占比过高 → 二进制。"""
    head = raw[:BINARY_SNIFF_BYTES]
    if not head:
        return False
    if head.startswith(UTF16_LE_BOM) or head.startswith(UTF16_BE_BOM):
        return False
    if b"\x00" in head:
        return True
    allowed = {0x09, 0x0A, 0x0D, 0x0B, 0x0C, 0x08, 0x1B, 0x7F}
    control = sum(1 for b in head if b < 0x20 and b not in allowed)
    return (control / len(head)) > 0.05


def detect_and_decode(raw: bytes) -> Tuple[str, str]:
    """探测编码并解码。返回 (encoding_key, text)；失败抛 ValueError("binary"|"encoding")。"""
    try:
        if raw.startswith(UTF8_BOM):
            return "utf-8-bom", raw[len(UTF8_BOM):].decode("utf-8")
        if raw.startswith(UTF16_LE_BOM):
            return "utf-16-le", raw[2:].decode("utf-16-le")
        if raw.startswith(UTF16_BE_BOM):
            return "utf-16-be", raw[2:].decode("utf-16-be")
        if looks_binary(raw):
            raise ValueError("binary")
        try:
            return "utf-8", raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
        # GBK（Python 的 gbk 编解码器）：能解码就按 GBK 处理，保存时也按 GBK 写回
        return "gbk", raw.decode("gbk")
    except UnicodeDecodeError as exc:
        raise ValueError("encoding") from exc


def encode_text(text: str, encoding_key: str) -> bytes:
    """按原编码回写。GBK 用 Python 的 gbk 编解码器；无法表示的字符抛 UnicodeEncodeError。"""
    if encoding_key == "utf-8":
        return text.encode("utf-8")
    if encoding_key == "utf-8-bom":
        return UTF8_BOM + text.encode("utf-8")
    if encoding_key == "utf-16-le":
        return UTF16_LE_BOM + text.encode("utf-16-le")
    if encoding_key == "utf-16-be":
        return UTF16_BE_BOM + text.encode("utf-16-be")
    if encoding_key == "gbk":
        return text.encode("gbk")
    raise ValueError("unknown encoding: " + str(encoding_key))


def detect_eol(text: str) -> str:
    """判断换行风格：crlf / cr / lf（默认 lf）。"""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    if crlf > 0 and crlf >= lf and crlf >= cr:
        return "crlf"
    if cr > lf and cr > 0:
        return "cr"
    return "lf"


def apply_eol(text: str, eol: str) -> str:
    """浏览器 textarea 会把换行统一成 \\n；保存时按文件原换行风格还原。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if eol == "crlf":
        return normalized.replace("\n", "\r\n")
    if eol == "cr":
        return normalized.replace("\n", "\r")
    return normalized


def is_markdown(path: Path) -> bool:
    return path.suffix.lower().lstrip(".") in MARKDOWN_EXTENSIONS


def is_known_text_name(path: Path) -> bool:
    ext = path.suffix.lower().lstrip(".")
    if ext in TEXT_EXTENSIONS:
        return True
    return path.name.lower() in TEXT_FILENAMES


# ── 原子写 ──────────────────────────────────────────────────────────────────

def atomic_write(path: Path, data: bytes) -> None:
    """同目录临时文件 → fsync → os.replace 覆盖原文件；失败清理临时文件。"""
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".am-md-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _mtime_text(mtime: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))


# ── 本地面板 HTTP 服务（127.0.0.1 随机端口 + 一次性 token） ──────────────────

def _load_ui_html() -> str:
    cached = _UI_CACHE.get("html")
    if cached is not None:
        return cached
    ui_path = Path(__file__).resolve().with_name("ui.html")
    html = ui_path.read_text(encoding="utf-8")
    _UI_CACHE["html"] = html
    return html


class _PanelHandler(BaseHTTPRequestHandler):
    """只服务面板页与本次会话的那一个文件；其它路径一律 404。"""

    server_version = "AM-MD-EDITOR/" + VERSION
    sys_version = ""

    # 请求日志写 stderr（stdout 是协议，不能被污染）
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        try:
            sys.stderr.write("[am-md-editor http] " + (fmt % args) + "\n")
        except Exception:  # noqa: BLE001
            pass

    # ── 受控响应 ──
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        """防 DNS rebinding 的轻量加固：Host 只认回环。token 仍是主闸。"""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
        if host.startswith("["):  # IPv6 字面量 [::1]:port
            return host.startswith("[::1]")
        name = host.rsplit(":", 1)[0] if ":" in host else host
        return name in ("127.0.0.1", "localhost")

    def _query_token(self) -> str:
        try:
            query = urlsplit(self.path).query
        except ValueError:
            return ""
        values = parse_qs(query).get("token") or []
        return values[0] if values else ""

    def _authorized(self) -> bool:
        current = str(_STATE.get("token") or "")
        given = self._query_token()
        if not current or not given:
            return False
        return hmac.compare_digest(given, current)

    def _route_path(self) -> str:
        try:
            return urlsplit(self.path).path or "/"
        except ValueError:
            return "/"

    def _deny(self, message: str = "会话已失效或令牌不正确，请回到 AssetManager 重新右键打开文本面板。") -> None:
        self._send_json(403, {"error": message})

    # ── GET ──
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._deny("只允许本机回环访问。")
            return
        path = self._route_path()
        if path in ("/", "/index.html"):
            if not self._authorized():
                self._deny()
                return
            self._handle_get_ui()
            return
        if path == "/api/file":
            if not self._authorized():
                self._deny()
                return
            self._handle_get_file()
            return
        self._send_json(404, {"error": "没有这个地址。"})

    # ── PUT ──
    def do_PUT(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._deny("只允许本机回环访问。")
            return
        path = self._route_path()
        if path == "/api/file":
            if not self._authorized():
                self._deny()
                return
            self._handle_put_file()
            return
        self._send_json(404, {"error": "没有这个地址。"})

    def do_POST(self) -> None:  # noqa: N802
        self._send_json(404, {"error": "面板不提供该接口。"})

    # ── 面板页 ──
    def _handle_get_ui(self) -> None:
        try:
            html = _load_ui_html()
        except OSError as exc:
            self._send(
                500,
                ("<!doctype html><meta charset='utf-8'><body style='font-family:sans-serif;padding:24px'>"
                 "<h2>面板文件缺失</h2><p>找不到 ui.html，请重新安装插件 AM-MD-EDITOR。</p>"
                 f"<p style='color:#888'>{exc}</p></body>").encode("utf-8"),
                "text/html; charset=utf-8",
            )
            return
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    # ── GET /api/file ──
    def _handle_get_file(self) -> None:
        session = _STATE.get("session")
        if not isinstance(session, dict):
            self._send_json(404, {"error": "还没有打开任何文件，请从素材右键重新打开。"})
            return
        path = Path(session["path"])
        try:
            raw = path.read_bytes()
            mtime = path.stat().st_mtime
        except OSError as exc:
            self._send_json(500, {"error": f"读取文件失败：{exc}"})
            return
        try:
            encoding_key, text = detect_and_decode(raw)
        except ValueError:
            self._send_json(500, {"error": "文件内容已变化，无法按文本解码，请回到 AssetManager 重新打开。"})
            return
        # 会话只在本实例内部更新（文件被别的程序改了编码/换行时按现状显示，保存沿用）
        session["encoding"] = encoding_key
        eol = detect_eol(text)
        session["eol"] = eol
        session["size"] = len(raw)
        payload: Dict[str, Any] = {
            "path": str(path),
            "name": path.name,
            "ext": path.suffix.lower().lstrip("."),
            "size": len(raw),
            "encoding": encoding_key,
            "encodingLabel": ENCODING_LABELS.get(encoding_key, encoding_key),
            "eol": eol,
            "content": text,
            "isMarkdown": is_markdown(path),
            "truncated": False,
            "mtime": mtime,
            "mtimeText": _mtime_text(mtime),
        }
        self._send_json(200, payload)

    # ── PUT /api/file（body 只有 {content}，路径永远来自会话，不接受请求体指定路径） ──
    def _handle_put_file(self) -> None:
        session = _STATE.get("session")
        if not isinstance(session, dict):
            self._send_json(404, {"error": "还没有打开任何文件，请从素材右键重新打开。"})
            return
        path = Path(session["path"])
        if not path.is_file():
            self._send_json(410, {"error": "原文件已不存在，无法保存。可以另存一份或重新导入素材。"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length <= 0:
            self._send_json(400, {"error": "请求体为空，没有可保存的内容。"})
            return
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "内容过大（超过 32 MB），已拒绝保存。"})
            return
        raw_body = self.rfile.read(length)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "请求格式不对（需要 JSON）。"})
            return
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, str):
            self._send_json(400, {"error": "缺少 content 字段（字符串）。"})
            return

        eol = str(session.get("eol") or "lf")
        final_text = apply_eol(content, eol)
        encoding_key = str(session.get("encoding") or "utf-8")
        try:
            data = encode_text(final_text, encoding_key)
        except UnicodeEncodeError:
            self._send_json(400, {
                "error": "当前文件是 GBK 编码，内容里有 GBK 表示不了的字符（例如 emoji）。"
                         "请删掉这些字符再保存，或先把文件转成 UTF-8。",
            })
            return
        except ValueError as exc:
            self._send_json(500, {"error": f"保存失败：{exc}"})
            return

        try:
            atomic_write(path, data)
        except OSError as exc:
            self._send_json(500, {"error": f"写入失败：{exc}（文件可能被其它程序占用或没有写权限）"})
            return
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = time.time()
        session["size"] = len(data)
        self._send_json(200, {
            "ok": True,
            "size": len(data),
            "encoding": encoding_key,
            "encodingLabel": ENCODING_LABELS.get(encoding_key, encoding_key),
            "eol": eol,
            "mtime": mtime,
            "mtimeText": _mtime_text(mtime),
        })

    # ── 未实现的方法 ──
    def do_DELETE(self) -> None:  # noqa: N802
        self._send_json(404, {"error": "面板不提供该接口。"})

    def do_PATCH(self) -> None:  # noqa: N802
        self._send_json(404, {"error": "面板不提供该接口。"})


def _ensure_server(token: str, session: Dict[str, Any]) -> str:
    """单例复用：整个进程只起一个 127.0.0.1 服务；新打开只轮换 token 并替换会话。"""
    with _SERVER_LOCK:
        server = _STATE.get("server")
        if server is None:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _PanelHandler)
            server.daemon_threads = True
            _STATE["server"] = server
            _STATE["port"] = int(server.server_address[1])
            thread = threading.Thread(target=server.serve_forever, name="am-md-editor-http", daemon=True)
            thread.start()
        _STATE["token"] = token
        _STATE["session"] = session
        port = int(_STATE["port"])
    return f"http://127.0.0.1:{port}/?token={token}"


# ── 业务：打开文本面板 ──────────────────────────────────────────────────────

def handle_open_asset(asset: Dict[str, Any], request_id: str = "") -> None:
    raw_path = str(asset.get("path") or "").strip()
    if not raw_path:
        _fail("这个素材没有本地文件路径，没法当文本打开。", request_id)
        return
    path = Path(raw_path)
    try:
        if not path.exists():
            _fail(f"找不到文件：{path.name or raw_path}（可能已被移动或删除）。", request_id)
            return
        if path.is_dir():
            _fail("这是一个文件夹，不是文本文件。", request_id)
            return
        if not path.is_file():
            _fail("这不是普通文件，暂时打不开。", request_id)
            return
        stat = path.stat()
    except OSError as exc:
        _fail(f"读取文件信息失败：{exc}", request_id)
        return

    if stat.st_size > MAX_FILE_BYTES:
        size_mb = stat.st_size / 1048576.0
        _fail(f"「{path.name}」有 {size_mb:.1f} MB，超过 8 MB 上限，暂不支持在面板里打开。", request_id)
        return

    try:
        raw = path.read_bytes()
    except OSError as exc:
        _fail(f"读取文件失败：{exc}", request_id)
        return

    known_text = is_known_text_name(path)
    try:
        encoding_key, text = detect_and_decode(raw)
    except ValueError as exc:
        reason = str(exc)
        if reason == "binary":
            _fail(f"「{path.name}」看起来不是文本文件（含二进制内容），文本查看与编辑只处理文本文件。", request_id)
        elif reason == "encoding":
            _fail(f"「{path.name}」的文字编码无法识别（试过 UTF-8 与 GBK），暂时打不开。", request_id)
        else:
            _fail(f"「{path.name}」打不开：{reason}", request_id)
        return

    # 未知扩展名能走到这里 = 没被二进制启发式拦下、且能按 UTF-8/GBK 解码，按文本处理
    resolved = path
    try:
        resolved = path.resolve()
    except OSError:
        pass
    session: Dict[str, Any] = {
        "path": str(resolved),
        "encoding": encoding_key,
        "eol": detect_eol(text),
        "size": len(raw),
    }
    token = secrets.token_hex(16)  # 一次性 token：32 hex
    try:
        url = _ensure_server(token, session)
    except OSError as exc:
        _fail(f"文本面板服务启动失败：{exc}", request_id)
        log("启动本地 HTTP 服务失败：" + repr(exc))
        return
    if request_id:
        emit("panel", requestId=request_id, url=url, title=PANEL_TITLE)
    else:
        emit("open-url", url=url, title=PANEL_TITLE)
    log(
        f"打开文本面板：{path.name}（{ENCODING_LABELS.get(encoding_key, encoding_key)}，"
        f"{len(text)} 字符，{len(raw)} 字节，{'Markdown' if is_markdown(path) else ('已知文本' if known_text else '探测为文本')}，"
        f"token 已轮换）"
    )


def handle_menu_open(payload: Dict[str, Any], source: str) -> None:
    asset = payload.get("asset")
    if source == "plugin-row" or not isinstance(asset, dict):
        toast("请在素材上右键 →「插件 › 查看 / 编辑文本」；插件这一行只提供「支持的格式」与「关于文本查看与编辑」。")
        return
    handle_open_asset(asset)


def show_formats() -> None:
    toast(
        "支持所有文本文件：.md .markdown .mdx .txt .text .json .jsonc .yaml .yml .ini .toml .csv .tsv .log，"
        "以及常见源码（.py .js .ts .tsx .css .html .xml .vue .sh .bat .ps1 …）。"
        "未知扩展名会自动探测（非二进制且可解码即当文本）；图片 / 字体 / 压缩包等二进制文件会被拒绝；单文件上限 8 MB。"
    )


def show_about() -> None:
    toast(
        f"文本查看与编辑 v{VERSION}（AM-MD-EDITOR）· AssetManager 官方插件：双击文本素材（或右键 → 查看 / 编辑文本）"
        "在应用内查看窗口里查看 / 编辑当前文本，Markdown 带渲染预览，Ctrl+S 原子写回原文件并保留原编码"
        "（UTF-8 / UTF-8 BOM / UTF-16 / GBK）；不申请任何 API 权限，不联网，只读写你打开的那一个文件。"
    )


# ── 主循环 ──────────────────────────────────────────────────────────────────

def handle_invoke(hook: str, payload: Dict[str, Any]) -> None:
    if hook == "open":
        # AM-0055：宿主双击素材触发 —— 与右键同一条打开逻辑，但用 panel 消息回给查看窗口
        asset = payload.get("asset")
        request_id = str(payload.get("requestId") or "").strip()
        if not isinstance(asset, dict):
            _fail("素材信息缺失，打不开文本面板。", request_id)
            return
        handle_open_asset(asset, request_id=request_id)
        return
    if hook != "context-menu":
        log(f"忽略未处理的 hook：{hook or '(空)'}")
        return
    menu = str(payload.get("menu") or "").strip()
    source = str(payload.get("source") or "").strip()
    if menu == MENU_OPEN or menu.startswith(MENU_OPEN):
        handle_menu_open(payload, source)
    elif menu == MENU_FORMATS or menu.startswith(MENU_FORMATS):
        show_formats()
    elif menu == MENU_ABOUT or menu.startswith(MENU_ABOUT):
        show_about()
    else:
        log(f"收到未识别的菜单：{menu or '(空)'}（source={source or '未知'}）")


def _reconfigure_stdio() -> None:
    """宿主会注入 PYTHONUTF8=1；这里再兜底一次，保证中文与 JSON 不被系统代码页弄坏。"""
    targets = (
        ("stdin", {"encoding": "utf-8", "errors": "replace"}),
        ("stdout", {"encoding": "utf-8", "errors": "replace"}),
        ("stderr", {"encoding": "utf-8", "errors": "replace"}),
    )
    for name, kwargs in targets:
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(**kwargs)
            except (ValueError, OSError):
                pass


def main() -> int:
    _reconfigure_stdio()
    log(f"文本查看与编辑 v{VERSION} 已启动，等待 AssetManager 调用。")
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
        except ValueError:
            log("忽略无法解析的 stdin 行")
            continue
        if not isinstance(msg, dict):
            log("忽略非对象消息")
            continue
        kind = msg.get("type")
        if kind == "init":
            _STATE["pluginId"] = str(msg.get("pluginId") or FALLBACK_PLUGIN_ID)
            log(f"握手完成：pluginId={_STATE['pluginId']}，apiLevel={msg.get('apiLevel')}，权限：无")
        elif kind == "invoke":
            hook = str(msg.get("hook") or "")
            payload = msg.get("payload")
            try:
                handle_invoke(hook, payload if isinstance(payload, dict) else {})
            except Exception as exc:  # noqa: BLE001 - 单次调用出错不能把插件进程带崩
                toast(f"文本查看与编辑出错了：{exc}")
                last_line = traceback.format_exc().strip().splitlines()[-1]
                log("异常：" + repr(exc) + " @ " + last_line)
        else:
            log(f"忽略未知消息类型：{kind}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
