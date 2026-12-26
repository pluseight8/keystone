#!/usr/bin/env python3
"""Exercise the Android full-route client with a pinned gateway and no host Internet."""

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
import re
import selectors
import shlex
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/linux"))
from emulator_nearby import check_secure_windows, fresh_nodes, wait
from internet_fixture import NAT4, NAT6, SERVICE4, SERVICE6, certificate
from ip_gateway import configure_gateway, worker_command
from netns_lab import inside, make_namespace, run

APP = "org.keystone.net"
PROBE = APP + ".probe"
LOCAL4, LOCAL6 = "10.77.0.2", "fd42:77::2"


def profile_resolvers(using_code):
    # KNP1 carries one address. The manual form exercises both families.
    return (SERVICE4,) if using_code else (SERVICE4, SERVICE6)


def check_consent_windows(report, package):
    check_secure_windows(report, package, dialog=True)


class ExitFixture:
    def __init__(self, binary, node_id, work, evidence, *, gateway_binary=None, bridge_nodelay=False):
        self.binary, self.node_id, self.work, self.evidence = (
            binary,
            node_id,
            work,
            evidence,
        )
        self.gateway_binary = gateway_binary if gateway_binary is not None else binary
        self.bridge_nodelay = bridge_nodelay
        self.stack = contextlib.ExitStack()

    def __enter__(self):
        try:
            self.prepare()
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        self.stack.__exit__(*exc)

    def prepare(self):
        self.gw, svc = make_namespace(), make_namespace()
        self.stack.callback(os.close, self.gw)
        self.stack.callback(os.close, svc)
        self.ca = certificate(self.work)
        with inside(self.gw):
            run("ip", "link", "add", "egress", "type", "veth", "peer", "name", "site")
            run("ip", "link", "set", "site", "netns", f"/proc/{os.getpid()}/fd/{svc}")
            run("ip", "link", "set", "egress", "up")
            run("ip", "addr", "add", NAT4 + "/30", "dev", "egress")
            run("ip", "-6", "addr", "add", NAT6 + "/64", "dev", "egress", "nodad")
            run("ip", "route", "add", SERVICE4 + "/32", "via", "198.18.12.2")
            run("ip", "-6", "route", "add", SERVICE6 + "/128", "via", "2001:db8:12::2")
            assigned = [ipaddress.ip_address(a) for a in (LOCAL4, LOCAL6)]
            self.tun = configure_gateway(assigned, "egress", 32)
            self.stack.callback(os.close, self.tun)
        with inside(svc):
            run("ip", "link", "set", "site", "up")
            run("ip", "addr", "add", "198.18.12.2/30", "dev", "site")
            run("ip", "-6", "addr", "add", "2001:db8:12::2/64", "dev", "site", "nodad")
            run("ip", "addr", "add", SERVICE4 + "/32", "dev", "lo")
            run("ip", "-6", "addr", "add", SERVICE6 + "/128", "dev", "lo", "nodad")
            output = self.stack.enter_context(
                self.evidence.open("w+", encoding="utf-8")
            )
            site = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(ROOT / "platforms/linux/internet_fixture.py"),
                    self.work,
                ],
                stdout=output,
                stderr=output,
            )
            self.stack.callback(self.stop, site)
        self.wait(
            lambda: self.evidence.stat().st_size != 0 or site.poll() is not None, 12
        )
        if "SERVICE READY" not in self.evidence.read_text():
            raise RuntimeError(
                f"private HTTPS/DNS/echo fixture unavailable: {site.poll()}, {self.evidence.read_text()}"
            )
        self.policy = self.work / "policy.json"
        self.policy.write_text(
            json.dumps(
                {
                    "allow_tcp": True,
                    "allow_udp": True,
                    "allow_dns": True,
                    "allow_ipv4": True,
                    "allow_ipv6": True,
                    "allow_nat64": False,
                    "allowed_ports": [53, 443, 15000],
                    "denied_ports": [],
                    "max_concurrent_flows": 32,
                    "max_bandwidth_bps": 80000000,
                    "region_hint": "private emulator fixture",
                }
            )
        )
        self.node = None
        self.gateway_port = 0
        self.start_gateway()
        fixture = self

        class Underlay(socketserver.BaseRequestHandler):
            def handle(self):
                with inside(fixture.gw):
                    target = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                with target, selectors.DefaultSelector() as sel:
                    try:
                        target.connect(("127.0.0.1", fixture.gateway_port))
                        # Optional Linux diagnostic. The two transport endpoints
                        # already request TCP_NODELAY. Measure the extra bridge
                        # separately without changing the Android CI baseline.
                        if fixture.bridge_nodelay:
                            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            target.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        sel.register(self.request, selectors.EVENT_READ, target)
                        sel.register(target, selectors.EVENT_READ, self.request)
                        while events := sel.select(50):
                            for key, _ in events:
                                data = key.fileobj.recv(16384)
                                if not data:
                                    return
                                key.data.sendall(data)
                    except OSError:
                        pass

        self.direct_bytes = []
        self.direct_connections = []

        class Decoy(socketserver.BaseRequestHandler):
            def handle(self):
                fixture.direct_connections.append(self.client_address)
                self.request.settimeout(16)
                try:
                    data = self.request.recv(1)
                    if data:
                        fixture.direct_bytes.append(data)
                        self.request.sendall(data)
                except OSError:
                    pass

        def start_listener(handler):
            server = self.stack.enter_context(
                socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
            )
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.stack.callback(server.shutdown)
            return server.server_address[1]

        self.protected_port = start_listener(Underlay)
        self.direct_port = start_listener(Decoy)

    def start_gateway(self):
        with inside(self.gw):
            args = worker_command(
                self.gateway_binary,
                "ip-gateway",
                "--state-dir",
                self.work / "exit",
                "--client-id",
                self.node_id,
                "--assigned",
                LOCAL4,
                "--assigned",
                LOCAL6,
                "--bind-tls-tcp",
                f"127.0.0.1:{self.gateway_port}",
                "--bind-quic",
                "127.0.0.1:0",
                "--confirm-unmetered",
                "--underlay-interface",
                "egress",
                "--exit-policy",
                self.policy,
            )
            self.node = subprocess.Popen(
                args, stdin=self.tun, stdout=subprocess.PIPE, text=True
            )
        self.stack.callback(self.stop, self.node)
        with selectors.DefaultSelector() as sel:
            sel.register(self.node.stdout, selectors.EVENT_READ)
            if not sel.select(8):
                raise TimeoutError("Rust exit not ready")
        cfg = json.loads(self.node.stdout.readline())
        self.gateway_port = int(cfg["tls_tcp_addr"].rsplit(":", 1)[-1])
        self.pin = cfg["node_id"]

    def release_download(self):
        if self.node.poll() is None:
            raise RuntimeError("Cannot release the file before the exit stops")
        (self.work / "exit-stopped").touch(exist_ok=False)

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    @staticmethod
    def wait(func, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if value := func():
                return value
            time.sleep(0.15)
        raise TimeoutError("fixture condition was not reached")


class Emulator:
    def __init__(self, adb, *, preview=False):
        self.adb = adb
        self.app = APP + ".preview" if preview else APP
        self.label = "Keystone Preview" if preview else "Keystone"

    def run(self, *args, timeout=16):
        return subprocess.check_output(
            self.adb + list(args), timeout=timeout, text=True
        )

    def shell(self, *args):
        return self.run("shell", *args)

    def verify_apk(self, package, expected):
        path = self.shell("pm", "path", package).strip()
        if not re.fullmatch(r"package:/data/app/[-=~a-zA-Z0-9_.]+/(?:[-=~a-zA-Z0-9_.]+/)?base\.apk", path):
            raise RuntimeError("expected one installed APK")
        result = self.shell("sha256sum", path.removeprefix("package:")).split()
        if not result or result[0] != expected:
            raise RuntimeError("installed APK differs from input")

    def default_wifi(self):
        # Boot completion can precede both DHCP and selection of the default
        # network. A connected SSID alone can coexist with a cellular default.
        wifi = self.shell("cmd", "wifi", "status").splitlines()
        if 'Wifi is connected to "AndroidWifi"' not in wifi:
            return None
        service = self.shell("dumpsys", "connectivity")
        default = re.search(r"Active default network: (\d+)\b", service)
        if default and any("ni{WIFI" in line and f"network{{{default[1]}}}" in line
                           for line in service.splitlines()):
            return default[1]
        return None

    def await_fixture_wifi(self):
        # A fresh guest can briefly prefer AndroidWifi before switching
        # back to cellular. Observe one continuously selected network ID.
        # Select the fixture SSID at most once, before the first TCP control.
        selected = False
        candidate = since = None

        def ready():
            nonlocal selected, candidate, since
            current = self.default_wifi()
            if current is None:
                candidate = since = None
                if not selected:
                    from emulator_handover import select_radio
                    select_radio(self, "Wifi")
                    selected = True
                return False
            now = time.monotonic()
            if current != candidate:
                candidate, since = current, now
                return False
            return now - since >= 5

        try:
            wait(ready, "Wi-Fi did not settle", 60)
        except TimeoutError:
            raise RuntimeError("guest Wi-Fi was not selected before VPN setup") from None

    def start_app(self, *, return_from_settings=False):
        self.shell("wm", "dismiss-keyguard")
        # Android can keep VPN Settings above MainActivity in Keystone's
        # task. Bring the existing Activity back without stopping the VPN.
        # NEW_TASK | CLEAR_TOP | SINGLE_TOP, only on a disposable Settings visit.
        flags = ("-f", "0x34000000") if return_from_settings else ()
        return self.shell("am", "start", "-W", *flags, "-n", self.app + "/" + APP + ".MainActivity")

    def nodes(self):
        return fresh_nodes(self.shell, "/data/local/tmp/keystone-internet-ui.xml", self.app)

    def decline_notifications(self):
        """On a fresh emulator only, decline the optional prompt before VPN setup."""
        self.answer_notification_prompt(allow=False)

    def answer_notification_prompt(self, *, allow):
        if int(self.shell("getprop", "ro.build.version.sdk")) < 33:
            raise RuntimeError("Android 13+ required for the notification prompt")
        if allow and (self.shell("getprop", "ro.kernel.qemu").strip() != "1"
                      or self.shell("am", "get-current-user").strip() != "0"
                      or self.notification_permission() is not False):
            raise RuntimeError("Expected a fresh emulator with notifications off")
        label = "VPN notifications · off"
        self.click(label, scroll=True, package=self.app)
        controller = "com.android.permissioncontroller"

        def permission_dialog():
            tree = self.nodes()
            nodes = [node for node in tree if node.get("package") == controller]
            # API 35 can expose only a zero-height root while building the
            # permission window. Wait within the original observation budget.
            # Never tap again or retry a populated, unexpected request.
            if len(tree) == len(nodes) == 1:
                frame = nodes[0]
                if (frame.get("class") == "android.widget.FrameLayout"
                        and frame.get("enabled") == "true" and frame.get("clickable") == "false"
                        and not any(frame.get(key) for key in ("text", "content-desc", "resource-id"))
                        and re.fullmatch(r"\[[0-9]+,([0-9]+)\]\[[0-9]+,\1\]", frame.get("bounds", ""))):
                    return None
            return nodes

        nodes = ExitFixture.wait(permission_dialog, 15)
        role = "allow" if allow else "deny"
        buttons = [n for n in nodes if n.get("resource-id") == controller + f":id/permission_{role}_button"
                   and n.get("enabled") == "true" and n.get("clickable") == "true"
                   and (not allow or n.get("text", "").casefold() == "allow")]
        # The system may add Unicode direction markers around the application label.
        # Match the whole English AOSP request so "Keystone Preview" cannot pass for "Keystone".
        message = f"Allow {self.label} to send you notifications?"
        prompts = [n for n in nodes if re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "",
                                              n.get("text", "")).strip() == message]
        if len(buttons) != 1 or len(prompts) != 1:
            raise RuntimeError("Unexpected Android notification prompt")
        self.tap(buttons[0])
        label = "VPN notifications · on" if allow else label
        ExitFixture.wait(lambda: any(n.get("package") == self.app and n.get("text") == label
                                    for n in self.nodes()), 12)
        if self.notification_permission() is not allow:
            raise RuntimeError("Android notification permission was not granted" if allow
                               else "Android notification permission did not remain denied")
        self.click("Done", package=self.app)
        print("KNP:notifications:granted" if allow else "KNP:notifications:declined", flush=True)

    def notification_permission(self):
        permissions = self.shell("dumpsys", "package", self.app)
        matches = re.findall(r"^\s*android\.permission\.POST_NOTIFICATIONS: granted=(true|false)(?:,|$)",
                             permissions, re.M)
        return matches[0] == "true" if len(matches) == 1 else None

    def open_form(self):
        toggle = next((n for n in self.nodes() if n.get("package") == self.app and n.get("text") == "Settings"), None)
        if toggle is not None:
            self.tap(toggle)

    def device_id(self):
        self.open_form()
        def read():
            matches = [n.get("text") for n in self.nodes() if n.get("package") == self.app
                       and n.get("class") == "android.widget.TextView"
                       and re.fullmatch("[a-f0-9]{64}", n.get("text", ""))]
            if len(matches) > 1:
                raise RuntimeError("ambiguous Android device identity")
            return matches[0] if matches else None
        return ExitFixture.wait(read, 12)

    def choose_exit(self):
        self.open_form()
        nearby = next((n for n in self.nodes() if n.get("text") == "Nearby participants"), None)
        if nearby is not None and nearby.get("checked") == "true":
            self.tap(nearby)
        self.click("Internet through a chosen exit", scroll=True)

    def type_text(self, value):
        # Android can drop the tail of a long burst of injected key events
        # on a busy guest. Bound each burst and let the caller verify every
        # character in the focused field before advancing to the next step.
        for start in range(0, len(value), 16):
            self.shell("input", "text", shlex.quote(value[start:start + 16]))

    def enter_codes(self, hint, codes):
        # Avoid injecting a long contact list during the keyboard transition.
        # Back would close the prompt if the soft keyboard has already gone.
        # An ElementTree leaf is false in a Boolean context, even when it
        # represents a visible field. Wait for a non-empty collection.
        fields = ExitFixture.wait(
            lambda: [n for n in self.nodes() if n.get("package") == self.app
                     and n.get("enabled") != "false" and n.get("class") == "android.widget.EditText"
                     and n.get("text") in ("", hint) and n.get("hint") in (None, "", hint)], 12)
        if len(fields) != 1:
            raise RuntimeError("ambiguous code input")
        self.tap(fields[0])

        def ready():
            return any(n.get("class") == "android.widget.EditText" and n.get("focused") == "true"
                       and n.get("package") == self.app for n in self.nodes())

        wait(ready, "code field did not gain focus", 10)
        if "mInputShown=true" in self.shell("dumpsys", "input_method"):
            self.shell("input", "keyevent", "KEYCODE_BACK")
            wait(lambda: "mInputShown=true" not in self.shell("dumpsys", "input_method") and ready(),
                 "code input did not settle", 10)

        # A multiline 'input text' call mixes shifted punctuation, Enter and
        # another shifted prefix in one burst. Check each line before continuing.
        def entered():
            return next((n.get("text", "").split() for n in self.nodes()
                         if n.get("class") == "android.widget.EditText" and n.get("package") == self.app), [])

        for index, code in enumerate(codes):
            if index:
                self.shell("input", "keyevent", "KEYCODE_ENTER")
            self.type_text(code)
            try:
                wait(lambda: entered() == codes[:index + 1], "code field did not match test input", 12)
            except TimeoutError:
                print("Code entry mismatch", index + 1, "line lengths", [len(s) for s in entered()], flush=True)
                raise

    def pick_download(self, name):
        # Wait for DocumentsUI, not a matching label in the previous app.
        packages = ("com.android.documentsui", "com.google.android.documentsui")
        def chooser():
            return [n for n in self.nodes() if n.get("package") in packages
                    and (n.get("text") == name or n.get("content-desc") in ("Show roots", "Open navigation drawer"))]

        controls = ExitFixture.wait(chooser, 12)
        if not any(n.get("text") == name for n in controls):
            self.tap(controls[0])
            self.click("Downloads", package=controls[0].get("package"))
        selected = ExitFixture.wait(lambda: [n for n in chooser() if n.get("text") == name], 12)
        if len(selected) != 1:
            raise RuntimeError("Ambiguous file in Android document picker")
        self.tap(selected[0])

    def setup_code(self, fixture, *, document=False):
        self.open_form()
        host = "10.0.2.2"
        port = str(fixture.protected_port)
        fields = ["KNP1", fixture.node_id, fixture.pin, host, port, LOCAL4, LOCAL6, SERVICE4]

        def still_stopped():
            if any(self.tunnel_routes()) or "stage=dial" in self.run("logcat", "-d", "-s", "KeystonePath:I"):
                raise RuntimeError("VPN or dial appeared before setup code approval")
            tree = self.nodes()
            if not any(n.get("text") == "Stopped" for n in tree) or not any(
                n.get("text") == "Nearby participants" and n.get("checked") == "true" for n in tree
            ):
                raise RuntimeError("invalid or cancelled code changed the active profile")

        def response():
            tree = self.nodes()
            if any(n.get("text") in ("Use the selected exit?",
                                     "Invalid setup code or wrong device. Check with the operator.")
                   for n in tree if n.get("package") == self.app):
                return tree
            return None

        def review(values, *, operator_file=False):
            self.click("Enter setup code", scroll=True, package=self.app)
            code = "|".join(values)
            if not document:
                self.enter_codes("Setup code", [code])
                self.click("Review", package=self.app)
                return ExitFixture.wait(response, 12)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp, f"exit-{uuid.uuid4().hex[:8]}.txt")
                if operator_file:
                    # Use the operator's writer for the final approval. The
                    # preceding valid document also exercises CRLF on cancel.
                    from connection_code import write_document
                    write_document(path, *values[1:])
                else:
                    path.write_bytes((code + "\r\n").encode("ascii"))
                remote = "/sdcard/Download/" + path.name
                self.run("push", str(path), remote)
                try:
                    self.click("Open local .txt file…", package=self.app)
                    self.pick_download(path.name)
                    return ExitFixture.wait(response, 35)
                finally:
                    self.shell("rm", "-f", remote)

        version = int(re.search(r"\bversionCode=(\d+)\b", self.shell("dumpsys", "package", self.app))[1])
        rejected = [(1, fixture.pin), (2, fixture.node_id), (3, "::ffff:10.0.2.2"),
                    (4, "0" + port), (6, LOCAL4), (7, "localhost")]
        if version >= 25:
            rejected.extend([(3, LOCAL4), (3, ipaddress.ip_address(LOCAL6).exploded), (7, "255.255.255.255")])
        if document:
            if version < 28:
                raise RuntimeError("Setup document checks require Android client code 28 or newer")
            rejected = [(1, fixture.pin), (7, SERVICE4 + "\n" + "|".join(fields))]
        for index, value in rejected:
            invalid = fields.copy()
            invalid[index] = value
            if not any(n.get("text") == "Invalid setup code or wrong device. Check with the operator."
                       for n in review(invalid)):
                raise RuntimeError("invalid setup code accepted")
            self.click("OK")
            still_stopped()
        for cancel in (True, False):
            tree = review(fields, operator_file=document and not cancel)
            if not any(n.get("text") == "Use the selected exit?" for n in tree):
                raise RuntimeError("verified setup code was rejected")
            if version >= 48:
                from emulator_protection import notice_visible
                if not notice_visible(tree, self.app, int(self.shell("getprop", "ro.build.version.sdk")),
                                      version=version):
                    raise RuntimeError("Missing DNS disclosure before Android exit approval")
                print("KNP:dns-notice:" + ("cancel" if cancel else "review"), flush=True)
            review_text = next(n.get("text") for n in tree if n.get("resource-id") == "android:id/message")
            if (fixture.pin not in review_text.splitlines() or f"{host}:{port}" not in review_text
                    or "DNS  " + SERVICE4 not in review_text):
                raise RuntimeError("exit review omitted the identity, TLS contact or DNS")
            if version >= 23:
                assignments = [line[4:] for line in review_text.splitlines() if line.startswith("IP  ")]
                if len(assignments) != 1 or [ipaddress.ip_address(value) for value in assignments[0].split(", ")] != [
                    ipaddress.ip_address(LOCAL4), ipaddress.ip_address(LOCAL6)
                ]:
                    raise RuntimeError("exit review omitted the assigned tunnel addresses")
            if cancel:
                if version >= 35:
                    check_consent_windows(self.shell("dumpsys", "window", "windows"), self.app)
                    print("KNP:consent:secure-windows", flush=True)
                self.click("Cancel")
                still_stopped()
        print("Wrong-device and malformed setup codes rejected. Exit identity, DNS and cancellation verified.", flush=True)

    @staticmethod
    def bounds(node):
        match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if not match:
            raise RuntimeError("Invalid Android control bounds")
        x1, y1, x2, y2 = map(int, match.groups())
        if x1 >= x2 or y1 >= y2:
            raise RuntimeError("Empty Android control bounds")
        return x1, y1, x2, y2

    def tap(self, node):
        x1, y1, x2, y2 = self.bounds(node)
        self.shell("input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))

    def disconnect_exit(self, *, review=False):
        # An upgrade trial can start with an older Preview in this same guest.
        from emulator_profile import disconnect_exit
        versions = re.findall(r"\bversionCode=([1-9][0-9]*)\b", self.shell("dumpsys", "package", self.app))
        if len(versions) != 1:
            raise RuntimeError("Expected one installed Android client version")
        disconnect_exit(self, int(versions[0]), review=review)

    def click(self, label, scroll=False, package=None):
        def matches():
            return [node for node in self.nodes()
                    if node.get("text", "").casefold() == label.casefold()
                    and node.get("enabled") != "false"
                    and (package is None or node.get("package") == package)]

        if scroll:
            for _ in range(3):
                if found := matches():
                    self.tap(found[0])
                    return
                self.swipe()
        self.tap(ExitFixture.wait(matches, 10)[0])

    def swipe(self, *, reverse=False):
        view = ExitFixture.wait(lambda: [n for n in self.nodes() if n.get("class") == "android.widget.ScrollView"
                                         and n.get("package") == self.app], 10)[0]
        x1, y1, x2, y2 = self.bounds(view)
        x = str((x1 + x2) // 2)
        margin = (y2 - y1) // 6
        start, end = y2 - margin, y1 + margin
        if reverse:
            start, end = end, start
        self.shell("input", "swipe", x, str(start), x, str(end), "450")

    def reveal_field(self, tree, field):
        # A short Preview display can expose just a few pixels of the next
        # input. Scroll before the first tap, never replay entered text.
        view = next((n for n in tree if n.get("class") == "android.widget.ScrollView"
                     and n.get("package") == self.app), None)
        if view is None:
            return True  # e.g. the profile name dialog
        _, top, _, bottom = self.bounds(view)
        _, first, _, last = self.bounds(field)
        visible = min(last, bottom) - max(first, top)
        if (top < first and last < bottom) or visible >= max(1, min(64, (bottom - top) // 20)):
            return True
        self.swipe(reverse=first <= top)
        return False

    def enter(self, label, value):
        for _ in range(5):
            tree = self.nodes()
            field = next(
                (
                    node
                    for node in tree
                    if label in (node.get("text"), node.get("hint"))
                    and node.get("package") == self.app
                    and node.get("class") == "android.widget.EditText"
                ),
                None,
            )
            if field is not None:
                if field.get("enabled") == "false" or field.get("focusable") == "false":
                    raise RuntimeError("Profile field is not editable")
                if not self.reveal_field(tree, field):
                    continue
                self.fill_field(field, label, value)
                return
            self.swipe()
        raise LookupError(f"input {label} not visible")

    def enter_profile_name(self, value):
        self.enter_dialog_field("Profile name", value, "Save", "Profile name")

    def open_contact_picker(self, pin):
        if not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise RuntimeError("Invalid fixture contact identity")
        self.click("Manage backup contacts", scroll=True, package=self.app)
        self.click("Import signed invitation…", package=self.app)
        self.enter_dialog_field("Full NodeId from the operator", pin, "Choose file", "Contact identity",
                                title="Verify the contact identity", submit=True)

    def enter_dialog_field(self, label, value, positive, description, *, title=None, submit=False):
        # A snapshot can still show the underlying form, or Android may omit
        # the blank field's hint. Never swipe through a separate dialog.

        def prompt():
            tree = [n for n in self.nodes() if n.get("package") == self.app]
            if any(n.get("text") == "Complete the connection fields first." for n in tree):
                raise RuntimeError("Profile validation failed before the name prompt")
            if title is not None and sum(n.get("text") == title for n in tree) != 1:
                return None
            actions = []
            for role, text in (("button1", positive), ("button2", "Cancel")):
                matches = [n for n in tree if n.get("resource-id") == "android:id/" + role
                           and n.get("text", "").casefold() == text.casefold()
                           and n.get("enabled") == "true" and n.get("clickable") == "true"]
                if len(matches) != 1:
                    return None
                actions.append(matches[0])
            fields = [n for n in tree if n.get("class") == "android.widget.EditText"]
            if len(fields) != 1:
                return None
            field = fields[0]
            if (field.get("hint") not in (None, "", label)
                    or field.get("enabled") != "true" or field.get("focusable") != "true"):
                return None
            return field, actions[0]

        def blank():
            current = prompt()
            return current if current and current[0].get("text") in ("", label) else None

        try:
            field = ExitFixture.wait(blank, 15)[0]
        except TimeoutError:
            raise RuntimeError(f"{description} prompt did not become editable") from None
        self.fill_field(field, label, value, dialog=prompt)
        if submit:
            # Use the freshly verified window, including the complete PIN,
            # after the keyboard closes. Never repeat a file-picker tap.
            current = prompt()
            if not current or current[0].get("text") != value:
                raise RuntimeError("Contact identity changed before opening the file picker")
            self.tap(current[1])

    def fill_field(self, field, label, value, *, dialog=None):
        def focused():
            if dialog is not None:
                current = dialog()
                return [current[0]] if current and current[0].get("focused") == "true" else []
            return [n for n in self.nodes() if n.get("class") == "android.widget.EditText"
                    and n.get("package") == self.app and n.get("focused") == "true"]

        self.tap(field)
        wait(lambda: any(n.get("text") in ("", label) and n.get("hint") in (None, "", label)
                         for n in focused()),
             "profile field did not gain focus", 10)
        self.type_text(value)
        wait(lambda: any(n.get("text") == value for n in focused()),
             "profile field did not match test input", 10)
        if "mInputShown=true" in self.shell("dumpsys", "input_method"):
            self.shell("input", "keyevent", "KEYCODE_BACK")
            wait(lambda: "mInputShown=true" not in self.shell("dumpsys", "input_method"),
                 "profile keyboard did not close", 10)

    def probe_start(self, action, port=0, reset=True):
        record = uuid.uuid4().hex[:12]
        if reset:
            self.shell("am", "force-stop", PROBE)
        self.shell(
            "am",
            "start",
            "-W",
            # A second Activity is required while the original probe socket is
            # alive; the default single task would reuse the first Activity.
            *(("-f", "0x18000000") if not reset else ()),
            "-n",
            PROBE + "/.VpnProbe",
            "--es",
            "action",
            action,
            "--es",
            "record",
            record,
            "--es",
            "destination",
            "10.0.2.2",
            "--ei",
            "port",
            str(port),
        )
        return record

    def probe_rows(self, record):
        prefix = record + " "
        rows = [
            line[len(prefix):]
            for line in self.run("logcat", "-b", "main", "-d", "-v", "raw", "-s", "KeystoneProbe:I").splitlines()
            if line.startswith(prefix)
        ]
        if any(line.startswith("SUITE/") or line == "PASS suite" for line in rows):
            from emulator_endurance import suite_receipt
            return suite_receipt(rows)
        return rows

    def probe_result(self, record, expected, timeout=35):
        def read():
            rows = self.probe_rows(record)
            if any(line.startswith((expected, "FAIL", "NO CONNECTION", "PASS ")) for line in rows):
                return rows
            return None

        rows = ExitFixture.wait(read, timeout)
        if expected != "PASS controls":
            print("\n".join(rows), flush=True)
        if expected.startswith("NO CONNECTION"):
            valid = (len(rows) == 1 and re.fullmatch(r"NO CONNECTION (timeout|unreachable|denied|refused)", rows[0])
                     and (expected == "NO CONNECTION" or rows[0] == expected))
        elif expected == "PASS suite":
            from emulator_endurance import check_suite
            check_suite(rows)
            return rows
        elif expected.startswith("PASS "):
            valid = (rows[-1:] == [expected]
                     and not any(row.startswith(("FAIL", "NO CONNECTION", "PASS ")) for row in rows[:-1]))
        else:
            valid = (not any(row.startswith(("FAIL", "NO CONNECTION")) for row in rows)
                     and expected in rows)
        if not valid:
            if expected == "PASS controls":
                from emulator_controls import IncompleteControls
                raise IncompleteControls(rows)
            raise RuntimeError(f"probe missing {expected!r}")
        return rows

    def probe(self, action, expected, port=0, timeout=35):
        return self.probe_result(self.probe_start(action, port), expected, timeout)

    def tunnel_routes(self):
        return tuple(
            "default dev tun" in self.shell("ip", *family, "route", "show", "table", "all")
            for family in ((), ("-6",))
        )

    def tunnel(self, present, seconds=25):
        ExitFixture.wait(lambda: self.tunnel_routes() == (present, present), seconds)

    def reconnect(self, pin, *, after_forget=False):
        self.click("Connect", scroll=True)
        actions = set()

        def advance():
            tree = self.nodes()
            routes = self.tunnel_routes()
            if after_forget and any(routes):
                raise RuntimeError("VPN routes reappeared without fresh Android approval")

            def button(package, resource, label):
                return next((n for n in tree if n.get("package") == package
                             and n.get("class") == "android.widget.Button"
                             and n.get("resource-id") == "android:id/" + resource
                             and n.get("text", "").casefold() == label), None)

            exit_approval = button(self.app, "button1", "use internet exit")
            if exit_approval is not None:
                if not any(n.get("package") == self.app and
                           pin in n.get("text", "").splitlines() for n in tree):
                    raise RuntimeError("exit approval did not identify the expected fixture")
                if "exit" not in actions:
                    self.tap(exit_approval)
                    actions.add("exit")
                return False
            vpn = "com.android.vpndialogs"
            if any(n.get("package") == vpn for n in tree):
                action = button(vpn, "button2", "cancel") if after_forget else button(vpn, "button1", "ok")
                if action is None:
                    raise RuntimeError("unrecognized Android VPN consent dialog")
                if "android" not in actions:
                    self.tap(action)
                    actions.add("android")
                return False
            if after_forget:
                return "android" in actions and any(n.get("package") == self.app for n in tree)
            return all(routes)

        try:
            ExitFixture.wait(advance, 30)
        except TimeoutError as error:
            expected = "fresh Android VPN consent" if after_forget else "both VPN routes"
            raise RuntimeError(f"reconnect did not reach {expected}") from error
        if after_forget:
            self.tunnel(False)

    def settings(self):
        self.shell(
            "am",
            "start",
            "-W",
            "-f",
            "0x10008000",
            "-a",
            "android.settings.VPN_SETTINGS",
        )
        tree = self.nodes()
        if any(n.get("text") == "Always-on VPN" for n in tree) and any(
            n.get("content-desc") == self.label for n in tree
        ):
            return
        gears = [
            n
            for n in tree
            if n.get("resource-id", "").rsplit("/", 1)[-1] == "settings_button"
            or n.get("content-desc", "").casefold() == "settings"
        ]
        if len(gears) != 1:
            raise RuntimeError(
                "expected a single VPN app settings button in the disposable emulator"
            )
        self.tap(gears[0])

    def confirm_settings(self):
        labels = {"ok", "turn on", "allow"}
        for n in self.nodes():
            if (
                n.get("text", "").casefold() in labels
                and n.get("class") == "android.widget.Button"
            ):
                self.tap(n)
                return

    def lockdown(self, enable, *, check_policy=False):
        self.settings()
        self.click("Always-on VPN")
        self.confirm_settings()
        if enable:
            if check_policy:
                from emulator_protection import check_protection
                check_protection(self, "always")
                self.settings()
            self.click("Block connections without VPN")
            self.confirm_settings()
        expected_app = self.app if enable else "null"
        expected_lock = "1" if enable else "0"
        ExitFixture.wait(
            lambda: (
                self.shell("settings", "get", "secure", "always_on_vpn_app").strip()
                == expected_app
                and self.shell(
                    "settings", "get", "secure", "always_on_vpn_lockdown"
                ).strip()
                == expected_lock
            ),
            12,
        )

    def reboot(self):
        self.run("reboot")
        self.run("wait-for-device", timeout=70)
        ExitFixture.wait(
            lambda: self.shell("getprop", "sys.boot_completed").strip() == "1", 80
        )
        self.shell("wm", "dismiss-keyguard")

    def ready(self, stable_checks=1):
        stable = 0

        def read_only_echo():
            nonlocal stable
            try:
                self.probe("ready", "PASS exit ready", timeout=5)
                stable += 1
            except (RuntimeError, TimeoutError):
                stable = 0
            if stable >= stable_checks:
                return True
            time.sleep(2)
            return False

        ExitFixture.wait(read_only_echo, 40)

    def verify_lockdown(self, fixture, offline_boot=False, controls=None, *, check_policy=False, dns=None,
                        backup_dns=None):
        if check_policy:
            from emulator_protection import check_protection
            check_protection(self, "off")
        self.lockdown(True, check_policy=check_policy)
        self.tunnel(True)
        self.ready()
        if check_policy:
            check_protection(self, "blocked")
        self.probe("socket", "NO CONNECTION", fixture.direct_port)
        if (dns or backup_dns) and not re.fullmatch("[1-9][0-9]{0,8}", self.shell("pidof", self.app).strip()):
            raise RuntimeError("Missing original Android VPN process")
        self.shell("am", "force-stop", self.app)
        self.probe("socket", "NO CONNECTION", fixture.direct_port)
        if controls:
            controls.check(self, "forced-stop")
        if dns:
            dns.check(self, "forced-stop")
        check_decoy(fixture, 1, "lockdown leaked when the VPN app was forcibly stopped")
        self.start_app()
        try:
            self.tunnel(True, seconds=4)
        except TimeoutError:
            self.reconnect(fixture.pin)
        self.ready()
        self.probe("suite", "PASS suite", timeout=60)
        if backup_dns:
            # Exercise recovery on the original boot before a reboot can
            # reset the resolver. The setup guest still tests the stopped VPN.
            controls.check(self, "restarted")
            backup_dns.check(self, "restarted")
        if offline_boot:
            from emulator_handover import select_radio
            select_radio(self, "Offline")
        self.reboot()
        self.tunnel(True)
        if offline_boot:
            self.probe("socket", "NO CONNECTION", fixture.direct_port)
            check_decoy(fixture, 1, "direct connection after offline boot")
            select_radio(self, "Wifi")
            print("Always-on VPN armed after offline boot; restored the fixture Wi-Fi underlay", flush=True)
        # Android can move the VPN to another physical network while its boot
        # connectivity detection settles. These are read-only readiness echoes.
        self.ready(stable_checks=3)
        self.probe("suite", "PASS suite", timeout=60)
        self.probe("socket", "NO CONNECTION", fixture.direct_port)
        if controls:
            controls.check(self, "reboot")
        if dns:
            dns.check(self, "reboot")
        if backup_dns:
            backup_dns.check(self, "reboot")
        if check_policy:
            check_protection(self, "reboot")
        check_decoy(fixture, 1, "reboot with lockdown leaked to the ordinary network")
        print(
            "Android Always-on restored the same gateway after reboot; lockdown blocked the underlay decoy through force-stop and reboot",
            flush=True,
        )
        self.lockdown(False)

    def verify_revoke(self, direct_port, pin):
        self.start_app()
        self.reconnect(pin)
        self.probe("socket", "NO CONNECTION", direct_port)
        self.settings()
        self.click("Forget VPN")
        button = next(
            (
                node
                for node in self.nodes()
                if node.get("text", "").casefold() in {"forget", "ok"}
                and node.get("class") == "android.widget.Button"
            ),
            None,
        )
        if button is None:
            raise RuntimeError("expected native VPN permission revocation confirmation")
        self.tap(button)
        self.tunnel(False)
        self.probe("socket", "PASS direct socket", direct_port)
        self.start_app()
        self.reconnect(pin, after_forget=True)
        print(
            "Android Forget VPN removed both default routes, restored ordinary routing and required fresh Android consent",
            flush=True,
        )


def check_decoy(fixture, expected, reason):
    # Even an extra handshake without a payload is evidence of a direct path.
    if len(fixture.direct_connections) != expected or fixture.direct_bytes != [b"\x0b"] * expected:
        raise RuntimeError(reason)


def check_disconnect_screen(guest):
    """Check UI, selected service and both route tables before leaving for the socket probe."""
    from emulator_smoke import wait_for_tun_removal
    from install import ActiveVpn, check_vpn_stopped

    def ready():
        own = [n for n in guest.nodes() if n.get("package") == guest.app]
        actions = [n for n in own if n.get("text") in ("Connect", "Disconnect")]
        if (len(actions) != 1 or actions[0].get("text") != "Connect"
                or actions[0].get("class") != "android.widget.Button"
                or any(actions[0].get(flag) != "true" for flag in ("enabled", "clickable"))
                or any(n.get("text") in ("Disconnecting…", "VPN session profile") for n in own)):
            return False
        try:
            check_vpn_stopped(guest.shell, guest.app)
        except ActiveVpn:
            return False
        return guest.tunnel_routes() == (False, False)

    try:
        ExitFixture.wait(ready, 15)
    except TimeoutError:
        raise RuntimeError("Android VPN shutdown not confirmed") from None
    wait_for_tun_removal(guest.shell, guest.nodes, guest.app)
    print("KNP:disconnect:service-routes-ui", flush=True)


def main():
    from emulator_endurance import INTERVAL, INTERVALS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb-port", type=int, default=5049)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--preview", action="store_true", help="expect the separate Keystone Preview APK")
    parser.add_argument("--upgrade-preview", nargs=3, metavar=("NEW_APK", "NEW_SHA256", "SIGNER_SHA256"),
                        help="update a configured Preview, then reconnect with the original approved profile")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    load = parser.add_mutually_exclusive_group()
    load.add_argument("--check-load", action="store_true",
                      help="measure ordinary TCP RTT during verified IPv4 and IPv6 HTTPS downloads")
    load.add_argument("--compare-load-modes", action="store_true",
                      help="repeat the load test in Normal, Low Latency, Economy and again in Normal")
    parser.add_argument("--check-upload", action="store_true",
                        help="measure TCP replies while writing verified HTTPS uploads over IPv4 and IPv6")
    parser.add_argument("--resume-download", choices=("v4", "v6"),
                        help="interrupt an HTTPS download and verify range recovery in a fresh app process")
    parser.add_argument("--endurance-minutes", type=int,
                        help="repeat the application suite after gateway recovery for a fixed duration")
    parser.add_argument("--endurance-interval-seconds", type=int, choices=INTERVALS,
                        help="schedule one complete suite per interval, default 120 seconds")
    parser.add_argument("--endurance-without-webview", action="store_true",
                        help="measure the ordinary socket and HTTPS app on guests without a working WebView")
    parser.add_argument("--check-direct-families", action="store_true",
                        help="require working TCP and UDP controls on both emulator host aliases before and after VPN")
    parser.add_argument("--check-doze-outage", action="store_true",
                        help="verify the original VPN through two minutes of forced deep idle with the gateway stopped")
    parser.add_argument("--check-dns-paths", action="store_true",
                        help="check Android default DNS with a disposable -dns-server 127.0.0.1 underlay")
    parser.add_argument("--check-backup-dns", action="store_true",
                        help="check backup DNS through gateway loss and offline reboot in a separate guest")
    parser.add_argument(
        "--check-lockdown",
        action="store_true",
        help="force-stop and reboot the disposable emulator under Android Always-on and lockdown",
    )
    parser.add_argument("--check-vpn-protection", action="store_true",
                        help="compare the displayed VPN blocking state with Android through reboot")
    parser.add_argument("--check-exit-retry", action="store_true",
                        help="restart only the worker during an extra gateway outage on unmetered Wi-Fi")
    parser.add_argument(
        "--focus-lockdown",
        action="store_true",
        help="skip the independent gateway-restart suite",
    )
    parser.add_argument(
        "--check-revoke",
        action="store_true",
        help="use Android Settings to forget an active VPN",
    )
    parser.add_argument(
        "--check-handover",
        action="store_true",
        help="exercise repeat radio changes, a kept TCP socket, both radios down and screen lock",
    )
    parser.add_argument("--compare-bound", nargs="?", const="second", choices=("first", "second"),
                        help="also hold a separate application socket explicitly bound to the VPN")
    notifications = parser.add_mutually_exclusive_group()
    notifications.add_argument("--check-notification-denial", action="store_true",
                               help="decline the optional notification request before connecting on Android 13+")
    notifications.add_argument("--check-languages", action="store_true",
                               help="approve notifications and verify English and Russian on an active AOSP 35 VPN")
    parser.add_argument("--check-session-modes", action="store_true",
                        help="change live mode with one ordinary TCP socket and reconnect with saved settings")
    parser.add_argument("--check-mode-tile", action="store_true",
                        help="use the optional system tile while a separate app remains resumed")
    parser.add_argument("--check-session-profile", action="store_true",
                        help="verify a protected session profile for the direct fixture and restore the editor")
    parser.add_argument("--check-exit-approval", action="store_true",
                        help="revoke exit approval on the disconnected disposable guest and reopen for review")
    parser.add_argument("--check-backup-contact", action="store_true",
                        help="check the signed alternative in an open profile dialog across exit loss and recovery")
    parser.add_argument("--check-battery-saver", action="store_true",
                        help="check automatic Economy and recovery with Android Battery Saver on a fresh emulator")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--check-setup-code", action="store_true",
                        help="exercise direct TLS exit setup, wrong-device codes, cancellation and explicit approval")
    setup.add_argument("--check-setup-document", action="store_true",
                        help="exercise local code files, wrong-device and multiline rejection, cancellation and approval")
    setup.add_argument("--check-backup", action="store_true",
                        help="import a signed alternative using DocumentsUI and recover from an unreachable primary")
    parser.add_argument("--offline-boot", action="store_true", help="boot under lockdown with both virtual radios off, then restore fixture Wi-Fi")
    args = parser.parse_args()
    if args.upgrade_preview:
        if not (args.preview and args.check_setup_code and args.check_direct_families and args.check_dns_paths):
            parser.error("--upgrade-preview requires --preview --check-setup-code --check-direct-families --check-dns-paths")
        if (args.check_lockdown or args.check_doze_outage or args.check_handover or args.check_languages or
                args.endurance_minutes is not None):
            parser.error("use a separate guest for the Preview upgrade")
        args.check_session_profile = True
    if args.check_direct_families and args.focus_lockdown:
        parser.error("direct family controls require the gateway restart test")
    if args.resume_download and (not args.check_direct_families or args.check_backup or args.check_handover):
        parser.error("download recovery requires direct controls and a single exit")
    if args.check_doze_outage and (not args.check_direct_families or args.check_lockdown):
        parser.error("Doze outage requires dual-stack controls on an independent guest without lockdown")
    report = args.evidence / "android-endurance.json"
    interval = args.endurance_interval_seconds or INTERVAL
    suite_timeout = 60
    if args.endurance_interval_seconds is not None and args.endurance_minutes is None:
        parser.error("--endurance-interval-seconds requires --endurance-minutes")
    if args.endurance_without_webview and args.endurance_minutes is None:
        parser.error("--endurance-without-webview requires --endurance-minutes")
    if args.endurance_minutes is not None:
        if (not 2 <= args.endurance_minutes <= 1440 or args.endurance_minutes * 60 % interval
                or args.focus_lockdown):
            parser.error("endurance requires 2–1440 minutes, whole intervals and the gateway restart test")
        if interval > INTERVAL:
            # Bound host-side observation on slower emulators. All socket,
            # TLS and application timeouts in the probe APK stay unchanged.
            suite_timeout = interval - 30
        if report.exists():
            parser.error("use an evidence directory without an existing endurance result")
        worker_hash = hashlib.sha256(args.binary.read_bytes()).hexdigest()
    if args.compare_bound and not args.check_handover:
        parser.error("--compare-bound requires --check-handover")
    if args.offline_boot and not args.check_lockdown:
        parser.error("--offline-boot requires --check-lockdown")
    if args.check_vpn_protection and not args.check_lockdown:
        parser.error("--check-vpn-protection requires --check-lockdown")
    if args.check_exit_retry and not args.check_direct_families:
        parser.error("--check-exit-retry requires --check-direct-families")
    if args.check_dns_paths and not args.check_direct_families:
        parser.error("--check-dns-paths requires --check-direct-families")
    if args.check_dns_paths and args.focus_lockdown:
        parser.error("--check-dns-paths requires the gateway failure and recovery stages")
    if args.check_backup_dns:
        if args.check_dns_paths or args.check_doze_outage or args.check_vpn_protection:
            parser.error("use a separate guest for backup DNS recovery")
        if not (args.check_backup_contact and args.check_direct_families and args.offline_boot):
            parser.error("--check-backup-dns requires --check-backup-contact --check-direct-families --offline-boot")
    if args.check_session_profile and (args.check_backup or args.focus_lockdown or args.check_handover):
        parser.error("--check-session-profile requires the direct exit fixture")
    if args.check_exit_approval and (not args.check_session_profile or args.check_revoke
                                     or args.check_lockdown or args.endurance_minutes is not None):
        parser.error("--check-exit-approval requires a separate direct --check-session-profile guest")
    if args.check_backup_contact and (not args.check_backup or args.focus_lockdown):
        parser.error("--check-backup-contact requires --check-backup and the gateway restart test")
    if args.focus_lockdown and not args.check_lockdown:
        parser.error("--focus-lockdown requires --check-lockdown")
    default4 = subprocess.check_output(["ip", "route", "show", "default"])
    default6 = subprocess.check_output(["ip", "-6", "route", "show", "default"])
    if default4 or default6:
        parser.error("run in the emulator's isolated host network namespace")
    args.evidence.mkdir(exist_ok=True, parents=True)
    guest = Emulator(["adb", "-P", str(args.adb_port), "-s", args.serial], preview=args.preview)
    if (
        not args.serial.startswith("emulator-")
        or guest.shell("getprop", "ro.kernel.qemu").strip() != "1"
    ):
        parser.error("requires a disposable emulator")
    for package in (APP, APP + ".preview", PROBE):
        if subprocess.run(
            guest.adb + ["shell", "pm", "path", package],
            capture_output=True,
            check=False,
        ).stdout.strip():
            parser.error("requires a fresh emulator without the VPN and probe APKs")
    client_hash = hashlib.sha256(args.apk.read_bytes()).hexdigest()
    upgrade = None
    if args.upgrade_preview:
        from emulator_preview_upgrade import PreviewUpgrade
        upgrade = PreviewUpgrade(args, guest, client_hash)
    guest.run("install", str(args.apk.resolve()))
    guest.verify_apk(guest.app, client_hash)
    guest.start_app()
    node = guest.device_id()
    if args.check_notification_denial:
        print("KNP:phase:notifications", flush=True)
        guest.decline_notifications()
    if args.check_languages:
        print("KNP:phase:notifications", flush=True)
        if guest.shell("getprop", "ro.build.version.sdk").strip() != "35" or any(guest.tunnel_routes()):
            raise RuntimeError("Expected an idle AOSP 35 emulator")
        guest.answer_notification_prompt(allow=True)
    from emulator_controls import DirectControls
    from emulator_dns import DnsControls
    dns_observer = contextlib.nullcontext()
    if args.check_dns_paths:
        dns_observer = DnsControls(lockdown=args.check_lockdown, doze=args.check_doze_outage,
                                   upgrade=upgrade is not None, lookup=args.check_lockdown)
    elif args.check_backup_dns:
        dns_observer = DnsControls(backup=True, lookup=True)
    with (
        tempfile.TemporaryDirectory() as work,
        ExitFixture(
            args.binary.resolve(),
            node,
            Path(work),
            args.evidence / "exit-services.jsonl",
        ) as fixture,
        (DirectControls() if args.check_direct_families else contextlib.nullcontext()) as controls,
        dns_observer as dns,
    ):
        probe = Path(work, "probe.apk")
        run(Path(__file__).parent / "probe/build.sh", fixture.ca, probe)
        probe_hash = hashlib.sha256(probe.read_bytes()).hexdigest()
        guest.run("install", "-r", str(probe))
        guest.verify_apk(PROBE, probe_hash)
        # Every guest gets a freshly signed probe containing its own test CA.
        # Keep its digest for standalone browser and transfer runs too.
        print("KNP:probe-sha256:" + probe_hash, flush=True)
        guest.await_fixture_wifi()
        guest.probe("initial", "PASS direct socket", fixture.direct_port)
        if controls:
            controls.check(guest, "before")
        if dns:
            dns.check(guest, "before")
        check_decoy(fixture, 1, "initial control did not reach only the expected listener")
        print("Direct control passed before VPN setup", flush=True)
        guest.start_app()
        using_code = args.check_setup_code or args.check_setup_document
        fixture.profile_resolvers = profile_resolvers(using_code)
        if args.check_setup_code:
            from install import ActiveVpn, check_vpn_stopped
            check_vpn_stopped(guest.shell, guest.app)
        if using_code:
            print("KNP:phase:setup-code", flush=True)
            guest.setup_code(fixture, document=args.check_setup_document)
        else:
            print("KNP:phase:manual-profile", flush=True)
            guest.choose_exit()
            for label, value in (
                ("64 hexadecimal digits", fixture.pin),
                ("Numeric IP and port", f"10.0.2.2:{1 if args.check_backup else fixture.protected_port}"),
                ("IPv4 from exit operator", LOCAL4),
                ("IPv6 from exit operator", LOCAL6),
                ("One or two numeric IPs, comma-separated", ",".join(fixture.profile_resolvers)),
            ):
                guest.enter(label, value)
        if args.check_backup:
            print("KNP:phase:profile-restore", flush=True)
            guest.click("Saved profiles", scroll=True)
            guest.click("Save current settings…", package=guest.app)
            guest.enter_profile_name("Fixture")
            guest.click("Save", package=guest.app)
            guest.click("Saved profiles", scroll=True)
            guest.click("Fixture")
            guest.click("Load profile")
            invite = Path(work, "keystone-approved.json")
            pin = subprocess.check_output(worker_command(args.binary.resolve(), "invite", "--state-dir", Path(work, "exit"),
                "--tls-endpoint", f"10.0.2.2:{fixture.protected_port}", "--output", invite), text=True).strip()
            assert pin == fixture.pin
            guest.run("push", str(invite), "/sdcard/Download/keystone-approved.json")
            print("KNP:phase:backup-invitation", flush=True)
            guest.open_contact_picker(pin)
            print("KNP:phase:file-picker", flush=True)
            guest.pick_download("keystone-approved.json")
            guest.click("Allow contact", package=guest.app)
        print("KNP:phase:exit-consent", flush=True)
        if args.check_handover:
            fixture.stop(fixture.node)
        if not using_code:
            guest.click("Connect", scroll=True)
        if args.check_backup_contact:
            from emulator_profile import check_backup_review
            check_backup_review(guest, fixture)
        guest.click("Use internet exit", package=guest.app)
        guest.click("OK", package="com.android.vpndialogs")
        guest.tunnel(True)
        print("KNP:phase:initial-route", flush=True)
        if args.check_setup_code:
            try:
                check_vpn_stopped(guest.shell, guest.app)
            except ActiveVpn:
                print("KNP:installer:active-vpn-refused", flush=True)
            else:
                raise RuntimeError("Installer failed to recognize the running VPN")
        if args.check_handover:
            guest.probe("socket", "NO CONNECTION", fixture.direct_port)
            check_decoy(fixture, 1, "direct connection during VPN initial setup before authentication")
            print(
                "Both default routes installed before exit authentication; independent direct decoy blocked",
                flush=True,
            )
            fixture.start_gateway()
        guest.ready()
        print(
            "Android installed IPv4 and IPv6 default routes through the VPN", flush=True
        )
        if upgrade:
            upgrade.exercise(guest, node, controls, dns)
        if args.check_session_profile:
            from emulator_profile import profile_check
            profile_check(guest, fixture, "en")
        if args.check_languages:
            from emulator_language import check_languages
            check_languages(guest, node, review=fixture if args.check_session_profile else None)
        if args.check_session_modes:
            from emulator_session import check_session_modes
            check_session_modes(guest, fixture)
        if args.check_mode_tile:
            from emulator_tile import check_tile
            check_tile(guest)
            check_decoy(fixture, 1, "Direct traffic during Android Quick Settings changes")
        if args.check_battery_saver:
            from emulator_saver import check_battery_saver
            check_battery_saver(guest, fixture)
        if args.check_exit_retry:
            from emulator_retry import check_retry
            check_retry(guest, fixture, controls, review=args.check_session_profile)
        if args.check_handover:
            from emulator_handover import verify_handover

            print("KNP:phase:handover", flush=True)
            verify_handover(guest, fixture, args.evidence, args.compare_bound)
        if args.compare_load_modes:
            from emulator_load import compare
            print("KNP:phase:load", flush=True)
            compare(guest, fixture, upload=args.check_upload)
        elif args.check_load:
            print("KNP:phase:load", flush=True)
            guest.probe("latency", "PASS load", timeout=180)
            guest.tunnel(True)
            check_decoy(fixture, 1, "direct traffic during load measurement")
        if args.check_upload and not args.compare_load_modes:
            print("KNP:phase:load", flush=True)
            guest.probe("upload", "PASS upload", timeout=180)
            guest.tunnel(True)
            check_decoy(fixture, 1, "direct traffic during upload")
        if not args.focus_lockdown:
            print("KNP:phase:applications", flush=True)
            guest.probe("suite", "PASS suite", timeout=suite_timeout)
            if args.endurance_without_webview:
                print("KNP:coverage:WebView excluded from this endurance run", flush=True)
            else:
                guest.probe("browser", "PASS WebView HTTPS")
            guest.probe("socket", "NO CONNECTION", fixture.direct_port)
            check_decoy(fixture, 1, "full VPN leaked to underlay")
            if controls:
                controls.check(guest, "active")
            if dns:
                dns.check(guest, "active")
            notices = None
            if args.check_languages:
                from emulator_language import ExitNotices
                notices = ExitNotices(guest)
                notices.check(guest, "active")
            print("KNP:phase:gateway-loss", flush=True)
            if args.check_doze_outage:
                from emulator_doze import check_outage
                from emulator_language import vpn_session
                page_size = int(guest.shell("getconf", "PAGESIZE"))
                if page_size not in (4096, 16384, 65536):
                    raise RuntimeError("Unexpected Android kernel units")
                prior_session = vpn_session(guest, page_size)
            if args.check_backup_contact:
                from emulator_profile import profile_check
                profile_check(guest, fixture, "backup-outage")
            else:
                if args.resume_download:
                    from emulator_resume import Transfer
                    download = Transfer(guest, args.resume_download)
                fixture.stop(fixture.node)
                if args.resume_download:
                    download.interrupted(guest, fixture)
            guest.probe("socket", "NO CONNECTION", fixture.direct_port)
            guest.tunnel(True)
            if controls:
                controls.check(guest, "gateway-down")
            if dns:
                dns.check(guest, "gateway-down")
            if notices:
                notices.check(guest, "gateway-down")
            check_decoy(fixture, 1, "VPN leaked when the gateway stopped")
            if args.check_doze_outage:
                check_outage(guest, controls, page_size, prior_session, dns=dns)
                check_decoy(fixture, 1, "Direct traffic on wake with the gateway down")
            print(
                "Gateway loss kept both VPN default routes and blocked the directly reachable TCP decoy",
                flush=True,
            )
            fixture.start_gateway()
            if args.check_doze_outage:
                print("KNP:phase:doze-reconnect", flush=True)
                restarted = time.monotonic()
            guest.ready()
            if args.check_doze_outage:
                ready_ms = int((time.monotonic() - restarted) * 1000)
                if not 0 < ready_ms < 40000:
                    raise RuntimeError("Exit recovery after Doze exceeded the readiness deadline")
                print(f"KNP:doze:ready:{ready_ms}", flush=True)
            guest.probe("suite", "PASS suite", timeout=suite_timeout)
            if controls:
                controls.check(guest, "recovered")
            if args.check_doze_outage:
                if vpn_session(guest, page_size) != prior_session:
                    raise RuntimeError("VPN session changed during the Doze outage")
                print("KNP:doze:recovered", flush=True)
            if dns:
                dns.check(guest, "recovered")
            if notices:
                notices.check(guest, "recovered")
            if args.check_backup_contact:
                profile_check(guest, fixture, "backup-restored")
            elif args.resume_download:
                download.finish(guest)
            if args.endurance_minutes is not None:
                from emulator_endurance import measure, summarize
                print("KNP:phase:endurance", flush=True)
                endurance = measure(guest, fixture, args.endurance_minutes, interval)
                guest.probe("socket", "NO CONNECTION", fixture.direct_port)
                check_decoy(fixture, 1, "Direct traffic after the Android endurance interval")
        if args.check_lockdown:
            print("KNP:phase:lockdown", flush=True)
            guest.verify_lockdown(fixture, args.offline_boot, controls, check_policy=args.check_vpn_protection,
                                  dns=dns if args.check_dns_paths else None,
                                  backup_dns=dns if args.check_backup_dns else None)
        print("KNP:phase:disconnect", flush=True)
        guest.start_app()
        # Android can tear down the VPN when the user turns Always-on off.
        # Exercise the actual manual stop action on a live dual-stack tunnel.
        if args.check_lockdown and guest.tunnel_routes() == (False, False):
            print("Android removed the VPN after Always-on was disabled. Reconnecting the saved exit.", flush=True)
            guest.reconnect(fixture.pin)
            guest.ready()
            # The readiness probe runs in its own foreground Activity.
            guest.start_app()
        guest.tunnel(True)
        ExitFixture.wait(lambda: any(n.get("package") == guest.app and n.get("text") == "Disconnect"
                                     and n.get("enabled") == "true" for n in guest.nodes()), 15)
        guest.disconnect_exit(review=args.check_exit_approval)
        guest.tunnel(False)
        check_disconnect_screen(guest)
        guest.probe("socket", "PASS direct socket", fixture.direct_port)
        if controls:
            controls.check(guest, "after")
        if dns:
            dns.check(guest, "after")
        if args.check_session_profile:
            from emulator_profile import stopped_check
            stopped_check(guest)
        if args.check_exit_approval:
            from emulator_profile import check_exit_approval
            check_exit_approval(guest, fixture, node)
        check_decoy(fixture, 2, "manual stop did not restore ordinary routing cleanly")
        print(
            "Manual disconnect removed both VPN routes and the underlay decoy became reachable again",
            flush=True,
        )
        if args.check_revoke:
            print("KNP:phase:revoke", flush=True)
            guest.verify_revoke(fixture.direct_port, fixture.pin)
            check_decoy(fixture, 3, "unexpected direct traffic during VPN revocation")
    if args.endurance_minutes is not None:
        guest.verify_apk(guest.app, client_hash)
        guest.verify_apk(PROBE, probe_hash)
        if hashlib.sha256(args.binary.read_bytes()).hexdigest() != worker_hash:
            raise RuntimeError("Linux worker bytes changed during the trial")
        for family in ("-4", "-6"):
            if subprocess.check_output(["ip", family, "route", "show", "default"]):
                raise RuntimeError("Host network isolation changed")
        endurance.update(webview="excluded" if args.endurance_without_webview else "passed",
                         package=guest.app, android_api=int(guest.shell("getprop", "ro.build.version.sdk")),
                         apk_sha256=client_hash, probe_sha256=probe_hash, worker_sha256=worker_hash)
        print(json.dumps(summarize(endurance)), flush=True)
        with report.open("x") as output:
            json.dump(endurance, output, indent=2)
            output.write("\n")


if __name__ == "__main__":
    main()
