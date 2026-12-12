#!/usr/bin/env python3
"""Read Linux network state or watch it for changes without changing the network."""

import argparse
import ipaddress
import json
import os
import platform
import subprocess
import time
from pathlib import Path

SERVICES = ("NetworkManager", "systemd-networkd", "systemd-resolved", "keystone-system-client",
            "keystone-system-guard", "keystone-system-lockdown")
TABLES = ("keystone_scope", "keystone_system", "keystone_system_lockdown")


def query(*args):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env={**os.environ, "LC_ALL": "C"}, check=True,
                           timeout=2, text=True, errors="replace")
        return p.stdout
    except (OSError, subprocess.SubprocessError):
        return None


def records(*args):
    data = query(*args)
    if data is not None:
        try:
            return json.loads(data)
        except ValueError:
            pass
    return None


def resolver():
    path = Path("/etc/resolv.conf")
    try:
        source = path.resolve(strict=True)
        with source.open() as stream:
            content = stream.read(65537)
        if len(content) > 65536:
            return None, None
    except (OSError, RuntimeError, UnicodeError):
        return None, None
    servers = []
    config = []
    for line in content.splitlines():
        words = line.split("#", 1)[0].split(";", 1)[0].split()
        if not words:
            continue
        config.append(words)
        if words[0] == "nameserver" and len(words) == 2:
            try:
                servers.append(ipaddress.ip_address(words[1]))
            except ValueError:
                pass
    mode = {"/run/systemd/resolve/stub-resolv.conf": "resolved-stub",
            "/usr/lib/systemd/resolv.conf": "resolved-static-stub",
            "/run/systemd/resolve/resolv.conf": "resolved-upstream"}.get(str(source), "file")
    return {"mode": mode, "ipv4_servers": sum(s.version == 4 for s in servers),
            "ipv6_servers": sum(s.version == 6 for s in servers)}, (mode, config)


def routes(family):
    entries = records("ip", "-j", family, "route", "show", "table", "all", "exact", "default")
    if entries is None:
        return None, None
    stable = [{k: r[k] for k in ("dst", "type", "dev", "table", "gateway", "metric",
                                  "protocol", "prefsrc", "pref", "nexthops") if k in r}
              for r in entries]
    canonical = sorted(json.dumps(r, sort_keys=True) for r in stable)
    return {"total": len(entries),
            "main": sum(r.get("table", "main") in ("main", 254) for r in entries),
            "dhcp": sum(r.get("protocol") in ("dhcp", 16) for r in entries),
            "ra": sum(r.get("protocol") in ("ra", 9) for r in entries)}, canonical


def snapshot(system_services=False):
    private = {}
    public = {}
    try:
        distro = platform.freedesktop_os_release().get("ID", "")
    except OSError:
        distro = ""
    public["distribution"] = distro if distro in {"arch", "omarchy", "debian", "ubuntu", "fedora", "bazzite"} else "other"
    for version in (4, 6):
        label = f"ipv{version}_default_routes"
        public[label], private[label] = routes(f"-{version}")
        label = f"ipv{version}_rules"
        private[label] = records("ip", "-j", f"-{version}", "rule", "show")
        public[label] = len(private[label]) if private[label] is not None else None
    links_with_addresses = records("ip", "-j", "address", "show", "scope", "global")
    addresses = None if links_with_addresses is None else sorted(
        (link["ifindex"], addr["family"], addr["local"], addr["prefixlen"],
         bool(addr.get("tentative")), bool(addr.get("deprecated")))
        for link in links_with_addresses for addr in link.get("addr_info", [])
        if addr.get("family") in ("inet", "inet6") and "local" in addr and "prefixlen" in addr)
    private["global_addresses"] = addresses
    public["global_addresses"] = None if addresses is None else {
        "ipv4": sum(a[1] == "inet" for a in addresses),
        "ipv6": sum(a[1] == "inet6" for a in addresses),
    }
    links = records("ip", "-j", "link", "show")
    private["links"] = None if links is None else sorted(
        (l.get("ifindex"), l.get("ifname"), sorted(l.get("flags", ())), l.get("mtu"))
        for l in links)
    public["links"] = None if links is None else {
        "total": len(links), "carrier_up": sum("LOWER_UP" in l.get("flags", ()) for l in links),
        "ks0_present": any(l.get("ifname") == "ks0" for l in links)}
    public["resolver"], private["resolver"] = resolver()
    tables = records("nft", "-j", "list", "tables", "inet")
    public["visible_keystone_tables"] = None if tables is None else sorted(
        item["table"]["name"] for item in tables.get("nftables", [])
        if item.get("table", {}).get("name") in TABLES)
    if system_services:
        # The system bus can belong to a different namespace. Query it only on request.
        info = query("systemctl", "show", "--property=Id,ActiveState,LoadState",
                     *(service + ".service" for service in SERVICES))
        services = {}
        for record in (info or "").strip().split("\n\n"):
            fields = dict(line.split("=", 1) for line in record.splitlines() if "=" in line)
            name = fields.get("Id", "").removesuffix(".service")
            if name in SERVICES:
                services[name] = ("absent" if fields.get("LoadState") == "not-found"
                                  else fields.get("ActiveState", "unknown"))
        public["system_bus_services"] = {name: services.get(name, "unknown") for name in SERVICES}
        if services.get("systemd-resolved") == "active":
            per_link = query("resolvectl", "dns")
            private["resolved_dns"] = per_link
            public["resolved_dns"] = "observed" if per_link is not None else "unavailable"
    # Private comparison can detect a changed gateway/DNS with the same public count.
    return public, {**public, **private}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "watch"), nargs="?", default="status")
    parser.add_argument("--system-services", action="store_true", help="also read system-bus unit states and resolved DNS changes")
    parser.add_argument("--interval", type=float, default=5, help="watch polling interval in seconds")
    args = parser.parse_args()
    if not 0.1 <= args.interval <= 300:
        parser.error("--interval must be between 0.1 and 300 seconds")
    previous = None
    try:
        while True:
            state, internal = snapshot(args.system_services)
            changed = sorted(k for k in internal.keys() | (previous or {}).keys()
                             if previous is not None and internal.get(k) != previous.get(k))
            if previous is None or changed:
                print(json.dumps({"state": state, "changed": changed}), flush=True)
            if args.action == "status":
                return
            previous = internal
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
