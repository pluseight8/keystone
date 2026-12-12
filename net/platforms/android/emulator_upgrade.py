#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check an in-place signer-preserving upgrade on an empty disposable Android emulator."""
import argparse
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PACKAGE = "org.keystone.net"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, default=5037)
    parser.add_argument("--serial", required=True)
    for name in ("baseline", "foreign", "upgrade"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--from-version", type=int, required=True)
    parser.add_argument("--to-version", type=int, required=True)
    args = parser.parse_args()
    adb = ["adb", "-P", str(args.adb_port), "-s", args.serial]

    def command(*words, check=True):
        return subprocess.run([*adb, *words], capture_output=True, text=True, timeout=60, check=check)

    def verify_version(code):
        info = command("shell", "dumpsys", "package", PACKAGE).stdout
        if not re.search(r"\bversionCode=" + str(code) + r"\b", info):
            raise RuntimeError("installed version differs from the requested fixture")

    def identity():
        command("shell", "wm", "dismiss-keyguard")
        command("shell", "am", "start", "-W", "-n", PACKAGE + "/.MainActivity")
        xml = "/data/local/tmp/keystone-upgrade-ui.xml"
        try:
            for _ in range(5):
                command("shell", "uiautomator", "dump", xml)
                tree = ET.fromstring(command("shell", "cat", xml).stdout)
                settings = next((node for node in tree.iter("node") if node.get("package") == PACKAGE
                                 and node.get("text") == "Settings"), None)
                if settings is not None:
                    x1, y1, x2, y2 = map(int, re.findall(r"\d+", settings.get("bounds")))
                    command("shell", "input", "tap", str((x1+x2)//2), str((y1+y2)//2))
                    continue
                pins = [node.get("text") for node in tree.iter("node")
                        if node.get("package") == PACKAGE and node.get("class") == "android.widget.TextView"
                        and re.fullmatch("[0-9a-f]{64}", node.get("text", ""))]
                if len(pins) == 1:
                    return pins[0]
                time.sleep(0.5)
            raise RuntimeError("no single fresh device identity on screen")
        finally:
            command("shell", "rm", "-f", xml, check=False)

    if not args.serial.startswith("emulator-") or command("shell", "getprop", "ro.kernel.qemu").stdout.strip() != "1":
        parser.error("requires a disposable emulator")
    if args.to_version <= args.from_version or command("shell", "pm", "path", PACKAGE, check=False).stdout.strip():
        parser.error("requires an empty install and an increasing version code")
    command("install", args.baseline)
    verify_version(args.from_version)
    pin = identity()
    foreign = command("install", "-r", args.foreign, check=False)
    if foreign.returncode == 0 or "INSTALL_FAILED_UPDATE_INCOMPATIBLE" not in foreign.stdout + foreign.stderr:
        raise RuntimeError("Android did not reject the foreign signer for the expected reason")
    verify_version(args.from_version)
    if pin != identity():
        raise RuntimeError("identity changed after rejected update")
    command("install", "-r", args.upgrade)
    verify_version(args.to_version)
    if pin != identity():
        raise RuntimeError("identity changed across trusted update")
    print("Different signer rejected; trusted higher version installed; device identity preserved.")


if __name__ == "__main__":
    main()
