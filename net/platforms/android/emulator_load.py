# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare real application traffic across UI-selected Android profiles."""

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
        guest.probe("socket", "NO CONNECTION", fixture.direct_port)
        if len(fixture.direct_bytes) != 1 or len(fixture.direct_connections) != 1:
            raise RuntimeError("direct traffic during load comparison")
        guest.start_app()
        print(f"KNP:measured:{mode}", flush=True)
