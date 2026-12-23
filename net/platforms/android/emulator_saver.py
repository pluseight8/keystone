# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check Android Battery Saver on a fresh, isolated emulator only."""

import re
from contextlib import contextmanager

from emulator_language import vpn_session
from emulator_load import verify_mode
from emulator_nearby import require, wait


def power_state(report, *, powered, enabled):
    # Android also prints mIsPowered in the general service section.
    # Match only the actual state machine and reject ambiguous snapshots.
    parts = report.split("Battery saver state machine:")
    if len(parts) != 2:
        return False
    section = re.split(r"(?m)^\S", parts[1], maxsplit=1)[0]
    required = dict(Enabled=enabled, full=enabled, adaptive=False, mBootCompleted=True, mSettingsLoaded=True,
                    mBatteryStatusSet=True, mIsPowered=powered, mSettingBatterySaverEnabled=enabled)
    for key, expected in required.items():
        values = re.findall(r"(?m)^[ \t]*" + key + r"=([^\r\n]*)", section)
        if values != [str(expected).lower()]:
            return False
    return True


def battery_source(report):
    if not report.startswith("Current Battery Service state:") or "UPDATES STOPPED" in report:
        return None
    fields = re.findall(r"(?m)^[ \t]+(AC|USB|Wireless|Dock) powered: (\S+)$", report)
    values = dict(fields)
    if (len(values) != len(fields) or not {"AC", "USB", "Wireless"} <= values.keys()
            or not all(v in ("true", "false") for v in values.values()) or "true" not in values.values()):
        return None
    return values


@contextmanager
def battery_saver(guest):
    require(guest.shell("getprop", "ro.kernel.qemu").strip() == "1",
            "Battery Saver test requires a disposable emulator")

    def matches(powered, enabled):
        return power_state(guest.shell("dumpsys", "power"), powered=powered, enabled=enabled)

    source = battery_source(guest.shell("dumpsys", "battery"))
    require(source and matches(True, False), "Expected a powered guest without a Battery Saver override")
    try:
        guest.shell("dumpsys", "battery", "unplug")
        wait(lambda: matches(False, False), "Emulator battery did not disconnect from power", 30)
        try:
            guest.shell("cmd", "power", "set-mode", "1")
            wait(lambda: matches(False, True), "Android did not enter Battery Saver", 30)
            yield
            require(matches(False, True), "Battery Saver ended before verification")
        finally:
            guest.shell("cmd", "power", "set-mode", "0")
    finally:
        guest.shell("dumpsys", "battery", "reset")
        wait(lambda: matches(True, False) and battery_source(guest.shell("dumpsys", "battery")) == source,
             "Emulator battery state was not restored", 30)


def check_battery_saver(guest, fixture):
    print("KNP:phase:battery-start", flush=True)
    size = int(guest.shell("getconf", "PAGESIZE"))
    require(size in (4096, 16384, 65536), "Unexpected Android kernel units")
    original = vpn_session(guest, size)

    def verify(mode, reason=""):
        verify_mode(guest, mode)
        guest.click("Done", package=guest.app)
        label = "Session mode · " + mode + reason
        wait(lambda: any(n.get("package") == guest.app and n.get("text") == label and n.get("enabled") == "true"
                         for n in guest.nodes()), "Android did not show the expected Battery Saver mode", 30)
        guest.probe("ready", "PASS exit ready")
        guest.probe("socket", "NO CONNECTION", fixture.direct_port)
        require(len(fixture.direct_connections) == 1 and len(fixture.direct_bytes) == 1,
                "Unexpected direct traffic during Battery Saver")
        require(vpn_session(guest, size) == original, "VPN session restarted during Battery Saver")

    verify("Normal")
    print("KNP:phase:battery-enable", flush=True)
    with battery_saver(guest):
        verify("Economy", "\nBattery Saver")
    print("KNP:phase:battery-restore", flush=True)
    verify("Normal")
    print("KNP:battery:normal-economy-normal", flush=True)
