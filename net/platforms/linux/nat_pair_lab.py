#!/usr/bin/env python3
"""Exercise two pinned QUIC introductions behind independent SNAT gateways."""
import argparse
import os
from pathlib import Path
import subprocess
from netns_lab import inside, make_namespace


def ip(*args):
    subprocess.run(["ip", *args], check=True)


def attach(ns, name, addr, bridge=None):
    ip("link", "add", name, "type", "veth", "peer", "name", name+"p")
    ip("link", "set", name+"p", "netns", f"/proc/{os.getpid()}/fd/{ns}")
    if bridge:
        ip("link", "set", name, "master", bridge)
    ip("link", "set", name, "up")
    with inside(ns):
        ip("addr", "add", addr+"/24", "dev", name+"p")
        ip("link", "set", name+"p", "up")


def exercise(binary, symmetric, one_sided, filtered):
    # All links live in fresh namespaces, including the simulated WAN.
    os.environ["KNP_PARENT_NET"] = os.readlink("/proc/self/ns/net")
    os.unshare(os.CLONE_NEWNET)
    ip("link", "add", "wan", "type", "bridge")
    ip("link", "set", "wan", "up")
    hosts = [make_namespace() for _ in range(4)]
    for i in range(2):
        gw = make_namespace()
        subnet = f"10.{91+i}.0"
        public = f"192.0.2.{1+i}"
        attach(hosts[2+i], f"o{i}", f"192.0.2.{11+i}", "wan")
        attach(gw, f"w{i}", public, "wan")
        with inside(gw):
            attach(hosts[i], "lan", subnet+".2")
            ip("addr", "add", subnet+".1/24", "dev", "lan")
            Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
            # Each destination has a different external source port. A peer
            # cannot use either observer's mapping to reach the sender.
            translation = (f'oifname "w{i}p" ip daddr 192.0.2.11 udp sport 45718 snat to {public}:50011\n'
                           f'oifname "w{i}p" ip daddr 192.0.2.12 udp sport 45718 snat to {public}:50012'
                           if symmetric or (one_sided and i == 0) else "")
            deny = 'iifname "lan" ip daddr { 192.0.2.1, 192.0.2.2 } drop' if filtered else ""
            rules = f"""table ip test {{
chain input {{
type filter hook input priority 0; policy drop;
}}
chain forward {{
type filter hook forward priority 0; policy drop;
{deny}
iifname "lan" udp dport 1024-65535 accept
ct state established,related accept
}}
chain source {{
type nat hook postrouting priority srcnat;
{translation}
oifname "w{i}p" ip saddr {subnet}.2 snat to {public}
}}
}}
"""
            subprocess.run(["nft", "-f", "-"], input=rules, text=True, check=True)
        with inside(hosts[i]):
            ip("route", "add", "192.0.2.0/24", "via", subnet+".1")
    children = []
    try:
        for i, host in enumerate(hosts):
            with inside(host):
                children.append(subprocess.Popen([binary, str(i)], stdin=subprocess.PIPE,
                                                 stdout=subprocess.PIPE, text=True))
        pins = [child.stdout.readline().strip() for child in children]
        for i, child in enumerate(children):
            # Clients only get the observers. Only the lab observers know
            # which two disposable devices have agreed to participate.
            child.stdin.write(" ".join(pins if i >= 2 else pins[2:])+"\n")
            child.stdin.flush()
        for child in children:
            if child.stdout.readline().strip() != "ready":
                raise RuntimeError("participant failed to bind")
        for child in children:
            child.stdin.write("start\n")
            child.stdin.close()
        if any([child.wait(timeout=35) for child in children]):
            raise RuntimeError("NAT trial failed")
        expected = "relay" if symmetric or one_sided or filtered else "direct"
        for child in children[:2]:
            if child.stdout.readline().strip() != expected:
                raise RuntimeError("unexpected path")
        print(f"PASS two observers, two SNAT gateways, bidirectional {expected} QUIC PeerData")
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--symmetric", action="store_true")
    modes.add_argument("--one-sided", action="store_true")
    modes.add_argument("--filtered", action="store_true")
    args = parser.parse_args()
    exercise(args.binary.resolve(strict=True), args.symmetric, args.one_sided, args.filtered)
