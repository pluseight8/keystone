"""Select an existing system tunnel. Never create or reconfigure a network."""
import fcntl
import ipaddress
import json
import re
import socket
import struct
import subprocess


class Unavailable(RuntimeError):
    """A requested or detected tunnel could not be selected unambiguously."""


def available(links):
    """Only live, selectable devices. Do not infer the remote protocol from names."""
    if not isinstance(links, list):
        raise Unavailable()
    candidates = []
    for row in links:
        if not isinstance(row, dict):
            raise Unavailable()
        info = row.get("linkinfo") or {}
        kind = info.get("info_kind")
        if kind not in {"wireguard", "amneziawg"} and not (
                kind == "tun" and (info.get("info_data") or {}).get("type") == "tun"):
            continue
        flags = row.get("flags", [])
        if "UP" not in flags:
            continue
        name, index = row.get("ifname"), row.get("ifindex")
        key = f"{name}@{index}"
        if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}", name)
                or name == "lo" or type(index) is not int or not 1 < index < 2**31
                or "NO-CARRIER" in flags or row.get("operstate") not in {"UNKNOWN", "UP"}):
            raise Unavailable()
        candidates.append(key)
    return candidates


def select(links, requested=None, *, required=False):
    """Resolve to a name@index pair once, before creating any workers."""
    candidates = [key for key in available(links)
                  if requested is None or requested in (key, key.partition("@")[0])]
    if not candidates and requested is None and not required:
        return None
    if len(candidates) != 1:
        raise Unavailable()
    return candidates[0]


def read_links():
    try:
        rows = subprocess.check_output(["ip", "-j", "-details", "link", "show"],
                                       stderr=subprocess.DEVNULL, timeout=2)
        return json.loads(rows)
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        raise Unavailable() from None


def detect(requested=None, *, required=False):
    try:
        return select(read_links(), requested, required=required)
    except (ValueError, TypeError, AttributeError):
        raise Unavailable() from None


def require_route(key, host):
    """Refuse split routes before enrollment or application launch.

    Device-bound KNP sockets still matter if routing changes after this check.
    The worker repeats it for all parsed contacts, including signed invitations.
    """
    try:
        addr = ipaddress.ip_address(host)
        if "%" in host:
            raise Unavailable()
        route = subprocess.check_output(["ip", "-j", "route", "get", str(addr)],
                                        stderr=subprocess.DEVNULL, timeout=2)
        rows = json.loads(route)
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("dev") != key.partition("@")[0]:
            raise Unavailable()
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        raise Unavailable() from None


def require_contacts(key, contacts):
    """Check the numeric bootstrap addresses of a directly configured profile."""
    checked = set()
    for entry in contacts:
        slots = entry.partition("@")[2].split(",")
        if len(slots) != 2:
            raise Unavailable()
        for endpoint in slots:
            if endpoint == "-":
                continue
            host, _, _port = endpoint.rpartition(":")
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            if host not in checked:
                require_route(key, host)
                checked.add(host)


def alive(key):
    """Check IFF_UP, carrier and identity without running ip in a polling loop."""
    name, _, index = key.partition("@")
    try:
        if str(socket.if_nametoindex(name)) != index:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            result = fcntl.ioctl(sock, 0x8913, struct.pack("16s24x", name.encode()))  # SIOCGIFFLAGS
        flags = struct.unpack_from("H", result, 16)[0]
        return flags & 0x41 == 0x41  # IFF_UP | IFF_RUNNING
    except OSError:
        return False
