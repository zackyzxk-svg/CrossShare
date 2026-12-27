"""服务端传输跟踪: 记录对方发起的下载 / 上传, 推送进度给本机界面。"""
import re
import threading
import time
import urllib.parse
import uuid

from ..progress import TransferStat


TASK_ID_RE = re.compile(r"[0-9a-f]{8,32}")


class TransferTracker:
    """接收端记录正在进行的传输 (对方下载 / 对方上传), 用于在本机界面显示进度。

    对方通过请求头告知任务信息 (X-CS-Task 等); 浏览器没有这些头, 每个文件单独算一个任务。"""
    MAX_ITEMS = 200
    IDLE_TIMEOUT = 15     # 秒: 运行中的任务超过这么久没有数据, 标记为中断
    KEEP_FINISHED = 120   # 秒: 已结束的任务保留多久

    def __init__(self, on_event):
        self.on_event = on_event
        self.lock = threading.Lock()
        self.items = {}
        self._pushed = {}

    def get(self, handler, kind, name, length):
        h = handler.headers
        tid = (h.get("X-CS-Task") or "").lower()
        ip = handler.client_address[0]
        if TASK_ID_RE.fullmatch(tid):
            key = f"{tid}-{kind}"
            label = urllib.parse.unquote(h.get("X-CS-Label") or "")[:200] or name
            peer = urllib.parse.unquote(h.get("X-CS-From") or "")[:64]
            total = header_int(h.get("X-CS-Total"), length)
            files = header_int(h.get("X-CS-Files"), 1)
        else:
            key, label, peer, total, files = uuid.uuid4().hex, name, "浏览器", length, 1
        with self.lock:
            t = self.items.get(key)
            if t is None:
                self._prune()
                t = TransferStat("r-" + key, kind, label, f"{peer} ({ip})" if peer else ip, total, files)
                self.items[key] = t
                new = True
            else:
                new = False
                if t.status != "running":  # 已被判定结束 (例如超时) 后又有数据, 重新打开
                    t.status, t.t_end = "running", None
            t.current = name
            t.last_active = time.time()
        self._push(t, force=new)
        return t

    def add(self, t, n):
        with self.lock:
            t.bytes += n
            t.last_active = time.time()
            if t.total and t.bytes >= t.total and t.status == "running":
                t.finish("done")
        self._push(t, force=t.status != "running")

    def file_done(self, t, name):
        with self.lock:
            t.files += 1
            t.current = name
        self._push(t)

    def end(self, tid, status, error=""):
        """对方告知任务结束 (完成 / 取消 / 出错)。"""
        if status not in ("done", "cancelled", "error"):
            status = "error"
        with self.lock:
            changed = [t for k, t in self.items.items()
                       if k.startswith(tid + "-") and t.finish(status, error[:200])]
        for t in changed:
            self._push(t, force=True)

    def sweep(self):
        now = time.time()
        stale = []
        with self.lock:
            for t in self.items.values():
                if t.status == "running" and now - t.last_active > self.IDLE_TIMEOUT:
                    t.finish("interrupted")
                    stale.append(t)
            self._prune(now)
        for t in stale:
            self._push(t, force=True)

    def _prune(self, now=None):
        now = now or time.time()
        for k in [k for k, t in self.items.items()
                  if t.status != "running" and now - (t.t_end or now) > self.KEEP_FINISHED]:
            del self.items[k]
        while len(self.items) >= self.MAX_ITEMS:
            k = min(self.items, key=lambda k: self.items[k].last_active)
            del self.items[k]
        for k in [k for k in self._pushed if k not in self.items]:
            del self._pushed[k]

    def _push(self, t, force=False):
        if not self.on_event:
            return
        now = time.time()
        with self.lock:
            if not force and now - self._pushed.get(t.id, 0) < 0.25:
                return
            self._pushed[t.id] = now
            t.sample()
            d = t.as_dict()
        try:
            self.on_event({"type": "remote_task", "task": d})
        except Exception:
            pass


def header_int(v, default):
    try:
        return max(int(v), 0)
    except (TypeError, ValueError):
        return default
