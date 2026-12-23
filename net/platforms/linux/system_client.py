#!/usr/bin/env python3
"""VM-wide KNP route guard and unprivileged TUN worker launcher."""

import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
import pwd
import re
import secrets
import shutil
import stat
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

TUN = "ks0"
WORKER = "keystone-tunnel"
TABLE = 43792
GUARD = "keystone_system"
LOCKDOWN = "keystone_system_lockdown"
UNDERLAY_RULE = 9730
PROTECTED_RULE = 9731
RUN = Path("/run/keystone-system")
STATE = RUN / "guard.json"
RESOLVER = RUN / "resolv.conf"
NSS = RUN / "nsswitch.conf"
CACHE = RUN / "empty-nscd"
SYSTEM_RESOLVER = Path("/etc/resolv.conf")
SYSTEM_NSS = Path("/etc/nsswitch.conf")
LOCKED = RUN.with_name("keystone-system-lockdown")
LIFECYCLE_LOCK = RUN.with_suffix(".lock")


def command(*args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


@dataclass(frozen=True)
class Profile:
    interface: str
    exit_id: str
    assigned: tuple
    resolvers: tuple
    contacts: tuple
    worker_uid: int

    @classmethod
    def load(cls, path):
        metadata = path.lstat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != 0
            or metadata.st_mode & 0o022
        ):
            raise ValueError("configuration must be a root-owned regular file")
        with path.open() as source:
            raw = source.read(32769)
            if len(raw.encode("utf-8")) > 32768:
                raise ValueError("configuration exceeds 32 KiB")
            data = json.loads(raw)
        pin = data["exit_id"]
        iface = data["interface"]
        assigned = tuple(map(ipaddress.ip_address, data["assigned"]))
        resolvers = tuple(map(ipaddress.ip_address, data["dns"]))
        contacts = tuple(data["contacts"])
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,15}", iface) or iface in ("lo", TUN):
            raise ValueError("a fixed underlay interface is required")
        if not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise ValueError("exit requires a full pin")
        if len(assigned) != 2 or {ip.version for ip in assigned} != {4, 6}:
            raise ValueError("exactly one IPv4 and one IPv6 assignment is required")
        if not 1 <= len(resolvers) <= 3 or not 1 <= len(contacts) <= 8:
            raise ValueError(
                "supply one to three resolvers and one to eight pinned contacts"
            )
        for addr in [*assigned, *resolvers]:
            if (
                addr.is_unspecified
                or addr.is_loopback
                or addr.is_multicast
                or addr.is_link_local
            ):
                raise ValueError("invalid assigned or resolver address")
        uid = pwd.getpwnam(WORKER).pw_uid
        if uid == 0:
            raise ValueError("the worker account must be non-root")
        result = cls(iface, pin, assigned, resolvers, contacts, uid)
        tuple(result.endpoints())
        return result

    def endpoints(self):
        for contact in self.contacts:
            identity, separator, endpoints = contact.partition("@")
            slots = endpoints.split(",")
            if (
                not separator
                or not re.fullmatch(r"[0-9a-f]{64}", identity)
                or len(slots) != 2
            ):
                raise ValueError("expected FULL_PIN@QUIC,TLS contact")
            if slots == ["-", "-"]:
                raise ValueError("contact requires at least one endpoint")
            for protocol, endpoint in zip(("udp", "tcp"), slots, strict=True):
                if endpoint == "-":
                    continue
                address, port = endpoint.rsplit(":", 1)
                ip = ipaddress.ip_address(address.strip("[]"))
                if not port.isdecimal() or not 1 <= int(port) <= 65535:
                    raise ValueError("invalid endpoint port")
                if (
                    ip.is_loopback
                    or ip.is_unspecified
                    or ip.is_multicast
                    or ip.is_link_local
                    or ip in self.assigned
                ):
                    raise ValueError("invalid, local or recursive underlay endpoint")
                yield protocol, ip, int(port)

    def filter(self, owner):
        if not re.fullmatch(r"[a-f0-9]{32}", owner):
            raise ValueError("invalid guard ownership marker")
        exceptions = [
            f'  oifname "{self.interface}" meta skuid {self.worker_uid} '
            f"{'ip' if ip.version == 4 else 'ip6'} daddr {ip} {proto} dport {port} counter accept"
            for proto, ip, port in self.endpoints()
        ]
        neighbor = (
            f'  oifname "{self.interface}" ip6 hoplimit 255 icmpv6 type '
            "{ nd-neighbor-solicit, nd-neighbor-advert } limit rate 30/minute burst 8 packets accept"
        )
        # Pin egress on this VM's dedicated Ethernet interface too. Stop a
        # newly selected NetworkManager profile from sending DHCP while the
        # worker is recovering. Install both tables in one nft transaction.
        return "\n".join(
            [
                f"create table inet {GUARD} {{",
                f' comment "{owner}"',
                " chain output { type filter hook output priority -5; policy drop;",
                '  oifname "lo" accept',
                f'  oifname "{TUN}" counter accept',
                *exceptions,
                neighbor,
                "  counter drop",
                " }",
                " chain forward { type filter hook forward priority -5; policy drop; }",
                "}",
                f"create table netdev {GUARD} {{",
                f' comment "{owner}"',
                f' chain physical {{ type filter hook egress device "{self.interface}" priority 0; policy drop;',
                "  ether type arp accept",
                *exceptions,
                neighbor,
                '  ip protocol udp udp sport 68 udp dport 67 counter drop comment "dhcp4"',
                "  counter drop",
                " }",
                "}",
                "",
            ]
        )

    def fingerprint(self):
        canonical = json.dumps(
            [self.interface, self.exit_id, list(map(str, self.assigned)),
             list(map(str, self.resolvers)), self.contacts, self.worker_uid]
        ).encode()
        return hashlib.sha256(canonical).hexdigest()


def family(ip):
    return f"-{ip.version}"


def owned_root():
    if os.geteuid() != 0:
        raise PermissionError("route guard requires root")
    command("systemd-detect-virt", "--vm", "--quiet")


def table_exists(name=GUARD, *, domain="inet"):
    tables = json.loads(
        command("nft", "-j", "list", "tables", capture_output=True).stdout
    )["nftables"]
    return any(
        item.get("table", {}).get("family") == domain
        and item["table"].get("name") == name
        for item in tables
    )


def ip_rows(flag, *arguments):
    return json.loads(command("ip", flag, "-N", "-j", *arguments, capture_output=True).stdout)


def priorities(flag):
    return {row.get("priority") for row in ip_rows(flag, "rule", "show")}


def owned_routing(flag, uid, address, *, partial=False):
    """Match complete rules and the exclusive table, permitting missing entries during recovery."""
    expected = [
        {"priority": UNDERLAY_RULE, "src": "all", "uid_start": uid, "uid_end": uid, "table": "254"},
        {"priority": PROTECTED_RULE, "src": "all", "table": str(TABLE)},
    ]
    for row in ip_rows(flag, "rule", "show"):
        if row.get("priority") not in (UNDERLAY_RULE, PROTECTED_RULE):
            continue
        row["table"] = str(row.get("table"))
        if row not in expected:
            return False
        expected.remove(row)
    if expected and not partial:
        return False

    # "table all" distinguishes a missing table from a failed kernel query.
    routes = [r for r in ip_rows(flag, "route", "show", "table", "all")
              if str(r.get("table")) == str(TABLE)]
    if not routes:
        return partial
    if len(routes) != 1:
        return False
    route = routes[0]
    source = route.get("prefsrc")
    if route.get("dst") != "default" or route.get("dev") != TUN or not source:
        return False
    if address is not None and source != str(address):
        return False
    # A previous installation's recovery state may lack the saved addresses.
    # A source on the owned TUN still distinguishes its direct default route.
    if address is None and not any(
        item.get("local") == source for dev in ip_rows(flag, "addr", "show", "dev", TUN)
        for item in dev.get("addr_info", [])
    ):
        return False
    defaults = {"type": 1, "protocol": 3, "scope": 253 if flag == "-4" else 0,
                "metric": 0 if flag == "-4" else 1024, "pref": "medium"}
    if set(route) - {"dst", "dev", "table", "prefsrc", "flags"} - defaults.keys():
        return False
    return (all(str(route.get(key, value)) == str(value) for key, value in defaults.items())
            and set(route.get("flags", ())) <= {"linkdown"})


def arm():
    if not LOCKED.exists():
        if table_exists(LOCKDOWN):
            raise FileExistsError("existing Keystone lockdown table")
        LOCKED.touch(mode=0o600, exist_ok=False)
    # Refresh the owned lockdown even if a firewall manager flushed its chains.
    # Deletion and creation in one nft transaction keep denial atomic.
    replace = f"delete table inet {LOCKDOWN}\n" if table_exists(LOCKDOWN) else ""
    command(
        "nft", "-f", "-", text=True,
        input=replace + f'''table inet {LOCKDOWN} {{
 chain output {{ type filter hook output priority -6; policy drop; oifname "lo" accept; }}
 chain forward {{ type filter hook forward priority -6; policy drop; }}
}}
''',
    )


def release_lockdown():
    if LOCKED.exists():
        if table_exists(LOCKDOWN):
            command("nft", "delete", "table", "inet", LOCKDOWN)
        LOCKED.unlink()


def write_state(state):
    draft = STATE.with_suffix(".new")
    draft.write_text(json.dumps(state))
    draft.replace(STATE)


def owned_filter(domain, owner):
    rules = command("nft", "--stateless", "-j", "list", "table", domain, GUARD,
                    capture_output=True).stdout
    labels = [r["table"].get("comment") for r in json.loads(rules)["nftables"] if "table" in r]
    if not owner or labels != [owner]:
        raise RuntimeError(f"unrecognized {domain} guard table, keeping lockdown")
    return rules


def filter_fingerprint(owner):
    return hashlib.sha256(owned_filter("inet", owner) + owned_filter("netdev", owner)).hexdigest()


def resolver_fingerprints():
    return [hashlib.sha256(path.read_bytes()).hexdigest() for path in (RESOLVER, NSS)]


def matches_resolver(state):
    # A bind can still point at the original inode after an in-place write.
    # Also check the public paths in case the resolver symlink was retargeted.
    return (
        state.get("resolver_files") == resolver_fingerprints()
        and SYSTEM_RESOLVER.samefile(RESOLVER)
        and SYSTEM_NSS.samefile(NSS)
        and all(os.path.samefile(source, target) for source, target in state["binds"])
    )


def matches_running_profile(profile):
    if not STATE.exists() or not table_exists() or not Path(f"/sys/class/net/{TUN}").exists():
        return False
    state = json.loads(STATE.read_text())
    if (not state.get("ready") or state.get("profile") != profile.fingerprint()
            or not state.get("owner") or not table_exists(domain="netdev")
            or state.get("filter") != filter_fingerprint(state["owner"])):
        return False
    for address in profile.assigned:
        if not owned_routing(family(address), profile.worker_uid, address):
            return False
    return matches_resolver(state)


def label_resolver_copy(source, destination):
    # Bind mounts expose the source inode's label. Only the newly written
    # resolver and NSS copies should inherit their respective target labels.
    if not Path("/sys/fs/selinux/enforce").is_file():
        return
    target = destination.resolve(strict=True)
    command("chcon", f"--reference={target}", source)
    if os.getxattr(source, "security.selinux") != os.getxattr(target, "security.selinux"):
        raise RuntimeError("resolver copy has the wrong SELinux context")


def up(profile):
    if RUN.exists():
        if not matches_running_profile(profile):
            raise FileExistsError(
                "guard state differs from the profile; lockdown is retained until explicit restore"
            )
        release_lockdown()
        print("Keystone system IP guard resumed with its existing rules", flush=True)
        return
    command("ip", "link", "show", "dev", profile.interface, stdout=subprocess.DEVNULL)
    if Path(f"/sys/class/net/{TUN}").exists():
        raise FileExistsError(f"refusing to alter existing {TUN}")
    if table_exists() or table_exists(domain="netdev"):
        raise FileExistsError("existing Keystone system firewall table")
    for address in profile.assigned:
        if priorities(family(address)) & {UNDERLAY_RULE, PROTECTED_RULE}:
            raise ValueError("reserved routing priorities are already in use")
        routes = subprocess.run(
            ["ip", family(address), "-j", "route", "show", "table", str(TABLE)],
            capture_output=True,
            check=False,
        )
        if routes.returncode == 0 and json.loads(routes.stdout):
            raise ValueError("reserved routing table is already in use")
    target = SYSTEM_RESOLVER.resolve(strict=True)
    if not target.is_file():
        raise ValueError("resolv.conf must resolve to an existing regular file")
    RUN.mkdir(mode=0o700)
    # Write recovery state before any kernel changes. Failure after installing
    # the filter deliberately leaves protection in place until explicit restore.
    binds = [[str(RESOLVER), str(target)], [str(NSS), str(SYSTEM_NSS)]]
    caches = sorted({Path("/run/nscd").resolve(), Path("/var/run/nscd").resolve()})
    if any(cache.is_dir() for cache in caches):
        CACHE.mkdir()
        binds += [[str(CACHE), str(cache)] for cache in caches if cache.is_dir()]
    state = {"binds": binds, "uid": profile.worker_uid, "owner": secrets.token_hex(16),
             "assigned": list(map(str, profile.assigned)),
             "profile": profile.fingerprint(), "ready": False}
    write_state(state)
    RESOLVER.write_text("".join(f"nameserver {addr}\n" for addr in profile.resolvers))
    nss = SYSTEM_NSS.read_text()
    nss, count = re.subn(r"(?m)^hosts:[^\n]*", "hosts: files dns", nss)
    NSS.write_text(nss if count else nss + "\nhosts: files dns\n")
    # These are mounted over system-readable files. Keep the parent runtime
    # directory private so the control token remains accessible only to root.
    RESOLVER.chmod(0o644)
    NSS.chmod(0o644)
    label_resolver_copy(RESOLVER, target)
    label_resolver_copy(NSS, SYSTEM_NSS)
    state["resolver_files"] = resolver_fingerprints()
    if CACHE.is_dir():
        CACHE.chmod(0o755)
    command("nft", "-f", "-", input=profile.filter(state["owner"]), text=True)
    command(
        "ip", "tuntap", "add", "dev", TUN, "mode", "tun", "user", profile.worker_uid
    )
    command("ip", "link", "set", "dev", TUN, "mtu", 1280, "up")
    for address in profile.assigned:
        flag = family(address)
        extra = ["nodad"] if address.version == 6 else []
        command(
            "ip",
            flag,
            "addr",
            "add",
            f"{address}/{address.max_prefixlen}",
            "dev",
            TUN,
            *extra,
        )
        command(
            "ip",
            flag,
            "route",
            "add",
            "table",
            TABLE,
            "default",
            "dev",
            TUN,
            "src",
            address,
        )
        command(
            "ip",
            flag,
            "rule",
            "add",
            "pref",
            UNDERLAY_RULE,
            "uidrange",
            f"{profile.worker_uid}-{profile.worker_uid}",
            "lookup",
            "main",
        )
        command("ip", flag, "rule", "add", "pref", PROTECTED_RULE, "lookup", TABLE)
    for source, destination in binds:
        command("mount", "--bind", source, destination)
    if not all(owned_routing(family(address), profile.worker_uid, address) for address in profile.assigned):
        raise RuntimeError("installed routing state differs; lockdown is retained")
    if not matches_resolver(state):
        raise RuntimeError("installed resolver state differs; lockdown is retained")
    state["ready"] = True
    state["filter"] = filter_fingerprint(state["owner"])
    write_state(state)
    release_lockdown()
    print("Keystone system IP guard active", flush=True)


def restore():
    active = subprocess.run(
        ["systemctl", "is-active", "--quiet", "keystone-system-client.service",
         "keystone-system-guard.service", "keystone-system-lockdown.service"],
        check=False,
    )
    if active.returncode == 0:
        raise RuntimeError("stop the worker and both guard services before explicit restore")
    if active.returncode not in (3, 4):
        raise RuntimeError("could not verify that Keystone services are stopped")
    if not STATE.exists():
        release_lockdown()
        return
    arm()
    state = json.loads(STATE.read_text())
    # Older VM versions owned an inet table only. Leave unrelated netdev
    # tables alone when restoring an older installation.
    domains = ("inet", "netdev") if "owner" in state else ("inet",)
    present_tables = [d for d in domains if table_exists(domain=d)]
    if "owner" in state:
        for domain in present_tables:
            owned_filter(domain, state["owner"])
    addresses = {family(ip): ip for ip in map(ipaddress.ip_address, state.get("assigned", []))}
    for flag in ("-4", "-6"):
        if not owned_routing(flag, state["uid"], addresses.get(flag), partial=True):
            raise RuntimeError("conflicting reserved routing state; resolve it at the VM console before restore")
    for source, target in reversed(state["binds"]):
        if (
            Path(target).exists()
            and Path(source).exists()
            and os.path.samefile(target, source)
        ):
            command("umount", target)
    for flag in ["-4", "-6"]:
        present = priorities(flag)
        if PROTECTED_RULE in present:
            command("ip", flag, "rule", "del", "pref", PROTECTED_RULE, "lookup", TABLE)
        if UNDERLAY_RULE in present:
            command(
                "ip",
                flag,
                "rule",
                "del",
                "pref",
                UNDERLAY_RULE,
                "uidrange",
                f"{state['uid']}-{state['uid']}",
                "lookup",
                "main",
            )
        if priorities(flag) & {UNDERLAY_RULE, PROTECTED_RULE}:
            raise RuntimeError(
                "routing rules remain; leaving the protection filter in place"
            )
    if Path(f"/sys/class/net/{TUN}").exists():
        command("ip", "link", "del", "dev", TUN)
    if present_tables:
        batch = "".join(f"delete table {d} {GUARD}\n" for d in present_tables)
        command("nft", "-f", "-", text=True, input=batch)
    if any(table_exists(domain=d) for d in domains):
        raise RuntimeError("protection filter is still present")
    shutil.rmtree(RUN)
    release_lockdown()
    print("Keystone system guard released the original routes and resolver", flush=True)


def worker(profile, args):
    if os.geteuid() != profile.worker_uid:
        raise PermissionError("system worker must run under its own service account")
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    try:
        # TUNSETIFF attaches to the persistent descriptor created for this UID.
        fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH22x", TUN.encode(), 0x1001))
        os.dup2(fd, 0)
    finally:
        if fd != 0:
            os.close(fd)
    arguments = [
        str(args.binary),
        "ip-client",
        "--linux-system-scope",
        "--state-dir",
        str(args.state_dir),
        "--exit-id",
        profile.exit_id,
        "--control-port",
        str(args.control_port),
        *(value for ip in profile.assigned for value in ("--assigned", str(ip))),
        *(value for contact in profile.contacts for value in ("--contact", contact)),
    ]
    os.execv(args.binary, arguments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("arm", "up", "restore", "worker"))
    parser.add_argument(
        "--config", type=Path, default=Path("/etc/keystone/system-client.json")
    )
    parser.add_argument(
        "--binary", type=Path, default=Path("/usr/local/bin/keystone-node")
    )
    parser.add_argument(
        "--state-dir", type=Path, default=Path("/var/lib/keystone-tunnel")
    )
    parser.add_argument("--control-port", type=int, default=17891)
    args = parser.parse_args()
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    if args.action == "worker":
        worker(Profile.load(args.config), args)
        return
    owned_root()
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(LIFECYCLE_LOCK, flags, 0o600), "r+") as lifecycle:
        fcntl.flock(lifecycle, fcntl.LOCK_EX)
        if args.action == "restore":
            restore()
        else:
            arm()
            if args.action == "up":
                up(Profile.load(args.config))


if __name__ == "__main__":
    main()
