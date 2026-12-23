"""Radio and packet acceptance for the isolated Android API 35 fixture."""

import argparse
import json
import re
import socketserver
import subprocess
import threading
import time

from emulator_internet import APP, Emulator, ExitFixture


PEER_DIAL_FAILURES = frozenset({
    "socket-create-failed", "protect-or-bind-failed", "tcp-connect-failed",
    "neighbor-verification-failed", "endpoint-verification-failed", "dial-cancelled-by-network-change",
})
PEER_STAGES = PEER_DIAL_FAILURES | {
    "underlay-Wifi", "underlay-Ethernet", "underlay-Cellular", "underlay-Unknown",
    "underlay-update-rejected", "dial", "authenticated", "authenticated-path-lost",
    "retired-for-network-change", "retry-backoff", "retry-after-wake",
}


def peer_route_progress(events):
    """Describe the current generation since its last authentication, without log lines or IDs."""
    recent = [(generation, name) for generation, name, _ in events if name in PEER_STAGES]
    if not recent:
        return "unknown"
    generation, stage = recent[-1]
    failure = None
    attempts = 0
    for current, name in reversed(recent):
        if current != generation or name == "authenticated":
            break
        if name in PEER_DIAL_FAILURES and failure is None:
            failure = name
        if name == "dial":
            attempts += 1
    if failure is None:
        return stage
    count = str(attempts) if attempts <= 999 else "many"
    return f"{stage} last-failure={failure} dials={count}"


def stage_events(guest):
    return read_stage_events(guest.adb)


def read_stage_events(adb):
    rows = subprocess.check_output(
        adb + ["logcat", "-d", "-v", "monotonic", "-s", "KeystonePath:I"],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=8,
    )
    events = []
    for line in rows.splitlines():
        if match := re.search(r"gen=(\d+) stage=([A-Za-z0-9-]+)$", line):
            events.append((int(match[1]), match[2], line))
    return events


def select_radio(guest, radio):
    if radio == "Cellular":
        guest.shell("svc", "data", "enable")
        guest.shell("svc", "wifi", "disable")
    elif radio == "Wifi":
        guest.shell("svc", "wifi", "enable")
        # An isolated host cannot answer Internet-validation probes. The API 35
        # lab may disable autojoin for the SSID. Select it as the user would.
        guest.shell("cmd", "wifi", "connect-network", "AndroidWifi", "open")
    else:
        guest.shell("svc", "wifi", "disable")
        guest.shell("svc", "data", "disable")


def active_generation(events, expected):
    # The route may have changed during setup or while opening both sockets.
    # A previous selection and authentication do not establish the current path.
    state = {}
    for generation, stage, _ in reversed(events):
        if stage.startswith("underlay-"):
            if stage == f"underlay-{expected}" and (expected == "Unknown" or state.get(generation)):
                return generation
            return None
        if stage in ("authenticated", "authenticated-path-lost", "retired-for-network-change"):
            state.setdefault(generation, stage == "authenticated")
    return None


def wait_radio(guest, expected, cursor):
    def matching():
        return active_generation(stage_events(guest)[cursor:], expected)

    try:
        return ExitFixture.wait(matching, 40)
    except TimeoutError:
        after = stage_events(guest)[cursor:]
        if not any(stage == f"underlay-{expected}" for _, stage, _ in after):
            raise RuntimeError("requested underlay was not selected") from None
        if not any(stage == "dial" for _, stage, _ in after):
            raise RuntimeError("no dial after underlay selection") from None
        raise RuntimeError("new underlay did not retain an authenticated path") from None


def blocked(guest, fixture, expected_decoys):
    guest.tunnel(True)
    guest.probe("socket", "NO CONNECTION", fixture.direct_port)
    # The host listener is independent of the client. A successful direct TCP
    # handshake is visible even if the application never sends its marker.
    assert (
        len(fixture.direct_bytes) == len(fixture.direct_connections) == expected_decoys
    ), "direct decoy was reached while full protection was active"


def paired_timing(log, index, radio, generation, fresh, sockets):
    """Use one guest clock. Keep only offsets, counts and fixed categories."""
    if sockets.keys() != {"Original", "Bound"} or len({fresh, *sockets.values()}) != 3:
        raise RuntimeError("distinct probe records required")
    rows = []
    for line in log.splitlines():
        match = re.match(r"^\s*(\d+)\.(\d{3})\s+.*?\s(KeystonePath|KeystoneProbe)\s*: (.*)$", line)
        if match:
            rows.append((int(match[1]) * 1000 + int(match[2]), match[3], match[4]))

    def timestamp(tag, message):
        times = [ms for ms, source, value in rows if source == tag and value == message]
        if not times:
            raise RuntimeError("paired handover marker missing")
        # Multiple attempts on the same generation are possible. The trigger
        # and fresh socket result, unlike a dial, each identify one event.
        if tag == "KeystoneProbe" and len(times) != 1:
            raise RuntimeError("ambiguous paired socket marker")
        return times[0]

    start = timestamp("KeystoneProbe", f"KnpSwitch{index}")
    selected, dial, verified = [timestamp("KeystonePath", f"gen={generation} stage={stage}") - start
                                for stage in (f"underlay-{radio}", "dial", "authenticated")]
    ready = timestamp("KeystoneProbe", f"{fresh} PASS exit ready") - start
    if not 0 <= selected <= dial <= verified <= ready:
        raise RuntimeError("inconsistent guest handover clocks")
    flows = {}
    for kind in ("Original", "Bound"):
        prefix = sockets[kind] + " HOLD "
        opened = timestamp("KeystoneProbe", prefix + "opened before transition")
        replies = []
        terminal = None
        for ms, tag, message in rows:
            if tag != "KeystoneProbe" or not message.startswith(prefix):
                continue
            value = message[len(prefix):]
            reply = re.fullmatch(r"exchange ([1-9]\d?) peak_ms=(\d{1,6}) late=(\d{1,2})", value)
            if reply:
                number, peak, late = map(int, reply.groups())
                previous, old_peak, old_late = replies[-1] if replies else (ms - start, 0, 0)
                if (number != len(replies) + 1 or number > 96 or terminal or ms < opened
                        or ms - start < previous or peak < old_peak or not old_late <= late <= old_late + 1
                        or (peak > 3500) != (late > 0) or (peak > max(3500, old_peak) and late == old_late)):
                    raise RuntimeError("incomplete exchange log")
                replies.append((ms - start, peak, late))
                continue
            if value == "opened before transition" and not replies and not terminal:
                continue
            end = re.fullmatch(r"(finished on original socket|closed after \d{1,2} \([A-Za-z0-9_$]+\)|"
                               r"interrupted by read timeout after \d{1,2}) op=(done|read|write) "
                               r"cause=(ok|timeout|eof|aborted|reset|pipe|network|socket|io) "
                               r"vpn=(same|changed|absent)", value)
            if not end or terminal:
                raise RuntimeError("invalid or duplicate socket outcome")
            outcome = end[1].split()[0]
            if outcome != "finished":
                if (int(re.search(r"after (\d+)", end[1])[1]) != len(replies) or len(replies) >= 96
                        or end[2] == "done" or end[3] == "ok"
                        or (outcome == "interrupted" and end[3] != "timeout")):
                    raise RuntimeError("inconsistent socket outcome")
            terminal = (ms - start, outcome, *end.groups()[1:])
        if not replies or not terminal or replies[0][0] > 0 or terminal[0] < max(0, replies[-1][0]):
            raise RuntimeError("missing paired socket observations")
        elapsed, outcome, op, cause, vpn = terminal
        if outcome == "finished" and (len(replies) != 96 or op != "done" or cause != "ok"
                                      or replies[-1][0] < verified):
            raise RuntimeError("incomplete held TCP exchange")
        flows[kind.lower()] = dict(outcome=outcome, operation=op, reason=cause, vpn_snapshot=vpn,
                                   replies=len(replies), before_marker=sum(t < 0 for t, _, _ in replies),
                                   last_reply_ms=replies[-1][0], terminal_ms=elapsed,
                                   peak_echo_ms=replies[-1][1], over_3500_ms=replies[-1][2])
    return dict(index=index, selected_ms=selected, first_dial_ms=dial, authenticated_ms=verified,
                fresh_echo_ms=ready, **flows)


def verify_handover(guest, fixture, evidence, compare_bound=False):
    timings = []
    # Positive decoy control happened before the VPN. The receiver is run by a
    # separate regular app and protected by the same OS VPN rules as other apps.
    assert len(fixture.direct_bytes) == len(fixture.direct_connections) == 1
    try:
        # Start on real guest Wi-Fi. This is separate from route reachability.
        events = stage_events(guest)
        if active_generation(events, "Wifi") is None:
            select_radio(guest, "Wifi")
            wait_radio(guest, "Wifi", 0)
        for index, (radio, locked) in enumerate(
            [
                ("Cellular", False),
                ("Wifi", False),
                ("Cellular", True),
            ],
            1,
        ):
            modes = [("Original", "hold")]
            if compare_bound:
                modes.append(("Bound", "bound"))
                if compare_bound == "first":
                    modes.reverse()
            sockets = {}
            for kind, mode in modes:
                print(f"KNP:phase:switch-{index}-{mode}", flush=True)
                record = guest.probe_start(mode, reset=not sockets)
                guest.probe_result(record, "HOLD opened before transition", timeout=12)
                sockets[kind] = record
            if locked:
                print(f"KNP:phase:switch-{index}-sleep", flush=True)
                guest.shell("input", "keyevent", "KEYCODE_SLEEP")
                ExitFixture.wait(
                    lambda: any(
                        f"mWakefulness={state}" in guest.shell("dumpsys", "power")
                        for state in ("Asleep", "Dozing")
                    ),
                    10,
                )
            before = {kind: sum(row.startswith("HOLD exchange ") for row in guest.probe_rows(rec))
                      for kind, rec in sockets.items()}
            events = stage_events(guest)
            if active_generation(events, "Wifi" if radio == "Cellular" else "Cellular") is None:
                raise RuntimeError("radio changed before the recorded handover")
            cursor = len(events)
            print(f"KNP:phase:switch-{index}-select", flush=True)
            if compare_bound:
                guest.shell("log", "-p", "i", "-t", "KeystoneProbe", f"KnpSwitch{index}")
            started = time.monotonic()
            select_radio(guest, radio)
            generation = wait_radio(guest, radio, cursor)
            authenticated = time.monotonic() - started
            if locked:
                state = guest.shell("dumpsys", "power")
                assert "mWakefulness=Asleep" in state or "mWakefulness=Dozing" in state
                guest.shell("input", "keyevent", "KEYCODE_WAKEUP")
                guest.shell("wm", "dismiss-keyguard")
            # Leave the original Activity process running when verifying fresh
            # TCP, so a separate app start cannot cause its first connection to fail.
            print(f"KNP:phase:switch-{index}-fresh", flush=True)
            fresh = guest.probe_start("ready", reset=False)
            guest.probe_result(fresh, "PASS exit ready", timeout=16)
            fresh_elapsed = time.monotonic() - started
            print(f"KNP:phase:switch-{index}-outcome", flush=True)
            for kind, record in sockets.items():
                try:

                    def original_outcome(record=record):
                        rows = guest.probe_rows(record)
                        return next(
                            (
                                row
                                for row in rows
                                if row.startswith(
                                    (
                                        "HOLD closed",
                                        "HOLD interrupted",
                                        "HOLD finished",
                                        "FAIL",
                                    )
                                )
                            ),
                            None,
                        )

                    outcome = ExitFixture.wait(original_outcome, 55)
                except TimeoutError:
                    raise RuntimeError("original socket had no recorded result") from None
                replies = [row for row in guest.probe_rows(record) if row.startswith("HOLD exchange ")]
                after = len(replies)
                if not replies or outcome.startswith("FAIL"):
                    raise RuntimeError("held echo verification failed")
                timing = re.search(r"peak_ms=(\d+) late=(\d+)", replies[-1])
                if not timing:
                    raise RuntimeError("missing original socket timing")
                print(f"{kind} socket {index}: peak_verified_ms={timing[1]}, replies_over_3500_ms={timing[2]}",
                      flush=True)
                print(
                    f"Handover {index}: selected {radio}, generation {generation}, locked={locked}, "
                    f"KNP verified in {authenticated:.2f}s, fresh TCP in {fresh_elapsed:.2f}s; {outcome}, "
                    f"{kind.lower()} socket replies before/after trigger={before[kind]}/{after}",
                    flush=True,
                )
            if compare_bound:
                log = guest.run("logcat", "-d", "-v", "monotonic", "-s", "KeystonePath:I", "KeystoneProbe:I")
                timings.append(paired_timing(log, index, radio, generation, fresh, sockets))
            blocked(guest, fixture, 1)

        if compare_bound:
            with (evidence / "paired-timing.json").open("x") as out:
                json.dump(timings, out, indent=2)
        cursor = len(stage_events(guest))
        select_radio(guest, "Unknown")
        wait_radio(guest, "Unknown", cursor)
        guest.probe("ready", "NO CONNECTION", timeout=12)
        blocked(guest, fixture, 1)
        print(
            "Both radios down: no new exit connection; both VPN defaults still installed",
            flush=True,
        )

        started = time.monotonic()
        cursor = len(stage_events(guest))
        select_radio(guest, "Wifi")
        generation = wait_radio(guest, "Wifi", cursor)
        guest.ready()
        print(
            f"Restored Wi-Fi, generation {generation}; fresh TCP in {time.monotonic() - started:.2f}s",
            flush=True,
        )
        blocked(guest, fixture, 1)
        # Re-enable mobile data after recovering, leaving the disposable guest
        # ready for the independently exercised full-route and lifecycle checks.
        guest.shell("svc", "data", "enable")
    finally:
        guest.shell("input", "keyevent", "KEYCODE_WAKEUP")
        guest.shell("wm", "dismiss-keyguard")
        guest.shell("svc", "data", "enable")
        guest.shell("svc", "wifi", "enable")
        (evidence / "android-path-events.log").write_text(
            "\n".join(line for _, _, line in stage_events(guest)) + "\n"
        )


def direct_control(guest, expect_cellular, cost_control=False):
    if (
        not guest.adb[-1].startswith("emulator-")
        or guest.shell("getprop", "ro.kernel.qemu").strip() != "1"
    ):
        raise RuntimeError("requires a disposable emulator")
    if any(
        subprocess.check_output(["ip", family, "route", "show", "default"])
        for family in ("-4", "-6")
    ):
        raise RuntimeError(
            "requires the isolated emulator host namespace without default routes"
        )
    installed = subprocess.run(
        guest.adb + ["shell", "pm", "path", APP], capture_output=True, check=False
    )
    if installed.stdout.strip():
        raise RuntimeError("independent radio control requires Keystone to be absent")

    class Echo(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.sendall(self.request.recv(128))

    with socketserver.TCPServer(("127.0.0.1", 0), Echo) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]

        def observation(expected_radio):
            service = guest.shell("dumpsys", "connectivity")
            default = re.search(r"Active default network: (\w+)", service)
            has_cell = any("ni{MOBILE" in line for line in service.splitlines())
            echo = subprocess.run(
                guest.adb
                + [
                    "shell",
                    f"printf independent-control | timeout 3 nc -w 2 10.0.2.2 {port}",
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            reached = echo.stdout.strip() == "independent-control"
            print(
                f"{expected_radio} without VPN, default={default[1] if default else 'unknown'}, "
                f"cellular agent={has_cell}, direct TCP echo={reached}",
                flush=True,
            )
            return reached

        previous = ExitFixture.wait(guest.default_wifi, 60)
        if not observation("Wi-Fi"):
            raise RuntimeError("positive preflight TCP control failed")
        if cost_control:
            # Android can remove the Wi-Fi network object while applying the
            # billing override even though the fixture SSID is unchanged.
            setting = guest.adb + [
                "shell",
                "cmd",
                "netpolicy",
                "set",
                "metered-network",
                "AndroidWifi",
            ]
            try:
                subprocess.run(
                    setting + ["true"], capture_output=True, check=False, timeout=8
                )
                if "AndroidWifi;true" not in guest.shell(
                    "cmd", "netpolicy", "list", "wifi-networks"
                ):
                    raise RuntimeError(
                        "Android did not apply the Wi-Fi billing override"
                    )
                time.sleep(6)
                current = ExitFixture.wait(guest.default_wifi, 30)
                if not observation("Same SSID after billing override"):
                    raise RuntimeError(
                        "direct echo did not recover after the billing override"
                    )
                print(
                    f"Android network IDs without VPN, Wi-Fi before={previous}, after={current}; "
                    f"replaced={previous != current}",
                    flush=True,
                )
            finally:
                subprocess.run(
                    setting + ["undefined"], capture_output=True, check=False, timeout=8
                )
                server.shutdown()
            return
        try:
            select_radio(guest, "Cellular")
            time.sleep(8)
            if observation("Wi-Fi off") != expect_cellular:
                raise RuntimeError(
                    "observed cellular reachability differed from fixture expectation"
                )
        finally:
            select_radio(guest, "Wifi")
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument(
        "--expect-cellular", choices=["reachable", "absent"], required=True
    )
    parser.add_argument("--check-wifi-billing-override", action="store_true")
    args = parser.parse_args()
    direct_control(
        Emulator(["adb", "-P", str(args.adb_port), "-s", args.serial]),
        args.expect_cellular == "reachable",
        cost_control=args.check_wifi_billing_override,
    )
