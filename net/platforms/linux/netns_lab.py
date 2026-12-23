#!/usr/bin/env python3
"""Rootless namespace acceptance test. Requires Linux, Python >=3.12, ip, nft, setpriv."""

import argparse
import concurrent.futures
import contextlib
import fcntl
import itertools
import json
import math
import os
import selectors
import signal
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

APP = ("192.0.2.1", "2001:db8:1::1")
GATEWAY = ("198.51.100.1", "2001:db8:2::1")
SERVICE = ("198.51.100.2", "2001:db8:2::2")
DNS = (
    bytes.fromhex("4b5301000001000000000000") + b"\x05probe\x04test\x00\x00\x01\x00\x01"
)
DNS_ANSWER = (
    DNS[:2]
    + bytes.fromhex("81800001000100000000")
    + DNS[12:]
    + bytes.fromhex("c00c00010001000000000004c0000209")
)
NAT64_SERVICE = "2001:db8:64::c633:6402"
PAYLOAD = bytes(range(256)) * 32


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def child_pids(parent, proc=Path("/proc")):
    """Direct children of all threads, including on kernels without PROC_CHILDREN."""
    tasks = proc / str(parent) / "task"
    if (tasks / str(parent) / "children").exists():
        for task in tasks.iterdir():
            try:
                children = (task / "children").read_text().split()
            except FileNotFoundError:  # Thread exited during enumeration.
                continue
            yield from map(int, children)
        return

    # /proc/PID/stat uses the thread group ID for PPID. The command field
    # can contain spaces, closing parentheses, newlines and non-UTF-8 bytes.
    for path in proc.iterdir():
        if not path.name.isdecimal():
            continue
        try:
            fields = (path / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if int(fields[1]) == parent:
            yield int(path.name)


def current_ns():
    return os.open("/proc/self/ns/net", os.O_RDONLY)


def make_namespace():
    original = current_ns()
    try:
        os.unshare(os.CLONE_NEWNET)
        run("ip", "link", "set", "lo", "up")
        return current_ns()
    finally:
        os.setns(original, os.CLONE_NEWNET)
        os.close(original)


@contextlib.contextmanager
def inside(ns):
    original = current_ns()
    try:
        os.setns(ns, os.CLONE_NEWNET)
        yield
    finally:
        os.setns(original, os.CLONE_NEWNET)
        os.close(original)


def tun():
    # IFF_TUN | IFF_NO_PI. The last close deletes the nonpersistent interface.
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH22x", b"ks0", 0x1001))
    run("ip", "link", "set", "ks0", "mtu", "1280", "up")
    return fd


def wait_ready(proc, line):
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stderr, selectors.EVENT_READ)
        if not selector.select(12):
            raise TimeoutError(f"waiting for {line}")
        observed = proc.stderr.readline().strip()
        if observed != line:
            raise RuntimeError(f"expected {line}, got {observed!r}")


def service(ipv4_only):
    # The source observed here proves the gateway performed SNAT on the test-only link.
    with selectors.DefaultSelector() as sel, contextlib.ExitStack() as stack:
        for index, family in enumerate((socket.AF_INET, socket.AF_INET6)):
            if ipv4_only and index == 1:
                continue
            for typ, port in [(socket.SOCK_STREAM, 8080), (socket.SOCK_DGRAM, 53), (socket.SOCK_DGRAM, 8080)]:
                sock = stack.enter_context(socket.socket(family, typ))
                sock.bind((SERVICE[index], port))
                if typ == socket.SOCK_STREAM:
                    sock.listen(4)
                sel.register(sock, selectors.EVENT_READ, (index, port))
        print("SERVICE READY", file=sys.stderr, flush=True)
        while True:
            for key, _ in sel.select(10):
                index, port = key.data
                if port == 53:
                    data, addr = key.fileobj.recvfrom(1024)
                    assert data[2:] == DNS[2:] and addr[0] == GATEWAY[index], (
                        data,
                        addr,
                    )
                    key.fileobj.sendto(data[:2] + DNS_ANSWER[2:], addr)
                elif key.fileobj.type == socket.SOCK_DGRAM:
                    data, addr = key.fileobj.recvfrom(1024)
                    assert addr[0] == GATEWAY[index] and len(data) == 960
                    key.fileobj.sendto(data, addr)
                else:
                    conn, addr = key.fileobj.accept()
                    with conn:
                        conn.settimeout(4)
                        assert addr[0] == GATEWAY[index], addr
                        request = read_exact(conn, len(PAYLOAD))
                        assert request == PAYLOAD
                        conn.sendall(request[::-1])


def read_exact(sock, size):
    parts = bytearray()
    while len(parts) < size:
        chunk = sock.recv(size - len(parts))
        if not chunk:
            raise EOFError("short TCP response")
        parts.extend(chunk)
    return bytes(parts)


def probe(nat64=False, verbose=True):
    for index, family in enumerate((socket.AF_INET, socket.AF_INET6)):
        if nat64 and index == 0:
            continue
        target = NAT64_SERVICE if nat64 else SERVICE[index]
        with socket.socket(family) as sock:
            sock.settimeout(4)
            sock.connect((target, 8080))
            sock.sendall(PAYLOAD)
            assert read_exact(sock, len(PAYLOAD)) == PAYLOAD[::-1]
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.connect((target, 53))
            sock.send(DNS)
            assert sock.recv(512) == DNS_ANSWER
        if verbose:
            print(
                f"{family.name}: TCP 8192 B and DNS A response OK; service saw {GATEWAY[0 if nat64 else index]}"
            )


def measure():
    # A bulk TCP transfer runs while ordinary UDP DNS requests sample the same service.
    started = threading.Event()
    stop = threading.Event()

    def bulk():
        count = 0
        then = time.monotonic()
        while not stop.is_set() or count == 0:
            with socket.create_connection((SERVICE[0], 8080), timeout=4) as sock:
                sock.sendall(PAYLOAD)
                started.set()
                assert read_exact(sock, len(PAYLOAD)) == PAYLOAD[::-1]
            count += 1
        return count * 2 * len(PAYLOAD), time.monotonic() - then

    durations = []
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(bulk)
        try:
            if not started.wait(5):
                raise TimeoutError("bulk worker failed to start")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((SERVICE[0], 53))
                sock.settimeout(0.5)
                for i in range(64):
                    # Bind responses to the query; ignore any late reply from an older sample.
                    ident = i.to_bytes(2, "big")
                    sent = time.monotonic()
                    sock.send(ident + DNS[2:])
                    try:
                        while time.monotonic() - sent < 0.5:
                            response = sock.recv(512)
                            if response == ident + DNS_ANSWER[2:]:
                                durations.append((time.monotonic() - sent) * 1000)
                                break
                    except TimeoutError:
                        pass
        finally:
            stop.set()
        byte_count, elapsed = future.result()
    assert len(durations) >= 2
    ordered = sorted(durations)

    def pct(fraction):
        return round(ordered[math.ceil(fraction * len(ordered)) - 1], 3)

    # Eight small bursts with at most eight datagrams in flight. Validate the
    # whole echo and count each sequence once, including a deadline in lost bursts.
    udp_start = time.monotonic()
    udp_received = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((SERVICE[0], 8080))
        for burst in range(8):
            packets = {i.to_bytes(2, "big") + PAYLOAD[:958] for i in range(8 * burst, 8 * burst + 8)}
            for payload in sorted(packets):
                sock.send(payload)
            deadline = time.monotonic() + 0.5
            while packets and (left := deadline - time.monotonic()) > 0:
                sock.settimeout(left)
                try:
                    reply = sock.recv(1024)
                except TimeoutError:
                    break
                if reply in packets:
                    packets.remove(reply)
                    udp_received += 1
    udp_seconds = time.monotonic() - udp_start
    print(
        json.dumps(
            {
                "samples": 64,
                "dns_lost": 64 - len(durations),
                "p50_ms": pct(0.5),
                "p95_ms": pct(0.95),
                "p99_ms": pct(0.99),
                "mean_abs_successive_delta_ms": round(
                    statistics.mean(
                        abs(a - b) for a, b in itertools.pairwise(durations)
                    ),
                    3,
                ),
                "udp_echoes_received": udp_received,
                "udp_echoes_sent": 64,
                "udp_verified_return_Mbit_s": round(udp_received * 960 * 8 / udp_seconds / 1e6, 3),
                "tcp_payload_bytes_both_directions": byte_count,
                "transfer_seconds": round(elapsed, 4),
                "tcp_goodput_Mbit_s": round(byte_count * 8 / elapsed / 1e6, 3),
            }
        )
    )


@contextlib.contextmanager
def translator(binary):
    # This helper is called inside the disposable gateway namespace.
    with tempfile.TemporaryDirectory() as tmp:
        conf = Path(tmp, "tayga.conf")
        conf.write_text(
            "tun-device nat64\nipv4-addr 192.0.2.254\nipv6-addr 2001:db8:3::fe\n"
            "prefix 2001:db8:64::/96\nmap 192.0.2.3 2001:db8:1::1\n"
        )
        run(str(binary), "--config", str(conf), "--mktun")
        run("ip", "link", "set", "nat64", "up")
        run("ip", "route", "add", "192.0.2.3/32", "dev", "nat64")
        run("ip", "-6", "route", "add", NAT64_SERVICE, "dev", "nat64")
        run("ip", "addr", "add", "192.0.2.253/32", "dev", "nat64")
        run("ip", "-6", "addr", "add", "2001:db8:3::1/128", "dev", "nat64", "nodad")
        run(
            "nft",
            "-f",
            "-",
            text=True,
            input="""
add rule inet lab forward iifname "ks0" oifname "nat64" ip6 saddr 2001:db8:1::1 ip6 daddr 2001:db8:64::c633:6402 meta l4proto { tcp, udp } accept
add rule inet lab forward iifname "nat64" oifname "egress" ip saddr 192.0.2.3 ip daddr 198.51.100.2 tcp dport 8080 accept
add rule inet lab forward iifname "nat64" oifname "egress" ip saddr 192.0.2.3 ip daddr 198.51.100.2 udp dport 53 accept
add rule inet lab forward iifname "egress" oifname "nat64" ct state established accept
add rule inet lab forward iifname "nat64" oifname "ks0" ip6 daddr 2001:db8:1::1 ct state established accept
""",
        )
        proc = subprocess.Popen(
            [str(binary), "--config", str(conf), "--nodetach"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            yield
        finally:
            proc.terminate()
            proc.wait()


def check_alternate_link(app, endpoint, ipv6_only, stack):
    # This link is reachable before filtering. Keep connected sockets open so
    # the test also detects an overbroad conntrack exemption in the output chain.
    with inside(app):
        run("ip", "link", "add", "other0", "type", "veth", "peer", "name", "other1")
        run(
            "ip", "link", "set", "other1", "netns", f"/proc/{os.getpid()}/fd/{endpoint}"
        )
        run("ip", "link", "set", "other0", "up")
    with inside(endpoint):
        run("ip", "link", "set", "other1", "up")
    pairs = []
    for family, src, dst, prefix in [
        (socket.AF_INET, "192.0.2.9", "192.0.2.10", "/30"),
        (socket.AF_INET6, "2001:db8:4::1", "2001:db8:4::2", "/64"),
    ]:
        if ipv6_only and family == socket.AF_INET:
            continue
        extra = ["nodad"] if family == socket.AF_INET6 else []
        with inside(endpoint):
            run("ip", "addr", "add", dst + prefix, "dev", "other1", *extra)
            server = stack.enter_context(socket.socket(family, socket.SOCK_DGRAM))
            server.bind((dst, 53))
            server.settimeout(1)
        with inside(app):
            run("ip", "addr", "add", src + prefix, "dev", "other0", *extra)
            client = stack.enter_context(socket.socket(family, socket.SOCK_DGRAM))
            client.connect((dst, 53))
            client.settimeout(1)
        client.send(DNS)
        data, address = server.recvfrom(512)
        assert data == DNS
        server.sendto(DNS_ANSWER, address)
        assert client.recv(512) == DNS_ANSWER
        server.settimeout(0.15)
        pairs.append((client, server))
    return pairs


def check_filter(pairs):
    for client, server in pairs:
        try:
            client.send(DNS)
        except PermissionError:
            pass  # Linux can report an nft output drop directly to the sender.
        try:
            server.recv(512)
        except TimeoutError:
            continue
        raise RuntimeError("DNS escaped over an established alternate link")


def lab(binary, direct, tls, v6_underlay, benchmark, impaired, tayga, soak, stack):
    nat64 = tayga is not None
    # This guard also applies if someone invokes the private child entry point manually.
    os.unshare(os.CLONE_NEWNET)
    # Some kernels also instantiate dormant GRE fallback devices in each new namespace.
    assert not subprocess.check_output(["ip", "route", "show", "default"]).strip()
    run("ip", "link", "set", "lo", "up")
    if v6_underlay:
        run("ip", "-4", "addr", "flush", "dev", "lo")
        assert not subprocess.check_output(["ip", "-o", "-4", "addr"]).strip()
    app, gateway, svc = (make_namespace() for _ in range(3))
    alternate = make_namespace()
    stack.callback(os.close, alternate)
    pairs = check_alternate_link(app, alternate, nat64, stack)
    with inside(app):
        app_tun = tun()
        for i, flag in enumerate(["-4", "-6"]):
            if nat64 and i == 0:
                continue
            extra = ["nodad"] if i else []
            run("ip", flag, "addr", "add", APP[i], "dev", "ks0", *extra)
            run(
                "ip",
                flag,
                "route",
                "add",
                NAT64_SERVICE if nat64 else SERVICE[i],
                "dev",
                "ks0",
                "src",
                APP[i],
            )
        # Exercise the shipped filter, confined to the app namespace. The underlay
        # and gateway use different namespaces and require no mark exemption here.
        run("nft", "-f", str(Path(__file__).with_name("killswitch.nft")))
    check_filter(pairs)
    with inside(gateway):
        gateway_tun = tun()
        run("ip", "link", "add", "egress", "type", "veth", "peer", "name", "service")
        run("ip", "link", "set", "service", "netns", f"/proc/{os.getpid()}/fd/{svc}")
        run("ip", "link", "set", "egress", "up")
        for i, (flag, mask) in enumerate([("-4", "/30"), ("-6", "/64")]):
            extra = ["nodad"] if i else []
            run("ip", flag, "addr", "add", GATEWAY[i] + mask, "dev", "egress", *extra)
            run("ip", flag, "route", "add", APP[i], "dev", "ks0")
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
        Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("1")
        run(
            "nft",
            "-f",
            "-",
            text=True,
            input="""
table inet lab {
    chain forward {
        type filter hook forward priority filter; policy drop;
        iifname "ks0" oifname "egress" ip saddr 192.0.2.1 ip daddr 198.51.100.2 tcp dport 8080 accept
        iifname "ks0" oifname "egress" ip6 saddr 2001:db8:1::1 ip6 daddr 2001:db8:2::2 tcp dport 8080 accept
        iifname "ks0" oifname "egress" ip saddr 192.0.2.1 ip daddr 198.51.100.2 udp dport { 53, 8080 } accept
        iifname "ks0" oifname "egress" ip6 saddr 2001:db8:1::1 ip6 daddr 2001:db8:2::2 udp dport { 53, 8080 } accept
        iifname "egress" oifname "ks0" ct state established accept
    }
    chain post {
        type nat hook postrouting priority srcnat;
        oifname "egress" masquerade
    }
}
""",
        )
        if nat64:
            stack.enter_context(translator(tayga))
    with inside(svc):
        run("ip", "link", "set", "service", "up")
        run("ip", "addr", "add", SERVICE[0] + "/30", "dev", "service")
        if not nat64:
            run(
                "ip", "-6", "addr", "add", SERVICE[1] + "/64", "dev", "service", "nodad"
            )
        server = subprocess.Popen(
            [
                sys.executable,
                __file__,
                "--service",
                *(["--ipv4-service"] if nat64 else []),
            ],
            stderr=subprocess.PIPE,
            text=True,
        )
    try:
        wait_ready(server, "SERVICE READY")
        flags = [
            flag
            for flag, enabled in [
                ("--direct", direct),
                ("--tls", tls),
                ("--v6-underlay", v6_underlay),
                ("--nat64", nat64),
            ]
            if enabled
        ]
        flags.append(f"--lifetime={120 + soak}")

        worker = subprocess.Popen(
            [
                "prlimit",
                "--as=1073741824:1073741824",
                "--",
                "setpriv",
                "--bounding-set=-all",
                "--inh-caps=-all",
                "--ambient-caps=-all",
                "--no-new-privs",
                str(binary),
                *flags,
            ],
            stdin=app_tun,
            stdout=gateway_tun,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "TOKIO_WORKER_THREADS": "2"},
        )
        try:
            wait_ready(worker, "TUN READY")
            for line in Path(f"/proc/{worker.pid}/status").read_text().splitlines():
                if line.startswith(("CapEff:", "CapBnd:")):
                    assert int(line.split()[1], 16) == 0, line
            with inside(app):
                before = json.loads(
                    subprocess.check_output(["ip", "-j", "-s", "link", "show", "ks0"])
                )[0]["stats64"]
                probe(nat64)
            if impaired:
                run(
                    "tc",
                    "qdisc",
                    "replace",
                    "dev",
                    "lo",
                    "root",
                    "netem",
                    "delay",
                    "2ms",
                    "loss",
                    "random",
                    "1%",
                    "seed",
                    "27",
                )
            with inside(app):
                if benchmark:
                    measure()
                if soak:
                    end = time.monotonic() + soak
                    samples = []
                    while time.monotonic() < end:
                        probe(nat64, verbose=False)
                        status = (
                            Path(f"/proc/{worker.pid}/status").read_text().splitlines()
                        )
                        rss = int(
                            next(
                                line for line in status if line.startswith("VmRSS:")
                            ).split()[1]
                        )
                        samples.append(rss)
                        if rss > 128 * 1024:
                            raise RuntimeError(f"RSS exceeded 128 MiB: {rss} KiB")
                        time.sleep(min(2, max(0, end - time.monotonic())))
                    print(
                        f"{soak}s soak: {len(samples)} probe sets; RSS KiB first/min/max/last",
                        [samples[0], min(samples), max(samples), samples[-1]],
                        flush=True,
                    )
                after = json.loads(
                    subprocess.check_output(["ip", "-j", "-s", "link", "show", "ks0"])
                )[0]["stats64"]
                print(
                    "App TUN bytes:",
                    {d: after[d]["bytes"] - before[d]["bytes"] for d in ("rx", "tx")},
                )
            if impaired:
                run("tc", "-s", "qdisc", "show", "dev", "lo")
            worker.send_signal(signal.SIGINT)
            if worker.wait(5):
                raise RuntimeError(worker.stderr.read())
            print(worker.stderr.read().strip())
            check_filter(pairs)
            print(
                "Established alternate DNS sockets blocked before and after worker stop"
            )
            with (
                inside(app),
                socket.socket(
                    socket.AF_INET6 if nat64 else socket.AF_INET, socket.SOCK_DGRAM
                ) as sock,
            ):
                sock.settimeout(0.35)
                sock.sendto(DNS, (NAT64_SERVICE if nat64 else SERVICE[0], 53))
                try:
                    sock.recv(512)
                except TimeoutError:
                    print("Worker stopped: no DNS response on the protected route")
                else:
                    raise RuntimeError("unexpected path after worker shutdown")
        finally:
            if worker.poll() is None:
                worker.kill()
            worker.wait()
    finally:
        server.terminate()
        server.wait()
        for fd in [app_tun, gateway_tun, app, gateway, svc]:
            os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "target/debug/examples/tun_lab",
    )
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--direct",
        action="store_true",
        help="use a direct KNP link to the same pinned gateway",
    )
    parser.add_argument(
        "--tls", action="store_true", help="use TLS/TCP on all KNP links"
    )
    parser.add_argument(
        "--v6-underlay",
        action="store_true",
        help="remove IPv4 addresses from the isolated underlay",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="measure 64 DNS transactions during verified bulk TCP",
    )
    parser.add_argument(
        "--netem",
        action="store_true",
        help="measure under 2 ms delay and 1% seeded outer-packet loss on the private underlay",
    )
    parser.add_argument(
        "--soak-seconds",
        type=int,
        default=0,
        help="repeat TCP and DNS for this duration with a 128 MiB sampled RSS ceiling",
    )
    parser.add_argument(
        "--tayga",
        type=Path,
        help="run an IPv6-only service route to an IPv4-only socket via this TAYGA executable",
    )
    parser.add_argument("--ipv4-service", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 <= args.soak_seconds <= 86400:
        parser.error("soak duration must be in [0,86400]")
    if args.netem and not args.benchmark:
        parser.error("--netem requires --benchmark")
    if args.tayga and args.benchmark:
        parser.error("--benchmark measures a native dual-stack service")

    if args.service:
        service(args.ipv4_service)
    elif args.isolated:
        with contextlib.ExitStack() as stack:
            lab(
                args.binary,
                args.direct,
                args.tls,
                args.v6_underlay,
                args.benchmark,
                args.netem,
                args.tayga,
                args.soak_seconds,
                stack,
            )
    else:
        if not args.binary.is_file():
            parser.error("build the tun_lab Cargo example first")
        os.execvp(
            "unshare",
            [
                "unshare",
                "--user",
                "--map-root-user",
                sys.executable,
                __file__,
                "--isolated",
                *sys.argv[1:],
            ],
        )
