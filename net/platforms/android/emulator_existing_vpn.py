#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
r"""Check KNP over an independent VPN on a fresh isolated AOSP API 35 emulator.

Run on Linux with KVM, unprivileged user namespaces, /dev/net/tun, ip, ss,
Python 3.12+, JDK 17 and an API 35 AOSP x86_64 SDK. Use a disposable build
of the ordinary client without a prepackaged peer. The fixture is a separate
test-only APK. From net/platforms/android with ANDROID_HOME and JAVA_HOME set:

    bash vpn_fixture/build.sh "$LAB/test-vpn"
    python3 -B emulator_existing_vpn.py --binary "$WORKER" --apk "$APK" \
        --vpn-apk "$LAB/test-vpn/fixture.apk" --evidence "$LAB/test-vpn-run" --remember

Omit --remember for the v18 approval dialog. Both output directories must be new.
No external traffic or host routes are needed.
The direct controls count accepted connections without reading data.
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_nearby import AVD, IMAGE, command, make_avd, require, wait
from emulator_internet import APP, Emulator
from netns_lab import inside, make_namespace, tun

VPN = "org.keystone.testvpn"
CLIENT, PEER = "10.77.42.1", "10.77.42.2"
OFF_ROUTE = "10.77.42.3"
PORT = 45718
ENDPOINT = f"{PEER}:{PORT}"
ADB_PORT, SERIAL = "5233", "emulator-5594"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def isolated():
    require(os.getpid() == 1 and os.geteuid() == 0 and
            os.readlink("/proc/self/ns/net") != os.environ["KNP_OUTER_NETNS"],
            "requires a new user, process and network namespace")
    require([i["ifname"] for i in json.loads(command("ip", "-j", "link"))] == ["lo"],
            "expected loopback only")
    for family in ("-4", "-6"):
        require(not command("ip", family, "route", "show", "default"), "unexpected default route")


@contextlib.contextmanager
def guest_device(args):
    make_avd()
    adb = [str(args.sdk / "platform-tools/adb"), "-P", ADB_PORT]
    guest = Emulator(adb + ["-s", SERIAL])
    command(*adb, "--one-device", SERIAL, "start-server")
    with (Path.home() / "boot.log").open("x") as log:
        proc = subprocess.Popen(["nice", "-n", "10", args.sdk / "emulator/emulator", "-avd", AVD,
                                 "-port", SERIAL.split("-")[1], "-no-window", "-no-audio",
                                 "-no-snapshot", "-no-boot-anim", "-no-metrics", "-gpu", "off",
                                 "-feature", "-Vulkan", "-no-skin", "-cores", "2", "-memory", "1536",
                                 "-accel", "on"], stdout=log, stderr=subprocess.STDOUT)
        try:
            guest.run("wait-for-device", timeout=100)
            wait(lambda: guest.shell("getprop", "sys.boot_completed").strip() == "1", "boot incomplete", 140)
            for prop, expected in (("ro.kernel.qemu", "1"), ("ro.build.version.sdk", "35"),
                                   ("ro.product.cpu.abi", "x86_64"), ("ro.hardware", "ranchu")):
                require(guest.shell("getprop", prop).strip() == expected, "expected API 35 x86_64 AVD")
            guest.shell("wm", "dismiss-keyguard")
            for apk, package in ((args.apk, APP), (args.vpn_apk, VPN)):
                guest.run("install", "-t", str(apk), timeout=55)
                path = guest.shell("pm", "path", package).strip()
                require(path.startswith("package:") and "\n" not in path, "expected one installed APK")
                require(guest.shell("sha256sum", path.removeprefix("package:")).split()[0] == digest(apk),
                        "installed APK differs from input")
            yield guest
        finally:
            subprocess.run(guest.adb + ["emu", "kill"], capture_output=True, timeout=6)
            try:
                proc.wait(12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            subprocess.run(adb + ["kill-server"], capture_output=True, timeout=8)


def allowed(packet, outbound):
    source, dest = (CLIENT, PEER) if outbound else (PEER, CLIENT)
    port = 22 if outbound else 20
    return (40 <= len(packet) <= 1280 and packet[0] == 0x45 and packet[9] == 6
            and int.from_bytes(packet[2:4], "big") == len(packet)
            and not int.from_bytes(packet[6:8], "big") & 0x3fff
            and packet[12:20] == socket.inet_aton(source) + socket.inet_aton(dest)
            and int.from_bytes(packet[port:port + 2], "big") == PORT)


class Transport:
    """Only the fixed test tuple crosses from the AVD to the peer namespace."""
    def __init__(self, namespace):
        self.namespace = namespace
        self.direct = self.controls = self.outbound = self.inbound = self.starts = 0
        self.stop = threading.Event()

    def connections(self):
        with inside(self.namespace):
            sockets = command("ss", "-4Hnt", "state", "established",
                              "src", ENDPOINT, "dst", CLIENT)
        return len(sockets.splitlines())

    def pump(self, bridge, link, listeners):
        remote = None
        with selectors.DefaultSelector() as selector:
            for fd in (bridge, link, *listeners):
                selector.register(fd, selectors.EVENT_READ)
            while not self.stop.is_set():
                for key, _ in selector.select(0.25):
                    if key.fileobj in listeners:
                        # No payload reads on the direct listener.
                        with key.fileobj.accept()[0] as conn:
                            self.direct += 1
                            with contextlib.suppress(OSError):
                                conn.sendall(b"direct-control\n")
                    elif key.fileobj == bridge:
                        packet, sender = bridge.recvfrom(1281)
                        if sender[0] == "127.0.0.1" and allowed(packet, True):
                            remote = sender
                            if packet[33] & 0x12 == 0x02:  # TCP SYN without ACK
                                self.starts += 1
                            os.write(link, packet)
                            self.outbound += 1
                    else:
                        packet = os.read(link, 1281)
                        if remote and allowed(packet, False):
                            bridge.sendto(packet, remote)
                            self.inbound += 1

    def check_direct_paths(self, guest):
        for host in (PEER, OFF_ROUTE):
            require(self.direct == self.controls, "unexpected direct connection")
            probe = guest.shell(f"timeout 4 nc -w 2 {host} {PORT} </dev/null")
            self.controls += 1
            require(probe.strip() == "direct-control" and self.direct == self.controls,
                    "direct test listener unreachable")


@contextlib.contextmanager
def peer(binary, device):
    with contextlib.ExitStack() as stack:
        # The same address is reachable directly in the outer namespace. Only
        # the separate inner namespace serves TLS. Neither has a default route.
        listeners = []
        for host in (PEER, OFF_ROUTE):
            command("ip", "addr", "add", host + "/32", "dev", "lo")
            listener = stack.enter_context(socket.socket())
            listener.bind((host, PORT))
            listener.listen(4)
            listeners.append(listener)
        bridge = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        bridge.bind(("127.0.0.1", 45719))
        ns = make_namespace()
        stack.callback(os.close, ns)
        with inside(ns):
            link = tun()
            stack.callback(os.close, link)
            command("ip", "addr", "add", PEER + "/32", "dev", "ks0")
            command("ip", "route", "add", CLIENT + "/32", "dev", "ks0")
            # The worker's separate personal IP adapter is unused. It carries
            # no route to the VPN transport and has no external interfaces.
            adapter = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
            stack.callback(os.close, adapter)
            fcntl.ioctl(adapter, 0x400454CA, struct.pack("16sH22x", b"private0", 0x1001))
            command("ip", "link", "set", "private0", "up")
            proc = subprocess.Popen([binary, "peer", "--peer-id", device, "--state-dir", Path.home() / "peer",
                                     "--pair", "192.0.2.2,192.0.2.1", "--bind-tls-tcp", ENDPOINT],
                                    stdin=adapter, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, env={**os.environ, "TOKIO_WORKER_THREADS": "2"})
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                require(selector.select(10), "peer startup timed out")
            info = json.loads(proc.stdout.readline())
            require(info["tls"] == ENDPOINT and re.fullmatch("[a-f0-9]{64}", info["node_id"]),
                    "unexpected test peer")
            transport = Transport(ns)
            thread = threading.Thread(target=transport.pump, args=(bridge, link, listeners), daemon=True)
            thread.start()
            try:
                yield transport, info["node_id"]
                require(thread.is_alive() and proc.poll() is None, "test transport exited")
            finally:
                transport.stop.set()
                thread.join(timeout=3)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def labels(guest):
    return [n.get("text", "") for n in guest.nodes() if n.get("package") == APP]


def vpn_route(guest):
    table = guest.shell("ip", "-4", "route", "show", "table", "all")
    route = re.search(rf"^{re.escape(PEER)}(?:/32)?\s+dev (tun\d+)\b", table, re.M)
    if not route:
        return None
    iface = route[1]
    require(not re.search(r"^default\s+dev tun\d+", table, re.M), "unexpected VPN default")
    address = guest.shell("ip", "-4", "addr", "show", "dev", iface)
    require(CLIENT + "/32" in address, "unexpected VPN address")
    require(VPN + "/.TestVpn" in guest.shell("dumpsys", "activity", "services", VPN),
            "test VPN is not running")
    number = address.split(":")[0]
    require(number.isdigit(), "missing tunnel index")
    return number


def verify_no_own_vpn(guest):
    require("KeystoneVpnService" not in guest.shell("dumpsys", "activity", "services", APP),
            "Keystone started its own VPN")
    require("stage=dial" not in guest.run("logcat", "-d", "-s", "KeystonePath:I"),
            "unexpected Keystone VPN dial")


def start_vpn(guest):
    guest.shell("am", "start", "-W", "-n", VPN + "/.Consent")
    consent = next((n for n in guest.nodes() if n.get("package") == "com.android.vpndialogs"
                    and n.get("resource-id") == "android:id/button1" and n.get("text", "").lower() == "ok"), None)
    require(consent is not None, "expected Android consent for the fixture VPN")
    guest.tap(consent)
    wait(lambda: vpn_route(guest), "test VPN route missing", 10)
    guest.start_app()
    return vpn_route(guest)


def review_peer(guest, pin, host):
    guest.click("Connect")
    require("Connect through VPN" in labels(guest), "expected VPN-specific prompt")
    guest.enter("Peer code", shlex.quote(f"KNPPEER1|{pin}|{host}|{PORT}"))
    guest.click("Review")
    review = "\n".join(labels(guest))
    require("Verify VPN peer" in review and pin in review and f"{host}:{PORT}" in review,
            "missing peer review")


def authenticate(guest, link, route, button):
    tx, rx, starts = link.outbound, link.inbound, link.starts
    guest.click(button)
    wait(lambda: "Peer verified via VPN" in labels(guest), "peer not authenticated via VPN", 35)
    require(link.outbound > tx and link.inbound > rx and link.starts > starts and link.connections() == 1
            and link.direct == link.controls and vpn_route(guest) == route,
            "expected an established connection through the existing VPN only")
    verify_no_own_vpn(guest)
    print("Pinned TLS peer verified through the test VPN", flush=True)


def restart_client(guest, link, route, *, saved=False):
    starts = link.starts
    guest.shell("am", "force-stop", APP)
    wait(lambda: link.connections() == 0, "client connection did not close", 15)
    tx = link.outbound
    guest.start_app()
    state = labels(guest)
    require("Stopped" in state and vpn_route(guest) == route, "VPN changed on restart")
    if saved:
        require(any(text.startswith("Saved peer through your active VPN.") and ENDPOINT in text
                    for text in state), "expected the approved peer on restart")
    else:
        require(any(text.startswith("Your VPN is active.") for text in state),
                "an unconfirmed or one-time peer was retained")
    verify_no_own_vpn(guest)
    require("Stopped" in labels(guest) and link.connections() == 0 and link.starts == starts
            and link.outbound == tx and link.direct == link.controls, "traffic before manual connect")


def reject_mismatch(guest, link, route, pin):
    # A mistaken public ID must not be remembered, even with a reachable endpoint.
    other = ("0" if pin[0] != "0" else "1") + pin[1:]
    review_peer(guest, other, PEER)
    require(link.outbound == link.inbound == 0 and link.direct == link.controls, "dial before approval")
    guest.click("Connect and remember")
    wait(lambda: "VPN peer disconnected" in labels(guest), "missing pin mismatch refusal", 20)
    require(link.outbound and link.inbound and link.connections() == 0 and link.direct == link.controls,
            "expected a failed handshake through the VPN")
    restart_client(guest, link, route)
    print("Unconfirmed peer rejected", flush=True)


def check_locked(guest, expected):
    nodes = [node for node in guest.nodes() if node.get("package") == APP]
    require(any(node.get("text") == expected for node in nodes)
            and any(node.get("text", "").startswith("Turn on your VPN") for node in nodes)
            and any(node.get("text") == "Connect" and node.get("enabled") == "false" for node in nodes),
            "saved peer must require VPN until explicitly forgotten")
    verify_no_own_vpn(guest)


def forget(guest, pin, device):
    guest.shell("am", "force-stop", APP)
    guest.start_app()
    check_locked(guest, "VPN required")
    guest.open_form()
    guest.click("Forget VPN peer", scroll=True)
    dialog = "\n".join(labels(guest))
    require("Forget VPN peer?" in dialog and pin in dialog and ENDPOINT in dialog,
            "missing confirmation to forget the selected contact")
    guest.click("Forget")
    require("Stopped" in labels(guest), "forget should restore idle mode")
    guest.shell("am", "force-stop", APP)
    guest.start_app()
    state = labels(guest)
    require("Stopped" in state and any(text.startswith("People on this network") for text in state)
            and any(node.get("package") == APP and node.get("text") == "Connect"
                    and node.get("enabled") == "true" for node in guest.nodes()),
            "expected original idle mode after forgetting")
    require(guest.device_id() == device, "forget changed the device identity")
    verify_no_own_vpn(guest)


def exercise(args, guest):
    guest.start_app()
    device = guest.device_id()
    guest.click("Done")
    with peer(args.binary, device) as (link, pin):
        link.check_direct_paths(guest)
        route = start_vpn(guest)
        require(route and "Stopped" in labels(guest), "unexpected initial participant state")
        verify_no_own_vpn(guest)
        print("Test VPN active with only the peer route", flush=True)

        # The second address is directly reachable but absent from the VPN.
        review_peer(guest, pin, OFF_ROUTE)
        guest.click("Connect and remember" if args.remember else "Connect via VPN")
        require(any(text.startswith("Your VPN has no usable route to this peer.") for text in labels(guest)),
                "expected refusal before dialing outside the VPN")
        guest.click("OK")
        require("Stopped" in labels(guest) and vpn_route(guest) == route,
                "unexpected participant state after route refusal")
        require(link.outbound == link.inbound == 0 and link.direct == link.controls,
                "dial outside the VPN")
        if args.remember:
            reject_mismatch(guest, link, route, pin)

        starts = link.starts
        review_peer(guest, pin, PEER)
        require(link.starts == starts and link.direct == link.controls, "dial before approval")
        authenticate(guest, link, route, "Connect once" if args.remember else "Connect via VPN")
        guest.click("Disconnect")
        wait(lambda: "Stopped" in labels(guest) and link.connections() == 0, "manual disconnect failed", 15)
        require(vpn_route(guest) == route, "disconnect stopped the independent VPN")
        authenticate(guest, link, route, "Connect")

        if args.remember:
            # One-time approval dies with the client. A confirmed, remembered
            # peer only needs the main Connect action on the next launch.
            restart_client(guest, link, route)
            review_peer(guest, pin, PEER)
            authenticate(guest, link, route, "Connect and remember")
            restart_client(guest, link, route, saved=True)
            authenticate(guest, link, route, "Connect")

        # Keep Keystone in the foreground. Stop only the independent VPN.
        guest.shell("am", "force-stop", VPN)
        wait(lambda: "VPN peer disconnected" in labels(guest), "missing VPN loss", 20)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if args.remember:
                check_locked(guest, "VPN peer disconnected")
            else:
                state = labels(guest)
                require("VPN peer disconnected" in state and "Connect" in state, "unexpected reconnect")
                verify_no_own_vpn(guest)
            for family in ("-4", "-6"):
                table = guest.shell("ip", family, "route", "show", "table", "all")
                require(not re.search(r"\bdev tun\d+\b", table), "unexpected new VPN route")
        result = dict(off_route_refused=True, authenticated=True, reconnected=True,
                      loss_observation_seconds=10, disconnected=True)
        if args.remember:
            forget(guest, pin, device)
            result.update(mismatched_pin_rejected=True, one_time_approval_expired=True,
                          reconnected_after_restart=True, idle_before_connect=True,
                          vpn_required_after_restart=True, forgotten=True, device_id_unchanged=True)
        link.check_direct_paths(guest)
        result.update(outbound_packets=link.outbound, inbound_packets=link.inbound,
                      direct_controls=link.controls, unexpected_direct_connections=link.direct - link.controls)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("apk", "vpn-apk", "binary", "evidence"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--sdk", type=Path, default=os.environ.get("ANDROID_HOME"))
    parser.add_argument("--remember", action="store_true", help="check the v19 consent and forget workflow")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.sdk or not (args.sdk / IMAGE / "system.img").is_file():
        parser.error("set ANDROID_HOME or pass --sdk for the API 35 x86_64 AOSP image")
    for key in ("apk", "vpn_apk", "binary", "sdk"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    args.evidence = args.evidence.resolve()
    os.umask(0o077)
    if not args.inside:
        args.evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
        with tempfile.TemporaryDirectory(prefix="avd-", dir=args.evidence) as path:
            env = dict(PATH=os.environ["PATH"], LANG="C.UTF-8", HOME=path, TMPDIR=path, XDG_RUNTIME_DIR=path,
                       ANDROID_HOME=str(args.sdk), ANDROID_SDK_ROOT=str(args.sdk),
                       ANDROID_USER_HOME=f"{path}/.android", ANDROID_EMULATOR_HOME=f"{path}/.android",
                       ANDROID_AVD_HOME=f"{path}/.android/avd", ANDROID_ADB_SERVER_PORT=ADB_PORT,
                       ADB_LOCAL_TRANSPORT_MAX_PORT="5595", ADB_MDNS_AUTO_CONNECT="0",
                       KNP_OUTER_NETNS=os.readlink("/proc/self/ns/net"))
            subprocess.run(["unshare", "-Urnpf", "--kill-child", "--mount-proc", "--", sys.executable,
                            "-IB", Path(__file__).resolve(), "--inside", "--sdk", args.sdk, "--apk", args.apk,
                            "--vpn-apk", args.vpn_apk, "--binary", args.binary, "--evidence", args.evidence,
                            *(["--remember"] if args.remember else [])],
                           env=env, check=True, timeout=520)
        return
    isolated()
    command("ip", "link", "set", "lo", "up")
    with guest_device(args) as guest:
        result = exercise(args, guest)
    isolated()
    result.update(android_api=35, apk_sha256=digest(args.apk), vpn_apk_sha256=digest(args.vpn_apk),
                  binary_sha256=digest(args.binary))
    (args.evidence / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
