# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Change the session from System UI while a separate application remains resumed."""

import re
import time

from emulator_language import vpn_session
from emulator_load import verify_mode
from emulator_nearby import require, wait
from emulator_session import progress


PROBE = "org.keystone.net.probe"
TILE = "org.keystone.net.ModeTileService"
ORDER = ("Normal", "Low Latency", "Economy", "Normal")
READ_SECONDS = 35


def installed(raw, package):
    """Read just the expected component. The test never rewrites the tile list."""
    prefix = package + "/"
    accepted = {f"custom({prefix}{TILE})"}
    if package == "org.keystone.net":
        accepted.add(f"custom({prefix}.ModeTileService)")
    found = [row for row in raw.strip().split(",") if row in accepted]
    require(len(found) <= 1, "Duplicate Android mode tile")
    return bool(found)


def resumed(report):
    lines = re.findall(r"(?m)^\s*(?:mResumedActivity|mTopResumedActivity|topResumedActivity)[:=]\s*"
                       r"ActivityRecord\{[^\n]*?\bu0 ([^\s}]+)", report)
    return bool(lines) and all(value in (PROBE + "/.VpnProbe", PROBE + "/" + PROBE + ".VpnProbe")
                               for value in lines)


def picker_window(report, package):
    matches = []
    for block in re.split(r"(?m)^[ \t]*Window #\d+ Window\{", report)[1:]:
        if not re.search(r"(?m)^[ \t]*mOwnerUid=\d+[^\n]*\bpackage=" + re.escape(package) + r"(?=\s|$)", block):
            continue
        if re.search(r"\bty=(QS_DIALOG|2035)\b", block):
            matches.append(re.search(r"(?m)^[ \t]*fl=[^\n]*\bSECURE\b", block))
    if not matches:
        return "missing"
    if len(matches) != 1:
        return "multiple"
    return "secure" if matches[0] else "unprotected"


def picker_closed(report, package):
    # System UI may still be animating the dismissed window when the socket
    # replies arrive. Never open the next picker while one is still attached.
    require(re.search(r"(?m)^[ \t]*Window #\d+ Window\{", report), "Missing Android window report")
    state = picker_window(report, package)
    require(state in ("secure", "missing"), f"Android tile dialog after action ({state})")
    return state == "missing"


def picker(nodes, guest, expected):
    own = [node for node in nodes if node.get("package") == guest.app]
    title = guest.label + " · Until VPN disconnects"
    options = [n for n in own if n.get("class") == "android.widget.CheckedTextView"]
    if (sum(n.get("text") == title for n in own) != 1
            or [n.get("text") for n in options] != ["Normal", "Economy", "Low Latency"]
            or any(n.get("enabled") != "true" or n.get("checked") not in ("true", "false") for n in options)
            or [n.get("text") for n in options if n.get("checked") == "true"] != [expected]):
        return None
    return {n.get("text"): n for n in options}


def after_reading(guest, expected):
    options = picker(guest.nodes(), guest, expected)
    state = picker_window(guest.shell("dumpsys", "window", "windows"), guest.app)
    require(state == "secure", f"Android tile dialog after reading ({state})")
    require(options, "Android tile dialog after reading (content)")
    return options


def show_tile(guest, component, expected):
    guest.shell("cmd", "statusbar", "expand-settings")
    # System UI may put the new tile on a later page. Swipe only within
    # the system's tile pager. Activate only the named lab component.
    def visible():
        nodes = [n for n in guest.nodes() if n.get("package") == "com.android.systemui"]
        if any(n.get("text") == guest.label for n in nodes):
            return any(n.get("text") == expected for n in nodes)
        pages = [n for n in nodes if n.get("resource-id") == "com.android.systemui:id/qs_pager"]
        if len(pages) == 1:
            left, top, right, bottom = guest.bounds(pages[0])
            y = str((top + bottom) // 2)
            margin = (right - left) // 6
            guest.shell("input", "swipe", str(right - margin), y, str(left + margin), y, "250")
        return False

    wait(visible, "Missing active Android mode tile", 30)
    guest.shell("cmd", "statusbar", "click-tile", component)
    wait(lambda: picker(guest.nodes(), guest, expected), "Missing Android tile mode dialog", 20)
    state = picker_window(guest.shell("dumpsys", "window", "windows"), guest.app)
    require(state == "secure", f"Android tile dialog on opening ({state})")
    options = picker(guest.nodes(), guest, expected)
    require(options, "Android tile dialog on opening (content)")
    return options


def check_tile(guest):
    require(guest.app in ("org.keystone.net", "org.keystone.net.preview")
            and guest.shell("getprop", "ro.kernel.qemu").strip() == "1"
            and guest.shell("am", "get-current-user").strip() == "0", "Expected the disposable Android user")
    component = guest.app + "/" + TILE
    size = int(guest.shell("getconf", "PAGESIZE"))
    require(size in (4096, 16384, 65536), "Unexpected Android kernel units")
    original = vpn_session(guest, size)

    def present():
        return installed(guest.shell("settings", "get", "secure", "sysui_qs_tiles"), guest.app)

    def unchanged():
        require(resumed(guest.shell("dumpsys", "activity", "activities")), "Probe Activity lost the foreground")
        require(vpn_session(guest, size) == original, "Android VPN changed during Quick Settings check")

    require(not present(), "Use a fresh guest without the Android mode tile")
    print("KNP:phase:tile-add", flush=True)
    try:
        guest.shell("cmd", "statusbar", "add-tile", component)
        wait(present, "Android mode tile was not added", 20)
        verify_mode(guest, "Normal")
        guest.click("Done", package=guest.app)
        # This action is a plain Activity thread. No dataSync service runs.
        record = guest.probe_start("background")
        guest.probe_result(record, "HOLD opened before transition", timeout=12)

        def exchanges():
            return progress(guest.probe_rows(record))[0]

        wait(lambda: exchanges() >= 2, "Missing initial tile control replies", 12)
        unchanged()
        for index, previous in enumerate(ORDER):
            print("KNP:phase:tile-dialog", flush=True)
            options = show_tile(guest, component, previous)
            opened = time.monotonic()
            if index == 0:
                # Allow both the four-second worker sample and AOSP's
                # 30-second binding delay to elapse while the picker is open.
                time.sleep(READ_SECONDS)
                options = after_reading(guest, previous)
            unchanged()
            before = exchanges()
            visible_ms = int((time.monotonic() - opened) * 1000)
            if index + 1 == len(ORDER):
                guest.shell("input", "keyevent", "KEYCODE_BACK")
            else:
                guest.tap(options[ORDER[index + 1]])
            wait(lambda: picker_closed(guest.shell("dumpsys", "window", "windows"), guest.app),
                 "Android tile dialog stayed open after action", 10)
            wait(lambda: exchanges() >= before + 2, "Missing original socket replies after tile action", 20)
            unchanged()
            count, peak, late = progress(guest.probe_rows(record))
            print(f"KNP:tile:{previous}:{before}:{count}:{peak}:{late}:{visible_ms}", flush=True)
    finally:
        guest.shell("cmd", "statusbar", "collapse")
        guest.shell("cmd", "statusbar", "remove-tile", component)
        wait(lambda: not present(), "Android mode tile was not removed", 20)
    unchanged()
    progress(guest.probe_rows(record))
    guest.ready()
    verify_mode(guest, "Normal")
    guest.click("Done", package=guest.app)
    require(vpn_session(guest, size) == original, "Android VPN changed after Quick Settings check")
    print("KNP:tile:removed", flush=True)


def summary(output):
    markers = [row for row in output.splitlines() if row.startswith((b"KNP:phase:tile-", b"KNP:tile:"))]
    error = "Incomplete Android Quick Settings verification"
    require(len(markers) == 2 + 2 * len(ORDER) and markers[0] == b"KNP:phase:tile-add"
            and markers[-1] == b"KNP:tile:removed", error)
    results = []
    last, peak, late = 2, 0, 0
    for index, mode in enumerate(ORDER):
        require(markers[1 + index * 2] == b"KNP:phase:tile-dialog", error)
        row = re.fullmatch(rb"KNP:tile:" + mode.encode() +
                           rb":([1-9]\d{0,2}):([1-9]\d{0,2}):(0|[1-9]\d{0,4}):(0|[1-9]\d{0,2}):(0|[1-9]\d{0,5})",
                           markers[2 + index * 2])
        require(row, error)
        before, after, maximum, delayed, visible_ms = map(int, row.groups())
        require((index != 0 or visible_ms >= READ_SECONDS * 1000)
                and last <= before <= after - 2 and after < 720 and peak <= maximum
                and late <= delayed <= late + after - (last if index else 0)
                and (maximum > 3500) == (delayed > 0)
                and (maximum <= 3500 or maximum == peak or delayed > late), error)
        last, peak, late = after, maximum, delayed
        results.append(dict(mode=mode, before=before, after=after, peak_ms=maximum, late=delayed,
                            visible_ms=visible_ms))
    return results
