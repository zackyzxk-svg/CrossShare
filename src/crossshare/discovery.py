"""局域网自动发现 (UDP 广播): 服务端应答, 客户端探测。"""
import json
import socket
import sys
import threading
import time

from .constants import DISCOVERY_PORT, PROBE
from .utils import local_ips


def discovery_responder(cfg, stop=None):
    """响应局域网发现广播, 直到 stop (threading.Event) 被置位。"""
    stop = stop or threading.Event()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    try:
        s.bind(("", DISCOVERY_PORT))
    except OSError as e:
        print(f"! 自动发现不可用 (UDP {DISCOVERY_PORT}: {e}), 他人需手动输入地址", file=sys.stderr)
        s.close()
        return
    s.settimeout(0.5)
    try:
        while not stop.is_set():
            try:
                data, addr = s.recvfrom(1024)
                if data == PROBE:
                    s.sendto(json.dumps(cfg.info()).encode(), addr)
            except socket.timeout:
                continue
            except OSError:
                time.sleep(0.5)
    finally:
        s.close()


def discover(timeout=1.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("", 0))
    s.settimeout(0.2)
    targets = {"255.255.255.255", "127.0.0.1"}
    for ip in local_ips():  # 额外尝试 /24 子网广播, 应对多网卡
        targets.add(ip.rsplit(".", 1)[0] + ".255")
    peers = {}
    end = time.time() + timeout
    next_send = 0.0
    while time.time() < end:
        if time.time() >= next_send:
            for t in targets:
                try:
                    s.sendto(PROBE, (t, DISCOVERY_PORT))
                except OSError:
                    pass
            next_send = time.time() + 0.5
        try:
            data, addr = s.recvfrom(4096)
            info = json.loads(data.decode())
            if info.get("app") != "crossshare":
                continue
        except (socket.timeout, ValueError, UnicodeDecodeError):
            continue
        except OSError:
            continue
        info["host"] = addr[0]
        old = peers.get(info["id"])
        if old is None or old["host"].startswith("127."):  # 优先显示局域网地址
            peers[info["id"]] = info
    s.close()
    return sorted(peers.values(), key=lambda p: (p["name"].lower(), p["host"]))
