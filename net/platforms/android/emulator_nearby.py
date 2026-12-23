#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check mutual Android/Linux KNP participation on a disposable, disconnected TAP."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET


APP = "org.keystone.net"
AVD = "KNPStageEight"
TAP = "knptap"
GROUP = "239.255.75.78"
HOST = "192.168.77.1"
IMAGE = "system-images/android-35/default/x86_64/"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def app_windows(report, package):
    """Read each numbered window's own owner, layout type and public flags."""
    # AOSP dumps the primary list first. It can then dump some of the same
    # windows again under "Hiding System Alert Windows" and other headings.
    # Never attach a secondary dump to the last numbered window.
    header = re.compile(r"^([ \t]*)Window #\d+ Window\{")
    owner = re.compile(r"^[ \t]*mOwnerUid=\d+.*\bpackage=" + re.escape(package) + r"(?=\s|$)")
    lines = report.splitlines()
    for index, line in enumerate(lines):
        match = header.match(line)
        if not match:
            continue
        indent = match[1]
        owned = False
        attrs = []
        for i in range(index + 1, len(lines)):
            row = lines[i]
            if row and not row.startswith((indent + " ", indent + "\t")):
                break
            if owner.match(row):
                owned = True
            if row.lstrip().startswith("mAttrs="):
                layout = re.search(r"\bty=(\w+)\b", row)
                # Only the layout's fl= line applies. Ignore private flags,
                # animator state and any later copy of this window.
                following = lines[i + 1] if i + 1 < len(lines) else ""
                public = re.match(re.escape(indent) + r"[ \t]+fl=(.*)", following)
                attrs.append((layout[1] if layout else None, public[1] if public else ""))
        if owned:
            require(len(attrs) == 1 and attrs[0][0], "Missing or ambiguous Android window attributes")
            kind, flags = attrs[0]
            yield line, kind, bool(re.search(r"\bSECURE\b", flags))


def check_secure_windows(report, package, *, dialog):
    """Check the active app and exit-review dialog without exporting any window text."""
    found = set()
    failure = ("Expected secure Android activity and consent windows" if dialog
               else "Expected secure Android activity window")
    for title, kind, secure in app_windows(report, package):
        if "MainActivity" not in title:
            continue
        if kind not in ("BASE_APPLICATION", "APPLICATION") or not secure:
            raise RuntimeError(failure)
        found.add(kind)
    if "BASE_APPLICATION" not in found or (dialog and "APPLICATION" not in found):
        raise RuntimeError(failure)


def check_layout_protection(shell, package, version, layout_shot):
    """Protected builds use layout bounds and window flags instead of screenshots."""
    if version < 35:
        return
    if layout_shot is not None:
        raise RuntimeError("Android code 35 and newer protects screenshots. Remove --layout-shot.")
    check_secure_windows(shell("dumpsys", "window", "windows"), package, dialog=False)


def fresh_nodes(shell, path, package=APP):
    """Never replay a stale screen or tap while the device key is opening."""
    end = time.monotonic() + 15
    while True:
        for _ in range(2):
            shell("rm", "-f", path)
            try:
                status = shell("uiautomator", "dump", path)
            except subprocess.CalledProcessError as error:
                # Android killed the disposable reader. Discard its partial
                # file and try only the observation again. Never retry a tap.
                if error.returncode != 137:
                    raise
                print("KNP:ui-reader-killed", flush=True)
                continue
            if "dumped to: " + path in status:
                nodes = list(ET.fromstring(shell("cat", path)).iter("node"))
                break
        else:
            raise RuntimeError("fresh UI dump unavailable")
        if not any(n.get("package") == package and n.get("class") == "android.widget.TextView"
                   and n.get("text") in ("Opening device key…", "Чтение ключа устройства…") for n in nodes):
            return nodes
        require(time.monotonic() < end, "Android device key did not open")
        time.sleep(.2)


def nearby_failure(error):
    """Limit public diagnostics to the source lines and fixed failure types."""
    kind = "assertion"
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        kind = "timeout"
    elif isinstance(error, subprocess.CalledProcessError):
        kind = "command"
    elif isinstance(error, KeyError):
        kind = "missing-control"
    lines = []
    frame = error.__traceback__
    while frame:
        name = Path(frame.tb_frame.f_code.co_filename).name
        if name in ("emulator_nearby.py", "emulator_russian.py"):
            lines.append(f"{name} line {frame.tb_lineno}")
        frame = frame.tb_next
    return "Android nearby " + kind + " at " + " / ".join(lines[-4:])


def command(*args, timeout=15):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def wait(probe, reason, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(.5)
    raise TimeoutError(reason)


def wait_for_device(run, proc):
    # A failed launcher has no ADB transport. Report its exit promptly
    # instead of waiting for a boot that can no longer succeed.
    deadline = time.monotonic() + 100
    while True:
        status = proc.poll()
        if status is not None:
            print(f"KNP:emulator-exit={status}", flush=True)
            raise RuntimeError("emulator exited before attaching to ADB")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print("KNP:emulator-running", flush=True)
            raise TimeoutError("ADB transport unavailable")
        try:
            run("wait-for-device", timeout=min(5, remaining))
            return
        except subprocess.TimeoutExpired:
            continue


def launch(args):
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="knp-lan-", dir="/var/tmp") as tmp:
        # Do not reuse the caller's AVD, daemon state, Android keys or emulator sockets.
        env = dict(PATH=os.environ["PATH"], LANG="C.UTF-8", HOME=tmp, TMPDIR=tmp, XDG_RUNTIME_DIR=tmp,
                   ANDROID_HOME=str(args.sdk), ANDROID_SDK_ROOT=str(args.sdk),
                   ANDROID_USER_HOME=f"{tmp}/.android", ANDROID_EMULATOR_HOME=f"{tmp}/.android",
                   ANDROID_AVD_HOME=f"{tmp}/.android/avd", ANDROID_ADB_SERVER_PORT="5201",
                   ADB_LOCAL_TRANSPORT_MAX_PORT="5597", ADB_MDNS_AUTO_CONNECT="0",
                   KNP_OUTER_NETNS=os.readlink("/proc/self/ns/net"))
        subprocess.run(["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork",
                        "--mount-proc", "--kill-child", "--", sys.executable, "-IB", Path(__file__).resolve(),
                        "--inside", "--sdk", args.sdk, "--apk", args.apk, "--binary", args.binary,
                        "--tap-backend", args.tap_backend, "--evidence", args.evidence],
                       env=env, check=True, timeout=760)


def private_lan():
    require(os.getpid() == 1 and os.geteuid() == 0 and
            os.readlink("/proc/self/ns/net") != os.environ["KNP_OUTER_NETNS"],
            "expected a private PID and network namespace")
    require([i["ifname"] for i in json.loads(command("ip", "-j", "link"))] == ["lo"],
            "expected a new network namespace with loopback only")
    command("ip", "link", "set", "lo", "up")
    command("ip", "tuntap", "add", "dev", TAP, "mode", "tap")
    command("ip", "addr", "add", HOST + "/24", "dev", TAP)
    command("ip", "-6", "addr", "add", "fd73:1::1/128", "dev", TAP, "nodad")
    command("ip", "link", "set", TAP, "up")
    command("ip", "route", "add", GROUP + "/32", "dev", TAP, "src", HOST)
    check_isolation()


def check_isolation():
    require({i["ifname"] for i in json.loads(command("ip", "-j", "link"))} == {"lo", TAP},
            "unexpected interface in test namespace")
    for family in ("-4", "-6"):
        require(not command("ip", family, "route", "show", "default"), "unexpected default route")


def system_target(api):
    require(type(api) is int and api in (35, 36, 37), "Expected an API 35, 36 or 37 guest")
    # Android 17 uses a dotted SDK package name and an integer ro.build.version.sdk.
    return "android-37.0" if api == 37 else f"android-{api}"


def system_image(api):
    return f"system-images/{system_target(api)}/default/x86_64/"


def guest_memory(api):
    return {35: 1536, 36: 2560, 37: 3072}[api]


def make_avd(name=AVD, *, api=35):
    image = system_image(api)
    avds = Path(os.environ["ANDROID_AVD_HOME"])
    folder = avds / (name + ".avd")
    folder.mkdir(parents=True)
    (avds / (name + ".ini")).write_text(f"avd.ini.encoding=UTF-8\npath={folder}\ntarget={system_target(api)}\n")
    (folder / "config.ini").write_text(f"""AvdId={name}
avd.ini.displayname={name}
abi.type=x86_64
hw.cpu.arch=x86_64
hw.cpu.ncore=2
hw.ramSize={guest_memory(api)}
hw.lcd.width=720
hw.lcd.height=1280
hw.lcd.density=320
hw.keyboard=no
hw.gpu.enabled=no
hw.wifi=yes
hw.camera.back=none
hw.camera.front=none
disk.dataPartition.size=2048M
image.sysdir.1={image}
tag.id=default
tag.display=Default
""")


class Fixture:
    def __init__(self, args):
        self.args = args
        self.adb = [args.sdk / "platform-tools/adb", "-P", "5201"]
        self.children = []

    def spawn(self, log, *argv):
        with (self.args.evidence / log).open("x") as stream:
            self.children.append(subprocess.Popen(argv, stdout=stream, stderr=subprocess.STDOUT))

    def alive(self):
        require(all(p.poll() is None for p in self.children), "lab process exited, see private logs")

    def guest(self, *args, timeout=15):
        self.alive()
        return command(*self.adb, "-s", "emulator-5596", *args, timeout=timeout)

    def shell(self, *args):
        return self.guest("shell", *args)

    def start(self):
        self.spawn("dhcp.log", "dnsmasq", "--no-daemon", "--conf-file=/dev/null", "--port=0",
                   "--bind-interfaces", "--interface=" + TAP, "--except-interface=lo",
                   "--dhcp-range=192.168.77.16,192.168.77.30,255.255.255.0,1h",
                   "--dhcp-option=3," + HOST, "--dhcp-option=6," + HOST,
                   "--dhcp-leasefile=" + str(Path.home() / "leases"))
        command(*self.adb, "--one-device", "emulator-5596", "start-server")
        flags = (["-netsim-args", "--wifi-tap " + TAP] if self.args.tap_backend == "netsim"
                 else ["-feature", "-WiFiPacketStream", "-wifi-tap", TAP])
        self.spawn("boot.log", "nice", "-n", "10", self.args.sdk / "emulator/emulator",
                   "-avd", AVD, "-port", "5596", "-no-window", "-no-audio", "-no-snapshot",
                   "-no-boot-anim", "-no-metrics", "-gpu", "off", "-feature", "-Vulkan",
                   "-no-skin", "-cores", "2", "-memory", "1536", "-accel", "on", *flags)
        wait_for_device(self.guest, self.children[-1])
        wait(lambda: self.shell("getprop", "sys.boot_completed") == "1", "boot incomplete", 140)
        require(self.shell("getprop", "ro.kernel.qemu") == "1" and
                self.shell("getprop", "ro.build.version.sdk") == "35" and
                self.shell("getprop", "ro.product.cpu.abi") == "x86_64" and
                self.shell("getprop", "ro.hardware") == "ranchu", "expected API 35 x86_64 AVD")
        self.shell("wm", "dismiss-keyguard")
        self.shell("svc", "data", "disable")
        self.shell("svc", "wifi", "enable")
        if 'Wifi is connected to "AndroidWifi"' not in self.shell("cmd", "wifi", "status").splitlines():
            self.shell("cmd", "wifi", "connect-network", "AndroidWifi", "open")
        wait(lambda: re.search(r"\binet 192\.168\.77\.(1[6-9]|2\d|30)/24\b",
                               self.shell("ip", "-4", "addr", "show", "dev", "wlan0")),
             "no Wi-Fi TAP lease, check boot.log and dhcp.log")
        require("dev " + TAP in command("ip", "route", "get", GROUP), "multicast off TAP")
        check_isolation()
        self.guest("install", "-t", self.args.apk, timeout=55)
        path = self.shell("pm", "path", APP)
        require(path.startswith("package:") and self.shell("sha256sum", path.removeprefix("package:")).split()[0]
                == hashlib.sha256(self.args.apk.read_bytes()).hexdigest(), "installed APK mismatch")
        self.version = int(re.search(r"\bversionCode=(\d+)\b", self.shell("dumpsys", "package", APP))[1])
        self.host_mode = self.version >= 21
        self.open_app()
        self.state = Path.home() / "participant"
        subprocess.run([self.args.binary, "keygen", "--state-dir", self.state], check=True,
                       stdout=subprocess.DEVNULL, timeout=10)

    def start_linux(self, log):
        self.linux_log = self.args.evidence / log
        options = ["--ephemeral"] if self.version >= 61 else []
        self.spawn(log, self.args.binary, "join", "--state-dir", self.state, *options)
        self.participant = self.children[-1]

    def stop_linux(self):
        self.alive()
        self.participant.send_signal(signal.SIGINT)
        require(self.participant.wait(10) == 0, "Linux participant did not shut down cleanly")
        self.children.remove(self.participant)

    def open_app(self):
        self.shell("am", "start", "-W", "-n", APP + "/.MainActivity")

    def app_nodes(self):
        path = "/data/local/tmp/nearby.xml"
        return [node for node in fresh_nodes(self.shell, path) if node.get("package") == APP]

    def ui(self):
        return {node.get("text"): node for node in self.app_nodes() if node.get("text")}

    def click(self, label):
        node = self.ui()[label]
        require(node.get("enabled") == "true", "disabled action")
        x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
        self.shell("input", "tap", str((x1+x2)//2), str((y1+y2)//2))

    def no_vpn(self):
        for family in ("-4", "-6"):
            require(not re.search(r"\bdev tun\d+\b", self.shell("ip", family, "route", "show", "table", "all")),
                    "unexpected VPN route")
        require("stage=dial" not in self.guest("logcat", "-d", "-s", "KeystonePath:I"), "unexpected VPN dial")

    def counts(self):
        self.alive()
        raw = self.linux_log.read_text()
        rows = [json.loads(line) for line in raw.split("\n")[:-1] if line.startswith("{")]
        require(all(r["neighbors"] in (0, 1) and (r["state"] == "connected") == (r["neighbors"] == 1)
                    for r in rows), "unexpected Linux participant count or connection state")
        return [r["neighbors"] for r in rows]

    def linux(self, count):
        # Two fresh two-second Linux reports, excluding all earlier samples.
        offset = len(self.counts())
        wait(lambda: self.counts()[offset:][-2:] == [count, count],
             f"Linux did not report {count} neighbor(s) twice")

    def android_host(self, count):
        title = "Networks joined" if count else "Your network is active"

        def matches():
            screen = self.ui()
            return (title in screen and screen.get("Disconnect", {}).get("enabled") == "true"
                    and any(s.startswith(f"Direct neighbors · {count}\n") for s in screen))

        wait(matches, f"Android did not confirm a running host with {count} direct neighbor(s)", 25)
        self.no_vpn()

    def joined(self):
        self.linux(1)
        if self.host_mode:
            self.android_host(1)
        else:
            wait(lambda: "Connected nearby · 1" in self.ui(), "Android did not confirm one participant", 15)
            self.no_vpn()
        require(self.counts()[-1] == 1, "Linux neighbor vanished during Android confirmation")

    def session_keys(self):
        # The disconnected TAP contains exactly our Linux and Android fixtures.
        # Compare public announcements in memory. Persist no addresses or keys.
        check_isolation()
        observed = {}
        deadline = time.monotonic() + 30
        with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap:
            tap.bind((TAP, 0))
            tap.settimeout(1)
            while time.monotonic() < deadline and len(observed) < 2:
                try:
                    data = tap.recv(256)
                except socket.timeout:
                    continue
                if (len(data) == 140 and data[0] == 0x45 and data[9] == 17 and
                        data[16:20] == socket.inet_aton(GROUP) and data[28:32] == b"KNL\x01"
                        and data[12:16] == data[32:36]):
                    observed[socket.inet_ntoa(data[12:16]) == HOST] = data[44:76]
        require(len(observed) == 2, "missing LAN session announcements")
        return observed[True], observed[False]

    def host_first(self):
        # One Android tap for the entire sequence. The second Linux process
        # reuses the same test state. Its observations start in a fresh log.
        self.click("Connect")
        self.android_host(0)
        self.start_linux("linux-first.log")
        self.joined()
        if self.version >= 61:
            first, self.android_key = self.session_keys()
        self.stop_linux()
        self.android_host(0)
        self.start_linux("linux.log")
        self.joined()
        if self.version >= 61:
            second, same = self.session_keys()
            require(first != second and same == self.android_key, "unexpected session key lifetime")
        self.click("Disconnect")
        wait(lambda: "Stopped" in self.ui(), "Android did not stop its own network", 15)
        self.no_vpn()
        print("One Android start, direct neighbors 0 → 1 → 0 → 1, then Disconnect", flush=True)

    def russian_trial(self):
        # Last trial in this disposable guest. Only the client app changes locale.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import emulator_russian as ru

        def screen(count=None):
            title = ru.STOPPED if count is None else (ru.JOINED if count else ru.HOST)

            def matches():
                nodes = self.app_nodes()
                if not any(n.get("text") == title for n in nodes):
                    return False
                ru.check_layout(nodes, self.version, count)
                return True

            wait(matches, f"missing Russian host state: {title}", 45 if count else 25)
            check_isolation()
            self.no_vpn()
            require("KeystoneVpnService" not in self.shell("dumpsys", "activity", "services", APP),
                    "unexpected VPN service")

        self.stop_linux()
        check_isolation()
        require(self.shell("id", "-u") == "2000", "expected ordinary emulator shell")
        self.shell("am", "force-stop", APP)
        ru.set_russian(self.shell)
        self.open_app()
        screen()
        self.click(ru.CONNECT)
        screen(0)
        self.start_linux("linux-ru.log")
        screen(1)
        # Two new Linux observations after Android reports the link.
        self.linux(1)
        ru.check_layout(self.app_nodes(), self.version, 1)
        require(self.counts()[-1] == 1, "Linux neighbor vanished during Russian confirmation")
        self.stop_linux()
        screen(0)
        self.click(ru.DISCONNECT)
        screen()
        return dict(locale="ru-RU", android_connect_taps=1, android_direct_neighbors=[0, 1, 0],
                    linux_connected=1, linux_fresh_samples=2, android_stopped=True)

    def trial(self, leave):
        self.click("Connect")
        self.joined()
        if self.version >= 61:
            _, current = self.session_keys()
            require(current != self.android_key, "reused Android LAN key")
            self.android_key = current
        if leave == "home":
            self.shell("input", "keyevent", "KEYCODE_HOME")
        else:
            self.click("Disconnect")
        self.linux(0)
        if leave == "home":
            self.open_app()
        wait(lambda: "Stopped" in self.ui(), "Android did not stop local participation", 15)
        self.no_vpn()
        print(f"Both participants confirmed one neighbor. Linux returned to zero after {leave}.", flush=True)
        return dict(stop=leave, linux_connected=1, android_connected=1, linux_after=0, android_stopped=True)

    def close(self):
        for child in reversed(self.children):
            if child.poll() is None:
                child.send_signal(signal.SIGINT if child is getattr(self, "participant", None) else signal.SIGTERM)
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        subprocess.run([*self.adb, "kill-server"], capture_output=True, timeout=8)


def run(args):
    private_lan()
    make_avd()
    lab = Fixture(args)
    try:
        lab.start()
        screen = lab.ui()
        disclosure = "fresh session ID" if lab.version >= 61 else "public ID"
        require("Stopped" in screen and "Connect" in screen and any(disclosure in s for s in screen),
                "expected an unconfigured, stopped nearby participant")
        lab.no_vpn()
        if lab.host_mode:
            require(any("links nearby Keystone hosts automatically" in s and disclosure in s for s in screen),
                    "missing host disclosure before Connect")
            lab.host_first()
        else:
            lab.start_linux("linux.log")
        lab.linux(0)
        trials = [lab.trial(stop) for stop in ("disconnect", "home")]
        check_isolation()
        result = dict(android_api=35, tap_backend=args.tap_backend, vpn_routes_observed=False,
                      vpn_dial_observed=False, linux_before=0, trials=trials,
                      apk_sha256=hashlib.sha256(args.apk.read_bytes()).hexdigest(),
                      worker_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest())
        if lab.host_mode:
            result["host_first"] = dict(android_connect_taps=1, android_direct_neighbors=[0, 1, 0, 1],
                                        linux_peer_restart=True, android_stopped=True)
            result["russian_host"] = lab.russian_trial()
            if lab.version >= 61:
                result["session_key_rotations"] = dict(linux=1, android=2)
    finally:
        lab.close()
    (args.evidence / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True, help="new directory for private logs and summary")
    parser.add_argument("--sdk", type=Path, default=os.environ.get("ANDROID_HOME"), help="defaults to ANDROID_HOME")
    parser.add_argument("--tap-backend", choices=("netsim", "virtio"), default="netsim")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.sdk or not (args.sdk / IMAGE / "system.img").is_file():
        parser.error("set ANDROID_HOME or --sdk to an SDK with the API 35 default x86_64 image")
    for name in ("sdk", "apk", "binary", "evidence"):
        setattr(args, name, getattr(args, name).resolve())
    if not args.apk.is_file() or not args.binary.is_file():
        parser.error("supply a local APK and Linux worker")
    if args.inside:
        try:
            run(args)
        except Exception as error:
            print(nearby_failure(error), flush=True)
            raise
    else:
        launch(args)
