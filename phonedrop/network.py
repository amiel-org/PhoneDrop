"""Network interface discovery, virtual adapter filtering, and port binding helpers."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import asdict, dataclass
from typing import Iterable, Optional

import psutil

# Adapter name substrings that indicate VPN/TUN/virtual/Bluetooth interfaces
VIRTUAL_ADAPTER_KEYWORDS = (
    "tun",
    "tap",
    "xray",
    "clash",
    "mihomo",
    "sing-box",
    "singbox",
    "v2ray",
    "wintun",
    "wireguard",
    "tailscale",
    "zerotier",
    "openvpn",
    "wsl",
    "hyper-v",
    "vethernet",
    "vmware",
    "virtualbox",
    "vbox",
    "docker",
    "loopback",
    "bluetooth",
    "蓝牙",
    "isatap",
    "teredo",
    "npcap",
    "meta",
)


@dataclass(frozen=True)
class NetworkInterfaceInfo:
    """Candidate IPv4 LAN interface suitable for phone QR connections."""

    name: str
    ip: str
    netmask: str
    kind: str  # "wifi" | "ethernet" | "other"
    priority: int

    def to_dict(self) -> dict:
        return asdict(self)


def is_virtual_adapter(name: str) -> bool:
    """Return True when the interface name looks like a VPN, TUN, VM, or Bluetooth NIC."""
    lowered = name.lower()
    return any(kw in lowered for kw in VIRTUAL_ADAPTER_KEYWORDS)


def is_usable_lan_ipv4(ip_str: str) -> bool:
    """Return True if IPv4 is a valid routable private LAN address (excluding link-local/loopback)."""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ipaddress.AddressValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return addr.is_private


def classify_adapter(name: str) -> tuple[str, int]:
    """Classify adapter into wifi/ethernet/other and assign selection priority (lower is better)."""
    lowered = name.lower()
    if any(k in lowered for k in ("wlan", "wi-fi", "wifi", "wireless", "无线")):
        return "wifi", 10
    if any(k in lowered for k in ("ethernet", "以太网", "lan", "本地连接")) and "*" not in lowered:
        return "ethernet", 20
    return "other", 50


def filter_lan_interfaces(
    if_addrs: dict,
    if_stats: dict,
) -> list[NetworkInterfaceInfo]:
    """Filter raw psutil interface maps into prioritized physical LAN IPv4 interfaces."""
    candidates: list[NetworkInterfaceInfo] = []
    for name, addrs in if_addrs.items():
        stats = if_stats.get(name)
        if stats is not None and not stats.isup:
            continue
        if is_virtual_adapter(name):
            continue

        kind, priority = classify_adapter(name)
        for addr in addrs:
            if addr.family != socket.AF_INET:
                continue
            if not is_usable_lan_ipv4(addr.address):
                continue
            candidates.append(
                NetworkInterfaceInfo(
                    name=name,
                    ip=addr.address,
                    netmask=addr.netmask or "255.255.255.0",
                    kind=kind,
                    priority=priority,
                )
            )

    candidates.sort(key=lambda item: (item.priority, item.name, item.ip))
    return candidates


def discover_lan_interfaces() -> list[NetworkInterfaceInfo]:
    """Inspect active system interfaces and return clean LAN IPv4 candidates."""
    return filter_lan_interfaces(psutil.net_if_addrs(), psutil.net_if_stats())


def pick_default_interface(
    interfaces: Iterable[NetworkInterfaceInfo],
    preferred_name: Optional[str] = None,
) -> Optional[NetworkInterfaceInfo]:
    """Choose the best interface, honoring preferred_name if still up."""
    items = list(interfaces)
    if not items:
        return None
    if preferred_name:
        for item in items:
            if item.name == preferred_name:
                return item
    return items[0]


def pick_available_port(preferred_port: int = 8765, host: str = "0.0.0.0") -> int:
    """Return preferred_port if bindable, otherwise find an open nearby or ephemeral port."""
    for port in [preferred_port, *range(preferred_port + 1, preferred_port + 20), 0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return sock.getsockname()[1]
            except OSError:
                continue
    return preferred_port
