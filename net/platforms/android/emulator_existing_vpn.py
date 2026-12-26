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

Add --pool to --remember for the v20 approved list and cancellation checks.
Omit both for the v18 approval dialog. Both output directories must be new.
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
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_nearby import AVD, IMAGE, command, guest_memory, make_avd, require, wait, wait_for_device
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


def wait_for_android_services(shell):
    # API 36 can restart system_server after reporting sys.boot_completed.
    # Retry only read-only probes. Never repeat a potentially successful install.
    previous = None

    def ready():
        nonlocal previous
        before, previous = previous, None
        try:
            server = shell("pidof", "system_server").strip()
            if (re.fullmatch(r"[1-9][0-9]*", server)
                    and shell("getprop", "sys.boot_completed").strip() == "1"
                    and shell("pm", "path", "android").startswith("package:/")
                    and shell("sm", "list-volumes", "private").startswith("private mounted ")
                    and shell("wm", "size").startswith("Physical size:")
                    and shell("pidof", "system_server").strip() == server):
                previous = server
                return server == before
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        return False

    wait(ready, "boot incomplete", 160)


@contextlib.contextmanager
def guest_device(args, *, install_fixture=True, before_boot=None, avd=AVD, api=35, preview=False, dns_control=False):
    require(not install_fixture or (api == 35 and not preview), "Expected the regular API 35 VPN fixture")
    make_avd(avd, api=api)
    adb = [str(args.sdk / "platform-tools/adb"), "-P", ADB_PORT]
    guest = Emulator(adb + ["-s", SERIAL], preview=preview)
    command(*adb, "--one-device", SERIAL, "start-server")
    if before_boot:
        before_boot()
    with (Path.home() / "boot.log").open("x") as log:
        proc = subprocess.Popen(["nice", "-n", "10", args.sdk / "emulator/emulator", "-avd", avd,
                                 "-port", SERIAL.split("-")[1], "-no-window", "-no-audio",
                                 "-no-snapshot", "-no-boot-anim", "-no-metrics", "-gpu", "off",
                                 "-feature", "-Vulkan", "-no-skin", "-cores", "2",
                                 "-memory", str(guest_memory(api)),
                                 *(("-dns-server", "127.0.0.1") if dns_control else ()),
                                 "-accel", "on"], stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_for_device(guest.run, proc)
            if api >= 36:
                wait_for_android_services(guest.shell)
            else:
                wait(lambda: guest.shell("getprop", "sys.boot_completed").strip() == "1", "boot incomplete", 140)
            for prop, expected in (("ro.kernel.qemu", "1"), ("ro.build.version.sdk", str(api)),
                                   ("ro.product.cpu.abi", "x86_64"), ("ro.hardware", "ranchu")):
                require(guest.shell("getprop", prop).strip() == expected, f"expected API {api} x86_64 AVD")
            guest.shell("wm", "dismiss-keyguard")
            # The radio and exit tests require a clean AVD and install their
            # own APKs after checking that no client or probe is present.
            installs = ((args.apk, APP), (args.vpn_apk, VPN)) if install_fixture else ()
            for apk, package in installs:
                guest.run("install", "-t", str(apk), timeout=55)
                guest.verify_apk(package, digest(apk))
            yield guest
        finally:
            if proc.poll() is None:
                subprocess.run(guest.adb + ["emu", "kill"], capture_output=True, timeout=6)
            try:
                proc.wait(12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            subprocess.run(adb + ["kill-server"], capture_output=True, timeout=8)


def allowed(packet, outbound, discovery=False):
    source, dest = (CLIENT, PEER) if outbound else (PEER, CLIENT)
    if discovery and len(packet) == 140 and packet[9] == 17:
        return (packet[0] == 0x45 and packet[2:4] == b"\x00\x8c"
                and not int.from_bytes(packet[6:8], "big") & 0x3fff
                and packet[12:20] == socket.inet_aton(source) + socket.inet_aton("239.255.75.78")
                and packet[20:24] == struct.pack("!HH", PORT, PORT) and packet[28:32] == b"KNL\x01")
    port = 22 if outbound else 20
    if discovery and int.from_bytes(packet[42-port:44-port], "big") == PORT:
        port = 42 - port
    return (40 <= len(packet) <= 1280 and packet[0] == 0x45 and packet[9] == 6
            and int.from_bytes(packet[2:4], "big") == len(packet)
            and not int.from_bytes(packet[6:8], "big") & 0x3fff
            and packet[12:20] == socket.inet_aton(source) + socket.inet_aton(dest)
            and int.from_bytes(packet[port:port + 2], "big") == PORT)


class Transport:
    """Only the fixed test tuple crosses from the AVD to the peer namespace."""
    def __init__(self, namespace, discovery=False):
        self.discovery = discovery
        self.namespace = namespace
        self.direct = self.controls = self.outbound = self.inbound = self.starts = 0
        self.close_flags = 0
        self.stop = threading.Event()
        self.hold = threading.Event()
        self.dials = 0

    def connections(self):
        with inside(self.namespace):
            sockets = command("ss", "-4Hnt", "state", "established",
                              "src", ENDPOINT, "dst", CLIENT)
        return len(sockets.splitlines())

    def pump(self, bridge, link, listeners):
        remote = last_port = None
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
                        if sender[0] == "127.0.0.1" and allowed(packet, True, self.discovery):
                            remote = sender
                            if packet[33] & 0x12 == 0x02:  # TCP SYN without ACK
                                self.starts += 1
                                # Count a repeated SYN on the same connection only once.
                                if last_port != packet[20:22]:
                                    self.dials += 1
                                    last_port = packet[20:22]
                            if self.hold.is_set():
                                continue
                            os.write(link, packet)
                            self.outbound += 1
                            if packet[33] & 0x05:  # FIN or RST forwarded to the isolated peer
                                self.close_flags += 1
                    else:
                        packet = os.read(link, 1281)
                        if remote and allowed(packet, False, self.discovery):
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
def peer(binary, device, discovery=False):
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
            command("ip", "addr", "add", PEER + ("/24" if discovery else "/32"), "dev", "ks0")
            command("ip", "route", "add", CLIENT + "/32", "dev", "ks0")
            # The worker's separate personal IP adapter is unused. It carries
            # no route to the VPN transport and has no external interfaces.
            adapter = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
            stack.callback(os.close, adapter)
            fcntl.ioctl(adapter, 0x400454CA, struct.pack("16sH22x", b"private0", 0x1001))
            command("ip", "link", "set", "private0", "up")
            if discovery:
                command("ip", "route", "add", "239.255.75.78/32", "dev", "ks0")
                index = socket.if_nametoindex("ks0")
                args = [binary, "join", "--state-dir", Path.home() / "peer", "--ephemeral",
                        "--vpn-discovery", f"ks0@{index}"]
            else:
                args = [binary, "peer", "--peer-id", device, "--state-dir", Path.home() / "peer",
                                     "--pair", "192.0.2.2,192.0.2.1", "--bind-tls-tcp", ENDPOINT]
            proc = subprocess.Popen(args,
                                    stdin=adapter, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, env={**os.environ, "TOKIO_WORKER_THREADS": "2"})
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                require(selector.select(10), "peer startup timed out")
            info = json.loads(proc.stdout.readline())
            if discovery:
                require(info["neighbors"] == 0, "unexpected initial neighbor")
            else:
                require(info["tls"] == ENDPOINT and re.fullmatch("[a-f0-9]{64}", info["node_id"]),
                    "unexpected test peer")
            transport = Transport(ns, discovery)
            thread = threading.Thread(target=transport.pump, args=(bridge, link, listeners), daemon=True)
            thread.start()
            try:
                yield transport, proc if discovery else info["node_id"]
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


def vpn_route(guest, discovery=False):
    table = guest.shell("ip", "-4", "route", "show", "table", "all")
    route = re.search(rf"^{re.escape(PEER)}(?:/32)?\s+dev (tun\d+)\b", table, re.M)
    if not route:
        return None
    iface = route[1]
    require(not re.search(r"^default\s+dev tun\d+", table, re.M), "unexpected VPN default")
    address = guest.shell("ip", "-4", "addr", "show", "dev", iface)
    require(CLIENT + ("/24" if discovery else "/32") in address, "unexpected VPN address")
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


def start_vpn(guest, *, previous=None, discovery=False):
    guest.shell("am", "start", "-W", "-n", VPN + "/.Consent", "--ez", "discovery", str(discovery).lower())
    consent = None

    def prompt_or_route():
        nonlocal consent
        consent = next((n for n in guest.nodes() if n.get("package") == "com.android.vpndialogs"
                        and n.get("resource-id") == "android:id/button1" and n.get("enabled") == "true"
                        and n.get("text", "").lower() == "ok"), None)
        return consent is not None or (previous is not None and vpn_route(guest, discovery))

    wait(prompt_or_route, "expected Android consent for the fixture VPN", 12)
    if consent is not None:
        guest.tap(consent)
    wait(lambda: vpn_route(guest, discovery), "test VPN route missing", 10)
    guest.start_app()
    route = vpn_route(guest, discovery)
    require(route and route != previous, "expected a new independent VPN interface")
    return route


def check_entries(text, peers):
    # Check every complete public ID and address in approval order.
    for pin, host in peers:
        _, marker, rest = text.partition(pin)
        require(marker, "missing peer ID")
        _, marker, text = rest.partition(f"{host}:{PORT}")
        require(marker, "missing peer endpoint")


def review_peers(guest, peers):
    if "Settings" in labels(guest):
        guest.click("Settings")
    guest.click("VPN server settings", scroll=True)
    guest.enter_codes("Server addresses", [f"{pin}@{host}:{PORT}" for pin, host in peers])
    guest.click("Review")
    title = "Verify VPN peers" if len(peers) > 1 else "Verify VPN peer"
    wait(lambda: title in labels(guest), "missing peer review", 12)
    check_entries("\n".join(labels(guest)), peers)


def choose_action(guest, button):
    # AOSP can place the actions in a second ScrollView under a long list.
    # Scroll that panel, then tap only the requested, visible button.
    for attempt in range(3):
        nodes = [n for n in guest.nodes() if n.get("package") == APP]
        action = next((n for n in nodes if n.get("class") == "android.widget.Button"
                       and n.get("text", "").casefold() == button.casefold()), None)
        if action is not None:
            require(action.get("enabled") == "true", f"{button} disabled")
            guest.tap(action)
            return
        panel = next((n for n in nodes if n.get("resource-id") == "android:id/buttonPanel"
                      and n.get("scrollable") == "true"), None)
        require(panel is not None and attempt < 2, f"{button} not visible")
        left, top, right, bottom = map(int, re.findall(r"\d+", panel.get("bounds")))
        x = str((left + right) // 2)
        guest.shell("input", "swipe", x, str(bottom - 8), x, str(top + 8), "180")


def authenticate(guest, link, route, button, peers):
    tx, rx, dials = link.outbound, link.inbound, link.dials
    choose_action(guest, button)
    try:
        wait(lambda: "Peer verified via VPN" in labels(guest), "peer not authenticated via VPN", 35)
    except TimeoutError:
        state = labels(guest)
        print("Failed verification", dict(dials=link.dials - dials, tx=link.outbound - tx,
              rx=link.inbound - rx, direct=link.direct - link.controls,
              disconnected="VPN peer disconnected" in state, idle="Stopped" in state,
              unchanged_route=vpn_route(guest) == route), flush=True)
        raise
    require(link.outbound > tx and link.inbound > rx and link.dials > dials and link.connections() == 1
            and link.direct == link.controls and vpn_route(guest) == route,
            "expected an established connection through the existing VPN only")
    if len(peers) > 1:
        # A wrong pin requires a separate TLS attempt. An absent route requires none.
        require(link.dials - dials == sum(host == PEER for _, host in peers),
                "unexpected number of VPN connection attempts")
        require(any(f"2/2 · {ENDPOINT}" in label for label in labels(guest)),
                "expected the second approved contact")
    verify_no_own_vpn(guest)
    print("Pinned TLS peer verified through the test VPN", flush=True)


def idle_before_reconnect(guest, link, route, seconds):
    # Both reviewed IDs in the wrong-pin case intentionally lead to ONE
    # Economy peer. It admits a burst of two passive handshakes and earns
    # one more every ten seconds (keystone-policy/src/service_budget.rs).
    # During replenishment there must be no background attempt.
    starts = link.starts
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        require("Stopped" in labels(guest) and link.starts == starts and link.connections() == 0
                and link.direct == link.controls and vpn_route(guest) == route,
                "unexpected activity before manual reconnect")
        time.sleep(0.25)
    verify_no_own_vpn(guest)
    print(f"Idle for at least {seconds} s before manual reconnect", flush=True)


def cancel_pending(guest, link, route, peers):
    # Keep the first of two authorized attempts pending in the fixture.
    # After the user stops, the second contact would be reachable immediately.
    starts, dials = link.starts, link.dials
    review_peers(guest, peers)
    require(link.starts == starts and link.direct == link.controls, "dial before approval")
    link.hold.set()
    try:
        choose_action(guest, "Connect once")
        wait(lambda: link.starts > starts, "no pending VPN connection", 5)
        nodes = [n for n in guest.nodes() if n.get("package") == APP]
        state = [n.get("text", "") for n in nodes]
        require("Verifying peer via VPN…" in state and any(f"1/2 · {ENDPOINT}" in text for text in state)
                and link.connections() == 0, "expected the first connection to be pending")
        # Use the same UI snapshot to avoid spending the dial timeout on a second dump.
        stop = next((n for n in nodes if n.get("text") == "Disconnect" and n.get("enabled") == "true"), None)
        require(stop is not None, "pending connection cannot be stopped")
        guest.tap(stop)
        wait(lambda: "Stopped" in labels(guest), "cancel did not stop selection", 8)
        require(link.dials == dials + 1, "selection advanced while stopping")
        stopped = link.starts
    finally:
        link.hold.clear()
    # Cover the full 12 s dial timeout plus the delay before candidate two.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        require("Stopped" in labels(guest) and link.starts == stopped and link.connections() == 0
                and link.direct == link.controls and vpn_route(guest) == route,
                "unexpected attempt after cancellation")
    verify_no_own_vpn(guest)
    require(link.starts == stopped, "connection attempt after cancellation")
    print("No further connection after cancellation", flush=True)
    return link.starts - stopped


class StopTimeout(TimeoutError):
    """Only these fixed categories can reach a public runner annotation."""
    def __init__(self, stopped, forwarded):
        super().__init__()
        self.stopped = stopped
        self.forwarded = forwarded

    def category(self):
        if not self.stopped:
            return "Client stop unconfirmed"
        if self.forwarded:
            return "Peer still established after close signal"
        return "Peer still established without close signal"


def stop_client(guest, link):
    before = link.close_flags
    guest.shell("am", "force-stop", APP)
    stopped = False

    def closed():
        nonlocal stopped
        stopped = False
        try:
            guest.shell("pidof", APP)
        except subprocess.CalledProcessError as error:
            # Only pidof's no-match exit proves absence. Losing ADB does not.
            if error.returncode != 1 or error.output != "":
                raise
            stopped = True
        return stopped and link.connections() == 0

    try:
        wait(closed, "client connection did not close", 15)
    except TimeoutError:
        raise StopTimeout(stopped, link.close_flags > before) from None


def restart_client(guest, link, route, *, saved=()):
    starts = link.starts
    stop_client(guest, link)
    tx = link.outbound
    guest.start_app()
    state = labels(guest)
    require("Stopped" in state and vpn_route(guest) == route, "VPN changed on restart")
    if len(saved) > 1:
        require("Saved peers through your active VPN · 2" in state, "missing approved list on restart")
    elif saved:
        require(any(text.startswith("Saved peer through your active VPN.") and ENDPOINT in text
                    for text in state), "expected the approved peer on restart")
    else:
        require(any(text.startswith("Your VPN is active.") for text in state),
                "an unconfirmed or one-time peer was retained")
    verify_no_own_vpn(guest)
    require("Stopped" in labels(guest) and link.connections() == 0 and link.starts == starts
            and link.outbound == tx and link.direct == link.controls, "traffic before manual connect")


def reject_mismatch(guest, link, route, other):
    # A mistaken public ID must not be remembered, even with a reachable endpoint.
    review_peers(guest, [(other, PEER)])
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


def fixture_routes_removed(guest):
    # While Android tears down the fixture the interface can disappear
    # between "ip route" and "ip addr show dev". Observe both tables
    # directly. A command error must still fail the test.
    for family in ("-4", "-6"):
        table = guest.shell("ip", family, "route", "show", "table", "all")
        if re.search(r"(?:^|\s)dev\s+tun[0-9]+(?=\s|$)", table):
            return False
    return True


def reestablish_vpn(guest, link, previous):
    # Re-open the same test provider after losing its original interface.
    # Approval is retained, but a new VPN must never start KNP by itself.
    starts = link.starts
    route = start_vpn(guest, previous=previous)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = labels(guest)
        require("Saved peers through your active VPN · 2" in state and "Connect" in state
                and link.starts == starts and link.direct == link.controls and vpn_route(guest) == route,
                "unexpected connection on the new VPN")
        verify_no_own_vpn(guest)
    guest.shell("am", "force-stop", VPN)
    wait(lambda: fixture_routes_removed(guest), "replacement VPN did not stop", 10)


def forget(guest, peers, device):
    guest.shell("am", "force-stop", APP)
    guest.start_app()
    check_locked(guest, "VPN required")
    guest.open_form()
    title = "Forget VPN peers" if len(peers) > 1 else "Forget VPN peer"
    guest.click(title, scroll=True)
    state = labels(guest)
    require(title + "?" in state, "missing confirmation to forget the selected contact")
    check_entries("\n".join(state), peers)
    guest.click("Forget")
    require("Stopped" in labels(guest), "forget should restore idle mode")
    guest.shell("am", "force-stop", APP)
    guest.start_app()
    state = labels(guest)
    require("Stopped" in state and any(text.startswith("Your IP and a fresh session ID") for text in state)
            and any(node.get("package") == APP and node.get("text") == "Connect"
                    and node.get("enabled") == "true" for node in guest.nodes()),
            "expected original idle mode after forgetting")
    require(guest.device_id() == device, "forget changed the device identity")
    verify_no_own_vpn(guest)


def discover(args, guest):
    guest.start_app()
    guest.await_fixture_wifi()
    with peer(args.binary, None, discovery=True) as (link, proc):
        link.check_direct_paths(guest)
        # No multicast on a /32. An unsuccessful first attempt must still
        # remember VPN-only operation before any session has been established.
        narrow = start_vpn(guest)
        guest.click("Connect")
        wait(lambda: "VPN peer disconnected" in labels(guest), "expected discovery refusal", 15)
        guest.shell("am", "force-stop", VPN)
        wait(lambda: fixture_routes_removed(guest), "test VPN did not stop", 10)
        guest.shell("am", "force-stop", APP)
        guest.start_app()
        check_locked(guest, "VPN required")
        route = start_vpn(guest, previous=narrow, discovery=True)
        guest.click("Connect")
        wait(lambda: "Networks joined" in labels(guest), "automatic VPN discovery failed", 40)
        require(vpn_route(guest, True) == route and link.inbound and link.outbound, "missing VPN traffic")
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and selector.select(5):
                if json.loads(proc.stdout.readline())["neighbors"] == 1:
                    break
            else:
                raise RuntimeError("Linux did not authenticate Android")
        guest.shell("am", "force-stop", VPN)
        wait(lambda: "VPN peer disconnected" in labels(guest), "missing VPN loss", 15)
        check_locked(guest, "VPN peer disconnected")
        guest.shell("am", "force-stop", APP)
        guest.start_app()
        check_locked(guest, "VPN required")
        guest.open_form()
        guest.click("Allow local discovery", scroll=True)
        guest.click("Cancel", package=APP)
        wait(lambda: any(t.casefold() == "allow local discovery" for t in labels(guest)),
             "reset did not cancel", 10)
        guest.shell("am", "force-stop", APP)
        guest.start_app()
        check_locked(guest, "VPN required")
        guest.open_form()
        guest.click("Allow local discovery", scroll=True)
        guest.click("Allow", package=APP)
        wait(lambda: "Stopped" in labels(guest), "reset did not return to idle", 10)
        guest.shell("am", "force-stop", APP)
        guest.start_app()
        wait(lambda: "Stopped" in labels(guest), "expected idle after explicit reset", 10)
        require(any(node.get("package") == APP and node.get("text") == "Connect"
                    and node.get("enabled") == "true" for node in guest.nodes()),
                "expected enabled connection after explicit reset")
        verify_no_own_vpn(guest)
        require(link.direct == link.controls, "direct dial")
        return dict(discovery=True, taps=1, mutual_neighbors=1, stopped_on_loss=True,
                    locked_after_refusal=True, locked_after_restart=True, explicit_reset=True,
                    unexpected_direct_connections=link.direct - link.controls)


def exercise(args, guest):
    guest.start_app()
    device = guest.device_id()
    guest.click("Done")
    guest.await_fixture_wifi()
    with peer(args.binary, device) as (link, pin):
        link.check_direct_paths(guest)
        route = start_vpn(guest)
        require("Stopped" in labels(guest), "unexpected initial participant state")
        verify_no_own_vpn(guest)
        print("Test VPN active with only the peer route", flush=True)

        # Both identities are ephemeral. The first address is reachable
        # directly but outside the independent VPN route.
        other = json.loads(command(args.binary, "keygen"))["node_id"]
        require(re.fullmatch("[a-f0-9]{64}", other) and other not in (pin, device), "invalid fixture identity")
        once = saved = [(pin, PEER)]
        if args.pool:
            once = [(other, PEER), (pin, PEER)]
            saved = [(other, OFF_ROUTE), (pin, PEER)]
        review_peers(guest, [(other, OFF_ROUTE)])
        guest.click("Connect and remember" if args.remember else "Connect via VPN")
        require(any(text.startswith("Your VPN has no usable route to this peer.") for text in labels(guest)),
                "expected refusal before dialing outside the VPN")
        guest.click("OK")
        require("Stopped" in labels(guest) and vpn_route(guest) == route,
                "unexpected participant state after route refusal")
        require(link.outbound == link.inbound == 0 and link.direct == link.controls,
                "dial outside the VPN")
        if args.remember:
            reject_mismatch(guest, link, route, other)
        if args.pool:
            after_stop = cancel_pending(guest, link, route, once)
            restart_client(guest, link, route)

        starts = link.starts
        review_peers(guest, once)
        require(link.starts == starts and link.direct == link.controls, "dial before approval")
        authenticate(guest, link, route, "Connect once" if args.remember else "Connect via VPN", once)
        guest.click("Disconnect")
        wait(lambda: "Stopped" in labels(guest) and link.connections() == 0, "manual disconnect failed", 15)
        require(vpn_route(guest) == route, "disconnect stopped the independent VPN")
        if args.pool:
            idle_before_reconnect(guest, link, route, 20)
        authenticate(guest, link, route, "Connect", once)

        if args.remember:
            # One-time approval dies with the client. A confirmed, remembered
            # peer only needs the main Connect action on the next launch.
            restart_client(guest, link, route)
            if args.pool:
                idle_before_reconnect(guest, link, route, 10)
            review_peers(guest, saved)
            authenticate(guest, link, route, "Connect and remember", saved)
            restart_client(guest, link, route, saved=saved)
            if args.pool:
                idle_before_reconnect(guest, link, route, 10)
            authenticate(guest, link, route, "Connect", saved)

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
        if args.pool:
            reestablish_vpn(guest, link, route)
            result.update(new_vpn_idle=True, new_vpn_observation_seconds=5)
        if args.remember:
            forget(guest, saved, device)
            result.update(mismatched_pin_rejected=True, one_time_approval_expired=True,
                          reconnected_after_restart=True, idle_before_connect=True,
                          vpn_required_after_restart=True, forgotten=True, device_id_unchanged=True)
        if args.pool:
            result.update(approved_contacts=2, verified_position=2, pending_cancelled=True,
                          idle_before_reconnect_seconds=[20, 10, 10],
                          stop_observation_seconds=15, attempts_after_cancel=after_stop,
                          missing_route_skipped=True, mismatch_advanced=True)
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
    parser.add_argument("--pool", action="store_true", help="also test a v20 approved list (requires --remember)")
    parser.add_argument("--discovery", action="store_true")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.pool and not args.remember:
        parser.error("--pool requires --remember")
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
                            *(["--discovery"] if args.discovery else []),
                            *(["--remember"] if args.remember else []), *(["--pool"] if args.pool else [])],
                           env=env, check=True, timeout=520)
        return
    isolated()
    command("ip", "link", "set", "lo", "up")
    try:
        with guest_device(args) as guest:
            result = discover(args, guest) if args.discovery else exercise(args, guest)
    except Exception as error:
        # Everything in the guest, including command arguments and exception
        # messages, is private. Emit source locations from fixed modules only.
        modules = {"emulator_existing_vpn.py", "emulator_internet.py", "emulator_nearby.py"}
        frames = [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)
                  if Path(f.filename).name in modules]
        location = " → ".join(f"{name} line {line}" for name, line in frames[-4:])
        kind = next((e.__name__ for e in (TimeoutError, subprocess.TimeoutExpired, subprocess.CalledProcessError,
                                         AssertionError, RuntimeError, ValueError, OSError)
                     if isinstance(error, e)), "other")
        if isinstance(error, StopTimeout):
            kind = error.category()
        print(f"::notice title=Android VPN contact::{kind} at {location}", flush=True)
        raise SystemExit(1) from None
    isolated()
    result.update(android_api=35, apk_sha256=digest(args.apk), vpn_apk_sha256=digest(args.vpn_apk),
                  binary_sha256=digest(args.binary))
    (args.evidence / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
