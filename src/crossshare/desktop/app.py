"""CrossShare 桌面应用: pywebview 窗口 + 本地 HTML 界面, 业务逻辑复用服务端 / 客户端模块。"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser

import webview
from webview.dom import DOMEventHandler

from ..client import batch_label, resolve_peer
from ..constants import DEFAULT_PORT, MAX_WORKERS, VERSION, WORKERS
from ..discovery import discover, discovery_responder
from ..errors import Cancelled, CSError
from ..progress import NullProgress, TransferStat
from ..server import make_server
from .. import netinfo

APP_NAME = "CrossShare"
UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")


def config_dir():
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    elif os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP_NAME)


def default_downloads():
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    return d if os.path.isdir(d) else os.path.expanduser("~")


def open_in_file_manager(path):
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif os.name == "nt":
        os.startfile(path)  # noqa: 仅 Windows 存在
    else:
        subprocess.Popen(["xdg-open", path])


class Settings:
    """持久化的设置。出于安全考虑, 密码只保存在内存里, 不写入磁盘。"""
    FIELDS = ("share_dir", "name", "allow_upload", "port", "download_dir", "max_tasks", "threads", "interface")

    def __init__(self):
        self.path = os.path.join(config_dir(), "settings.json")
        self.share_dir = os.path.join(os.path.expanduser("~"), "CrossShare-Shared")
        self.name = socket.gethostname().split(".")[0]
        self.allow_upload = True
        self.port = DEFAULT_PORT
        self.download_dir = default_downloads()
        self.max_tasks = 3              # 同时进行的任务数, 其余排队
        self.threads = WORKERS     # 每个任务的并行连接数
        self.interface = ""             # 显示哪块网卡的地址; 空 = 默认网卡
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            for k in self.FIELDS:
                if k in data:
                    setattr(self, k, data[k])
        except (OSError, ValueError):
            pass

    def as_dict(self):
        return {k: getattr(self, k) for k in self.FIELDS}

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.as_dict(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


class Task(TransferStat):
    """本机发起的传输任务。"""

    def __init__(self, kind, label, peer):
        super().__init__(uuid.uuid4().hex[:8], kind, label, peer, status="queued")
        self.cancel = threading.Event()


class Api:
    """暴露给前端 JS 的方法 (window.pywebview.api.xxx)。
    pywebview 会把公开属性也暴露给 JS, 所以内部状态一律用下划线前缀。"""

    def __init__(self):
        self._window = None
        self._settings = Settings()
        self._password = ""
        self._httpd = None
        self._cfg = None
        self._stop_discovery = None
        self._peer_passwords = {}
        self._tasks = {}          # 本机发起的任务
        self._remote = {}         # 对方发起、本机作为共享端的任务
        self._lock = threading.Lock()
        self._slots = threading.Condition(self._lock)
        self._running = 0

    # ---------------- 前端通信
    def _emit(self, event):
        if self._window:
            try:
                self._window.evaluate_js(f"window.onBackendEvent({json.dumps(event, ensure_ascii=False)})")
            except Exception:
                pass

    def _on_server_event(self, event):
        if event.get("type") == "remote_task":
            t = event["task"]
            with self._lock:
                self._remote[t["id"]] = t
        self._emit(event)

    # ---------------- 状态与设置
    def get_state(self):
        sharing = self._httpd is not None
        ifaces, address = [], None
        if sharing:
            ifaces = [dict(i, address=f"{i['ip']}:{self._cfg.port}") for i in netinfo.interfaces()]
            chosen = netinfo.pick(ifaces, self._settings.interface)
            address = chosen["address"] if chosen else f"127.0.0.1:{self._cfg.port}"
        return {"version": VERSION, "settings": self._settings.as_dict(), "sharing": sharing,
                "has_password": bool(self._password), "address": address, "interfaces": ifaces,
                "port": self._cfg.port if sharing else None,
                "tasks": [t.as_dict() for t in self._tasks.values()] + list(self._remote.values())}

    def choose_folder(self, kind):
        if kind not in ("share_dir", "download_dir"):
            raise ValueError(kind)
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER,
                                              directory=getattr(self._settings, kind))
        if res:
            setattr(self._settings, kind, res[0] if isinstance(res, (list, tuple)) else res)
            self._settings.save()
        return self.get_state()

    def choose_files(self):
        res = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
        return list(res or [])

    def save_settings(self, data):
        if "name" in data:
            self._settings.name = str(data["name"]).strip()[:64] or socket.gethostname()
        if "allow_upload" in data:
            self._settings.allow_upload = bool(data["allow_upload"])
        if "port" in data:
            port = int(data["port"])
            if not 1024 <= port <= 65535:
                raise CSError("端口需在 1024-65535 之间")
            self._settings.port = port
        if "max_tasks" in data:
            self._settings.max_tasks = max(1, min(int(data["max_tasks"]), 10))
            with self._slots:
                self._slots.notify_all()  # 调大后让排队的任务立即开始
        if "interface" in data:
            self._settings.interface = str(data["interface"])[:128]
        if "threads" in data:
            self._settings.threads = max(1, min(int(data["threads"]), MAX_WORKERS))
        self._settings.save()
        return self.get_state()

    def open_path(self, kind):
        path = getattr(self._settings, kind)
        os.makedirs(path, exist_ok=True)
        open_in_file_manager(path)

    def open_url(self, url):
        if url.startswith("http://"):
            webbrowser.open(url)

    # ---------------- 共享
    def start_sharing(self, data):
        self.save_settings(data)
        self._password = str(data.get("password") or "")
        self.stop_sharing()
        root = os.path.realpath(os.path.expanduser(self._settings.share_dir))
        os.makedirs(root, exist_ok=True)
        httpd, cfg = make_server(root, self._settings.port, name=self._settings.name,
                                 password=self._password or None,
                                 allow_upload=self._settings.allow_upload,
                                 on_event=self._on_server_event)
        stop = threading.Event()
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        threading.Thread(target=discovery_responder, args=(cfg, stop), daemon=True).start()
        self._httpd, self._cfg, self._stop_discovery = httpd, cfg, stop
        return self.get_state()

    def stop_sharing(self):
        if self._httpd:
            self._stop_discovery.set()
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = self._cfg = self._stop_discovery = None
        return self.get_state()

    # ---------------- 访问其他设备
    def discover(self):
        own = self._cfg.id if self._cfg else None
        return [p for p in discover(1.5) if p["id"] != own]

    def _peer(self, addr, workers=WORKERS):
        return resolve_peer(addr, self._peer_passwords.get(addr) or None, workers, self._settings.name)

    def set_peer_password(self, addr, password):
        self._peer_passwords[addr] = password

    def browse(self, addr, path=""):
        with self._peer(addr) as peer:
            return peer.list(path)

    def _run_task(self, task, fn):
        """任务先排队, 同时运行的任务数不超过 max_tasks。"""
        def worker():
            try:
                with self._slots:
                    while self._running >= self._settings.max_tasks and not task.cancel.is_set():
                        self._slots.wait(0.5)
                    if task.cancel.is_set():
                        raise Cancelled()
                    self._running += 1
                task.status = "running"
                task.restart_clock()
                self._emit({"type": "task", "task": task.as_dict()})
                try:
                    fn(TaskProgress(self, task), self._settings.threads)
                finally:
                    with self._slots:
                        self._running -= 1
                        self._slots.notify_all()
                task.finish("done")
            except Cancelled:
                task.finish("cancelled")
            except CSError as e:
                task.finish("error", str(e))
            except Exception as e:  # 磁盘写满等
                task.finish("error", f"{type(e).__name__}: {e}")
            self._emit({"type": "task", "task": task.as_dict()})

        with self._lock:
            self._tasks[task.id] = task
        self._emit({"type": "task", "task": task.as_dict()})
        threading.Thread(target=worker, daemon=True).start()
        return task.id

    def download(self, addr, paths, peer_name=None):
        dest = self._settings.download_dir
        task = Task("download", batch_label([p.rstrip("/").rsplit("/", 1)[-1] for p in paths]),
                    peer_name or addr)

        def fn(progress, workers):
            with self._peer(addr, workers) as peer:
                peer.download(paths, dest, progress, task.label)
        return self._run_task(task, fn)

    def send(self, addr, remote_dir, local_paths, peer_name=None):
        local_paths = [p for p in local_paths if p]
        if not local_paths:
            return None
        task = Task("upload", batch_label([os.path.basename(p.rstrip("/\\")) for p in local_paths]),
                    peer_name or addr)

        def fn(progress, workers):
            with self._peer(addr, workers) as peer:
                peer.upload(local_paths, remote_dir, progress, task.label)
        return self._run_task(task, fn)

    def cancel_task(self, task_id):
        t = self._tasks.get(task_id)
        if t:
            t.cancel.set()

    def clear_tasks(self):
        with self._lock:
            for k in [k for k, t in self._tasks.items() if t.status not in ("running", "queued")]:
                del self._tasks[k]
            for k in [k for k, t in self._remote.items() if t["status"] != "running"]:
                del self._remote[k]
        return self.get_state()

    # ---------------- 拖放
    def _on_drop(self, event):
        files = event.get("dataTransfer", {}).get("files", [])
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if paths:
            self._emit({"type": "dropped", "paths": paths})

    def _on_loaded(self):
        try:
            doc = self._window.dom.document
            doc.events.dragenter += DOMEventHandler(lambda e: None, True, True)
            doc.events.dragover += DOMEventHandler(lambda e: None, True, True, debounce=500)
            doc.events.drop += DOMEventHandler(self._on_drop, True, True)
        except Exception as e:
            print("拖放不可用:", e, file=sys.stderr)


class TaskProgress(NullProgress):
    """把客户端的批量进度转成任务状态, 节流推送到前端。会被多个传输线程同时调用。"""

    def __init__(self, api, task):
        self.api, self.task = api, task
        self.lock = threading.Lock()
        self.last = 0.0

    def start(self, total_bytes, total_files):
        self.task.total, self.task.total_files = total_bytes, total_files
        self._push(force=True)

    def update(self, n):
        if self.task.cancel.is_set():
            raise Cancelled()
        with self.lock:
            self.task.bytes += n
        self._push()

    def file_done(self, name):
        with self.lock:
            self.task.files += 1
            self.task.current = name
        self._push()

    def _push(self, force=False):
        now = time.time()
        with self.lock:
            if not force and now - self.last < 0.25:
                return
            self.last = now
            self.task.sample()
            d = self.task.as_dict()
        self.api._emit({"type": "task", "task": d})


def main():
    # Windows 下打包成无控制台程序时 stdout/stderr 为 None, 写日志会抛异常
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    api = Api()
    with open(UI_FILE, encoding="utf-8") as f:
        html = f.read()
    window = webview.create_window(APP_NAME, html=html, js_api=api, width=980, height=680,
                                   min_size=(720, 480), text_select=True)
    api._window = window
    window.events.loaded += api._on_loaded
    try:
        webview.start(debug=bool(os.environ.get("CROSSSHARE_DEBUG")))
    finally:
        api.stop_sharing()
