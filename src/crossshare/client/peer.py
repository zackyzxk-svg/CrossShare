"""客户端: 访问远程共享, 并行下载 / 上传。"""
import base64
import http.client
import json
import os
import socket
import threading
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor

from ..constants import CHUNK, DEFAULT_PORT, SEGMENT_MIN, WORKERS
from ..discovery import discover
from ..errors import Cancelled, CSError
from ..progress import NullProgress
from ..utils import human, remove_file, safe_join, unique_path


class LimitedReader:
    """从文件的 offset 处读取 length 字节作为请求体, 顺带报告进度。"""

    def __init__(self, f, offset, length, progress):
        self.f, self.left, self.progress = f, length, progress
        f.seek(offset)

    def read(self, n=-1):
        if self.left <= 0:
            return b""
        b = self.f.read(self.left if n is None or n < 0 else min(n, self.left))
        if not b:  # 文件在发送过程中被截短; 不能少发, 否则对方会一直等
            raise CSError("本地文件在发送过程中被修改")
        self.left -= len(b)
        self.progress.update(len(b))
        return b


def batch_label(names):
    names = [n for n in names if n] or ["(空)"]
    return names[0] if len(names) == 1 else f"{names[0]} 等 {len(names)} 项"


def segment_count(size, workers):
    """大文件拆成几段并行传输; 每段至少 SEGMENT_MIN。"""
    if workers <= 1 or size < 2 * SEGMENT_MIN:
        return 1
    return int(min(workers, size // SEGMENT_MIN))


class _Job:
    """传输的最小单位: 一个小文件, 或大文件的一段。"""
    __slots__ = ("label", "size", "fn")

    def __init__(self, label, size, fn):
        self.label, self.size, self.fn = label, size, fn


class Peer:
    """访问一个共享。连接按线程复用 (keep-alive), 一批文件由 workers 个线程并行传输。
    同一个 Peer 同时只执行一批传输 (download / upload)。"""

    def __init__(self, base_url, password=None, workers=WORKERS, client_name=None):
        u = urllib.parse.urlsplit(base_url if "://" in base_url else "http://" + base_url)
        if u.scheme != "http" or not u.hostname:
            raise CSError(f"无效地址: {base_url}")
        self.host, self.port = u.hostname, u.port or 80
        self.base = f"http://{self.host}:{self.port}"
        self.workers = max(1, int(workers))
        self.client_name = client_name or socket.gethostname().split(".")[0]
        self.headers = {}
        if password:
            token = base64.b64encode(f"crossshare:{password}".encode()).decode()
            self.headers["Authorization"] = "Basic " + token
        self.task_headers = {}
        self.task_id = None
        self._local = threading.local()
        self._conns = []
        self._lock = threading.Lock()

    # ---------------- 连接
    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = http.client.HTTPConnection(self.host, self.port, timeout=30, blocksize=CHUNK)
            self._local.conn = c
            with self._lock:
                self._conns.append(c)
        return c

    def _drop(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def close(self):
        with self._lock:
            for c in self._conns:
                c.close()
            self._conns.clear()
        self._local = threading.local()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def request(self, method, path, body=None, headers=None):
        hdrs = dict(self.headers)
        hdrs.update(self.task_headers)
        hdrs.update(headers or {})
        for attempt in (0, 1):
            conn = self._conn()
            try:
                conn.request(method, path, body=body, headers=hdrs)
                r = conn.getresponse()
                break
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as e:
                self._drop()
                # 复用的空闲连接可能已被对方关闭: 没有请求体的请求自动重试一次
                if attempt or body is not None:
                    raise CSError(f"连接中断: {e}")
            except socket.timeout:
                self._drop()
                raise CSError(f"连接超时: {self.base}")
            except OSError as e:
                self._drop()
                raise CSError(f"无法连接 {self.base}: {e}")
            except BaseException:  # 取消等: 请求只发了一半, 连接不能再用
                self._drop()
                raise
        if r.status >= 400:
            data = r.read()
            if r.status == 401:
                raise CSError("需要密码或密码错误")
            try:
                msg = json.loads(data.decode()).get("error", "")
            except Exception:
                msg = ""
            raise CSError(f"请求失败 {r.status}: {msg or r.reason}")
        return r

    def json(self, path, method="GET", body=None, headers=None):
        r = self.request(method, path, body, headers)
        try:
            return json.loads(r.read().decode())
        except (OSError, http.client.HTTPException) as e:
            self._drop()
            raise CSError(f"连接中断: {e}")

    def list(self, rel=""):
        return self.json("/api/list?path=" + urllib.parse.quote(rel))

    def tree(self, rel=""):
        return self.json("/api/tree?path=" + urllib.parse.quote(rel))

    # ---------------- 批量传输
    def _run(self, jobs, progress, label, total_files):
        """并行执行传输任务。单个文件失败不影响其他文件, 取消则全部停止。
        同时通过请求头把任务信息告诉对方, 让对方界面也能显示进度。"""
        total = sum(j.size for j in jobs)
        self.task_id = uuid.uuid4().hex
        self.task_headers = {"X-CS-Task": self.task_id, "X-CS-Label": urllib.parse.quote(label),
                             "X-CS-Total": str(total), "X-CS-Files": str(total_files),
                             "X-CS-From": urllib.parse.quote(self.client_name)}
        progress.start(total, total_files)
        abort = threading.Event()
        errors = []
        guarded = _AbortGuard(progress, abort)
        status, err = "error", ""

        def work(job):
            if abort.is_set():
                return
            try:
                job.fn(guarded)
            except Cancelled:
                abort.set()
                raise
            except (CSError, OSError, http.client.HTTPException) as e:
                errors.append((job, e))

        ex = ThreadPoolExecutor(max(1, min(self.workers, len(jobs))))
        try:
            for f in [ex.submit(work, j) for j in jobs]:
                f.result()
            if errors:
                failed = {job.label for job, _ in errors}
                job, e = errors[0]
                err = f"{len(failed)} 个文件传输失败, 例如 {job.label}: {e}"
                raise CSError(err)
            status = "done"
        except (Cancelled, KeyboardInterrupt):
            status = "cancelled"
            raise
        except BaseException as e:
            err = err or str(e)
            raise
        finally:
            abort.set()
            ex.shutdown(wait=True)  # abort 置位后剩余任务会立即返回
            self.close()
            self._end_task(status, err)
            self.task_headers = {}
        progress.finish()

    def _end_task(self, status, error=""):
        """通知对方任务结束。尽力而为: 失败不影响本地结果。"""
        q = urllib.parse.urlencode({"id": self.task_id, "status": status, "error": error[:200]})
        c = http.client.HTTPConnection(self.host, self.port, timeout=3)
        try:
            c.request("POST", "/api/task_end?" + q, body=b"", headers=dict(self.headers))
            c.getresponse().read()
        except (OSError, http.client.HTTPException):
            pass
        finally:
            c.close()

    def download(self, paths, dest_dir, progress=None, label=None):
        """下载远程文件/目录 (可多个) 到本地目录。同名时自动改名, 不覆盖。"""
        progress = progress or NullProgress()
        os.makedirs(dest_dir, exist_ok=True)
        paths = [p.strip("/") for p in paths]
        jobs, parts, taken = [], [], set()
        for rel in paths:
            t = self.tree(rel)
            target = unique_path(os.path.join(dest_dir, rel.rsplit("/", 1)[-1] or "share"), taken)
            taken.add(target)
            if t["is_dir"]:
                os.makedirs(target, exist_ok=True)
                for d in t["dirs"]:
                    os.makedirs(safe_join(target, d), exist_ok=True)
                for f in t["files"]:
                    remote = f"{rel}/{f['path']}" if rel else f["path"]
                    self._download_jobs(jobs, parts, remote, safe_join(target, f["path"]), f["size"])
            else:
                self._download_jobs(jobs, parts, rel, target, t["size"])
        try:
            self._run(jobs, progress, label or batch_label([p.rsplit("/", 1)[-1] for p in paths]), len(parts))
        finally:
            for pf in parts:  # 失败或取消的文件, 清理临时文件
                pf.cleanup()

    def _download_jobs(self, jobs, parts, remote, final, size):
        n = segment_count(size, self.workers)
        pf = _PartFile(final, size, n)
        parts.append(pf)
        step = -(-size // n) if size else 1  # 向上取整
        for start in range(0, max(size, 1), step):
            stop = min(start + step, size)
            jobs.append(_Job(os.path.basename(final), stop - start,
                             lambda prog, s=start, e=stop: self._download_part(remote, pf, s, e, prog)))

    def _download_part(self, remote, pf, start, stop, progress):
        whole = pf.segments == 1
        headers = None if whole else {"Range": f"bytes={start}-{stop - 1}"}
        r = self.request("GET", "/files/" + urllib.parse.quote(remote), headers=headers)
        try:
            if not whole and r.status != 206:
                raise CSError("对方不支持分段下载")
            want = stop - start
            got = int(r.headers.get("Content-Length") or 0)
            if got != want:
                raise CSError(f"文件大小已变化 ({human(got)}/{human(want)})")
            buf = memoryview(bytearray(min(CHUNK, max(want, 1))))
            with pf.open() as f:
                f.seek(start)
                while got:
                    n = r.readinto(buf[:min(len(buf), got)])
                    if not n:
                        raise CSError("连接中断, 下载不完整")
                    f.write(buf[:n])
                    got -= n
                    progress.update(n)
            r.read()  # 把响应标记为读完 (空文件时尤其需要), 连接才能复用
        except BaseException:
            self._drop()  # 响应体可能没读完, 这条连接不能复用
            pf.failed = True
            raise
        if pf.segment_done():
            progress.file_done(os.path.basename(pf.final))

    def upload(self, paths, remote_dir, progress=None, label=None):
        """上传本地文件/目录 (可多个) 到远程目录。大文件拆成多段并行上传。"""
        progress = progress or NullProgress()
        files = []
        for local in paths:
            local = os.path.abspath(local)
            if os.path.isdir(local):
                base = os.path.basename(local.rstrip(os.sep))
                for dirpath, _, names in os.walk(local):
                    for fn in names:
                        p = os.path.join(dirpath, fn)
                        rel = os.path.relpath(p, local).replace(os.sep, "/")
                        files.append((p, f"{base}/{rel}", os.path.getsize(p)))
            elif os.path.isfile(local):
                files.append((local, os.path.basename(local), os.path.getsize(local)))
            else:
                raise CSError(f"本地文件不存在: {local}")
        jobs = []
        for local, name, size in files:
            n = segment_count(size, self.workers)
            uid = uuid.uuid4().hex if n > 1 else None
            step = -(-size // n) if size else 1
            for start in range(0, max(size, 1), step):
                length = min(step, size - start)
                jobs.append(_Job(name, length, lambda prog, l=local, nm=name, s=start, ln=length, sz=size, u=uid:
                                 self._upload_part(l, nm, remote_dir, s, ln, sz, u, prog)))
        label = label or batch_label([os.path.basename(p.rstrip("/\\")) for p in paths])
        self._run(jobs, progress, label, len(files))

    def _upload_part(self, local, name, remote_dir, offset, length, size, uid, progress):
        q = {"path": remote_dir, "name": name}
        if uid:
            q.update(uid=uid, offset=offset, size=size)
        with open(local, "rb") as f:
            res = self.json("/api/upload?" + urllib.parse.urlencode(q), "POST",
                            LimitedReader(f, offset, length, progress),
                            {"Content-Length": str(length), "Content-Type": "application/octet-stream"})
        if res.get("complete", True):
            progress.file_done(name)


class _PartFile:
    """下载中的文件: 先写 .part 临时文件, 所有分段完成后改名。"""

    def __init__(self, final, size, segments):
        self.final, self.size, self.segments = final, size, segments
        self.tmp = final + ".part"
        self.lock = threading.Lock()
        self.created = False
        self.done = 0
        self.failed = False
        self.finished = False

    def open(self):
        with self.lock:
            if not self.created:
                with open(self.tmp, "wb") as f:
                    f.truncate(self.size)  # 预分配, 各分段按偏移写入
                self.created = True
        return open(self.tmp, "r+b")

    def segment_done(self):
        with self.lock:
            self.done += 1
            if self.done < self.segments or self.failed:
                return False
            os.replace(self.tmp, unique_path(self.final))
            self.finished = True
            return True

    def cleanup(self):
        with self.lock:
            if self.created and not self.finished:
                self.created = False
                remove_file(self.tmp)


class _AbortGuard:
    """包装进度对象: 批量任务被中止后, 让其他线程在下一次 update 时停下。"""

    def __init__(self, progress, abort):
        self.p, self.abort = progress, abort

    def update(self, n):
        if self.abort.is_set():
            raise Cancelled()
        self.p.update(n)

    def file_done(self, name):
        self.p.file_done(name)


def resolve_peer(spec, password, workers=WORKERS, client_name=None):
    password = password or os.environ.get("CROSSSHARE_PASSWORD") or None
    kw = {"workers": workers, "client_name": client_name}
    if spec.startswith(("http://", "https://")):
        return Peer(spec, password, **kw)
    host, _, port = spec.rpartition(":") if ":" in spec else (spec, "", "")
    if port.isdigit():
        return Peer(f"http://{host}:{port}", password, **kw)
    try:
        socket.inet_aton(spec)
        return Peer(f"http://{spec}:{DEFAULT_PORT}", password, **kw)
    except OSError:
        pass
    matches = [p for p in discover() if p["name"].lower() == spec.lower()]
    if not matches:
        raise CSError(f"未找到名为 '{spec}' 的共享, 先运行 discover 查看, 或直接使用 IP:端口")
    if len(matches) > 1:
        raise CSError("有多个同名共享, 请使用 IP:端口: " +
                      ", ".join(f"{p['host']}:{p['port']}" for p in matches))
    p = matches[0]
    return Peer(f"http://{p['host']}:{p['port']}", password, **kw)
