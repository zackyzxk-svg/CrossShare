"""命令行: serve / discover / ls / get / send。"""
import argparse
import os
import sys
import threading
import time

from .client import resolve_peer
from .constants import DEFAULT_PORT, MAX_WORKERS, VERSION, WORKERS
from .discovery import discover, discovery_responder
from .errors import CSError
from .progress import Progress
from .server import make_server
from .netinfo import interfaces
from .utils import human


def cmd_serve(args):
    root = os.path.realpath(args.dir)
    if not os.path.isdir(root):
        raise SystemExit(f"目录不存在: {args.dir}")
    password = args.password or os.environ.get("CROSSSHARE_PASSWORD") or None

    def on_event(ev):
        # 命令行模式: 对方开始/结束传输时各打印一行
        if ev.get("type") != "remote_task":
            return
        t = ev["task"]
        verb = "下载" if t["kind"] == "serve" else "上传"
        if t["status"] == "running" and t["bytes"] == 0:
            print(f"→ {t['peer']} 开始{verb}: {t['label']} ({human(t['total'])})", file=sys.stderr)
        elif t["status"] != "running":
            word = {"done": "完成", "cancelled": "已取消", "error": "出错", "interrupted": "中断"}.get(t["status"], t["status"])
            print(f"✓ {t['peer']} {verb}{word}: {t['label']}  {human(t['bytes'])}  {human(t['speed'])}/s",
                  file=sys.stderr)

    httpd, cfg = make_server(root, args.port, args.bind, args.name, password, args.upload, on_event)
    threading.Thread(target=discovery_responder, args=(cfg,), daemon=True).start()

    print(f"CrossShare {VERSION}  共享名称: {cfg.name}")
    print(f"共享目录: {root}")
    print(f"上传: {'允许' if cfg.allow_upload else '禁止 (加 --upload 开启)'}")
    print(f"密码: {'已设置' if password else '未设置, 同一网络内任何人都可访问'}")
    ifaces = interfaces()
    if ifaces:
        print("本机地址 (其他设备输入此地址连接, 或用浏览器打开):")
        for i in ifaces:
            mark = "  ← 默认" if i["primary"] and len(ifaces) > 1 else ""
            print(f"    http://{i['ip']}:{cfg.port}/    {i['label']}{mark}")
    else:
        print(f"未连接网络, 本机可访问: http://127.0.0.1:{cfg.port}/")
    print("按 Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()


def cmd_discover(args):
    peers = discover(args.timeout)
    if not peers:
        print("未发现共享 (确认对方已运行 serve, 且在同一网络, 防火墙放行 UDP 47800)")
        return
    print(f"{'名称':<20} {'地址':<22} {'密码':<4} {'上传':<4}")
    for p in peers:
        addr = f"{p['host']}:{p['port']}"
        print(f"{p['name']:<20} {addr:<22} {'是' if p['auth'] else '否':<4} {'是' if p['upload'] else '否':<4}")


def cmd_ls(args):
    with resolve_peer(args.peer, args.password) as peer:
        d = peer.list(args.path)
    for e in d["entries"]:
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["mtime"]))
        size = "<DIR>" if e["is_dir"] else human(e["size"])
        print(f"{size:>10}  {ts}  {e['name']}{'/' if e['is_dir'] else ''}")


def cmd_get(args):
    with resolve_peer(args.peer, args.password, args.jobs) as peer:
        peer.download(args.paths, args.output, Progress("下载"))


def cmd_send(args):
    with resolve_peer(args.peer, args.password, args.jobs) as peer:
        peer.upload(args.files, args.to, Progress("上传"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="crossshare", description="跨平台局域网文件分享")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("serve", help="共享一个目录")
    p.add_argument("dir", nargs="?", default=".", help="要共享的目录 (默认当前目录)")
    p.add_argument("-p", "--port", type=int, default=DEFAULT_PORT, help=f"端口 (默认 {DEFAULT_PORT}, 被占用时自动递增)")
    p.add_argument("-b", "--bind", default="0.0.0.0", help="监听地址 (默认 0.0.0.0)")
    p.add_argument("-n", "--name", help="共享名称 (默认主机名)")
    p.add_argument("--upload", action="store_true", help="允许他人上传文件到该目录")
    p.add_argument("--password", help="访问密码 (也可用环境变量 CROSSSHARE_PASSWORD)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("discover", help="发现局域网内的共享")
    p.add_argument("-t", "--timeout", type=float, default=1.5)
    p.set_defaults(func=cmd_discover)

    for name, func, hlp in (("ls", cmd_ls, "列出远程目录"), ("get", cmd_get, "下载文件或目录"),
                            ("send", cmd_send, "上传文件或目录")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("peer", help="共享名称 / IP / IP:端口")
        p.add_argument("--password", help="访问密码 (也可用环境变量 CROSSSHARE_PASSWORD)")
        if name == "ls":
            p.add_argument("path", nargs="?", default="")
        else:
            p.add_argument("-j", "--jobs", type=int, default=WORKERS, choices=range(1, MAX_WORKERS + 1),
                           metavar=f"1-{MAX_WORKERS}", help=f"并行连接数 (默认 {WORKERS})")
            if name == "get":
                p.add_argument("paths", nargs="+", metavar="path", help="远程路径 (可多个)")
                p.add_argument("-o", "--output", default=".", help="保存目录 (默认当前目录)")
            else:
                p.add_argument("files", nargs="+", help="本地文件或目录")
                p.add_argument("--to", default="", help="远程目标目录 (默认根目录)")
        p.set_defaults(func=func)

    args = ap.parse_args(argv)
    try:
        args.func(args)
    except CSError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        sys.exit(130)
