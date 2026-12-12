#!/usr/bin/env python3
"""Sample direct IPv4 access before Android switches away from a live relay."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

import emulator_live_relay as relay
from emulator_live_relay import WAIT, lab


class Guest(lab.Emulator):
    """Keep the current probe record in memory to classify a failed suite."""

    def probe_start(self, action, port=0, reset=True):
        record = super().probe_start(action, port, reset)
        if action == "suite":
            self.suite_record = record
        return record


def outage(guest, fixture, primary, backup, cut):
    client = fixture.node_id
    initial_socket = primary.client_socket()
    before = relay.path_events(guest)
    baseline = len(relay.observations(fixture))
    result = {"attempts": []}

    def elapsed():
        return round(time.monotonic() - start, 4)

    def check_path():
        assert all(guest.tunnel_routes()), "VPN default route missing"
        a, b = primary.neighbors(), backup.neighbors()
        assert fixture.pin not in a and fixture.pin in b, "unexpected gateway links"
        assert (len(fixture.direct_connections), len(fixture.direct_bytes)) == (1, 1)
        return client in a and client not in b and primary.client_socket() == initial_socket

    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool, contextlib.ExitStack() as cleanup:
        cleanup.callback(stop.set)
        start = time.monotonic()
        cut.set()
        WAIT(lambda: fixture.pin not in primary.neighbors(), 5)
        result["loss_confirmed_s"] = elapsed()
        switch = pool.submit(relay.switch_observation, guest, fixture, backup, before, elapsed, stop)
        # Serial probe launches avoid cancelling another request in the same probe app.
        for action in ("direct", "exit", "direct", "direct"):
            if not check_path():
                break
            at = elapsed()
            if action == "direct":
                guest.probe("socket", "FAIL java.net.SocketTimeoutException: failed to connect",
                            fixture.direct_port)
            else:
                assert relay.echo(guest) == "timeout", "expected an unreachable test exit"
            end = elapsed()
            same_path = check_path()
            result["attempts"].append(dict(action=action, start_s=at, completed_s=end, result="timeout",
                                           same_path_at_both_checks=same_path))
            if not same_path:
                break
        assert "tcp_v4" not in relay.observations(fixture)[baseline:]
        timing = switch.result(timeout=40)

    anchored = [p for p in result["attempts"] if p["same_path_at_both_checks"] and p["completed_s"] <= 16]
    assert sum(p["action"] == "direct" for p in anchored) >= 2, "missed the early outage"
    assert any(p["action"] == "exit" for p in anchored)
    assert timing["last_backup_absent_s"] >= anchored[-1]["completed_s"]
    assert client not in primary.neighbors() and client in backup.neighbors()
    offset = len(relay.observations(fixture))
    at = elapsed()
    assert relay.echo(guest) == "pass"
    timing["fresh_echo"] = dict(start_s=at, completed_s=elapsed(), result="pass")
    assert "tcp_v4" in relay.observations(fixture)[offset:]
    result["switch"] = timing
    result["direct"] = dict(connections=len(fixture.direct_connections) - 1,
                            bytes=len(fixture.direct_bytes) - 1)
    assert result["direct"] == {"connections": 0, "bytes": 0}
    print("Early outage and recovery verified", result, flush=True)
    return result


def backup_suite(guest, fixture, primary, backup):
    before = relay.path_events(guest)
    offset = len(relay.observations(fixture))
    incoming = backup.client_socket()
    start = time.monotonic()
    try:
        result = relay.suite(guest, fixture)
        result["passed"] = True
    except RuntimeError as error:
        if str(error) != "probe missing 'PASS suite'":
            raise
        rows = guest.probe_rows(guest.suite_record)
        failure = "probe_failed"
        if any(row.startswith("FAIL java.net.SocketTimeoutException: failed to connect to v6.knp.test/")
               and "(port 443)" in row and "after 5000ms" in row for row in rows):
            failure = "https_v6_connect_timeout"
        result = dict(passed=False, failure=failure,
                      services=Counter(relay.observations(fixture)[offset:]))
    peers = backup.neighbors()
    result["seconds_to_check"] = round(time.monotonic() - start, 4)
    result["status"] = dict(
        primary_gateway_absent=fixture.pin not in primary.neighbors(),
        backup_gateway=fixture.pin in peers, backup_client=fixture.node_id in peers,
        same_backup_socket=fixture.node_id in peers and incoming == backup.client_socket(),
        both_vpn_defaults=all(guest.tunnel_routes()),
        events=Counter(stage for _, stage in relay.path_events(guest)[len(before):]),
    )
    if not result["passed"]:
        result["next_echo"] = relay.echo(guest)
        result["direct"] = relay.direct(guest, fixture, False)
    print("Backup suite", result, flush=True)
    return result


def run(args, guest, node):
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        fixture = stack.enter_context(lab.ExitFixture(
            args.binary.resolve(), node, Path(work), Path(work, "events"),
            gateway_binary=(args.gateway_binary or args.binary).resolve(),
        ))
        leg = relay.bridge(stack, fixture)
        standby = relay.bridge(stack, fixture)
        primary = relay.Relay(stack, fixture, "A", leg.server_address[1])
        backup = relay.Relay(stack, fixture, "B", standby.server_address[1])
        assert len({node, fixture.pin, primary.pin, backup.pin}) == 4
        probe = Path(work, "probe.apk")
        lab.run(Path(__file__).parent / "probe/build.sh", fixture.ca, probe)
        guest.run("install", str(probe))
        result = dict(apk_sha256=hashlib.sha256(args.apk.read_bytes()).hexdigest(),
                      worker_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                      gateway_sha256=hashlib.sha256(fixture.gateway_binary.read_bytes()).hexdigest(),
                      before_connect=relay.direct(guest, fixture, True))
        relay.pair(guest, fixture, primary, backup)
        result["primary"] = relay.suite(guest, fixture)
        WAIT(lambda: fixture.pin in primary.neighbors() and fixture.pin in backup.neighbors(), 20)
        result["outage"] = outage(guest, fixture, primary, backup, leg.cut)
        result["backup"] = backup_suite(guest, fixture, primary, backup)
        if not result["backup"]["passed"]:
            # Keep a failed first attempt visible even if the follow-up succeeds.
            result["retry"] = backup_suite(guest, fixture, primary, backup)
        assert primary.proc.poll() is None and fixture.pin not in primary.neighbors()
        guest.start_app()
        guest.click("Disconnect", scroll=True)
        guest.tunnel(False)
        result["after_disconnect"] = relay.direct(guest, fixture, True)
        assert len(fixture.direct_connections) == len(fixture.direct_bytes) == 2
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True, help="relay worker and default gateway")
    parser.add_argument("--gateway-binary", type=Path, help="override only the gateway for mixed-version checks")
    parser.add_argument("--evidence", type=Path, required=True, help="new directory for aggregate results")
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions are required")
    if any(subprocess.check_output(["ip", family, "route", "show", "default"]) for family in ("-4", "-6")):
        parser.error("use an isolated host network namespace with no default routes")
    guest = Guest(["adb", "-P", str(args.adb_port), "-s", args.serial])
    if not re.fullmatch(r"emulator-\d+", args.serial) or guest.shell("getprop", "ro.kernel.qemu").strip() != "1":
        parser.error("requires a disposable emulator")
    for package in (lab.APP, lab.PROBE):
        if subprocess.run(guest.adb + ["shell", "pm", "path", package], capture_output=True).stdout.strip():
            parser.error("requires a fresh emulator")
    args.evidence.mkdir(mode=0o700, parents=True)
    guest.shell("svc", "data", "disable")
    guest.shell("svc", "wifi", "enable")
    guest.shell("cmd", "wifi", "connect-network", "AndroidWifi", "open")
    WAIT(lambda: 'Wifi is connected to "AndroidWifi"' in guest.shell("cmd", "wifi", "status"), 20)
    guest.run("install", str(args.apk.resolve()))
    guest.start_app()
    node = next(n.get("text") for n in guest.nodes() if n.get("class") == "android.widget.TextView"
                and re.fullmatch("[a-f0-9]{64}", n.get("text", "")))
    result = run(args, guest, node)
    (args.evidence / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    if not result["backup"]["passed"]:
        raise SystemExit("First backup suite failed. Follow-up and controls saved separately.")
    print("Early direct checks, dual-stack suites and positive controls verified.", flush=True)


if __name__ == "__main__":
    main()
