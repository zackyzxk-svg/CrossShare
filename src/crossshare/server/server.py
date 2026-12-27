"""HTTP 服务器: 多线程服务、端口自动顺延、后台清理。"""
import os
import socket
import threading
from http.server import ThreadingHTTPServer

from ..errors import CSError
from .handler import Config, Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 会允许重复绑定同一端口, 导致端口探测失效
    allow_reuse_address = os.name != "nt"
    cfg = None  # type: Config

    def start_housekeeping(self):
        self._stop = threading.Event()

        def loop():
            while not self._stop.wait(2):
                self.cfg.transfers.sweep()
                self.cfg.cleanup_uploads()
        threading.Thread(target=loop, daemon=True).start()

    def server_close(self):
        super().server_close()
        if getattr(self, "_stop", None):
            self._stop.set()
        if self.cfg:
            self.cfg.cleanup_uploads(max_idle=0)


def make_server(root, port, bind="0.0.0.0", name=None, password=None, allow_upload=False, on_event=None):
    root = os.path.realpath(root)  # 路径越界检查依赖规范化的根目录 (如 macOS 的 /var -> /private/var)
    cfg = Config(root, name or socket.gethostname(), password, allow_upload, on_event)
    handler = type("BoundHandler", (Handler,), {"cfg": cfg})
    ports = [port] if port == 0 else range(port, port + 20)
    last_err = None
    for p in ports:
        try:
            httpd = Server((bind, p), handler)
            break
        except OSError as e:
            last_err = e
    else:
        raise CSError(f"无法绑定端口 {port}: {last_err}")
    httpd.cfg = cfg
    cfg.port = httpd.server_address[1]
    httpd.start_housekeeping()
    return httpd, cfg
