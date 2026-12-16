# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare real application traffic across UI-selected Android profiles."""

import json
import math
import re
import time


# Repeat the baseline to expose drift on the same emulator and exit.
ORDER = ("Normal", "Low Latency", "Economy", "Normal")


def live_mode(tree, package):
    # The spinner contains only the saved preference. Insist on the actual
    # policy, underlying network and cost reported by the running worker.
    labels = [n.get("text", "").split("\n", 1)[0] for n in tree if n.get("package") == package]
    matches = [label for label in labels if label.endswith(" · Wifi · unmetered")]
    if len(matches) == 1:
        mode = matches[0].split(" · ", 1)[0]
        if mode in ORDER and matches[0] == f"{mode} · Wifi · unmetered":
            return mode
    return None


def read_diagnostics(raw):
    """Check the public schema separately from the app implementation."""
    def unique(rows):
        if len(dict(rows)) != len(rows):
            raise ValueError("Repeated diagnostics field")
        return dict(rows)

    data = json.loads(raw, object_pairs_hook=unique)
    flags = {"metered", "internet_profile", "neighbor_reachable", "exit_verified", "external_reply"}
    counters = {"own_bytes", "transit_bytes", "overhead_bytes", "route_check_bytes"}
    keys = flags | counters | {"client", "schema", "profile", "underlay", "clock_status", "rtt"}
    if (not isinstance(data, dict) or set(data) != keys
            or type(data["schema"]) is not int or data["schema"] != 1
            or not isinstance(data["client"], str)
            or not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,9}(?:-alpha-test)?", data["client"])
            or data["profile"] not in ORDER
            or data["underlay"] not in ("Wifi", "Unknown", "Cellular", "Ethernet", "TetheredHotspot")
            or data["clock_status"] not in ("ok", "local_time_rollback", "peer_time_mismatch", "announcement_expired")
            or any(type(data[k]) is not bool for k in flags)
            or any(type(data[k]) is not int or not 0 <= data[k] < 2**63 for k in counters)
            or data["transit_bytes"] != 0):
        raise ValueError("Unexpected Android diagnostics")
    path = data["rtt"]
    timings = {"p50_ms", "p95_ms", "p99_ms", "jitter_ms"}
    if path is not None and (
            not isinstance(path, dict) or set(path) != timings | {"count"}
            or type(path["count"]) is not int or not 0 < path["count"] < 2**63
            or any(type(path[k]) not in (int, float) or path[k] < 0
                   or (isinstance(path[k], float) and not math.isfinite(path[k])) for k in timings)):
        raise ValueError("Unexpected path statistics")
    return data


def diagnostics_match(tree, package, mode):
    # Inspect the preview before dismissing it. Do not write any file during
    # load trials or include the contents of a failed preview in a CI log.
    messages = [node.get("text", "") for node in tree if node.get("package") == package
                and node.get("resource-id") == "android:id/message"]
    if len(messages) != 1 or mode not in ORDER:
        return False
    try:
        data = read_diagnostics(messages[0])
    except (TypeError, ValueError):
        return False
    return (data["profile"] == mode and data["internet_profile"]
            and not data["metered"] and data["underlay"] == "Wifi")


def check_preview(guest, mode):
    from emulator_nearby import check_secure_windows, wait
    guest.click("Export diagnostics", scroll=True, package=guest.app)
    wait(lambda: diagnostics_match(guest.nodes(), guest.app, mode),
         "Expected diagnostics for the current Android mode", 15)
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
    guest.click("Cancel", package=guest.app)


def verify_mode(guest, expected):
    guest.start_app()
    guest.open_form()
    end = time.monotonic() + 55
    while time.monotonic() < end:
        current = live_mode(guest.nodes(), guest.app)
        if current == expected:
            return
        if current is None:
            guest.swipe()
        else:
            time.sleep(.5)
    raise RuntimeError("expected active resource mode on unmetered Wi-Fi")


def switch(guest, fixture, previous, selected):
    # Start a new connection to the same approved exit. Both action buttons
    # are outside the scroll view. Reopening Settings returns it to the top.
    guest.click("Disconnect", package=guest.app)
    guest.tunnel(False)
    guest.click("Done", package=guest.app)
    guest.click("Settings", package=guest.app)
    guest.click(previous, scroll=True, package=guest.app)
    guest.click(selected, package=guest.app)
    guest.reconnect(fixture.pin)
    guest.ready()


def compare(guest, fixture, *, upload=False):
    for index, mode in enumerate(ORDER):
        if index:
            switch(guest, fixture, ORDER[index - 1], mode)
        verify_mode(guest, mode)
        guest.tunnel(True)
        guest.probe("latency", "PASS load", timeout=180)
        if upload:
            guest.tunnel(True)
            verify_mode(guest, mode)
            guest.probe("upload", "PASS upload", timeout=180)
        guest.tunnel(True)
        verify_mode(guest, mode)
        check_preview(guest, mode)
        guest.probe("socket", "NO CONNECTION", fixture.direct_port)
        if len(fixture.direct_bytes) != 1 or len(fixture.direct_connections) != 1:
            raise RuntimeError("direct traffic during load comparison")
        guest.start_app()
        print(f"KNP:measured:{mode}", flush=True)
