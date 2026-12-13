#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check KNP over a simulated existing VPN with a usable direct route.

unshare -Urn python3 -B vpn_underlay_lab.py --binary PATH --output NEW.json

Two real TUN devices exchange plain packets between private namespaces to
model a VPN. The regular workers, KNP handshakes and application are real.
"""

import argparse
import contextlib
import fcntl
import json
import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import client_gui_lab
import participant
import vpn_underlay
from full_ip_lab import (ASSIGNED, ECHO_PORT, OUTER, SERVICE4, SERVICE6, UNDERLAY,
                         can_exchange, payload_exchange, process_pid, udp_roundtrip, wait_for)
from ip_client import stop
from netns_lab import inside, run
from participant_graph_lab import digest, require_isolation


HERE = Path(__file__).resolve().parent
DEVICE = "knpvpn0"


class UnexpectedRoute(RuntimeError):
    """Include anonymous transport counts even on a failed assertion."""


def tunnel(stack, address):
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    stack.callback(os.close, fd)
    # IFF_TUN | IFF_NO_PI. These devices disappear when the shuttle closes.
    fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH22x", DEVICE.encode(), 0x1001))
    run("ip", "address", "add", address + "/30", "dev", DEVICE)
    run("ip", "link", "set", DEVICE, "up")
    return fd


def shuttle(client, remote, done):
    paths = {client: remote, remote: client}
    packets = {client: 0, remote: 0}
    while not done.is_set():
        for fd in select.select(list(paths), [], [], 0.1)[0]:
            data = os.read(fd, 65535)
            if not data or os.write(paths[fd], data) != len(data):
                raise RuntimeError("incomplete test tunnel packet")
            packets[fd] += 1
    return packets[client], packets[remote]


def counters():
    rows = json.loads(subprocess.check_output(
        ["nft", "-j", "list", "chain", "inet", "vpn_fixture", "out"]))["nftables"]
    result = {}
    for row in rows:
        if rule := row.get("rule"):
            result[rule["comment"]] = next(item["counter"]["packets"]
                                           for item in rule["expr"] if "counter" in item)
    return result


class Fixture:
    def __init__(self, gateway, details):
        self.gateway = gateway
        self.details = details
        port = details["tls_tcp_addr"].rsplit(":", 1)[1]
        self.contact = f"KNPPEER1|{details['node_id']}|{UNDERLAY}|{port}"
        self.stack = contextlib.ExitStack()
        self.key = None
        self.transfer = None
        self.assignment = 0

    def direct(self, *, force=False):
        # Confirm delivery to the same destination over under0. If the second
        # VPN takes precedence, explicitly select under0 for this control only.
        before = counters()["direct"]
        with inside(self.gateway):
            sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with sink, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            sink.bind((UNDERLAY, 0))
            sink.settimeout(2)
            if force:
                client.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"under0")
            client.sendto(b"fixture", sink.getsockname())
            if sink.recvfrom(64)[0] != b"fixture" or counters()["direct"] != before + 1:
                raise RuntimeError("direct route control failed")

    def reconnect(self, *, reuse_address=False, prefer_vpn=True):
        if self.transfer is not None:
            raise RuntimeError("tunnel already running")
        with contextlib.ExitStack() as stack:
            # The two workloads have independent assignments. Reusing the
            # address also exposes kernel replies to the preceding TCP session.
            if not reuse_address or not self.assignment:
                self.assignment += 1
            base = f"10.77.{90 + self.assignment}"
            client = tunnel(stack, base + ".1")
            with inside(self.gateway):
                remote = tunnel(stack, base + ".2")
            run("ip", "route", "add", UNDERLAY + "/32", "dev", DEVICE,
                "metric", "50" if prefer_vpn else "200")
            route = json.loads(subprocess.check_output(["ip", "-j", "route", "get", UNDERLAY]))
            if route[0]["dev"] != (DEVICE if prefer_vpn else "under0"):
                raise RuntimeError("unexpected test route preference")
            key = vpn_underlay.detect(required=True)
            if key == self.key or not vpn_underlay.alive(key):
                raise RuntimeError("expected a fresh active tunnel")
            self.key = key
            self.direct(force=prefer_vpn)
            self.before = counters()
            pool = stack.enter_context(ThreadPoolExecutor(1))
            self.done = threading.Event()
            self.transfer = pool.submit(shuttle, client, remote, self.done)
            stack.callback(self.done.set)
            self.stack = stack.pop_all()

    def counts(self):
        return {key: value - self.before[key] for key, value in counters().items()}

    def drop(self):
        if self.transfer is not None:
            try:
                self.before_drop = self.counts()
            finally:
                self.stack.close()
            self.packets = self.transfer.result()
            self.transfer = None
            if vpn_underlay.alive(self.key):
                raise RuntimeError("VPN still active after removing TUNs")

    def verify(self):
        if self.transfer is not None:
            raise RuntimeError("drop the tunnel before verification")
        counts = self.counts()
        counts.update(tun_out=self.packets[0], tun_in=self.packets[1],
                      direct_after_loss=counts["direct"] - self.before_drop["direct"])
        self.direct()
        if counts["direct"] or min(self.packets) <= 0 or not (counts["udp"] or counts["tcp"]):
            raise UnexpectedRoute(counts)
        return counts


@contextlib.contextmanager
def network(binary, work, pin):
    """Provide one isolated gateway, profile details and a disposable VPN for UI tests."""
    require_isolation()
    run("ip", "link", "set", "lo", "up")
    with client_gui_lab.network(binary, work, pin) as (details, worker), contextlib.ExitStack() as stack:
        gateway = os.open(f"/proc/{worker.pid}/ns/net", os.O_RDONLY)
        stack.callback(os.close, gateway)
        run("ip", "route", "add", UNDERLAY + "/32", "dev", "under0", "src", OUTER, "metric", "100")
        # No packet is dropped or redirected by this instrumentation.
        run("nft", "-f", "-", input=f"""table inet vpn_fixture {{
 chain out {{
  type filter hook output priority filter; policy accept;
  ip daddr {UNDERLAY} oifname "under0" counter comment "direct"
  ip daddr {UNDERLAY} oifname "under0" tcp flags & rst == rst counter comment "direct_rst"
  ip daddr {UNDERLAY} oifname "under0" tcp flags & syn == syn counter comment "direct_syn"
  ip daddr {UNDERLAY} oifname "under0" meta l4proto udp counter comment "direct_udp"
  ip daddr {UNDERLAY} oifname "{DEVICE}" meta l4proto tcp counter comment "tcp"
  ip daddr {UNDERLAY} oifname "{DEVICE}" tcp flags & rst == rst counter comment "tun_rst"
  ip daddr {UNDERLAY} oifname "{DEVICE}" tcp flags & syn == syn counter comment "tun_syn"
  ip daddr {UNDERLAY} oifname "{DEVICE}" meta l4proto udp counter comment "udp"
 }}
}}""", text=True)
        vpn = Fixture(gateway, details)
        stack.callback(vpn.drop)
        vpn.reconnect()
        yield vpn


def personal(binary, device, vpn):
    cancel, connected = threading.Event(), threading.Event()

    def deliver(state, count):
        if (state, count) == ("connected", 1):
            connected.set()

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(participant.run, binary, device, vpn.contact,
                             cancel, deliver, vpn=vpn.key)
        try:
            wait_for(lambda: connected.is_set() or future.done(), 20)
            if not connected.is_set():
                future.result()
                raise RuntimeError("personal contact never connected")
            vpn.drop()
            try:
                future.result(timeout=8)
            except vpn_underlay.Unavailable:
                counts = vpn.verify()
                if not counts["tcp"]:
                    raise RuntimeError("missing pinned TLS connection")
                return counts
            raise RuntimeError("personal participant did not report VPN loss")
        finally:
            cancel.set()


def application(work):
    """Ordinary TCP and UDP calls inside the profile's application scope."""
    if {name for _, name in socket.if_nameindex()} != {"lo", "ks0"}:
        raise RuntimeError("expected isolated application scope")
    wait_for(lambda: can_exchange(SERVICE4))
    for host in (SERVICE4, SERVICE6):
        with socket.create_connection((host, ECHO_PORT), timeout=5) as conn:
            payload_exchange(conn, 1, 128)
        udp_roundtrip(host)
    (work / "ready").touch()
    wait_for(lambda: (work / "cut").exists())
    for host in (SERVICE4, SERVICE6):
        if can_exchange(host):
            raise RuntimeError("TCP continued after the VPN disappeared")
        try:
            udp_roundtrip(host, deadline=0.8)
        except OSError:
            continue
        raise RuntimeError("UDP continued after the VPN disappeared")
    (work / "blocked").touch()


def scoped(binary, work, device, vpn, transport, *, split_route=False):
    launched = [sys.executable, "-B", HERE / "ip_client.py"]
    profile = work / "application.json"
    pin = vpn.details["node_id"]
    quic = vpn.details["quic_addr"] if transport == "quic" else "-"
    tls = vpn.details["tls_tcp_addr"] if transport != "quic" else "-"
    with contextlib.ExitStack() as stack:
        if transport == "fallback":
            with inside(vpn.gateway):
                sink = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                sink.bind((UNDERLAY, 0))
                quic = f"{UNDERLAY}:{sink.getsockname()[1]}"
        run(*launched, "--save-profile", profile, "--state-dir", device, "--exit-id", pin,
            "--contact", f"{pin}@{quic},{tls}", "--assigned", ASSIGNED[0],
            "--assigned", ASSIGNED[1], "--dns", SERVICE4)
        args = [*launched, "--binary", binary, "--profile", profile, "--require-vpn", "--"]
        if split_route:
            # The replacement TUN is up and reachable, but a kernel-generated
            # reset for the previous TCP session would use the direct link.
            denied = subprocess.run([*args, "/usr/bin/true"], capture_output=True, timeout=8)
            if denied.returncode != 2 or b"route to every contact" not in denied.stderr:
                raise RuntimeError("application accepted a split route")
            denied = subprocess.run([binary, "join", "--state-dir", device, "--vpn-interface", vpn.key,
                                     "--contact", f"{pin}@-,{vpn.details['tls_tcp_addr']}"],
                                    capture_output=True, timeout=8)
            if not denied.returncode or b"outside the selected VPN" not in denied.stderr:
                raise RuntimeError("worker accepted a split route")
            if any(vpn.counts().values()):
                raise RuntimeError("the refused launch sent traffic")
            # Only the isolated VPN fixture changes routes.
            run("ip", "route", "add", UNDERLAY + "/32", "dev", DEVICE, "metric", "50")
        app = ("import sys\nfrom pathlib import Path\nfrom vpn_underlay_lab import application\n"
               "application(Path(sys.argv[1]))")
        launcher = subprocess.Popen([*args, sys.executable, "-B", "-c", app, work],
                                    cwd=HERE, stdout=subprocess.DEVNULL)
        stack.callback(stop, launcher)
        wait_for(lambda: (work / "ready").exists() or launcher.poll() is not None, 45)
        if not (work / "ready").exists() or not process_pid(launcher.pid):
            raise RuntimeError("missing application echoes")
        vpn.drop()
        wait_for(lambda: process_pid(launcher.pid) is None, 8)
        (work / "cut").touch()
        if launcher.wait(timeout=12) != 0 or not (work / "blocked").exists():
            raise RuntimeError("scope did not remain isolated")
        counts = vpn.verify()
        if (bool(counts["udp"]) != (transport != "tls")
                or bool(counts["tun_syn"]) != (transport != "quic")
                or (transport == "quic" and counts["tcp"] != counts["tun_rst"])):
            raise RuntimeError("unexpected KNP transports")
        rejected = subprocess.run([*args, "/usr/bin/true"], capture_output=True, timeout=8)
        if rejected.returncode != 2 or b"active TUN" not in rejected.stderr:
            raise RuntimeError("missing VPN accepted at launch")
        return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--transport", choices=("quic", "tls", "fallback"), default="quic")
    parser.add_argument("--reuse-address", action="store_true",
                        help="reassign the previous address and count late kernel replies before relaunch")
    parser.add_argument("--split-route", action="store_true",
                        help="require refusal until the provider routes the destination over the new VPN")
    args = parser.parse_args()
    try:
        require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    binary = args.binary.absolute()
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    modules = ("app_profile.py", "client_gui_lab.py", "full_ip_lab.py", "internet_fixture.py",
               "ip_client.py", "ip_gateway.py", "netns_lab.py", "participant.py",
               "participant_graph_lab.py", "vpn_underlay.py")
    result = {"version": 1, "worker_sha256": digest(binary), "script_sha256": digest(Path(__file__)),
              "module_sha256": {name: digest(HERE / name) for name in modules},
              "initial_route_on_reconnect": "direct" if args.split_route else "vpn",
              "transport": args.transport, "reused_address": args.reuse_address, "passed": False}
    with args.output.open("x") as output:
        try:
            with tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                device = work / "device"
                participant._enroll(binary, device, None, None, None)
                pin = participant._registered(device)["node"]
                with network(binary, work, pin) as vpn:
                    result["personal"] = personal(binary, device, vpn)
                    original = vpn.key
                    vpn.reconnect(reuse_address=args.reuse_address, prefer_vpn=not args.split_route)
                    if vpn_underlay.alive(original):
                        raise RuntimeError("replacement device retained the original selector")
                    if args.reuse_address:
                        # The previous KNP client is gone, and the next one has
                        # not started yet. Keep these packets in the strict total.
                        time.sleep(3)
                        result["before_relaunch"] = vpn.counts()
                    try:
                        result["application"] = scoped(binary, work, device, vpn, args.transport,
                                                       split_route=args.split_route)
                        if args.split_route:
                            result["split_route_rejected_before_launch"] = True
                    finally:
                        if args.reuse_address and vpn.transfer is None:
                            result["before_second_loss"] = vpn.before_drop
            unchanged = (digest(binary) == result["worker_sha256"]
                         and digest(Path(__file__)) == result["script_sha256"]
                         and all(digest(HERE / k) == v for k, v in result["module_sha256"].items()))
            result.update(dual_stack_tcp_udp=True, blocked_after_loss=True,
                          missing_vpn_rejected=True, passed=unchanged)
        except UnexpectedRoute as error:
            result["unexpected_route"] = error.args[0]
            raise SystemExit("unexpected transport counters, see the result file") from None
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("VPN comparison failed")
    print("Verified pinned participation, scoped dual-stack echoes and isolation after VPN loss.")


if __name__ == "__main__":
    main()
