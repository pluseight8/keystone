# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Restart the Android worker during an independent private gateway outage."""

import re

from emulator_controls import check_rows
from emulator_handover import active_generation, stage_events
from emulator_language import vpn_session
from emulator_load import verify_mode
from emulator_nearby import check_secure_windows, require, wait
from emulator_session import select


def guard_progress(rows):
    """Only completed IPv4 + IPv6 send pairs on the initial default VPN count."""
    peak = 0
    for index, row in enumerate(rows, 1):
        failure = re.fullmatch(r"FAIL guard (unavailable|callback|changed|send4|send6|expired|service)", row)
        if failure:
            raise RuntimeError(f"Incomplete Android VPN guard observation ({failure[1]})")
        match = re.fullmatch(r"GUARD pairs=([1-9][0-9]{0,3}) peak_gap_ms=([1-9][0-9]{0,3})", row)
        require(match, "Incomplete Android VPN guard observation (record)")
        require(int(match[1]) == index * 5 < 1200, "Incomplete Android VPN guard observation (sequence)")
        require(max(peak, 90) <= int(match[2]) <= 5000, "Incomplete Android VPN guard observation (gap)")
        peak = int(match[2])
    return len(rows) * 5, peak


def worker_restarted(events, generation, *, recovered=False):
    stamps = [(g, event) for g, event, _ in events if event.startswith(("exit-worker-", "exit-restart-"))]
    expected = [(generation, "exit-restart-requested"), (generation, "exit-worker-started")]
    require(stamps == expected[:len(stamps)], "Unexpected Android exit restart")
    if stamps != expected:
        return False
    start = next(i for i, (_, stage, _) in enumerate(events) if stage == "exit-worker-started")
    authenticated = False
    for g, event, _ in events[start + 1:]:
        require(g == generation and not event.startswith("underlay-"), "Network changed during exit restart")
        if event == "authenticated":
            require(recovered, "Unexpected authentication after exit restart")
            authenticated = True
        elif event in ("authenticated-path-lost", "retired-for-network-change"):
            authenticated = False
    return not recovered or authenticated


def open_retry(guest):
    def visible():
        tree = [n for n in guest.nodes() if n.get("package") == guest.app]
        if any(n.get("text") == "Reconnect to exit" and n.get("enabled") == "true" for n in tree):
            return True
        if any(n.get("class") == "android.widget.ScrollView" and n.get("scrollable") == "true" for n in tree):
            guest.swipe()
        return False
    wait(visible, "Missing Android exit restart control", 35)
    guest.click("Reconnect to exit", package=guest.app)
    wait(lambda: any(n.get("package") == guest.app and n.get("text") == "Reconnect to exit?"
                     for n in guest.nodes()), "Missing Android exit restart review", 15)
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)


def check_retry(guest, fixture, controls, *, review=False):
    print("KNP:phase:retry-cancel", flush=True)
    require(controls is not None and guest.shell("getprop", "ro.kernel.qemu").strip() == "1",
            "Isolated emulator controls required")
    pages = int(guest.shell("getconf", "PAGESIZE"))
    require(pages in (4096, 16384, 65536), "Unexpected Android kernel units")
    original = vpn_session(guest, pages)
    generation = active_generation(stage_events(guest), "Wifi")
    pin = fixture.pin
    require(generation is not None, "Expected authenticated Wi-Fi before exit restart")

    def intact():
        require(vpn_session(guest, pages) == original, "Android replaced the VPN during exit restart")
        require(len(fixture.direct_connections) == len(fixture.direct_bytes) == 1, "Direct TCP during exit restart")
        controls.verify()

    verify_mode(guest, "Normal")
    open_retry(guest)
    guest.click("Cancel", package=guest.app)
    guest.click("Done", package=guest.app)
    select(guest, "Normal", "Low Latency")
    guest.probe("ready", "PASS exit ready")
    require(not any(stage.startswith(("exit-worker-", "exit-restart-")) for _, stage, _ in stage_events(guest)),
            "Canceled Android restart changed the worker")
    intact()

    print("KNP:phase:retry-outage", flush=True)
    fixture.stop(fixture.node)
    guest.probe("ready", "NO CONNECTION")
    intact()
    guest.start_app()
    wait(lambda: any(n.get("package") == guest.app and n.get("text", "").startswith("Recovering")
                     for n in guest.nodes()), "Gateway outage did not reach Android", 45)
    print("KNP:phase:retry-guard", flush=True)
    record = guest.probe_start("guard", controls.port)

    def sent():
        return guard_progress(guest.probe_rows(record))[0]

    wait(lambda: sent() >= 5, "Missing Android VPN guard traffic", 15)
    guest.start_app()
    open_retry(guest)
    before = sent()
    guest.click("Reconnect", package=guest.app)
    wait(lambda: worker_restarted(stage_events(guest), generation), "Exit worker did not restart", 30)
    started = sent()
    wait(lambda: sent() >= started + 10, "Android VPN guard traffic stopped", 20)
    after, peak = guard_progress(guest.probe_rows(record))
    require(5 <= before <= started <= after - 10, "Incomplete Android VPN guard traffic")
    intact()
    # End the guard probe deliberately. Recheck the stopped gateway, both
    # address families and both transports while the new worker is active.
    guest.probe("ready", "NO CONNECTION")
    check_rows(guest.probe("controls", "PASS controls", controls.port), False)
    require(worker_restarted(stage_events(guest), generation), "Exit worker did not restart")
    intact()
    print(f"KNP:retry:guard:{before}:{started}:{after}:{peak}", flush=True)

    print("KNP:phase:retry-restore", flush=True)
    fixture.start_gateway()
    require(fixture.pin == pin, "Unexpected gateway after exit restart")
    guest.ready(stable_checks=2)
    require(worker_restarted(stage_events(guest), generation, recovered=True),
            "No new authentication after exit restart")
    verify_mode(guest, "Low Latency")
    guest.click("Done", package=guest.app)
    if review:
        from emulator_profile import profile_check
        profile_check(guest, fixture, "retry")
    select(guest, "Low Latency", "Normal")
    guest.probe("ready", "PASS exit ready")
    intact()
    print("KNP:retry:restored", flush=True)
