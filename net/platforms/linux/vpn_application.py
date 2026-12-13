#!/usr/bin/env python3
"""Start one process over a VPN that already belongs to the user.

This mode does not start a KNP exit, import provider credentials or select
another tunnel if the chosen one disappears.
"""
import argparse
import ipaddress
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import vpn_underlay as vpn
from ip_client import FILTER, bind_resolver, stop
from netns_lab import run


HERE = Path(__file__).absolute()
PROBES = {4: "192.0.2.1", 6: "2001:db8::1"}
PRIVATE = {4: "192.0.2.254/30", 6: "2001:db8:0:fffe::2/64"}
GATEWAY = {4: "192.0.2.253", 6: "fe80::1"}


def routed(key, address):
    try:
        vpn.require_route(key, address)
        return True
    except vpn.Unavailable:
        return False


def resolver_addresses(key):
    """Use only the selected link's DNS. Never copy a host stub or search domain."""
    try:
        response = subprocess.check_output(
            ["resolvectl", "dns", key.partition("@")[0]], env={**os.environ, "LC_ALL": "C"},
            text=True, timeout=3, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    # A server carrying a TLS name or custom port cannot be represented in
    # resolv.conf. Never silently discard those provider requirements.
    return response.partition(": ")[2].split()[:8]


def settings(key, supplied=()):
    if not vpn.alive(key):
        raise vpn.Unavailable()
    families = [f for f, address in PROBES.items() if routed(key, address)]
    dns = []
    for value in supplied or resolver_addresses(key):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if (address.version in families and not address.is_loopback and not address.is_multicast
                and not address.is_unspecified and not address.is_link_local
                and "%" not in value and address not in ipaddress.ip_network(PRIVATE[address.version], strict=False)
                and routed(key, str(address)) and str(address) not in dns):
            dns.append(str(address))
    if not dns or (supplied and len(dns) != len(supplied)):
        raise vpn.Unavailable()
    return families, dns[:3]


def attach(key, families, pid):
    name = key.partition("@")[0]
    # Do not publish application listeners on the host. Never forward DNS
    # to the system stub or translate the private gateway to host loopback.
    argv = ["pasta", "--foreground", "--quiet", "--config-net", "--no-map-gw", "--no-splice",
            "--no-icmp", "--no-dhcp", "--no-dhcpv6", "-I", "kvpn0", "-m", "1280",
            "-t", "none", "-u", "none", "-T", "none", "-U", "none"]
    if len(families) == 1:
        argv.append(f"--ipv{families[0]}-only")
    for f in families:
        argv.extend([f"--outbound-if{f}", name, "-a", PRIVATE[f], "-g", GATEWAY[f]])
    argv.extend(["--userns", f"/proc/{pid}/ns/user", "--netns", f"/proc/{pid}/ns/net"])
    return argv


def child(args, app):
    with socket.socket(fileno=args.child) as channel:
        channel.settimeout(10)
        # This branch may run only in the freshly created private namespace.
        if (not args.family or not args.dns or not args.work
                or {name for _, name in socket.if_nameindex()} != {"lo"}):
            raise vpn.Unavailable()
        channel.sendall(b"N")
        if channel.recv(1) != b"P":
            raise vpn.Unavailable()
        run("ip", "link", "set", "lo", "up")
        run("nft", "-f", "-", input=FILTER.replace('"ks0"', '"kvpn0"'), text=True)
        bind_resolver(args.work, args.dns)
        channel.sendall(b"R")
        if channel.recv(1) != b"A":
            raise vpn.Unavailable()
        deadline = time.monotonic() + 6
        while not all(subprocess.run(["ip", f"-{f}", "route", "show", "default", "dev", "kvpn0"],
                                     capture_output=True).stdout for f in args.family):
            if time.monotonic() >= deadline:
                raise vpn.Unavailable()
            time.sleep(.05)
        channel.sendall(b"R")
        if channel.recv(1) != b"G":
            raise vpn.Unavailable()
    os.execvp("setpriv", ["setpriv", "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
                          "--no-new-privs", "--", *app])


def supervise(args, app):
    key = vpn.detect(args.vpn_interface, required=True)
    families, dns = settings(key, args.dns)
    if not shutil.which("pasta"):
        raise vpn.Unavailable()
    parent, remote = socket.socketpair()
    with tempfile.TemporaryDirectory(prefix="keystone-vpn-") as work, parent, remote:
        command = ["unshare", "--user", "--map-current-user", "--keep-caps", "--net", "--mount",
                   "--propagation", "private", sys.executable, "-EsB", HERE, "--child", str(remote.fileno()),
                   "--work", work, *(v for f in families for v in ("--family", str(f))),
                   *(v for d in dns for v in ("--dns", d)), "--", *app]
        scope = adapter = None
        try:
            scope = subprocess.Popen(command, pass_fds=(remote.fileno(),))
            remote.close()
            parent.settimeout(10)
            # The parent can inspect its child across the new user namespace.
            # The reverse is not generally allowed. Verify before any mounts.
            if (parent.recv(1) != b"N" or
                    any(os.path.samefile(f"/proc/self/ns/{ns}", f"/proc/{scope.pid}/ns/{ns}")
                        for ns in ("net", "mnt", "user"))):
                raise vpn.Unavailable()
            parent.sendall(b"P")
            if parent.recv(1) != b"R" or not vpn.alive(key):
                raise vpn.Unavailable()
            adapter = subprocess.Popen(attach(key, families, scope.pid), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            parent.sendall(b"A")
            if (parent.recv(1) != b"R" or adapter.poll() is not None
                    or settings(key, dns) != (families, dns)):
                raise vpn.Unavailable()
            parent.sendall(b"G")
            if args.notify is not None:
                os.write(args.notify, ("".join(map(str, families)) + "\n").encode())
            while scope.poll() is None:
                if adapter is not None and (adapter.poll() is not None or not vpn.alive(key)):
                    stop(adapter)
                    adapter = None
                    if args.notify is not None:
                        os.write(args.notify, b"lost\n")
                try:
                    scope.wait(.15)
                except subprocess.TimeoutExpired:
                    pass
            return scope.returncode
        finally:
            for proc in (adapter, scope):
                if proc is not None:
                    stop(proc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vpn-interface")
    parser.add_argument("--dns", action="append", default=[], help="numeric resolver supplied by this VPN")
    parser.add_argument("--child", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--family", type=int, choices=[4, 6], action="append", help=argparse.SUPPRESS)
    parser.add_argument("--work", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--notify", type=int, help=argparse.SUPPRESS)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] != ["--"] or len(args.command) < 2:
        parser.error("supply -- APPLICATION")
    if len(args.dns) > 3:
        parser.error("at most three VPN DNS addresses")

    def terminate(_signal, _frame):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    try:
        if args.child is not None:
            return child(args, args.command[1:])
        return supervise(args, args.command[1:])
    except (OSError, subprocess.SubprocessError, vpn.Unavailable):
        parser.error("check the VPN link, its routes, its DNS and pasta")


if __name__ == "__main__":
    sys.exit(main())
