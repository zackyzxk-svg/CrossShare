"""通用工具: 格式化、本机地址、路径处理。"""
import os
import socket

from .errors import CSError


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def local_ips():
    """本机 IPv4 地址, 默认路由所在网卡的地址排在最前。"""
    primary = None
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # UDP connect 不会真正发包, 只用于选出默认网卡
        primary = s.getsockname()[0]
        ips.add(primary)
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except OSError:
        pass
    return sorted((ip for ip in ips if not ip.startswith("127.")), key=lambda ip: (ip != primary, ip))


def unique_path(path, taken=()):
    """如果目标已存在 (或已被本批次占用), 生成 'name (1).ext' 形式的新路径, 避免覆盖。"""
    def free(p):
        return not os.path.exists(p) and p not in taken
    if free(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while not free(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def parse_range(header, size):
    """解析单段 Range 头。返回 None (无/忽略)、(start, end) 或 "invalid"。"""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    a, _, b = header[6:].strip().partition("-")
    try:
        if a == "":  # bytes=-N: 最后 N 字节
            n = int(b)
            if n <= 0:
                return "invalid"
            return (max(size - n, 0), size - 1) if size else "invalid"
        start = int(a)
        end = int(b) if b else size - 1
    except ValueError:
        return None
    if start >= size or end < start:
        return "invalid"
    return start, min(end, size - 1)


def resolve(root, rel):
    """把相对路径解析到共享根目录内; 越界(含符号链接越界)时抛 PermissionError。"""
    rel = (rel or "").replace("\\", "/").lstrip("/")
    # 只对已存在的部分做 realpath, 不存在的尾部 (例如上传到新建目录) 原样拼上。
    # Windows 上对不存在的路径做 realpath, 在其他线程同时创建上级目录时结果不稳定。
    existing, tail = os.path.join(root, rel), []
    while not os.path.lexists(existing):
        existing, name = os.path.split(existing)
        if not name:
            break
        tail.append(name)
    if ".." in tail:
        raise PermissionError(rel)
    real = os.path.realpath(existing)
    if os.name == "nt" and real.startswith("\\\\?\\") and not root.startswith("\\\\?\\"):
        real = real[4:]  # 并发创建目录时 realpath 偶尔会保留 \\?\ 前缀, 与 root 比较会被当成不同盘符
    full = os.path.join(real, *reversed(tail))
    try:
        inside = os.path.normcase(os.path.commonpath([root, full])) == os.path.normcase(root)
    except ValueError:  # Windows 下不同盘符
        inside = False
    if not inside:
        raise PermissionError(rel)
    return full


def remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def safe_join(base, rel):
    """把对方返回的相对路径拼到本地目录下, 拒绝 .. / 绝对路径等越界写入。"""
    parts = rel.replace("\\", "/").split("/")
    if not rel or any(p in ("", ".", "..") or ":" in p for p in parts):
        raise CSError(f"对方返回了不安全的路径: {rel!r}")
    return os.path.join(base, *parts)
