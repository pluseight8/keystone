#!/usr/bin/env python3
"""Exercise the actual VPN consent UI, kernel TUN and peer sockets on a fresh disposable emulator."""
import argparse
import json
import os
import signal
from pathlib import Path
import re
import selectors
import subprocess
import time
import xml.etree.ElementTree as ET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb-port", type=int, default=5037)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--check-metered-wifi", action="store_true")
    parser.add_argument("--expect-cost-generation-stable", action="store_true")
    parser.add_argument("--cost-settle-seconds", type=int, default=0)
    parser.add_argument("--check-reboot", action="store_true")
    parser.add_argument("--check-sleep", action="store_true")
    parser.add_argument("--check-emulated-cellular", action="store_true")
    parser.add_argument("--layout-shot", type=Path, help="save the pre-connect screen from the disposable emulator")
    args = parser.parse_args()
    if not 0 <= args.cost_settle_seconds <= 120:
        parser.error("--cost-settle-seconds must be between 0 and 120")
    adb = ["adb", "-P", str(args.adb_port), "-s", args.serial]
    app = "org.keystone.net"
    xml_path = "/data/local/tmp/keystone-peer-test.xml"

    def run(*cmd, timeout=12):
        return subprocess.check_output(adb + list(cmd), text=True, timeout=timeout)

    def shell(*cmd):
        return run("shell", *cmd)

    def nodes():
        shell("uiautomator", "dump", xml_path)
        return list(ET.fromstring(shell("cat", xml_path)).iter("node"))

    def tap(node):
        x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
        shell("input", "tap", str((x1+x2)//2), str((y1+y2)//2))

    def text_node(tree, label):
        return next(n for n in tree if n.get("text", "").casefold() == label.casefold())

    def wait_text(label):
        for _ in range(6):
            if any(n.get("text") == label for n in nodes()):
                return
        raise RuntimeError(f"status did not reach {label!r}")

    def wait_profile(fragment):
        for _ in range(12):
            if any(fragment in n.get("text", "") for n in nodes()):
                return
        raise RuntimeError(f"Android UI never reported {fragment}")

    def reconnect_echo():
        started = time.monotonic()
        for attempt in range(12):
            probe = subprocess.run(adb+["shell", "printf ready | timeout 3 nc -w 2 192.0.2.2 9000"],
                                   capture_output=True, text=True, timeout=6)
            if probe.stdout == "TCP peer: ready":
                print(f"Fresh TCP echo after observing profile: {time.monotonic()-started:.1f}s, {attempt+1} attempt(s)", flush=True)
                return
            time.sleep(.5)
        raise RuntimeError("no own path after underlay change")

    def binding_generation():
        values = re.findall(r"gen=(\d+) stage=authenticated", run("logcat", "-d", "-s", "KeystonePath:I"))
        if not values:
            raise RuntimeError("no authenticated binding generation in the disposable emulator log")
        return int(values[-1])

    def set_metered(value):
        # Android 15 shell returns 255 on some successful wifi policy writes.
        result = subprocess.run(adb+["shell","cmd","netpolicy","set","metered-network","AndroidWifi",value],
                                capture_output=True, text=True)
        expected = "none" if value == "undefined" else value
        records = shell("cmd", "netpolicy", "list", "wifi-networks").splitlines()
        if "AndroidWifi;" + expected not in records:
            raise RuntimeError(f"AndroidWifi policy update failed: {result.stdout} {result.stderr}")

    def check_data():
        for addr in ["192.0.2.2", "2001:db8:1::2"]:
            for proto, flags in [("TCP", ""), ("UDP", "-u")]:
                # Toybox nc can keep the receiving datagram socket open after delivering the reply.
                cmd = f"printf ks-verify | timeout 3 nc {flags} -w 2 {addr} 9000"
                result = subprocess.run(adb+["shell", cmd], capture_output=True, text=True, timeout=6)
                if result.stdout != proto + " peer: ks-verify":
                    raise RuntimeError(f"{proto} {addr}: {result.stdout!r} {result.stderr!r}")
                print(f"{proto} to {addr}: authenticated peer returned test payload", flush=True)

    def disconnect():
        tap(text_node(nodes(), "Disconnect"))
        for _ in range(40):
            if "dev tun0" not in shell("ip", "route", "show", "table", "all"):
                print("Disconnect removed guest TUN routes", flush=True)
                return
            time.sleep(.15)
        raise RuntimeError("guest TUN routes survived manual disconnect")

    if not args.serial.startswith("emulator-") or shell("getprop", "ro.kernel.qemu").strip() != "1":
        parser.error("requires a disposable emulator")
    if subprocess.run(adb+["shell","pm","path",app], capture_output=True).stdout.strip():
        parser.error("requires a fresh emulator without this app")
    run("install", str(args.apk))
    shell("wm", "dismiss-keyguard")
    shell("am", "start", "-W", "-n", app+"/.MainActivity")
    tree = nodes()
    scope = next(n for n in tree if n.get("text", "").startswith("Keystone carries TCP and UDP"))
    heading = text_node(tree, "Keystone")
    def bounds(node):
        return tuple(map(int, re.findall(r"\d+", node.get("bounds"))))

    stack = [bounds(n) for n in (heading, scope, text_node(tree, "Connect"), text_node(tree, "Disconnect"))]
    if not all(b[2] > b[0] and b[3] > b[1] for b in stack) or not (
        0 < stack[0][1] < stack[0][3] <= stack[1][1] < stack[1][3] <= stack[2][1] < stack[3][1]
    ):
        raise RuntimeError(f"scope disclosure or controls are obscured: {stack}")
    if args.layout_shot:
        with args.layout_shot.open("wb") as target:
            subprocess.run(adb + ["exec-out", "screencap", "-p"], check=True, stdout=target, timeout=8)
    print("Pre-connect heading, complete split-route description and both buttons visible in order", flush=True)
    device_id = next(n.get("text") for n in tree if re.fullmatch("[a-f0-9]{64}", n.get("text","")))
    helper = Path(__file__).with_name("emulator_peer.py")
    peer = subprocess.Popen([str(helper), "--binary", str(args.binary.resolve()), "--device-id", device_id],
                            stdout=subprocess.PIPE, start_new_session=True, text=True)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(peer.stdout, selectors.EVENT_READ)
            if not sel.select(8): raise TimeoutError("peer did not start")
        cfg = json.loads(peer.stdout.readline())
        fields = [n for n in tree if n.get("class") == "android.widget.EditText"]
        tap(fields[0]); shell("input", "text", cfg["node_id"])
        shell("input", "keyevent", "4")
        tap(fields[1]); shell("input", "text", "10.0.2.2:" + cfg["tls"].split(":")[-1])
        shell("input", "keyevent", "4")
        tap(text_node(nodes(), "Connect"))
        consent = nodes()
        if not any(n.get("package") == "com.android.vpndialogs" for n in consent):
            raise RuntimeError("expected the Android system VPN consent dialog")
        tap(text_node(consent, "OK"))
        wait_text("Authenticated peer route")
        print("System consent, pinned TLS connection and authenticated E2E probe succeeded", flush=True)
        check_data()
        if args.check_metered_wifi:
            if args.cost_settle_seconds:
                time.sleep(args.cost_settle_seconds)
                reconnect_echo()
            records = shell("cmd", "netpolicy", "list", "wifi-networks").splitlines()
            if "AndroidWifi;none" not in records:
                raise RuntimeError("cost test requires default AndroidWifi in the disposable AVD")
            before = binding_generation() if args.expect_cost_generation_stable else None
            try:
                set_metered("true")
                wait_profile("Economy · Wifi · metered")
                print("Same emulator Wi-Fi changed to metered: Economy active", flush=True)
                # Reconnect checks use fresh, read-only echo transactions.
                reconnect_echo()
                check_data()
                if before is not None:
                    if binding_generation() != before:
                        raise RuntimeError("a cost-only event retired the authenticated own socket")
                    print(f"Cost-only update kept authenticated generation {before}", flush=True)
            finally:
                set_metered("undefined")
        if args.check_sleep:
            shell("input", "keyevent", "KEYCODE_SLEEP")
            try:
                for _ in range(10):
                    state = shell("dumpsys", "power")
                    if "mWakefulness=Asleep" in state or "mWakefulness=Dozing" in state:
                        break
                    time.sleep(.4)
                else:
                    raise RuntimeError("screen sleep was not observed")
                time.sleep(3)
            finally:
                shell("input", "keyevent", "KEYCODE_WAKEUP")
                shell("wm", "dismiss-keyguard")
            wait_text("Authenticated peer route")
            check_data()
            print("Emulator screen sleep/wake: fresh TCP/UDP requests succeeded", flush=True)
        if args.check_emulated_cellular:
            try:
                shell("svc", "wifi", "disable")
                wait_profile("Economy · Cellular")
                print("Android default underlay moved to emulated cellular", flush=True)
                reconnect_echo()
                check_data()
            finally:
                shell("svc", "wifi", "enable")
            wait_profile("Normal · Wifi")
            reconnect_echo()
            check_data()
            print("Restored emulator Wi-Fi: new requests succeeded without manual Connect", flush=True)
        disconnect()
        shell("am", "force-stop", app)
        shell("am", "start", "-W", "-n", app+"/.MainActivity")
        tree = nodes()
        if not any(n.get("text") == device_id for n in tree):
            raise RuntimeError("device identity changed across restart")
        tap(text_node(tree, "Connect"))
        wait_text("Authenticated peer route")
        check_data()
        print("Same NodeId after process restart and second connection", flush=True)
        if args.check_reboot:
            boot = shell("cat", "/proc/sys/kernel/random/boot_id").strip()
            run("reboot")
            run("wait-for-device", timeout=90)
            for _ in range(90):
                if shell("getprop", "sys.boot_completed").strip() == "1":
                    break
                time.sleep(1)
            else:
                raise TimeoutError("emulator boot timeout")
            if shell("cat", "/proc/sys/kernel/random/boot_id").strip() == boot:
                raise RuntimeError("expected a new Android boot")
            shell("wm", "dismiss-keyguard")
            shell("am", "start", "-W", "-n", app+"/.MainActivity")
            tree = nodes()
            if "dev tun0" in shell("ip", "route", "show", "table", "all"):
                raise RuntimeError("unexpected automatically installed peer route")
            for value in ["Stopped", device_id, cfg["node_id"]]:
                if not any(n.get("text") == value for n in tree):
                    raise RuntimeError("profile or initial state changed across Android reboot")
            tap(text_node(tree, "Connect"))
            wait_text("Authenticated peer route")
            check_data()
            print("Emulator reboot: retained identity and pin, stopped until manual reconnect", flush=True)
        disconnect()
    finally:
        if peer.poll() is None:
            os.killpg(peer.pid, signal.SIGINT)
            try:
                peer.wait(4)
            except subprocess.TimeoutExpired:
                os.killpg(peer.pid, signal.SIGTERM)
                peer.wait()
        shell("rm", "-f", xml_path)


if __name__ == "__main__":
    main()
