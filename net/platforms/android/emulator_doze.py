# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Force a short deep idle interval only on a fresh, isolated AOSP test guest."""

from contextlib import ExitStack, contextmanager
import re
import time

from emulator_language import vpn_session
from emulator_nearby import require, wait
from emulator_protection import agrees_with_android
from emulator_saver import battery_source


OFFSETS = (0, 30, 60, 90, 120)


def matches(report, fields):
    return all(re.findall(r"\b" + name + r"=(\S+)", report) == [value] for name, value in fields.items())


def unlisted(report, package):
    rows = [line.strip().split(",") for line in report.splitlines()]
    return bool(rows) and all(len(row) == 3 and row[0] in ("system", "system-excidle", "user")
                              and row[1] and row[1] not in (package, "org.keystone.net.probe")
                              and re.fullmatch("[0-9]+", row[2]) for row in rows)


def device_state(shell, *, sleeping, enabled):
    state = "IDLE" if sleeping else "ACTIVE"
    yes, no = ("true", "false") if sleeping else ("false", "true")
    return (shell("cmd", "deviceidle", "get", "deep").strip() == state
            and matches(shell("dumpsys", "deviceidle"),
                        dict(mDeepEnabled=str(enabled).lower(), mForceIdle=yes, mScreenOn=no,
                             mCharging=no, mState=state))
            and matches(shell("dumpsys", "power"),
                        dict(mDeviceIdleMode=yes, mWakefulness="Asleep" if sleeping else "Awake")))


@contextmanager
def deep_idle(guest):
    shell = guest.shell
    require(guest.adb[-1].startswith("emulator-") and shell("getprop", "ro.kernel.qemu").strip() == "1"
            and shell("getprop", "ro.hardware").strip() == "ranchu"
            and shell("getprop", "ro.product.cpu.abi").strip() == "x86_64",
            "Doze check requires a disposable AOSP emulator")
    enabled = shell("cmd", "deviceidle", "enabled", "deep").strip()
    source = battery_source(shell("dumpsys", "battery"))

    def awake():
        return (device_state(shell, sleeping=False, enabled=enabled == "1")
                and battery_source(shell("dumpsys", "battery")) == source
                and shell("cmd", "deviceidle", "enabled", "deep").strip() == enabled)

    require(enabled in ("0", "1") and source and awake(), "Expected a powered, awake emulator before Doze")
    require(unlisted(shell("cmd", "deviceidle", "whitelist"), guest.app),
            "Expected no Doze exemption for the VPN or application")
    try:
        # Register each cleanup before the write. Even an ADB timeout can
        # follow an applied change. ExitStack attempts every restoration.
        with ExitStack() as restore:
            if enabled == "0":
                restore.callback(shell, "cmd", "deviceidle", "disable", "deep")
                shell("cmd", "deviceidle", "enable", "deep")
            restore.callback(shell, "dumpsys", "battery", "reset")
            shell("dumpsys", "battery", "unplug")
            shell("input", "keyevent", "KEYCODE_HOME")
            restore.callback(shell, "wm", "dismiss-keyguard")
            restore.callback(shell, "input", "keyevent", "KEYCODE_WAKEUP")
            shell("input", "keyevent", "KEYCODE_SLEEP")
            wait(lambda: matches(shell("dumpsys", "power"), dict(mWakefulness="Asleep")),
                 "Screen did not sleep before Doze", 30)
            restore.callback(shell, "cmd", "deviceidle", "unforce")
            shell("cmd", "deviceidle", "force-idle", "deep")
            wait(lambda: device_state(shell, sleeping=True, enabled=True), "Android did not enter deep Doze", 30)
            yield
    finally:
        wait(awake, "Android power state was not restored after Doze", 30)


def check_outage(guest, controls, page_size, original, *, dns=None):
    """Preserve the original service, TUN and both routes across a gateway outage."""
    def same_session():
        require(agrees_with_android(guest, "off"), "Unexpected Android policy during the Doze outage")
        require(vpn_session(guest, page_size) == original, "VPN session changed during the Doze outage")
        controls.verify()

    print("KNP:phase:doze-start", flush=True)
    same_session()
    with deep_idle(guest):
        print("KNP:phase:doze-idle", flush=True)
        start = time.monotonic()
        for offset in OFFSETS:
            deadline = start + offset
            time.sleep(max(0, deadline - time.monotonic()))
            observed = time.monotonic()
            require(deadline <= observed < deadline + 10, "Missed a Doze observation")
            require(device_state(guest.shell, sleeping=True, enabled=True), "Android left deep Doze early")
            same_session()
            require(time.monotonic() < deadline + 30, "Doze observation overran its interval")
            print(f"KNP:doze:idle:{int((observed - start) * 1000)}", flush=True)
    print("KNP:phase:doze-wake", flush=True)
    same_session()
    # Keep the exit down. A restored gateway could hide a change at wake.
    controls.check(guest, "wake-offline")
    if dns:
        dns.check(guest, "wake-offline")
    same_session()
    print("KNP:doze:restored", flush=True)


def summary(output):
    """Check the order of the isolated measurements without retaining system dumps."""
    error = "Missing or inconsistent Android Doze observations"
    rows = [line for line in output.splitlines() if line.startswith((
        b"KNP:doze:", b"KNP:phase:doze-", b"KNP:paths:", b"KNP:phase:gateway-loss", b"KNP:dns:", b"KNP:dns-stop:"))]
    before = [b"KNP:paths:before", b"KNP:dns:before", b"KNP:paths:active", b"KNP:dns:active",
              b"KNP:phase:gateway-loss", b"KNP:paths:gateway-down", b"KNP:dns:gateway-down",
              b"KNP:phase:doze-start", b"KNP:phase:doze-idle"]
    ready = [row for row in rows if row.startswith(b"KNP:doze:ready:")]
    require(len(ready) == 1 and re.fullmatch(rb"KNP:doze:ready:[1-9][0-9]{0,4}", ready[0]), error)
    ready_ms = int(ready[0].split(b":")[-1])
    require(ready_ms < 40000, error)
    after = [b"KNP:phase:doze-wake", b"KNP:paths:wake-offline", b"KNP:dns:wake-offline", b"KNP:doze:restored",
             b"KNP:phase:doze-reconnect", ready[0],
             b"KNP:paths:recovered", b"KNP:doze:recovered", b"KNP:dns:recovered", b"KNP:paths:after", b"KNP:dns:after"]
    require(len(rows) == len(before) + len(OFFSETS) + len(after)
            and rows[:len(before)] == before and rows[-len(after):] == after, error)
    times = []
    for offset, row in zip(OFFSETS, rows[len(before):-len(after)]):
        marker = re.fullmatch(rb"KNP:doze:idle:(0|[1-9][0-9]{0,5})", row)
        require(marker and offset * 1000 <= int(marker[1]) < offset * 1000 + 10000, error)
        times.append(int(marker[1]))
    return dict(idle_ms=times, wake="blocked", recovery="same-session", ready_ms=ready_ms,
                dns_paths=[line.split(b":")[-1].decode() for line in rows if line.startswith(b"KNP:dns:")])
