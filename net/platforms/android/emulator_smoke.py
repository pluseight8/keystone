#!/usr/bin/env python3
"""Exercise the actual VPN consent UI, kernel TUN and peer sockets on a fresh disposable emulator."""
import argparse
import hashlib
import json
import os
import signal
from pathlib import Path
import re
import selectors
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_nearby import check_layout_protection, fresh_nodes
from emulator_load import read_diagnostics
from emulator_handover import active_generation, peer_route_progress, read_stage_events
from install import ActiveVpn, Refused, check_vpn_stopped


def disconnect_button(nodes, action_row, app):
    """Wait for a stationary, unambiguous footer before the single tap."""
    previous = None
    for _ in range(5):
        tree = nodes()
        layout = action_row(tree, connected=True)
        matches = [node for node in tree if node.get("text") == "Disconnect"]
        if (len(matches) != 1 or matches[0].get("package") != app
                or matches[0].get("class") != "android.widget.Button"
                or matches[0].get("enabled") != "true" or matches[0].get("clickable") != "true"):
            raise RuntimeError("Missing or ambiguous Android disconnect button")
        if layout == previous:
            return matches[0]
        previous = layout
        time.sleep(.15)
    raise RuntimeError("Android disconnect button unstable")


def wait_for_tun_removal(shell, nodes, app):
    """Observe one disconnect. Never replay a tap on a changing action button."""
    for _ in range(40):
        remaining = [family for family in ("4", "6") if re.search(
            r"(?:^|\s)dev\s+tun[0-9]+(?=\s|$)", shell("ip", "-" + family, "route", "show", "table", "all"))]
        if not remaining:
            return
        time.sleep(.15)

    # Only collect diagnostics after the original polling budget is spent.
    # A later state change or an unavailable observation cannot turn this into a pass.
    try:
        check_vpn_stopped(shell, app)
        service = "absent"
    except ActiveVpn:
        service = "listed"
    except (Refused, OSError, subprocess.SubprocessError):
        service = "unknown"
    action = "unknown"
    try:
        buttons = [node for node in nodes() if node.get("package") == app
                   and node.get("class") == "android.widget.Button"
                   and node.get("text") in ("Connect", "Disconnect") and node.get("enabled") == "true"]
        if len(buttons) == 1:
            action = buttons[0].get("text").lower()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    families = "+".join("v" + family for family in remaining)
    raise RuntimeError(f"Android TUN routes after disconnect ({families}, service={service}, action={action})")


def wait_peer_route(nodes, app, scroll_back, bounds, events, timeout=50):
    """Observe authentication on the status screen without replaying Connect."""
    end = time.monotonic() + timeout
    states = {"Stopped": "stopped", "Starting": "starting", "Recovering": "recovering",
              "Interface stopped": "interface", "Session status unavailable": "unavailable"}
    last = "hidden"
    while time.monotonic() < end:
        tree = nodes()
        own = [n for n in tree if n.get("package") == app]
        confirmed = [n for n in own if n.get("text") == "Authenticated peer route"]
        if len(confirmed) == 1:
            bounds(confirmed[0])
            return
        last = next((states[n.get("text")] for n in own if n.get("text") in states), "hidden")
        # The signed invitation leaves the manual form scrolled down.
        # Once the status is visible, poll it in place as the link settles.
        if last == "hidden" and any(n.get("class") == "android.widget.ScrollView" for n in own):
            scroll_back(tree)
        time.sleep(.5)
    stage = peer_route_progress(events())
    raise RuntimeError(f"Peer route missing UI {last} path {stage}")


def reconnect_echo(adb, radio):
    """Only the read-only ready marker may be retried during handover."""
    started = time.monotonic()
    attempts = 0
    while attempts < 12 and time.monotonic() - started < 42:
        before = read_stage_events(adb)
        generation = active_generation(before, radio)
        if generation is not None:
            attempts += 1
            probe = subprocess.run(adb + ["shell", "printf ready | timeout 3 nc -w 2 192.0.2.2 9000"],
                                   capture_output=True, timeout=6)
            if probe.stdout == b"TCP peer: ready":
                after = read_stage_events(adb)
                # A lost path can be authenticated again in the same generation.
                # logcat may reformat its monotonic timestamps on each read.
                if ([row[:2] for row in after[:len(before)]] == [row[:2] for row in before]
                        and active_generation(after, radio) == generation
                        and not any(g == generation and stage in ("authenticated-path-lost", "retired-for-network-change")
                                    for g, stage, _ in after[len(before):])):
                    print(f"Fresh TCP echo after observing profile: {time.monotonic()-started:.1f}s, "
                          f"{attempts} attempt(s)", flush=True)
                    return generation
        time.sleep(.5)
    raise RuntimeError("no stable authenticated echo after underlay change")


def check_data(adb, radio=None, generation=None):
    verified = {}
    for addr, family in (("192.0.2.2", "v4"), ("2001:db8:1::2", "v6")):
        for proto, flags in (("TCP", ""), ("UDP", "-u")):
            # Toybox nc may leave its datagram socket open after a correct reply.
            cmd = f"printf ks-verify | timeout 3 nc {flags} -w 2 {addr} 9000"
            try:
                result = subprocess.run(adb + ["shell", cmd], capture_output=True, timeout=6)
            except subprocess.TimeoutExpired:
                error = "timeout"
            else:
                if result.stdout == f"{proto} peer: ks-verify".encode():
                    verified[proto + "_" + family] = True
                    print(f"{proto} to {addr}: authenticated peer returned test payload", flush=True)
                    continue
                if result.stdout:
                    error = "payload"
                elif result.returncode in (124, 137, 143):
                    error = "timeout"
                else:
                    error = "command" if result.returncode else "empty"
            binding = "unknown"
            if radio is not None:
                try:
                    current = active_generation(read_stage_events(adb), radio)
                    binding = "absent" if current is None else "same" if current == generation else "changed"
                except (OSError, subprocess.SubprocessError):
                    pass
            raise RuntimeError(f"peer echo {proto} {family} {error} binding {binding}")
    return verified


def check_asleep(shell, *, entering):
    # AOSP goes through Dozing before Asleep. Wait only before the window.
    # At the far boundary a single non-Asleep reading invalidates the sample.
    deadline = time.monotonic() + 15
    while True:
        power = shell("dumpsys", "power")
        if re.search(r"\bmWakefulness=Asleep\b", power):
            return "Asleep"
        if not entering:
            raise RuntimeError("guest was not asleep at the end of the sample")
        if time.monotonic() >= deadline:
            raise RuntimeError("guest did not reach Asleep before the sample")
        time.sleep(.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb-port", type=int, default=5037)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--check-metered-wifi", action="store_true")
    parser.add_argument("--expect-cost-generation-stable", action="store_true")
    parser.add_argument("--cost-settle-seconds", type=int, default=0)
    parser.add_argument("--check-diagnostics", action="store_true")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--check-first-invitation", action="store_true",
                       help="pair via DocumentsUI, testing a different pin and a cancelled review first")
    setup.add_argument("--upgrade-from", type=Path,
                       help="pair manually with the earlier APK, then update in place before reconnecting")
    parser.add_argument("--check-reboot", action="store_true")
    parser.add_argument("--check-sleep", action="store_true")
    parser.add_argument("--check-nearby", action="store_true",
                        help="exercise foreground-only local participation before pairing on a fresh code 15+ APK")
    parser.add_argument("--compare-idle", type=Path, metavar="OUTPUT.json",
                        help="after smoke checks, measure each mode for 135 s asleep in an isolated namespace")
    parser.add_argument("--check-emulated-cellular", action="store_true")
    parser.add_argument("--layout-shot", type=Path, help="new PNG file for a disposable guest running code 34 or older")
    args = parser.parse_args()
    if not 0 <= args.cost_settle_seconds <= 120:
        parser.error("--cost-settle-seconds must be between 0 and 120")
    if args.check_nearby and any(subprocess.check_output(["ip", family, "route", "show", "default"])
                                 for family in ("-4", "-6")):
        parser.error("--check-nearby requires an isolated emulator host namespace without default routes")
    if args.compare_idle:
        import idle_counters
        idle_counters.require_isolation()
        if os.path.lexists(args.compare_idle) or not args.compare_idle.parent.is_dir():
            parser.error("--compare-idle requires a new file in an existing directory")
    adb = ["adb", "-P", str(args.adb_port), "-s", args.serial]
    app = "org.keystone.net"
    xml_path = "/data/local/tmp/keystone-peer-test.xml"

    def run(*cmd, timeout=12):
        return subprocess.check_output(adb + list(cmd), text=True, timeout=timeout)

    def shell(*cmd):
        return run("shell", *cmd)

    def nodes():
        return fresh_nodes(shell, xml_path, app)

    def bounds(node):
        match = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", node.get("bounds", ""))
        if match is None:
            raise RuntimeError("UI element has no screen bounds")
        x1, y1, x2, y2 = map(int, match.groups())
        if x1 >= x2 or y1 >= y2:
            raise RuntimeError("UI element is outside the visible screen")
        return x1, y1, x2, y2

    def tap(node):
        x1, y1, x2, y2 = bounds(node)
        shell("input", "tap", str((x1+x2)//2), str((y1+y2)//2))

    def text_node(tree, label):
        return next(n for n in tree if n.get("text", "").casefold() == label.casefold())

    def viewport(tree):
        return next(n for n in tree if n.get("class") == "android.widget.ScrollView" and n.get("package") == app)

    def swipe(tree, down):
        x1, y1, x2, y2 = bounds(viewport(tree))
        x = str((x1 + x2) // 2)
        margin = (y2 - y1) // 5
        upper, lower = str(y1 + margin), str(y2 - margin)
        start, end = (lower, upper) if down else (upper, lower)
        shell("input", "swipe", x, start, x, end, "350")

    def find_visible(predicate, down, description, attempts=8):
        for attempt in range(attempts):
            tree = nodes()
            node = next((n for n in tree if n.get("package") == app and predicate(n)), None)
            if node is not None:
                bounds(node)
                return node
            if attempt + 1 < attempts:
                swipe(tree, down)
        raise RuntimeError(f"Android UI never showed {description}")

    def wait_text(label):
        if label == "Authenticated peer route":
            wait_peer_route(nodes, app, lambda tree: swipe(tree, False), bounds, lambda: read_stage_events(adb))
            return
        find_visible(lambda n: n.get("text") == label, False, repr(label))

    def wait_profile(fragment):
        settings(True)
        # Locate the metrics once. Scrolling past a still-changing profile
        # can leave the details off screen for every later poll.
        end = time.monotonic() + 55
        last = "missing"
        while time.monotonic() < end:
            tree = nodes()
            for node in tree:
                if node.get("package") != app:
                    continue
                text = node.get("text", "")
                if fragment in text:
                    bounds(node)
                    return
                match = re.match(r"(Economy|Normal|Low Latency) · (Wifi|Cellular|Unknown|Ethernet) · (metered|unmetered)", text)
                if match:
                    last = match.group()
                    time.sleep(.5)
                    break
            else:
                swipe(tree, True)
        raise RuntimeError(f"profile not observed: {fragment}, last visible: {last}")

    def version():
        return int(re.search(r"\bversionCode=(\d+)\b", shell("dumpsys", "package", app))[1])

    def settings(opened):
        if not compact:
            return
        tree = nodes()
        target = "Done" if opened else "Settings"
        if not any(n.get("text") == target for n in tree):
            tap(text_node(tree, "Settings" if opened else "Done"))
            text_node(nodes(), target)

    def home(tree, connected=False):
        text_node(tree, "Settings")
        if any(n.get("class") in ("android.widget.EditText", "android.widget.CheckBox", "android.widget.Spinner")
               or re.fullmatch("[0-9a-f]{64}", n.get("text", "")) for n in tree if n.get("package") == app):
            raise RuntimeError("configuration or NodeId visible on the main screen")
        action_row(tree, connected)

    def action_row(tree, connected):
        scroller = viewport(tree)
        content_bounds = bounds(scroller)
        if compact:
            visible = [n for n in tree if n.get("text") in ("Connect", "Disconnect")]
            if len(visible) != 1 or visible[0].get("text") != ("Disconnect" if connected else "Connect"):
                raise RuntimeError("expected one context-dependent connection action")
            button = visible[0]
            rect = bounds(button)
            if (button in scroller.iter() or button.get("class") != "android.widget.Button"
                    or button.get("clickable") != "true" or button.get("enabled") != "true"
                    or not (content_bounds[0] <= rect[0] < rect[2] <= content_bounds[2]
                            and content_bounds[3] <= rect[1])):
                raise RuntimeError("main action is disabled or not in the fixed footer")
            return (rect,)
        buttons = [text_node(tree, label) for label in ("Connect", "Disconnect")]
        for button, enabled in zip(buttons, (not connected, connected)):
            if (button in scroller.iter() or button.get("class") != "android.widget.Button"
                    or button.get("clickable") != "true" or (button.get("enabled") == "true") != enabled):
                raise RuntimeError("unexpected action placement or enabled state")
        left, right = map(bounds, buttons)
        if not (content_bounds[0] <= left[0] < left[2] <= right[0] < right[2] <= content_bounds[2]
                and content_bounds[3] <= left[1] == right[1] and left[3] == right[3]):
            raise RuntimeError(f"buttons are outside their common bottom row: {left}, {right}")
        return left, right

    def keyboard_visible():
        return bool(re.search(r"\bmInputShown=true\b", shell("dumpsys", "input_method")))

    def hide_keyboard():
        if keyboard_visible():
            shell("input", "keyevent", "KEYCODE_BACK")

    def select_fixture_wifi(metered=False):
        # This isolated SSID has no public Internet. Android may require an explicit
        # association after leaving it, even when the Wi-Fi radio is enabled.
        shell("svc", "wifi", "enable")
        if 'Wifi is connected to "AndroidWifi"' not in shell("cmd", "wifi", "status").splitlines():
            flags = ["-m"] if metered else []
            shell("cmd", "wifi", "connect-network", "AndroidWifi", "open", *flags)

    def set_metered(value):
        # Android 15 shell returns 255 on some successful wifi policy writes.
        result = subprocess.run(adb+["shell","cmd","netpolicy","set","metered-network","AndroidWifi",value],
                                capture_output=True, text=True)
        expected = "none" if value == "undefined" else value
        records = shell("cmd", "netpolicy", "list", "wifi-networks").splitlines()
        if "AndroidWifi;" + expected not in records:
            raise RuntimeError(f"AndroidWifi policy update failed: {result.stdout} {result.stderr}")

    def disconnect():
        tap(disconnect_button(nodes, action_row, app))
        wait_for_tun_removal(shell, nodes, app)
        wait_text("Stopped")
        action_row(nodes(), connected=False)
        print("Disconnect removed guest TUN routes and restored Connect", flush=True)

    def mobile_data_setting():
        value = shell("settings", "get", "global", "mobile_data").strip()
        if value not in ("0", "1"):
            raise RuntimeError("could not identify the emulator's initial mobile-data setting")
        return value

    def compare_idle(port):
        def ui_counters(mode):
            settings(True)
            text = find_visible(lambda n: "Peer RTT" in n.get("text", ""), True, "peer counters").get("text")
            # Before code 22 the detail row only showed the base resource profile.
            profile = "Normal" if initial_version < 22 and mode == "Low Latency" else mode
            if (profile + " · Wifi · unmetered" not in text or
                    'Wifi is connected to "AndroidWifi"' not in shell("cmd", "wifi", "status").splitlines()):
                raise RuntimeError(f"{mode}: expected unmetered AndroidWifi and profile {profile}")
            labels = dict(rtt_samples="Peer RTT · ms · n=", own="Own ", transit="Transit ",
                          overhead="Overhead ", path_maintenance="including route checks ")
            counters = {}
            for name, label in labels.items():
                match = re.search(re.escape(label) + r"(\d+)", text)
                if not match:
                    raise RuntimeError(f"{mode}: missing {name} counter")
                counters[name] = int(match[1])
            return counters

        def events():
            # Keep timestamped markers in memory so older smoke events may
            # rotate out. A missing baseline makes the interval unverifiable.
            log = run("logcat", "-v", "epoch", "-d", "-s", "KeystonePath:I")
            return re.findall(r"^(.+\bstage=)([\w-]+)\b", log, re.MULTILINE)

        def measure_mode(position, mode):
            settings(True)
            spinner = find_visible(lambda n: n.get("text") in idle_counters.MODES, True, "resource mode")
            if spinner.get("text") != mode:
                tap(spinner)
                tap(text_node(nodes(), mode))
            find_visible(lambda n: n.get("text") == mode, True, mode)
            prior = set(events())
            tap(text_node(nodes(), "Connect"))
            wait_text("Authenticated peer route")
            before = ui_counters(mode)
            start = time.monotonic()
            baseline = events()
            if not baseline or baseline[-1] in prior or baseline[-1][1] != "authenticated":
                raise RuntimeError(f"{mode}: missing fresh authentication in path log")
            shell("input", "keyevent", "KEYCODE_HOME")
            try:
                shell("input", "keyevent", "KEYCODE_SLEEP")
                print("KNP:phase:sleep-entry", flush=True)
                screen_start = check_asleep(shell, entering=True)
                print(f"{mode}: sampling peer traffic for 135 s without ADB", flush=True)
                print("KNP:phase:idle-measurement", flush=True)
                row = idle_counters.measure(port)
                screen_end = check_asleep(shell, entering=False)
            finally:
                shell("input", "keyevent", "KEYCODE_WAKEUP")
                shell("wm", "dismiss-keyguard")
                shell("am", "start", "-W", "-n", app+"/.MainActivity")
            print("KNP:phase:idle-wake", flush=True)
            time.sleep(2)
            after = ui_counters(mode)
            elapsed = time.monotonic() - start
            latest = events()
            if baseline[-1] not in latest:
                raise RuntimeError(f"{mode}: path log truncated")
            delta = [stage for _, stage in latest[latest.index(baseline[-1]) + 1:]]
            unexpected = set(delta) - set(idle_counters.PATH_EVENTS)
            if unexpected:
                cost = {"cost-metered", "cost-unmetered"}
                reason = "metering" if unexpected <= cost else "other"
                raise RuntimeError(f"{mode}: unexpected path event during sampling ({reason})")
            row.update(position=position, mode=mode, android_underlay="Wi-Fi unmetered",
                       screen_start=screen_start, screen_end=screen_end,
                       ui_observation_window_s=round(elapsed, 2),
                       ui_deltas={k: after[k] - before[k] for k in before},
                       path_event_deltas={k: delta.count(k) for k in idle_counters.PATH_EVENTS})
            row["fresh_transactions_after_wake"] = check_data(adb)
            disconnect()
            if "dev tun0" in shell("ip", "-6", "route", "show", "table", "all"):
                raise RuntimeError("guest IPv6 TUN routes survived manual disconnect")
            row["tun_gone"] = True
            return row

        data_setting = mobile_data_setting()
        try:
            if data_setting == "1":
                shell("svc", "data", "disable")
            select_fixture_wifi()
            if mobile_data_setting() != "0":
                raise RuntimeError("idle measurement requires mobile data off")
            rows = [measure_mode(i, mode) for i, mode in enumerate(idle_counters.MODES, 1)]
        finally:
            if data_setting == "1":
                shell("svc", "data", "enable")
        idle_counters.check_rows(rows)
        result = dict(apk_sha256=hashlib.sha256(args.apk.read_bytes()).hexdigest(),
                      worker_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(), modes=rows)
        with args.compare_idle.open("x") as output:
            json.dump(result, output, indent=2)
            output.write("\n")

    if not args.serial.startswith("emulator-") or shell("getprop", "ro.kernel.qemu").strip() != "1":
        parser.error("requires a disposable emulator")
    if subprocess.run(adb+["shell","pm","path",app], capture_output=True).stdout.strip():
        parser.error("requires a fresh emulator without this app")
    run("install", str(args.upgrade_from or args.apk))
    initial_version = version()
    compact = initial_version >= 15
    if args.check_nearby and not compact:
        parser.error("--check-nearby requires a code 15+ starting APK")
    shell("wm", "dismiss-keyguard")
    shell("am", "start", "-W", "-n", app+"/.MainActivity")
    tree = nodes()
    peer_scope = ("Profile scope when connected: TCP and UDP to the paired device at "
                  "192.0.2.2 and 2001:db8:1::2. DNS uses system routes.")
    exit_scope = "Profile scope when connected: IPv4, IPv6 and system DNS through the selected exit."
    mode_label = "Internet through a chosen exit"
    check_layout_protection(shell, app, initial_version, args.layout_shot)
    if args.layout_shot:
        with args.layout_shot.open("xb") as target:
            subprocess.run(adb + ["exec-out", "screencap", "-p"], check=True, stdout=target, timeout=8)
    if compact:
        home(tree)
        host_mode = initial_version >= 21
        disclosure = "People on this network can see your public ID. "
        if initial_version >= 61:
            disclosure = "Your IP and a fresh session ID are visible on this network. "
        if host_mode:
            disclosure += "Connect starts your network and links nearby Keystone hosts automatically. "
        text_node(tree, disclosure + "Internet routing stays unchanged.")
        if args.check_nearby:
            def no_vpn():
                if any("dev tun" in shell("ip", family, "route", "show", "table", "all")
                       for family in ("-4", "-6")) or "stage=dial" in run("logcat", "-d", "-s", "KeystonePath:I"):
                    raise RuntimeError("unexpected tunnel or VPN dial in nearby mode")

            def join():
                no_vpn()
                tap(text_node(nodes(), "Connect"))
                if host_mode:
                    wait_text("Your network is active")
                else:
                    time.sleep(2)
                active = nodes()
                home(active, connected=True)
                if host_mode:
                    text_node(active, "Your network is active")
                    text_node(active, "Direct neighbors · 0\nNearby hosts connect automatically. "
                              "No traffic forwarding. Keep Keystone on screen.")
                elif not any(n.get("text", "").startswith(("Looking for participants", "Connected nearby"))
                             for n in active):
                    raise RuntimeError("missing nearby status")
                no_vpn()

            join()
            tap(text_node(nodes(), "Disconnect"))
            wait_text("Stopped")
            join()
            shell("input", "keyevent", "KEYCODE_HOME")
            time.sleep(2)
            shell("am", "start", "-W", "-n", app+"/.MainActivity")
            wait_text("Stopped")
            home(nodes())
            no_vpn()
            print("Nearby mode stopped on Disconnect and HOME, with no VPN routes or VPN dial", flush=True)
        settings(True)
        local = find_visible(lambda n: n.get("text") == "Nearby participants", True, "local mode")
        if local.get("checked") != "true":
            raise RuntimeError("clean APK did not default to nearby mode")
        tap(local)
        wait_text(peer_scope)
        tree = nodes()
    heading = bounds(text_node(tree, "Keystone"))
    scope = bounds(text_node(tree, peer_scope))
    initial_row = action_row(tree, connected=False)
    if not (heading[1] < heading[3] <= scope[1] < scope[3] <= initial_row[0][1]):
        raise RuntimeError("pre-connect heading or split-route disclosure is obscured")
    device_id = next(n.get("text") for n in tree if re.fullmatch("[a-f0-9]{64}", n.get("text","")))
    if args.check_first_invitation:
        for label in ("Copy public NodeId", "Import peer invitation"):
            find_visible(lambda n: n.get("text", "").casefold() == label.casefold(), True, label)

    tap(find_visible(lambda n: n.get("text") == mode_label, not args.check_first_invitation, mode_label))
    wait_text(exit_scope)
    tree = nodes()
    if viewport(tree).get("scrollable") == "true":
        swipe(tree, down=True)
        tree = nodes()
        if any(n.get("text") == exit_scope or (not compact and n.get("text") == "Keystone"
               and bounds(n) == heading) for n in tree):
            raise RuntimeError("swipe left the form at its starting position")
        if action_row(tree, connected=False) != initial_row:
            raise RuntimeError("connection controls moved with the form")
        print("Exit form scrolled while the connection control stayed fixed", flush=True)
    else:
        print("Exit form fits the display; scrolling was not exercised", flush=True)
    find_visible(lambda n: n.get("text", "").casefold() == "android vpn settings", True, "VPN settings")
    tap(find_visible(lambda n: n.get("text") == mode_label, False, mode_label))
    wait_text(peer_scope)
    pin_hint, contact_hint = "64 hexadecimal digits", "Numeric IP and port"

    def field(hint):
        return find_visible(lambda n: n.get("class") == "android.widget.EditText" and
                            hint in (n.get("text"), n.get("hint")), True, hint)

    tap(field(pin_hint))
    tree = nodes()
    editing_row = action_row(tree, connected=False)
    if keyboard_visible():
        if editing_row[0][3] >= initial_row[0][3]:
            raise RuntimeError("bottom actions did not move above the soft keyboard")
        print("Bottom actions remain reachable above the visible soft keyboard", flush=True)
    else:
        print("No soft keyboard was visible during entry", flush=True)
    tap(text_node(tree, "Connect"))
    dialog = nodes()
    text_node(dialog, "Enter a full 64-digit NodeId")
    tap(text_node(dialog, "OK"))
    hide_keyboard()
    print("Both profile disclosures and empty-pin validation through Connect passed", flush=True)
    def first_invitation(cfg):
        name = "keystone-peer.json"
        location = "/sdcard/Download/" + name
        if shell("sh", "-c", "'test -e " + location + " && echo exists || echo free'").strip() != "free":
            raise RuntimeError("requires an unused fixture path on a disposable emulator")

        def action(label, down=False):
            tap(find_visible(lambda n: n.get("text", "").casefold() == label.casefold(), down, label))

        def still_stopped():
            wait_text("Stopped")
            tree = nodes()
            action_row(tree, connected=False)
            if find_visible(lambda n: n.get("text") == mode_label, True, mode_label).get("checked") != "false":
                raise RuntimeError("personal invitation selected internet exit mode")
            if any("dev tun" in shell("ip", family, "route", "show", "table", "all")
                   for family in ("-4", "-6")) or "stage=dial" in run("logcat", "-d", "-s", "KeystonePath:I"):
                raise RuntimeError("unexpected tunnel or dial before explicit Connect")

        def choose(paste=False):
            # The first visit starts at Copy, subsequent visits at the contact fields.
            action("Import peer invitation", down=paste)
            entry = next(n for n in nodes() if n.get("class") == "android.widget.EditText")
            tap(entry)
            if paste:
                shell("input", "keyevent", "KEYCODE_PASTE")
                if not any(n.get("class") == "android.widget.EditText" and n.get("text") == device_id
                           for n in nodes()):
                    raise RuntimeError("copied text differs from the public device NodeId")
            else:
                shell("input", "text", cfg["node_id"])
            hide_keyboard()
            tap(text_node(nodes(), "Choose file"))
            picker = nodes()
            if not any(n.get("package", "").endswith(".documentsui") for n in picker):
                raise RuntimeError("expected Android system document picker")
            if not any(n.get("text") == name for n in picker):
                tap(next(n for n in picker if n.get("content-desc") in ("Show roots", "Open navigation drawer")))
                tap(text_node(nodes(), "Downloads"))
            tap(text_node(nodes(), name))

        with tempfile.TemporaryDirectory() as work:
            path = Path(work, name)
            path.write_text(cfg["invitation"])
            run("push", str(path), location)
        try:
            action("Copy public NodeId")
            choose(paste=True)
            text_node(nodes(), "Check the invitation signature, expiry, NodeId and TLS address.")
            tap(text_node(nodes(), "OK"))
            still_stopped()
            field(pin_hint)
            field(contact_hint)
            print("Public NodeId copy verified, wrong peer pin rejected without changes", flush=True)
            endpoint = "10.0.2.2:" + cfg["tls"].rsplit(":", 1)[1]
            for label in ("Cancel", "Use peer"):
                choose()
                tree = nodes()
                message = next(n.get("text") for n in tree if n.get("resource-id") == "android:id/message")
                if not all(value in message.splitlines() for value in (cfg["node_id"], endpoint)):
                    raise RuntimeError("review omitted the signed peer identity or contact")
                tap(text_node(tree, label))
                still_stopped()
                if label == "Cancel":
                    field(pin_hint)
                    field(contact_hint)
                else:
                    for expected in (cfg["node_id"], endpoint):
                        find_visible(lambda n: n.get("class") == "android.widget.EditText" and
                                     n.get("text") == expected, True, "confirmed contact field")
            print("Cancellation left a blank profile. Verified peer filled both fields without a dial", flush=True)
        finally:
            shell("rm", "-f", location)

    helper = Path(__file__).with_name("emulator_peer.py")
    argv = [str(helper), "--binary", str(args.binary.resolve()), "--device-id", device_id]
    if args.check_first_invitation:
        argv.append("--signed-invitation")
    peer = subprocess.Popen(argv,
                            stdout=subprocess.PIPE, start_new_session=True, text=True)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(peer.stdout, selectors.EVENT_READ)
            if not sel.select(8): raise TimeoutError("peer did not start")
        cfg = json.loads(peer.stdout.readline())
        if args.check_first_invitation:
            first_invitation(cfg)
        else:
            tap(field(pin_hint))
            shell("input", "text", cfg["node_id"])
            hide_keyboard()
            tap(field(contact_hint))
            shell("input", "text", "10.0.2.2:" + cfg["tls"].split(":")[-1])
            hide_keyboard()
        if args.check_metered_wifi:
            select_fixture_wifi()
        print("KNP:phase:peer-consent", flush=True)
        tap(text_node(nodes(), "Connect"))
        consent = nodes()
        if not any(n.get("package") == "com.android.vpndialogs" for n in consent):
            raise RuntimeError("expected the Android system VPN consent dialog")
        tap(text_node(consent, "OK"))
        print("KNP:phase:peer-authentication", flush=True)
        wait_text("Authenticated peer route")
        action_row(nodes(), connected=True)
        if compact:
            home(nodes(), connected=True)
        print("System consent, pinned TLS connection and authenticated E2E probe succeeded", flush=True)
        print("KNP:phase:initial-echo", flush=True)
        check_data(adb)
        if args.check_diagnostics:
            settings(True)
            location = "/sdcard/Download/keystone-diagnostics.json"
            if shell("sh", "-c", "'test -e " + location + " && echo exists || echo free'").strip() != "free":
                raise RuntimeError("diagnostics check requires a fresh disposable download directory")
            tap(find_visible(lambda n: n.get("text", "").casefold() == "export diagnostics" and
                             n.get("enabled") == "true", True, "export button"))
            tree = nodes()
            raw = next(n.get("text") for n in tree if n.get("resource-id") == "android:id/message")
            data = read_diagnostics(raw)
            if (data["internet_profile"] or data["clock_status"] != "ok"
                    or re.search(r"[0-9a-f]{32}|(?:[0-9]+[.]){3}[0-9]+", raw)):
                raise RuntimeError("unexpected diagnostics fields or identifiers")
            # Use the Android system document picker on a fresh disposable image.
            tap(next(n for n in tree if n.get("text", "").lower() == "save"))
            picker = nodes()
            if not any(n.get("package", "").endswith(".documentsui") for n in picker):
                raise RuntimeError("expected Android system document picker")
            tap(next(n for n in picker if n.get("text", "").lower() == "save"))
            wait_text("Diagnostics saved")
            tap(text_node(nodes(), "OK"))
            saved = shell("cat", location)
            if read_diagnostics(saved) != data or saved.rstrip("\r\n") != raw:
                raise RuntimeError("saved file differs from preview")
            shell("rm", location)
            print("Diagnostics preview, field allowlist and saved JSON verified", flush=True)
        if args.check_metered_wifi:
            records = shell("cmd", "netpolicy", "list", "wifi-networks").splitlines()
            if "AndroidWifi;none" not in records:
                raise RuntimeError("cost test requires default AndroidWifi in the disposable AVD")
            # Keep the Wi-Fi network identity constant while changing only its cost.
            # With two eligible radios Android may prefer cellular when Wi-Fi becomes metered.
            data_setting = mobile_data_setting()
            try:
                if data_setting == "1":
                    shell("svc", "data", "disable")
                select_fixture_wifi()
                wait_profile("Normal · Wifi · unmetered")
                if args.cost_settle_seconds:
                    time.sleep(args.cost_settle_seconds)
                before = reconnect_echo(adb, "Wifi")
                set_metered("true")
                try:
                    wait_profile("Economy · Wifi · metered")
                except RuntimeError:
                    if 'Wifi is connected to "AndroidWifi"' in shell("cmd", "wifi", "status").splitlines():
                        raise
                    print("Billing override disconnected the fixture Wi-Fi; selecting the same metered SSID", flush=True)
                    select_fixture_wifi(metered=True)
                    wait_profile("Economy · Wifi · metered")
                print("Same emulator Wi-Fi changed to metered: Economy active", flush=True)
                # Reconnect checks use fresh, read-only echo transactions.
                print("KNP:phase:metered-echo", flush=True)
                generation = reconnect_echo(adb, "Wifi")
                check_data(adb, "Wifi", generation)
                after = active_generation(read_stage_events(adb), "Wifi")
                if after is None:
                    raise RuntimeError("new underlay did not retain an authenticated path")
                if after != before:
                    print("Wi-Fi billing override was followed by an authenticated rebind", flush=True)
                    if args.expect_cost_generation_stable:
                        raise RuntimeError("Wi-Fi billing override did not preserve the authenticated generation")
                else:
                    print(f"Cost-only update kept authenticated generation {before}", flush=True)
            finally:
                try:
                    set_metered("undefined")
                finally:
                    if data_setting == "1":
                        shell("svc", "data", "enable")
        if args.check_sleep:
            shell("input", "keyevent", "KEYCODE_SLEEP")
            try:
                for _ in range(10):
                    state = shell("dumpsys", "power")
                    if "mWakefulness=Asleep" in state or "mWakefulness=Dozing" in state:
                        break
                    time.sleep(.4)
                else:
                    raise RuntimeError("screen sleep was not observed")
                time.sleep(3)
            finally:
                shell("input", "keyevent", "KEYCODE_WAKEUP")
                shell("wm", "dismiss-keyguard")
            wait_text("Authenticated peer route")
            print("KNP:phase:wake-echo", flush=True)
            check_data(adb)
            print("Emulator screen sleep/wake: fresh TCP/UDP requests succeeded", flush=True)
        if args.check_emulated_cellular:
            data_setting = mobile_data_setting()
            try:
                shell("svc", "data", "enable")
                shell("svc", "wifi", "disable")
                wait_profile("Economy · Cellular")
                print("Android default underlay moved to emulated cellular", flush=True)
                print("KNP:phase:cellular-echo", flush=True)
                generation = reconnect_echo(adb, "Cellular")
                check_data(adb, "Cellular", generation)
            finally:
                try:
                    select_fixture_wifi()
                finally:
                    if data_setting == "0":
                        shell("svc", "data", "disable")
            wait_profile("Normal · Wifi")
            print("KNP:phase:wifi-echo", flush=True)
            generation = reconnect_echo(adb, "Wifi")
            check_data(adb, "Wifi", generation)
            print("Restored emulator Wi-Fi: new requests succeeded without manual Connect", flush=True)
        disconnect()
        shell("am", "force-stop", app)
        if args.upgrade_from:
            previous = version()
            run("install", "-r", str(args.apk))
            if version() <= previous:
                raise RuntimeError("expected an in-place version increase")
            compact = version() >= 15
        shell("am", "start", "-W", "-n", app+"/.MainActivity")
        if compact:
            home(nodes())
            settings(True)
        tree = nodes()
        if not any(n.get("text") == device_id for n in tree):
            raise RuntimeError("device identity changed across restart")
        if args.upgrade_from:
            wait_text("Stopped")
            for value in (cfg["node_id"], "10.0.2.2:" + cfg["tls"].rsplit(":", 1)[1]):
                find_visible(lambda n: n.get("class") == "android.widget.EditText" and
                             n.get("text") == value, True, "saved peer field")
            print("In-place upgrade retained the device NodeId, peer pin and TLS contact", flush=True)
        settings(False)
        if compact:
            home(nodes())
        tap(text_node(nodes(), "Connect"))
        wait_text("Authenticated peer route")
        print("KNP:phase:restart-echo", flush=True)
        check_data(adb)
        print("Same NodeId after process restart and second connection", flush=True)
        if args.check_reboot:
            boot = shell("cat", "/proc/sys/kernel/random/boot_id").strip()
            run("reboot")
            run("wait-for-device", timeout=90)
            for _ in range(90):
                if shell("getprop", "sys.boot_completed").strip() == "1":
                    break
                time.sleep(1)
            else:
                raise TimeoutError("emulator boot timeout")
            if shell("cat", "/proc/sys/kernel/random/boot_id").strip() == boot:
                raise RuntimeError("expected a new Android boot")
            shell("wm", "dismiss-keyguard")
            shell("am", "start", "-W", "-n", app+"/.MainActivity")
            tree = nodes()
            if "dev tun0" in shell("ip", "route", "show", "table", "all"):
                raise RuntimeError("unexpected automatically installed peer route")
            wait_text("Stopped")
            settings(True)
            for value in (device_id, cfg["node_id"]):
                find_visible(lambda n: n.get("text") == value, True, "saved identity")
            settings(False)
            tap(text_node(nodes(), "Connect"))
            wait_text("Authenticated peer route")
            print("KNP:phase:reboot-echo", flush=True)
            check_data(adb)
            print("Emulator reboot: retained identity and pin, stopped until manual reconnect", flush=True)
        disconnect()
        if args.compare_idle:
            compare_idle(int(cfg["tls"].rsplit(":", 1)[1]))
    finally:
        if peer.poll() is None:
            os.killpg(peer.pid, signal.SIGINT)
            try:
                peer.wait(4)
            except subprocess.TimeoutExpired:
                os.killpg(peer.pid, signal.SIGTERM)
                peer.wait()
        shell("rm", "-f", xml_path)


if __name__ == "__main__":
    main()
