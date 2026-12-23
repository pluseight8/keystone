#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check independent installations in the disposable identity-test/run.sh AVD."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

MAIN = "org.keystone.net"
PREVIEW = MAIN + ".preview"
SERIAL = "emulator-5580"
PORT = "5183"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def shell(*args):
    return subprocess.run(["adb", "-P", PORT, "-s", SERIAL, "shell", *args],
                          capture_output=True, check=True, text=True, timeout=120).stdout.strip()


def user_ids():
    rows = shell("pm", "list", "packages", "-U", MAIN).splitlines()
    matches = [re.fullmatch(r"package:(org\.keystone\.net(?:\.preview)?) uid:([0-9]+)", row) for row in rows]
    return {m[1]: m[2] for m in matches if m}


def tap(button):
    left, top, right, bottom = map(int, re.findall(r"\d+", button.get("bounds")))
    shell("input", "tap", str((left + right) // 2), str((top + bottom) // 2))


def system_ui_wait(tree, software):
    # A cold software-emulated Android 10 guest can leave System UI's
    # unresponsive dialog over the first launch. Never accept another app's
    # dialog, close an app or dismiss an ANR on a hardware-accelerated run.
    buttons = [n for n in tree.iter("node") if n.get("package") == "android"
               and n.get("resource-id") == "android:id/aerr_wait"]
    if not buttons:
        return None
    titles = [n.get("text", "") for n in tree.iter("node") if n.get("package") == "android"]
    require(software and len(buttons) == 1 and buttons[0].get("text", "").casefold() == "wait"
            and buttons[0].get("enabled") == "true"
            and any(re.fullmatch(r"System UI (?:isn['’]t|is not) responding\.?", title) for title in titles)
            and all("keystone" not in title.casefold() for title in titles),
            "Unresponsive Android application")
    return buttons[0]


def check_launch(launch):
    statuses = [line for line in launch.splitlines() if line.startswith("Status:")]
    require("Status: timeout" not in statuses, "Android timed out opening the requested activity")
    require(not any(line.startswith(("Error:", "Error type ", "Exception ")) for line in launch.splitlines()),
            "Android rejected the activity launch")
    require(statuses == ["Status: ok"], "Android did not confirm the requested activity")


def read_identity(package, *, opened=False):
    path = "/data/local/tmp/knp-preview-screen.xml"
    title = "Keystone Preview" if package == PREVIEW else "Keystone"
    waited = False
    stage = "ui-dump"
    try:
        for _ in range(12):
            shell("rm", "-f", path)
            if "dumped to: " + path not in shell("uiautomator", "dump", path):
                continue
            tree = ET.fromstring(shell("cat", path))
            button = system_ui_wait(tree, os.environ.get("accel") == "off")
            if button is not None:
                require(not waited, "Repeated System UI timeout")
                waited = True
                print("Waiting for Android System UI on the software emulator", flush=True)
                tap(button)
                continue
            nodes = [n for n in tree.iter("node") if n.get("package") == package]
            if not nodes:
                stage = "foreground"
                time.sleep(.5)
                continue
            if not any(n.get("text") == title for n in nodes):
                stage = "title"
                time.sleep(.5)
                continue
            settings = next((n for n in nodes if n.get("text") == "Settings" and n.get("enabled") == "true"
                             and n.get("class") == "android.widget.Button"), None)
            if settings is not None and not opened:
                tap(settings)
                opened = True
                stage = "opening-settings"
                continue
            ids = [n.get("text") for n in nodes if n.get("class") == "android.widget.TextView"
                   and re.fullmatch("[a-f0-9]{64}", n.get("text", ""))]
            if any(n.get("text") == "Done" for n in nodes):
                if len(ids) == 1:
                    return ids[0]
                stage = "settings-identity"
            else:
                stage = "settings-toggle" if not opened else "opening-settings"
            time.sleep(.5)
        raise RuntimeError(f"Could not verify the settings identity at {stage}")
    finally:
        shell("rm", "-f", path)


def identity(package):
    # Never print the ID, device UI or a command containing profile data.
    shell("am", "force-stop", package)
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    check_launch(shell("am", "start", "-W", "-n", package + "/" + MAIN + ".MainActivity"))
    return read_identity(package)


def verify_recreation(original):
    """Change density only on the fresh AVD. Do not reopen the Settings screen."""
    physical = shell("wm", "density")
    match = re.fullmatch(r"Physical density: ([0-9]+)", physical)
    require(match and 160 <= int(match[1]) <= 640, "Expected the unmodified display density")
    pid = shell("pidof", MAIN)
    require(re.fullmatch("[1-9][0-9]*", pid), "Expected one foreground client")

    def creations():
        log = shell("logcat", "-d", "-b", "events", "--pid=" + pid, "-v", "raw",
                    "-s", "am_on_create_called:I", "wm_on_create_called:I")
        return sum(MAIN + ".MainActivity" in row for row in log.splitlines())

    def recreated(before):
        deadline = time.monotonic() + 90
        while creations() <= before:
            require(time.monotonic() < deadline, "Activity recreation missing")
            time.sleep(.25)
        require(read_identity(MAIN, opened=True) == original, "Settings identity changed after recreation")
        require(shell("pidof", MAIN) == pid, "Client process restarted during recreation")

    count = creations()
    require(count >= 1, "Initial Activity creation missing")
    try:
        shell("wm", "density", str(int(match[1]) - 16))
        recreated(count)
        count = creations()
    finally:
        shell("wm", "density", "reset")
    require(shell("wm", "density") == physical, "Display density was not restored")
    recreated(count)
    print("Recreated the main screen twice with the same open Settings and identity.", flush=True)


def install_command(variant, action="--install"):
    installer = Path(__file__).resolve().parents[1] / "install.py"
    return [sys.executable, "-IB", installer, os.environ[variant], "--preview",
            "--sha256", os.environ[variant + "_digest"], "--signer-sha256", os.environ["preview_cert"],
            action, SERIAL, "--adb-port", PORT]


def verify_upgrade(command, previous, expected_users, expected_id):
    result = subprocess.check_output(command, text=True)
    require("Update installed and verified." in result.splitlines(), "Expected an in-place Preview upgrade")
    require(user_ids() == expected_users and identity(PREVIEW) == expected_id, "Preview identity changed on update")
    downgrade = subprocess.run(previous, capture_output=True, text=True, timeout=240)
    require(downgrade.returncode == 1 and
            "Refusing a downgrade or different bytes at the same version." in downgrade.stderr.splitlines(),
            "Expected a specific Preview downgrade refusal")
    print("In-place Preview upgrade preserved its UID and identity. Downgrade refused.", flush=True)


def main():
    require(os.geteuid() == 0 and os.environ["outer"] != os.readlink("/proc/self/ns/net")
            and os.environ["ANDROID_ADB_SERVER_PORT"] == PORT and shell("getprop", "ro.kernel.qemu") == "1",
            "Run only inside identity-test/run.sh")
    before = user_ids()
    require(set(before) == {MAIN}, "Expected only the fresh ordinary app")
    original = identity(MAIN)
    print("Verified the original device identity", flush=True)
    verify_recreation(original)
    command = install_command("preview")
    previous = install_command("previous") if os.environ.get("previous") else None
    setup = install_command("previous" if previous else "preview", "--check-device")
    result = subprocess.check_output(setup, text=True)
    require("New installation passed device checks. No installation attempted." in result.splitlines()
            and user_ids() == before, "Expected a read-only fresh installation check")
    print("Device checks left Preview absent.", flush=True)
    result = subprocess.check_output(previous or command, text=True)
    require("Installation verified." in result.splitlines(), "Expected a fresh Preview installation")
    after = user_ids()
    require(after.get(MAIN) == before[MAIN] and after.get(PREVIEW) not in (None, before[MAIN]),
            "Expected separate Android UIDs for the two applications")
    separate = identity(PREVIEW)
    require(separate != original, "Preview reused the original identity")
    if previous:
        old = re.fullmatch(r"Verified org\.keystone\.net\.preview version code ([1-9][0-9]*)\.",
                           result.splitlines()[0])
        require(old, "Missing previous Preview version")
        check = subprocess.check_output(install_command("preview", "--check-device"), text=True)
        require(f"Update from version code {old[1]} passed device checks. No installation attempted."
                in check.splitlines(), "Expected a read-only update check")
        check = subprocess.check_output(install_command("previous", "--check-installed"), text=True)
        require("Installed APK matches the verified file. No installation attempted." in check.splitlines()
                and user_ids() == after, "Read-only device checks changed the installation")
        print("Device checks left the previous Preview installed.", flush=True)
        mismatch = subprocess.run(install_command("preview", "--check-installed"), capture_output=True, text=True,
                                  timeout=240)
        require(mismatch.returncode == 1 and
                "Installed APK differs from the verified file. No installation attempted." in mismatch.stderr.splitlines(),
                "Expected the read-only comparison to refuse different Preview bytes")
        verify_upgrade(command, previous, after, separate)
    require(identity(MAIN) == original, "Main identity changed after installing Preview")
    result = subprocess.check_output(install_command("preview", "--check-installed"), text=True)
    require("Installed APK matches the verified file. No installation attempted." in result.splitlines(),
            "Expected a read-only match for the selected Preview APK")
    print("Read-only Preview comparison passed.", flush=True)
    result = subprocess.check_output(command, text=True)
    require("Already installed. APK bytes match." in result.splitlines(), "Preview readback failed")
    require(identity(PREVIEW) == separate and user_ids() == after, "Preview identity changed on restart")
    print("Independent Android UIDs and distinct device identities survived both restarts.")


if __name__ == "__main__":
    main()
