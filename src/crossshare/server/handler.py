"""HTTP 请求处理: 文件列表、下载 (支持 Range)、上传 (支持分段并行)、手机网页。"""
import base64
import hmac
import json
import mimetypes
import os
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler

from ..constants import CHUNK, PART_PREFIX, SENDFILE_BLOCK, VERSION
from ..utils import human, parse_range, remove_file, resolve, unique_path
from .tracker import TASK_ID_RE, TransferTracker, header_int

# 浏览器访问共享地址时显示的网页
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html"), "rb") as _f:
    INDEX_PAGE = _f.read()


class _Upload:
    """分段上传中的文件: 多个连接按偏移写入同一个临时文件, 收齐后改名。"""

    def __init__(self, tmp, target, size):
        self.tmp, self.target, self.size = tmp, target, size
        self.parts = {}       # offset -> length
        self.received = 0
        self.writers = 0
        self.failed = False
        self.last = time.time()


class Config:
    MAX_PENDING_UPLOADS = 64

    def __init__(self, root, name, password, allow_upload, on_event=None):
        self.root = root
        self.name = name
        self.password = password
        self.allow_upload = allow_upload
        self.on_event = on_event  # 可选回调: on_event(dict), 收到文件、传输进度等
        self.port = 0
        self.id = uuid.uuid4().hex
        self.lock = threading.Lock()   # 保护 uploads 以及最终改名 (避免并发时同名覆盖)
        self.uploads = {}              # 上传 id -> _Upload
        self.transfers = TransferTracker(on_event)

    def info(self):
        return {"app": "crossshare", "version": VERSION, "id": self.id, "name": self.name,
                "port": self.port, "auth": bool(self.password), "upload": self.allow_upload}

    def emit(self, event):
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                pass

    def cleanup_uploads(self, max_idle=120.0):
        """删除没人在写、且长时间没有动静的分段上传临时文件。max_idle=0 时全部清理。"""
        now = time.time()
        with self.lock:
            for uid, up in list(self.uploads.items()):
                if up.writers == 0 and (up.failed or now - up.last >= max_idle):
                    remove_file(up.tmp)
                    del self.uploads[uid]


class Handler(BaseHTTPRequestHandler):
    server_version = "CrossShare/" + VERSION
    protocol_version = "HTTP/1.1"   # 支持 keep-alive, 多个文件复用同一条连接
    disable_nagle_algorithm = True  # 避免小响应被 Nagle 算法延迟
    timeout = 120                   # 空闲连接超时, 防止线程被长期占用
    cfg = None  # type: Config

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{self.address_string()}] {fmt % args}\n")

    # --- 响应辅助
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")  # 告诉客户端别复用这条连接
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _error(self, code, msg):
        self._json({"error": msg}, code)

    def _authorized(self):
        if not self.cfg.password:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                pw = base64.b64decode(h[6:]).decode("utf-8").partition(":")[2]
            except Exception:
                pw = ""
            if hmac.compare_digest(pw.encode(), self.cfg.password.encode()):
                return True
        self._send(401, b"Unauthorized", headers={"WWW-Authenticate": 'Basic realm="CrossShare", charset="UTF-8"'})
        return False

    def _parse(self):
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        return urllib.parse.unquote(u.path), q

    # --- GET
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._authorized():
            return
        path, q = self._parse()
        try:
            if path == "/":
                self._send(200, INDEX_PAGE, "text/html; charset=utf-8")
            elif path == "/api/info":
                self._json(self.cfg.info())
            elif path == "/api/list":
                self._list(q.get("path", ""))
            elif path == "/api/stat":
                self._stat(q.get("path", ""))
            elif path == "/api/tree":
                self._tree(q.get("path", ""))
            elif path.startswith("/files/"):
                self._file(path[len("/files/"):])
            else:
                self._error(404, "not found")
        except PermissionError:
            self._error(403, "forbidden")
        except FileNotFoundError:
            self._error(404, "not found")
        except OSError:  # 客户端断开、超时等, 连接已不可用
            self.close_connection = True

    def _list(self, rel):
        full = resolve(self.cfg.root, rel)
        if not os.path.isdir(full):
            return self._error(404, "not a directory")
        entries = []
        with os.scandir(full) as it:
            for e in it:
                if e.name.startswith(PART_PREFIX):
                    continue
                try:
                    is_dir = e.is_dir()
                    st = e.stat()
                except OSError:
                    continue
                entries.append({"name": e.name, "is_dir": is_dir,
                                "size": 0 if is_dir else st.st_size, "mtime": int(st.st_mtime)})
        entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        rel_norm = os.path.relpath(full, self.cfg.root).replace(os.sep, "/")
        self._json({"path": "" if rel_norm == "." else rel_norm, "entries": entries})

    def _stat(self, rel):
        full = resolve(self.cfg.root, rel)
        st = os.stat(full)
        is_dir = os.path.isdir(full)
        self._json({"is_dir": is_dir, "size": 0 if is_dir else st.st_size, "mtime": int(st.st_mtime)})

    def _tree(self, rel):
        """一次返回整个目录树, 客户端下载目录时不用逐级请求。"""
        root = self.cfg.root
        full = resolve(root, rel)
        st = os.stat(full)
        if not os.path.isdir(full):
            return self._json({"is_dir": False, "size": st.st_size})
        files, dirs = [], []
        for dirpath, dirnames, filenames in os.walk(full):
            reldir = os.path.relpath(dirpath, full).replace(os.sep, "/")
            prefix = "" if reldir == "." else reldir + "/"
            if prefix:
                dirs.append(reldir)
            for fn in filenames:
                if fn.startswith(PART_PREFIX):
                    continue
                fp = os.path.join(dirpath, fn)
                try:
                    resolve(root, os.path.relpath(fp, root))  # 跳过指向共享目录外的符号链接
                    if not os.path.isfile(fp):
                        continue
                    size = os.path.getsize(fp)
                except OSError:
                    continue
                files.append({"path": prefix + fn, "size": size})
        self._json({"is_dir": True, "files": files, "dirs": dirs})

    def _file(self, rel):
        full = resolve(self.cfg.root, rel)
        if not os.path.isfile(full):
            return self._error(404, "not a file")
        with open(full, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            start, end = 0, size - 1
            rng = parse_range(self.headers.get("Range"), size)
            if rng == "invalid":
                return self._send(416, b"", headers={"Content-Range": f"bytes */{size}"})
            if rng:
                start, end = rng
            length = end - start + 1
            name = os.path.basename(full)
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
            self.end_headers()
            if self.command == "HEAD":
                return
            t = self.cfg.transfers.get(self, "serve", name, length)
            sent = 0
            if hasattr(os, "sendfile"):
                # macOS / Linux: 内核直接从文件发到网络, 不经过 Python 内存。分块发送以便统计进度
                while sent < length:
                    n = self.connection.sendfile(f, start + sent, min(SENDFILE_BLOCK, length - sent))
                    if not n:
                        break
                    sent += n
                    self.cfg.transfers.add(t, n)
            else:
                # Windows 的 socket.sendfile 回退实现每次只发 8KB, 自己用大块循环更快
                f.seek(start)
                while sent < length:
                    b = f.read(min(CHUNK, length - sent))
                    if not b:
                        break
                    self.wfile.write(b)
                    sent += len(b)
                    self.cfg.transfers.add(t, len(b))
            if sent != length:  # 文件在发送中被截短, 只能断开连接让客户端发现
                self.close_connection = True
            elif start + length == size:
                self.cfg.transfers.file_done(t, name)

    # --- POST
    def do_POST(self):
        # 请求体读完之前出错就关闭连接, 否则残留的请求体会被当成下一个请求
        self.close_connection = True
        if not self._authorized():
            return
        path, q = self._parse()
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError
        except ValueError:
            return self._error(411, "Content-Length required")
        try:
            if path == "/api/task_end":
                self._task_end(q, length)
            elif path == "/api/upload":
                self._upload(q, length)
            else:
                self._error(404, "not found")
        except OSError:
            self.close_connection = True

    def _task_end(self, q, length):
        if length > 4096:
            return self._error(413, "too large")
        self.rfile.read(length)
        self.close_connection = False
        tid = (q.get("id") or "").lower()
        if TASK_ID_RE.fullmatch(tid):
            self.cfg.transfers.end(tid, q.get("status", ""), q.get("error", ""))
        self._json({"ok": True})

    def _upload(self, q, length):
        if not self.cfg.allow_upload:
            return self._error(403, "upload disabled (服务端需加 --upload)")
        # name 可以带子路径(上传目录时), 统一做越界检查
        name = q.get("name", "").replace("\\", "/")
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            return self._error(400, "invalid name")
        try:
            target = resolve(self.cfg.root, "/".join([q.get("path", "")] + parts))
        except PermissionError:
            return self._error(403, "forbidden")
        parent = os.path.dirname(target)
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as e:
            return self._error(400, f"cannot create directory: {e}")
        if q.get("uid"):
            return self._upload_segment(q, length, target)

        t = self.cfg.transfers.get(self, "receive", parts[-1], length)
        tmp = os.path.join(parent, PART_PREFIX + uuid.uuid4().hex)
        try:
            with open(tmp, "wb") as f:
                remaining = self._recv_into(f, length, t)
            if remaining:
                return remove_file(tmp)  # 对方中途断开, 无需响应
            with self.cfg.lock:
                final = unique_path(target)
                os.replace(tmp, final)
        except OSError as e:
            remove_file(tmp)
            return self._error(500, str(e))
        self.close_connection = False
        self._finished_file(t, final, length)

    def _upload_segment(self, q, length, target):
        """分段上传: 同一文件的多个分段由多条连接同时写入, 全部到齐后改名。"""
        uid = q["uid"].lower()
        size, offset = header_int(q.get("size"), -1), header_int(q.get("offset"), -1)
        if not TASK_ID_RE.fullmatch(uid) or size < 0 or offset < 0 or offset + length > size:
            return self._error(400, "invalid segment")
        cfg = self.cfg
        with cfg.lock:
            up = cfg.uploads.get(uid)
            if up is None:
                if len(cfg.uploads) >= cfg.MAX_PENDING_UPLOADS:
                    return self._error(503, "too many uploads")
                tmp = os.path.join(os.path.dirname(target), PART_PREFIX + uuid.uuid4().hex)
                with open(tmp, "wb") as f:
                    f.truncate(size)
                up = cfg.uploads[uid] = _Upload(tmp, target, size)
            if up.failed or up.size != size or offset in up.parts:
                return self._error(409, "upload failed or segment duplicated")
            up.parts[offset] = length
            up.writers += 1
        t = cfg.transfers.get(self, "receive", os.path.basename(up.target), length)
        remaining = length
        try:
            with open(up.tmp, "r+b") as f:
                f.seek(offset)
                remaining = self._recv_into(f, length, t)
        except OSError:
            pass
        final = None
        with cfg.lock:
            up.writers -= 1
            up.last = time.time()
            if remaining:
                up.failed = True
            if up.failed:
                if up.writers == 0:  # 最后一个退出的连接负责清理
                    remove_file(up.tmp)
                    cfg.uploads.pop(uid, None)
                return None if remaining else self._error(500, "write failed")
            up.received += length
            if up.received == up.size:
                final = unique_path(up.target)
                os.replace(up.tmp, final)
                cfg.uploads.pop(uid, None)
        self.close_connection = False
        if final:
            self._finished_file(t, final, size)
        else:
            self._json({"ok": True, "complete": False})

    def _recv_into(self, f, length, t):
        """从请求体读 length 字节写入 f, 返回未读到的字节数 (非 0 表示对方断开)。"""
        remaining = length
        buf = memoryview(bytearray(min(CHUNK, max(length, 1))))
        while remaining > 0:
            n = self.rfile.readinto(buf[:min(len(buf), remaining)])
            if not n:
                break
            f.write(buf[:n])
            remaining -= n
            self.cfg.transfers.add(t, n)
        return remaining

    def _finished_file(self, t, final, size):
        rel = os.path.relpath(final, self.cfg.root).replace(os.sep, "/")
        self.log_message("uploaded %s (%s)", rel, human(size))
        self.cfg.transfers.file_done(t, os.path.basename(final))
        self.cfg.emit({"type": "received", "path": rel, "size": size, "from": t.peer})
        self._json({"ok": True, "complete": True, "path": rel, "size": size})
