#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify first use of a packaged personal peer on an isolated English API 35 AVD.

Use the ordinary emulator host alias 10.0.2.2. Provision a disposable Linux
identity before building the APK. Supply that same directory and TLS port here.
The guest may already have the exact APK installed. No field is edited.
"""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import subprocess
import sys
from zipfile import ZipFile

from emulator_internet import APP, Emulator, ExitFixture


ADDRESSES = {"-4": "192.0.2.2", "-6": "2001:db8:1::2"}
ASSET = "assets/keystone-peer.txt"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stop(proc):
    if proc.poll() is None:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@contextmanager
def serve(args, device, pin):
    # Reuse the same isolated dual-stack TUN and application fixtures as
    # emulator_smoke.py, with a pre-provisioned identity and a fixed TLS port.
    helper = Path(__file__).with_name("emulator_peer.py")
    first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with first, second:
        child = subprocess.Popen(
            ["unshare", "--user", "--map-root-user", "--net", sys.executable, "-B", helper,
             "--serve", str(second.fileno()), "--host-ns", os.readlink("/proc/self/ns/net")],
            pass_fds=(second.fileno(),))
        second.close()
        try:
            first.settimeout(10)
            msg, descriptors, _, _ = socket.recv_fds(first, 8, 1)
            require(msg == b"T" and len(descriptors) == 1, "missing peer fixture TUN")
            endpoint = f"127.0.0.1:{args.peer_port}"
            with os.fdopen(descriptors[0], "rb") as tun:
                worker = subprocess.Popen(
                    [args.binary, "peer", "--peer-id", device, "--state-dir", args.peer_dir,
                     "--bind-tls-tcp", endpoint, "--pair", "192.0.2.2,192.0.2.1",
                     "--pair", "2001:db8:1::2,2001:db8:1::1"],
                    stdin=tun, stdout=subprocess.PIPE, text=True)
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(worker.stdout, selectors.EVENT_READ)
                    require(selector.select(10), "Linux peer did not start")
                cfg = json.loads(worker.stdout.readline())
                require(cfg["node_id"] == pin and cfg["tls"] == endpoint, "Linux peer differs from the APK")
                yield
            finally:
                stop(worker)
        finally:
            first.close()
            stop(child)


def routes(guest, active):
    for family, address in ADDRESSES.items():
        table = guest.shell("ip", family, "route", "show", "table", "all")
        if active:
            require(re.search(rf"^{re.escape(address)}(?:/(?:32|128))?\s+dev tun\d+\b", table, re.M),
                    f"missing {family} peer route")
            require(not re.search(r"^default\s+dev tun\d+\b", table, re.M), "unexpected VPN default")
        else:
            require(not re.search(r"\bdev tun\d+\b", table), "unexpected VPN route")


def idle(guest, contact):
    tree = guest.nodes()
    labels = [n.get("text", "") for n in tree if n.get("package") == APP]
    require("Stopped" in labels and labels.count("Connect") == 1 and "Disconnect" not in labels
            and "Settings" in labels, "unexpected home actions")
    require(any(t.startswith("Paired device only.") and contact in t.splitlines() for t in labels),
            "packaged destination or personal scope missing on home screen")
    require(not any(n.get("class") == "android.widget.EditText" for n in tree)
            and not any(re.fullmatch("[a-f0-9]{64}", t) for t in labels), "expected collapsed settings")
    routes(guest, False)


def verify_profile(guest, pin, contact):
    idle(guest, contact)
    device = guest.device_id()
    require(device != pin, "peer and Android must be different participants")
    fields = set()
    for _ in range(5):
        fields.update(n.get("text") for n in guest.nodes() if n.get("package") == APP
                      and n.get("class") == "android.widget.EditText")
        if {pin, contact} <= fields:
            break
        guest.swipe()
    require({pin, contact} <= fields, "packaged pin or endpoint missing from settings")
    guest.click("Done")
    idle(guest, contact)
    return device


def run(args, guest, pin):
    contact = f"10.0.2.2:{args.peer_port}"
    guest.start_app()
    device = verify_profile(guest, pin, contact)
    with serve(args, device, pin):
        guest.click("Connect")
        consent = next((n for n in guest.nodes() if n.get("package") == "com.android.vpndialogs"
                        and n.get("resource-id") == "android:id/button1" and n.get("text", "").lower() == "ok"), None)
        require(consent is not None, "one tap must lead directly to Android's first VPN permission prompt")
        routes(guest, False)
        require("stage=dial" not in guest.run("logcat", "-d", "-s", "KeystonePath:I"),
                "unexpected VPN dial before permission")
        guest.tap(consent)
        ExitFixture.wait(lambda: any(n.get("text") == "Authenticated peer route" for n in guest.nodes()), 30)
        routes(guest, True)
        echoes = []
        for family, address in ADDRESSES.items():
            for protocol, flag in (("TCP", ""), ("UDP", "-u")):
                # Toybox can keep the UDP socket open after delivering a valid echo.
                cmd = f"printf ks-verify | timeout 3 nc {flag} -w 2 {address} 9000"
                result = subprocess.run(guest.adb + ["shell", cmd], capture_output=True, timeout=6, text=True)
                require(result.stdout == protocol + " peer: ks-verify", f"{protocol} {family} echo failed")
                echoes.append(protocol + "_v" + family[-1])
        guest.click("Disconnect")
        ExitFixture.wait(lambda: any(n.get("text") == "Stopped" for n in guest.nodes()), 20)
        idle(guest, contact)
    return echoes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--peer-dir", type=Path, required=True)
    parser.add_argument("--peer-port", type=int, required=True)
    args = parser.parse_args()
    require(re.fullmatch(r"emulator-\d+", args.serial), "requires an emulator serial")
    require(1 <= args.peer_port <= 65535 and 1 <= args.adb_port <= 65535, "invalid port")
    links = json.loads(subprocess.check_output(["ip", "-j", "link"]))
    require({i["ifname"] for i in links} <= {"lo", "modem-fixture"}, "requires the isolated emulator lab")
    for family in ADDRESSES:
        require(not subprocess.check_output(["ip", family, "route", "show", "default"]),
                "unexpected default route in the emulator lab")
    args.binary = args.binary.resolve(strict=True)
    pin = json.loads(subprocess.check_output(
        [args.binary, "device-id", "--state-dir", args.peer_dir], timeout=10))["node_id"]
    expected = f"KNPPEER1|{pin}|10.0.2.2|{args.peer_port}".encode("ascii")
    with ZipFile(args.apk) as archive:
        require(archive.namelist().count(ASSET) == 1 and archive.read(ASSET) in (expected, expected + b"\n"),
                "expected the specified Linux peer and emulator host alias in the APK")
    guest = Emulator(["adb", "-P", str(args.adb_port), "-s", args.serial])
    require(guest.shell("getprop", "ro.kernel.qemu").strip() == "1"
            and guest.shell("getprop", "ro.build.version.sdk").strip() == "35",
            "expected a disposable API 35 emulator")
    if not subprocess.run(guest.adb + ["shell", "pm", "path", APP], capture_output=True, timeout=10).stdout.strip():
        guest.run("install", str(args.apk.resolve()), timeout=45)
    path = guest.shell("pm", "path", APP).strip()
    require(path.startswith("package:") and "\n" not in path, "expected a single installed APK")
    apk_sha256 = digest(args.apk)
    require(guest.shell("sha256sum", path.removeprefix("package:")).split()[0] == apk_sha256,
            "installed APK differs from the input")
    try:
        echoes = run(args, guest, pin)
    finally:
        guest.shell("rm", "-f", "/data/local/tmp/keystone-internet-ui.xml")
    print(json.dumps(dict(apk_sha256=apk_sha256, worker_sha256=digest(args.binary), packaged_peer=True,
                          connect_taps=1, android_consent=True, echoes=echoes, disconnected=True)))


if __name__ == "__main__":
    main()
