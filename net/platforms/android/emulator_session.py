# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Keep one ordinary application socket across two live Android VPN mode changes."""

import re
import time

from emulator_language import vpn_session
from emulator_load import verify_mode
from emulator_nearby import check_secure_windows, require, wait


def interruption(row):
    """Preserve only a fixed socket outcome. Never forward raw logcat or exception text."""
    closed = re.fullmatch(r"HOLD (?:closed after \d{1,3} \([a-zA-Z]{1,60}\)|"
                          r"interrupted by read timeout after \d{1,3}) "
                          r"op=(read|write) cause=(timeout|reset|network|socket|eof|aborted|pipe|io) "
                          r"vpn=(same|absent|changed)", row)
    if closed:
        return " ".join(closed.groups())
    return {"HOLD default VPN absent": "vpn absent", "HOLD default VPN changed": "vpn changed",
            "HOLD echo mismatch": "mismatch", "HOLD finished on original socket op=done cause=ok vpn=same": "finished",
            "FAIL java.lang.IllegalStateException": "state"}.get(row, "unclassified")


def progress(rows):
    """Only the original socket's contiguous successful exchanges count."""
    error = "Missing continuous TCP session across the mode switch"
    require(rows[:1] == ["HOLD opened before transition"] and len(rows) <= 721, error)
    peak = late = 0
    for index, row in enumerate(rows[1:], 1):
        match = re.fullmatch(r"HOLD exchange ([1-9][0-9]{0,2}) peak_ms=(0|[1-9][0-9]{0,4}) "
                             r"late=(0|[1-9][0-9]{0,2})", row)
        if match is None:
            raise RuntimeError(f"{error} (replies={index - 1}, {interruption(row)})")
        number, current, delayed = map(int, match.groups())
        require(number == index and current >= peak and late <= delayed <= late + 1
                and (current > 3500) == (delayed > 0)
                and (current <= 3500 or current == peak or delayed > late), error)
        peak, late = current, delayed
    return len(rows) - 1, peak, late


def background_result(rows):
    """Record an interruption only in the separate, unchanged-mode control."""
    close = re.fullmatch(r"HOLD (?:closed after (\d{1,3}) \([a-zA-Z]{1,60}\)|"
                         r"interrupted by read timeout after (\d{1,3})) "
                         r"op=(read|write) cause=(timeout|reset|network|socket|eof|aborted|pipe|io) vpn=same",
                         rows[-1] if rows else "")
    if not close:
        return progress(rows)[0], "open", "ok"
    count = progress(rows[:-1])[0]
    closed, timeout, op, cause = close.groups()
    require(count > 0 and (closed or timeout) == str(count) and
            ((timeout is not None) == (cause == "timeout")), "Invalid background socket control")
    return count, op, cause


def check_background(guest):
    """Hide the Activity without any policy change. No session transfer service is running."""
    print("KNP:phase:session-background", flush=True)
    record = guest.probe_start("background")
    guest.probe_result(record, "HOLD opened before transition", timeout=12)
    wait(lambda: progress(guest.probe_rows(record))[0] >= 2, "Missing control replies", 12)
    before = progress(guest.probe_rows(record))[0]
    verify_mode(guest, "Normal")
    time.sleep(12)
    guest.click("Done", package=guest.app)
    hidden, _, _ = background_result(guest.probe_rows(record))
    fresh = guest.probe_start("ready", reset=False)
    guest.probe_result(fresh, "PASS exit ready", timeout=12)

    def observed():
        count, op, _ = background_result(guest.probe_rows(record))
        return op != "open" or count >= hidden + 2

    wait(observed, "Missing control result after returning to the probe", 30)
    after, op, cause = background_result(guest.probe_rows(record))
    require(before <= hidden <= after < 720, "Invalid background exchange sequence")
    print(f"KNP:mode-control:{before}:{hidden}:{after}:{op}:{cause}", flush=True)


def select(guest, previous, choice):
    guest.click("Session mode · " + previous, scroll=True, package=guest.app)

    def dialog():
        nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
        items = [n for n in nodes if n.get("class") == "android.widget.CheckedTextView"]
        if (sum(n.get("text") == "Until VPN disconnects" for n in nodes) != 1
                or [n.get("text") for n in items] != ["Normal", "Economy", "Low Latency"]
                or [n.get("text") for n in items if n.get("checked") == "true"] != [previous]):
            return None
        return next((n for n in items if n.get("text") == choice and n.get("enabled") == "true"
                     and n.get("checked") == "false"), None)

    wait(lambda: dialog() is not None, "Unexpected session mode dialog", 15)
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
    target = dialog()
    require(target is not None, "Unexpected session mode dialog")
    guest.tap(target)
    wait(lambda: any(n.get("package") == guest.app and n.get("text") == "Session mode · " + choice
                     and n.get("enabled") == "true" for n in guest.nodes()),
         "Worker did not confirm the new session mode", 30)


def check_session_modes(guest, fixture):
    print("KNP:phase:session-start", flush=True)
    size = int(guest.shell("getconf", "PAGESIZE"))
    require(size in (4096, 16384, 65536), "Unexpected Android kernel units")
    original = vpn_session(guest, size)
    verify_mode(guest, "Normal")
    guest.click("Done", package=guest.app)
    check_background(guest)
    require(vpn_session(guest, size) == original, "VPN session restarted during background control")
    verify_mode(guest, "Normal")
    guest.click("Done", package=guest.app)
    print("KNP:phase:session-transfer", flush=True)
    record = guest.probe_start("session")
    guest.probe_result(record, "HOLD opened before transition", timeout=12)

    def exchanges():
        return progress(guest.probe_rows(record))[0]

    wait(lambda: exchanges() > 0, "Missing initial TCP reply", 12)
    previous = "Normal"
    for selected in ("Low Latency", "Economy"):
        print("KNP:phase:session-switch", flush=True)
        guest.start_app()
        select(guest, previous, selected)
        require(vpn_session(guest, size) == original, "VPN session restarted during mode switch")
        at_change = exchanges()
        # Start a new Activity without stopping the original transfer.
        # A successful *new* socket alone is insufficient.
        fresh = guest.probe_start("ready", reset=False)
        guest.probe_result(fresh, "PASS exit ready", timeout=12)
        wait(lambda: exchanges() >= at_change + 2, "Missing TCP replies after mode switch", 30)
        count, peak, late = progress(guest.probe_rows(record))
        print(f"KNP:live-mode:{selected}:{at_change}:{count}:{peak}:{late}", flush=True)
        previous = selected

    verify_mode(guest, "Economy")
    require(vpn_session(guest, size) == original, "VPN session restarted during mode switch")
    progress(guest.probe_rows(record))
    # The following test intentionally closes the probe before disconnecting.
    guest.probe("socket", "NO CONNECTION", fixture.direct_port)
    require(len(fixture.direct_connections) == 1 and len(fixture.direct_bytes) == 1,
            "Unexpected direct traffic during mode switch")
    print("KNP:phase:session-restore", flush=True)
    guest.start_app()
    guest.click("Disconnect", package=guest.app)
    guest.tunnel(False)
    guest.reconnect(fixture.pin)
    guest.ready()
    verify_mode(guest, "Normal")
    guest.click("Done", package=guest.app)
    guest.ready()
    print("KNP:live-mode:restored-normal", flush=True)
