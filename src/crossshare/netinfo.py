"""本机网卡和 IPv4 地址 (只用标准库 + ctypes, 支持 macOS / Linux / Windows)。

interfaces() 返回可供其他设备连接的地址, 默认路由所在的网卡排在最前:
    [{"name": "en0", "label": "Wi-Fi (en0)", "ip": "192.168.1.5", "primary": True}, ...]
不含回环地址和 169.254.x.x 自分配地址 (没拿到 DHCP 地址时出现, 其他设备连不上)。
"""
import ctypes
import ctypes.util
import os
import socket
import subprocess
import sys


def primary_ip():
    """默认路由所在网卡的地址。UDP connect 不会真正发包, 只用于让系统选出出口网卡。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return None


def usable(ip):
    return not ip.startswith(("127.", "169.254.", "0."))


def interfaces():
    try:
        raw = _windows() if os.name == "nt" else _posix()
    except Exception:  # 读取网卡信息失败时退回只有地址、没有网卡名的列表
        raw = []
    if not raw:
        raw = [(ip, ip, "") for ip in _fallback_ips()]
    primary = primary_ip()
    seen, out = set(), []
    for name, ip, label in raw:
        if not usable(ip) or ip in seen:
            continue
        seen.add(ip)
        label = label or _guess_label(name)
        out.append({"name": name, "ip": ip, "primary": ip == primary,
                    "label": f"{label} ({name})" if label and label != name else name})
    out.sort(key=lambda i: (not i["primary"], _is_virtual(i["name"]), i["name"]))
    return out


def pick(ifaces, preferred_name=None):
    """按网卡名选出要显示的地址; 该网卡不在了就用默认网卡。"""
    for i in ifaces:
        if preferred_name and i["name"] == preferred_name:
            return i
    return ifaces[0] if ifaces else None


# ---------------------------------------------------------------- 网卡名称

def _guess_label(name):
    n = name.lower()
    if n.startswith(("wl", "wlan", "wifi")):
        return "无线网络"
    if n.startswith(("eth", "enp", "eno", "ens", "enx")):
        return "有线网络"
    if n.startswith(("bridge", "ap")):
        return "网桥 / 热点"
    if _is_virtual(name):
        return "虚拟网卡"
    return ""


def _is_virtual(name):
    n = name.lower()
    return n.startswith(("docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "utun", "tun", "tap",
                         "zt", "tailscale", "wg", "llw", "awdl", "anpi", "vethernet"))


_mac_ports = None


def _mac_port_names():
    """macOS: BSD 网卡名 -> 系统设置里显示的名称 (如 en0 -> Wi-Fi)。"""
    global _mac_ports
    if _mac_ports is None:
        _mac_ports = {}
        try:
            out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True,
                                 text=True, timeout=3).stdout
            port = None
            for line in out.splitlines():
                if line.startswith("Hardware Port:"):
                    port = line.split(":", 1)[1].strip()
                elif line.startswith("Device:") and port:
                    _mac_ports[line.split(":", 1)[1].strip()] = port
        except (OSError, subprocess.SubprocessError):
            pass
    return _mac_ports


# ---------------------------------------------------------------- macOS / Linux: getifaddrs

class _ifaddrs(ctypes.Structure):
    pass


_ifaddrs._fields_ = [
    ("ifa_next", ctypes.POINTER(_ifaddrs)),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint),
    ("ifa_addr", ctypes.c_void_p),
    ("ifa_netmask", ctypes.c_void_p),
    ("ifa_dstaddr", ctypes.c_void_p),
    ("ifa_data", ctypes.c_void_p),
]

_IFF_UP, _IFF_LOOPBACK = 0x1, 0x8


def _posix():
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    head = ctypes.POINTER(_ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        return []
    bsd = sys.platform != "linux"  # BSD 系 sockaddr 开头是 1 字节长度 + 1 字节地址族
    ports = _mac_port_names() if sys.platform == "darwin" else {}
    out = []
    try:
        p = head
        while p:
            ifa = p.contents
            p = ifa.ifa_next
            if not ifa.ifa_addr or not ifa.ifa_flags & _IFF_UP or ifa.ifa_flags & _IFF_LOOPBACK:
                continue
            sa = ctypes.string_at(ifa.ifa_addr, 8)
            family = sa[1] if bsd else int.from_bytes(sa[0:2], sys.byteorder)
            if family != socket.AF_INET:
                continue
            name = ifa.ifa_name.decode(errors="replace")
            out.append((name, socket.inet_ntoa(sa[4:8]), ports.get(name, "")))
    finally:
        libc.freeifaddrs(head)
    return out


# ---------------------------------------------------------------- Windows: GetAdaptersAddresses

def _windows():
    from ctypes import wintypes

    class SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]

    class UNICAST(ctypes.Structure):
        pass

    UNICAST._fields_ = [("Length", wintypes.ULONG), ("Flags", wintypes.DWORD),
                        ("Next", ctypes.POINTER(UNICAST)), ("Address", SOCKET_ADDRESS)]

    class ADAPTER(ctypes.Structure):
        pass

    # 只声明用到的前半部分字段; 缓冲区由系统分配, 后面的字段不读
    ADAPTER._fields_ = [
        ("Length", wintypes.ULONG), ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(ADAPTER)), ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.POINTER(UNICAST)), ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p), ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", ctypes.c_wchar_p), ("Description", ctypes.c_wchar_p),
        ("FriendlyName", ctypes.c_wchar_p), ("PhysicalAddress", ctypes.c_ubyte * 8),
        ("PhysicalAddressLength", wintypes.DWORD), ("Flags", wintypes.DWORD),
        ("Mtu", wintypes.DWORD), ("IfType", wintypes.DWORD), ("OperStatus", ctypes.c_int),
    ]
    IF_TYPE_LOOPBACK, IF_OPER_UP, ERROR_BUFFER_OVERFLOW = 24, 1, 111
    flags = 0x2 | 0x4 | 0x8  # 不要 anycast / multicast / DNS 服务器信息

    fn = ctypes.windll.iphlpapi.GetAdaptersAddresses
    size = wintypes.ULONG(16 * 1024)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        ret = fn(socket.AF_INET, flags, None, buf, ctypes.byref(size))
        if ret != ERROR_BUFFER_OVERFLOW:
            break
    if ret != 0:
        return []
    out = []
    p = ctypes.cast(buf, ctypes.POINTER(ADAPTER))
    while p:
        a = p.contents
        p = a.Next
        if a.IfType == IF_TYPE_LOOPBACK or a.OperStatus != IF_OPER_UP:
            continue
        u = a.FirstUnicastAddress
        while u:
            sa = ctypes.string_at(u.contents.Address.lpSockaddr, 8)
            u = u.contents.Next
            if int.from_bytes(sa[0:2], "little") == socket.AF_INET:
                name = a.FriendlyName or a.Description or ""
                out.append((name, socket.inet_ntoa(sa[4:8]), ""))
    return out


def _fallback_ips():
    ips = []
    p = primary_ip()
    if p:
        ips.append(p)
    try:
        ips += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return ips
