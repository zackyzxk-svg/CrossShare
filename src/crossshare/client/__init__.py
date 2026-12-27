"""客户端: 访问其他设备上的共享。"""
from .peer import Peer, batch_label, resolve_peer

__all__ = ["Peer", "batch_label", "resolve_peer"]
