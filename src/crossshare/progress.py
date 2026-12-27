"""传输进度: 进度接口、命令行进度条、任务状态。"""
import sys
import threading
import time

from .utils import human


class NullProgress:
    """进度接口: start / update / file_done / finish。update 会被多个线程同时调用, 可抛 Cancelled。"""

    def start(self, total_bytes, total_files):
        pass

    def update(self, n):
        pass

    def file_done(self, name):
        pass

    def finish(self):
        pass


class Progress(NullProgress):
    """命令行进度条, 显示整批传输的总进度。"""

    def __init__(self, label):
        self.label = label
        self.lock = threading.Lock()
        self.total = self.done = self.files = self.total_files = 0
        self.t0 = self.last = time.time()

    def start(self, total_bytes, total_files):
        self.total, self.total_files = total_bytes, total_files
        self.t0 = time.time()

    def update(self, n):
        with self.lock:
            self.done += n
            now = time.time()
            if now - self.last >= 0.2:
                self.last = now
                self._draw()

    def file_done(self, name):
        with self.lock:
            self.files += 1

    def _draw(self):
        pct = self.done * 100 / self.total if self.total else 100.0
        speed = self.done / max(time.time() - self.t0, 1e-6)
        sys.stderr.write(f"\r{self.label}  {self.files}/{self.total_files} 个文件  {pct:5.1f}%  "
                         f"{human(self.done)}/{human(self.total)}  {human(speed)}/s   ")
        sys.stderr.flush()

    def finish(self):
        self._draw()
        sys.stderr.write("\n")


class TransferStat:
    """一次传输任务的状态, 发送端和接收端共用这一结构推送给界面。"""

    def __init__(self, id, kind, label, peer="", total=0, total_files=0, status="running"):
        self.id, self.kind, self.label, self.peer = id, kind, label, peer
        self.total, self.total_files = total, total_files
        self.status = status   # queued | running | done | error | cancelled | interrupted
        self.error = ""
        self.current = ""      # 最近处理的文件
        self.bytes = 0
        self.files = 0
        self.t0 = self.last_active = time.time()
        self.t_end = None
        self.speed = 0.0       # 最近 3 秒的平均速度
        self._samples = [(self.t0, 0)]

    def restart_clock(self):
        self.t0 = self.last_active = time.time()
        self._samples = [(self.t0, self.bytes)]

    def sample(self):
        now = time.time()
        self._samples.append((now, self.bytes))
        while len(self._samples) > 2 and now - self._samples[0][0] > 3:
            self._samples.pop(0)
        t, b = self._samples[0]
        self.speed = (self.bytes - b) / max(now - t, 1e-6)

    def finish(self, status, error=""):
        """结束任务; 已结束的不再改变。返回状态是否有变化。"""
        if self.status in ("running", "queued"):
            self.status, self.error, self.t_end = status, error, time.time()
            return True
        return False

    def as_dict(self):
        if self.status == "running":
            speed = self.speed
        else:
            speed = self.bytes / max((self.t_end or time.time()) - self.t0, 1e-6)
        return {"id": self.id, "kind": self.kind, "label": self.label, "peer": self.peer,
                "status": self.status, "error": self.error, "current": self.current,
                "bytes": self.bytes, "total": self.total, "files": self.files,
                "total_files": self.total_files, "speed": speed}
