#!/usr/bin/env python3
"""Provision a KNP internet exit in a dedicated Linux network namespace."""

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from netns_lab import run, tun


def firewall(assigned, egress, flow_limit):
    rules = []
    for address in assigned:
        family, address_type = (
            ("ip", "ipv4_addr") if address.version == 4 else ("ip6", "ipv6_addr")
        )
        icmp = (
            "icmp type destination-unreachable icmp code frag-needed"
            if address.version == 4
            else "icmpv6 type packet-too-big"
        )
        conn = f"inet{address.version}_clients"
        rules.append(
            (
                f"set {conn} {{ type {address_type}; flags dynamic; size 1; }}",
                (
                    f'iifname "ks0" oifname "{egress}" {family} saddr {address} '
                    f"meta l4proto {{ tcp, udp }} ct state new add @{conn} {{ {family} saddr ct count over {flow_limit} }} drop"
                ),
                (
                    f'iifname "ks0" oifname "{egress}" {family} saddr {address} '
                    "meta l4proto { tcp, udp } ct state { new, established } counter accept"
                ),
                (
                    f'iifname "{egress}" oifname "ks0" {family} daddr {address} '
                    "meta l4proto { tcp, udp } ct state established counter accept"
                ),
                f'iifname "{egress}" oifname "ks0" {family} daddr {address} {icmp} ct state related counter accept',
                f'oifname "ks0" {family} daddr {address} {icmp} ct state related counter accept',
                f'iifname "ks0" oifname "{egress}" {family} saddr {address} masquerade',
            )
        )
    lines = ["table inet keystone_exit {"]
    lines.extend(rule[0] for rule in rules)
    lines.extend(
        [
            'chain input { type filter hook input priority filter; policy accept; iifname "ks0" counter drop; }',
            "chain forward { type filter hook forward priority filter; policy drop;",
            *(line for rule in rules for line in rule[1:5]),
            "}",
            "chain output { type filter hook output priority filter; policy accept;",
            *(rule[5] for rule in rules),
            'oifname "ks0" counter drop; }',
            "chain postrouting { type nat hook postrouting priority srcnat; policy accept;",
            *(rule[6] for rule in rules),
            "}",
            "}",
        ]
    )
    return "\n".join(lines)


def inner_rate(value):
    rate = int(value)
    if rate != 0 and not 128 <= rate <= 50_000:
        raise ValueError("inner IP rate must be 0 (off) or 128..50000 kbit/s")
    return rate


def pace_tun(rate):
    """Pace inner IP on a dedicated ks0 before KNP admission. No physical device changes."""
    rate = inner_rate(rate)
    if rate:
        run("tc", "qdisc", "add", "dev", "ks0", "root", "handle", "1:", "tbf",
            "rate", f"{rate}kbit", "burst", "6kb", "latency", "80ms")
        run("tc", "qdisc", "add", "dev", "ks0", "parent", "1:1", "fq_codel",
            "flows", "256", "limit", "96", "quantum", "1280")


def configure_gateway(assigned, egress, flow_limit, inner_kbit=0):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,15}", egress) or egress in {"lo", "ks0"}:
        raise ValueError("specify one dedicated egress interface")
    interfaces = Path("/proc/net/dev").read_text().splitlines()[2:]
    if egress not in {line.split(":")[0].strip() for line in interfaces}:
        raise ValueError("egress interface is unavailable in this namespace")
    if len(assigned) not in (1, 2) or len({addr.version for addr in assigned}) != len(
        assigned
    ):
        raise ValueError("one assigned address per enabled family is required")
    if not isinstance(flow_limit, int) or not 1 <= flow_limit <= 4096:
        raise ValueError("exit policy must permit 1..4096 conntrack entries")
    fd = tun()
    try:
        pace_tun(inner_kbit)
        # Keep the filter attached when the worker or TUN disappears. Dedicated
        # namespaces are the rollback boundary, and a new descriptor can reuse it.
        table = subprocess.run(
            ["nft", "list", "table", "inet", "keystone_exit"],
            capture_output=True,
            check=False,
        )
        if table.returncode == 0:
            # Replace existing rules and their flow counters atomically.
            prefix = "delete table inet keystone_exit\n"
        else:
            prefix = ""
        run(
            "nft",
            "-f",
            "-",
            input=prefix + firewall(assigned, egress, flow_limit),
            text=True,
        )
        for address in assigned:
            run(
                "ip",
                f"-{address.version}",
                "route",
                "replace",
                f"{address}/{address.max_prefixlen}",
                "dev",
                "ks0",
            )
            if address.version == 4:
                Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
            else:
                Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("1")
        return fd
    except BaseException:
        os.close(fd)
        raise


def worker_command(binary, *arguments, uid=None, gid=None):
    command = [
        "prlimit",
        "--as=1073741824:1073741824",
        "--",
        "setpriv",
        "--bounding-set=-all",
        "--inh-caps=-all",
        "--ambient-caps=-all",
        "--no-new-privs",
    ]
    if uid is not None:
        command.extend(["--reuid", str(uid), "--regid", str(gid), "--clear-groups"])
    return [*command, str(binary), *map(str, arguments)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--namespace",
        required=True,
        help="already provisioned, named dedicated network namespace",
    )
    parser.add_argument("--inner-kbit", type=inner_rate, default=0,
                        help="pace inner IP toward the client on ks0, in kbit/s (0 is off)")
    parser.add_argument("--egress", required=True)
    parser.add_argument(
        "--assigned", type=ipaddress.ip_address, action="append", required=True
    )
    parser.add_argument("--exit-policy", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--worker-uid", type=int, required=True)
    parser.add_argument("--worker-gid", type=int, required=True)
    args, worker_args = parser.parse_known_args()
    if not worker_args or worker_args[0] != "--":
        parser.error("put keystone-node ip-gateway arguments after --")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,63}", args.namespace) or args.namespace in {
        ".",
        "..",
    }:
        parser.error("invalid named namespace")
    if args.worker_uid <= 0 or args.worker_gid <= 0:
        parser.error(
            "the gateway worker must run as a dedicated non-root user and group"
        )
    ns = Path("/run/netns") / args.namespace
    # Deliberately never apply the firewall in the caller's default namespace.
    if not ns.exists() or not os.path.samefile(ns, "/proc/self/ns/net"):
        parser.error(
            "first enter the named dedicated network namespace with ip netns exec"
        )
    if os.path.samefile(ns, "/proc/1/ns/net"):
        parser.error("refusing to alter the initial network namespace")
    policy = json.loads(args.exit_policy.read_text())
    fd = configure_gateway(args.assigned, args.egress, policy["max_concurrent_flows"], args.inner_kbit)
    os.dup2(fd, 0)
    if fd != 0:
        os.close(fd)
    command = worker_command(
        args.binary.resolve(),
        "ip-gateway",
        "--underlay-interface",
        args.egress,
        "--exit-policy",
        args.exit_policy,
        *worker_args[1:],
        *(value for addr in args.assigned for value in ("--assigned", addr)),
        uid=args.worker_uid,
        gid=args.worker_gid,
    )
    os.execvp(command[0], command)


if __name__ == "__main__":
    sys.exit(main())
