#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Run one Android regression on a fresh, disconnected AOSP x86_64 AVD.

Use a Linux KVM runner with TUN, IPv6, user namespaces and Python 3.12+.
Use the separate Preview on API 36 for preview36, the regular client on
API 35 otherwise. To repeat the same setup test on a newer system, add
--setup-api 36 or --setup-api 37. Supply an APK without a packaged contact and a Linux worker.
Only the aggregate summary.json belongs in CI artifacts.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import idle_counters
import emulator_controls
import emulator_dns
import emulator_doze
import emulator_endurance
import emulator_load
from emulator_internet import NAT4, NAT6
from emulator_handover import PEER_DIAL_FAILURES, PEER_STAGES
import emulator_resume
from emulator_existing_vpn import ADB_PORT, SERIAL, guest_device
from emulator_nearby import AVD, command, require, system_image

EXIT = ["--check-lockdown", "--check-revoke", "--offline-boot"]
DOCUMENT_MINUTES = 6
EXTENDED_DOCUMENT_MINUTES = 240
PREVIEW_MINUTES = 2
SCENARIOS = {
    "radio": ["--check-nearby", "--check-first-invitation", "--check-metered-wifi",
              "--cost-settle-seconds", "35", "--check-diagnostics", "--check-sleep",
              "--check-emulated-cellular", "--check-reboot"],
    "setup": ["--check-notification-denial", "--check-setup-code", "--check-load",
              "--check-direct-families", "--check-dns-paths", "--check-vpn-protection", *EXIT],
    "document": ["--check-setup-document", "--compare-load-modes", "--check-direct-families",
                 "--resume-download", "v4",
                 "--endurance-minutes", str(DOCUMENT_MINUTES)],
    "preview36": ["--preview", "--check-setup-code", "--check-direct-families", "--check-dns-paths",
                  "--check-upload", "--check-doze-outage", "--resume-download", "v6",
                  "--endurance-minutes", str(PREVIEW_MINUTES)],
    "backup": ["--check-backup", "--check-backup-contact", "--check-handover", "--compare-bound", "first",
               "--check-direct-families", "--check-backup-dns", *EXIT],
    "languages": ["--check-languages", "--check-session-modes", "--check-mode-tile",
                  "--check-session-profile", "--check-exit-approval", "--check-battery-saver",
                  "--check-exit-retry", "--check-direct-families"],
    "idle": ["--compare-idle"],
}


def scenario_api(scenario, setup_api=None):
    if setup_api is not None:
        require(scenario == "setup" and type(setup_api) is int and setup_api in (35, 36, 37),
                "Only the setup guest supports an explicit system API")
        return setup_api
    return 36 if scenario == "preview36" else 35


def scenario_checks(scenario, extended):
    """Keep the same workload and cadence on short and four-hour guests."""
    checks = list(SCENARIOS[scenario])
    if extended:
        if scenario != "document":
            raise ValueError("Extended endurance requires the document scenario")
        checks[checks.index("--endurance-minutes") + 1] = str(EXTENDED_DOCUMENT_MINUTES)
    return checks


def check_network(expected):
    require({i["ifname"] for i in json.loads(command("ip", "-j", "link"))} == expected,
            "unexpected interface")
    for family in ("-4", "-6"):
        require(not command("ip", family, "route", "show", "default"), "unexpected default route")


def prepare_modem():
    # Keep ADB on loopback. Only the emulator needs a non-loopback IPv6
    # address to resolve its virtual cellular modem's local socket.
    command("ip", "link", "add", "modem-fixture", "type", "dummy")
    command("ip", "link", "set", "modem-fixture", "up")
    command("ip", "-6", "addr", "add", "fd73:1::1/128", "dev", "modem-fixture", "nodad")
    command("getent", "ahosts", "::1")
    check_network({"lo", "modem-fixture"})
    print("KNP:boot", flush=True)
    if os.access("/dev/kvm", os.R_OK | os.W_OK):
        print("KNP:kvm-access", flush=True)


def run_guest(args):
    require(os.getpid() == 1 and os.geteuid() == 0 and
            os.readlink("/proc/self/ns/net") != os.environ["KNP_OUTER_NETNS"],
            "expected private user, PID and network namespaces")
    check_network({"lo"})
    print("KNP:modem", flush=True)
    command("ip", "link", "set", "lo", "up")
    isolated = {"lo", "modem-fixture"}
    avd = AVD + args.scenario.capitalize()
    with guest_device(args, install_fixture=False, before_boot=prepare_modem, avd=avd,
                      api=scenario_api(args.scenario, args.setup_api), preview=args.scenario == "preview36",
                      dns_control=any(flag in SCENARIOS[args.scenario]
                                      for flag in ("--check-dns-paths", "--check-backup-dns"))) as guest:
        # Allow Android's virtual Wi-Fi and cellular services to settle after first boot.
        time.sleep(3)
        check_network(isolated)
        script = "emulator_smoke.py" if args.scenario in ("radio", "idle") else "emulator_internet.py"
        checks = [sys.executable, "-Bu", HERE / script, "--serial", SERIAL, "--adb-port", ADB_PORT,
                  "--apk", args.apk, "--binary", args.binary, *scenario_checks(args.scenario, args.extended_document)]
        if args.scenario == "idle":
            checks.append(Path.home() / "idle.json")
        elif args.scenario != "radio":
            checks.extend(["--evidence", Path.home() / "private-exit"])
        print("KNP:scenario", flush=True)
        # Only the probe build needs the Java runtime options.
        env = dict(os.environ, JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=2 -Xmx512m")
        status = subprocess.call(checks, env=env)
        if status:
            return 1
        print("KNP:verify", flush=True)
        guest.verify_apk(guest.app, digest(args.apk))
        check_network(isolated)
        print("KNP:passed", flush=True)
        return 0


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def idle_summary(path, apk, worker):
    # Keep all guest paths, socket identifiers and extra JSON fields private.
    rows = idle_counters.check(path, apk=apk, worker=worker)
    modes = []
    for row in rows:
        total, packets, payload = idle_counters.checked_totals(row)
        modes.append(dict(mode=row["mode"], screen_off_seconds=row["screen_off_window_s"],
                          ip_bytes=total, packets=packets, tcp_payload_bytes=payload,
                          rtt_samples=row["ui_deltas"]["rtt_samples"],
                          ui_seconds=row["ui_observation_window_s"]))
    return modes


def endurance_summary(path, output, apk, worker, *, extended=False, counters=None, preview=False):
    """Accept only the full browser-enabled measurement from this fresh guest."""
    report = emulator_endurance.read_report(path)
    counts = emulator_endurance.summarize(report)
    probes = [line for line in output.splitlines() if line.startswith(b"KNP:probe-sha256:")]
    require(not preview or (not extended and counters is None), "Extended counters require the document scenario")
    minutes = PREVIEW_MINUTES if preview else EXTENDED_DOCUMENT_MINUTES if extended else DOCUMENT_MINUTES
    package = "org.keystone.net.preview" if preview else "org.keystone.net"
    require(report["apk_sha256"] == apk and report["worker_sha256"] == worker
            and probes == [b"KNP:probe-sha256:" + report["probe_sha256"].encode()]
            and report["package"] == package and report["android_api"] == (36 if preview else 35)
            and report["duration_seconds"] == minutes * 60 and report["interval_seconds"] == 120
            and counts["webview"] == "passed" and counts["cpu_seconds"] > 0,
            "Android resource measurement differs from requested workload")
    if counters is not None:
        # Only re-serialize the fully validated schema. Never copy a guest
        # directory, Android log, endpoint, device identity or signed APK.
        with counters.open("x") as stream:
            json.dump(report, stream, allow_nan=False, indent=2)
            stream.write("\n")
    return dict(duration_seconds=report["duration_seconds"], probe_sha256=report["probe_sha256"], **counts)


def preview_checks(output, observed):
    """Require user-visible approval, independent app traffic and a clean stop."""
    required = {"initial_direct", "secure_windows", "setup", "webview_https", "gateway_loss", "manual_disconnect"}
    return (required.issubset(observed)
            and [line for line in output.splitlines() if line.startswith(b"KNP:installer:")]
            == [b"KNP:installer:active-vpn-refused"])


def disclosure_summary(output, scenario):
    """Check the disclosure on the matching client before recording any UI result."""
    error = "Missing or inconsistent Android DNS disclosure"
    require(scenario in ("setup", "document", "preview36", "languages"), error)
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:dns-notice:", b"KNP:phase:setup-code", b"KNP:consent:secure-windows", b"KNP:phase:exit-consent",
        b"KNP:phase:protection-off", b"KNP:protection:off", b"KNP:session-profile:ru", b"KNP:languages:"))]
    expected = [b"KNP:phase:exit-consent"]
    if scenario == "languages":
        expected += [b"KNP:session-profile:ru", b"KNP:dns-notice:help-ru", b"KNP:languages:en-ru-en"]
    else:
        expected[:0] = [b"KNP:phase:setup-code", b"KNP:dns-notice:cancel", b"KNP:consent:secure-windows",
                        b"KNP:dns-notice:review"]
        if scenario == "setup":
            expected += [b"KNP:phase:protection-off", b"KNP:dns-notice:help-en", b"KNP:protection:off"]
    require(timeline == expected, error)
    return [line.split(b":")[-1].decode() for line in expected if line.startswith(b"KNP:dns-notice:")]


def protection_summary(output):
    """Tie the displayed system states to separate ordinary-app controls on both address families."""
    error = "Incomplete Android VPN protection measurements"
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:probe-sha256:", b"KNP:paths:", b"KNP:phase:lockdown", b"KNP:phase:protection-",
        b"KNP:protection:", b"KNP:dns:", b"KNP:dns-stop:", b"KNP:phase:disconnect", b"KNP:phase:revoke"))]
    require(timeline and re.fullmatch(rb"KNP:probe-sha256:[0-9a-f]{64}", timeline[0]), error)
    stops = [line for line in timeline if line.startswith(b"KNP:dns-stop:")]
    require(len(stops) == 1, error)
    blocked = re.fullmatch(rb"KNP:dns-stop:(none|wifi):(timeout|unreachable|denied):(timeout|unreachable|denied)",
                           stops[0])
    require(blocked, error)
    states = ["off", "always", "blocked", "reboot"]
    dns = ["before", "active", "gateway-down", "recovered", "forced-stop", "reboot", "after"]
    expected = [timeline[0]]
    for stage in dns[:4]:
        expected.extend([f"KNP:paths:{stage}".encode(), f"KNP:dns:{stage}".encode()])
    expected.append(b"KNP:phase:lockdown")
    for state in states:
        if state == "reboot":
            expected.extend([b"KNP:paths:forced-stop", stops[0], b"KNP:dns:forced-stop",
                             b"KNP:paths:reboot", b"KNP:dns:reboot"])
        expected.extend([f"KNP:phase:protection-{state}".encode(), f"KNP:protection:{state}".encode()])
    expected.extend([b"KNP:phase:disconnect", b"KNP:paths:after", b"KNP:dns:after", b"KNP:phase:revoke"])
    require(timeline == expected, error)
    return dict(probe_sha256=timeline[0].split(b":")[-1].decode(), states=states, dns_paths=dns,
                stopped_dns=dict(zip(("network", "A", "AAAA"), (field.decode() for field in blocked.groups()))))


def handover_summary(output, path):
    """Bind three typed guest-clock pairs to the independently observed radio switches."""
    failure = "Missing or inconsistent paired handover results"
    timeline = [line for line in output.splitlines()
                if line.startswith((b"KNP:probe-sha256:", b"KNP:phase:handover", b"KNP:phase:switch-"))]
    require(timeline and re.fullmatch(rb"KNP:probe-sha256:[0-9a-f]{64}", timeline[0]), failure)
    stages = [timeline[0], b"KNP:phase:handover"]
    transitions = observations(output)["handovers"]
    pairs = json.loads(path.read_text(), object_pairs_hook=idle_counters.unique_fields)
    require(type(pairs) is list and len(pairs) == len(transitions) == 3, failure)
    offsets = ("selected_ms", "first_dial_ms", "authenticated_ms", "fresh_echo_ms")
    counts = {"replies", "before_marker", "last_reply_ms", "terminal_ms", "peak_echo_ms", "over_3500_ms"}
    for index, (transition, pair) in enumerate(zip(transitions, pairs), 1):
        phases = ["bound", "hold"] + (["sleep"] if index == 3 else []) + ["select", "fresh", "outcome"]
        stages.extend(f"KNP:phase:switch-{index}-{phase}".encode() for phase in phases)
        require(type(pair) is dict and pair.keys() == {*offsets, "index", "original", "bound"}
                and type(pair["index"]) is int and pair["index"] == transition["index"] == index
                and transition["radio"] == ("Wifi" if index == 2 else "Cellular")
                and transition["locked"] == (index == 3)
                and 0 <= transition["verified_seconds"] <= transition["fresh_tcp_seconds"] <= 1020, failure)
        times = [pair[field] for field in offsets]
        require(all(type(t) is int and 0 <= t <= 1_020_000 for t in times) and times == sorted(times), failure)
        for socket in ("original", "bound"):
            row = pair[socket]
            require(type(row) is dict and row.keys() == counts | {"outcome", "operation", "reason", "vpn_snapshot"}
                    and all(type(row[k]) is int for k in counts)
                    and row["vpn_snapshot"] in ("same", "absent", "changed")
                    and 0 <= row["before_marker"] <= row["replies"] and 1 <= row["replies"] <= 96
                    and (row["last_reply_ms"] < 0) == (row["before_marker"] == row["replies"])
                    and -1_020_000 <= row["last_reply_ms"] <= row["terminal_ms"] <= 1_020_000
                    and row["terminal_ms"] >= 0 and 0 <= row["peak_echo_ms"] <= 999_999
                    and 0 <= row["over_3500_ms"] <= row["replies"]
                    and (row["peak_echo_ms"] > 3500) == (row["over_3500_ms"] > 0), failure)
            if row["outcome"] == "finished":
                require(row["operation"] == "done" and row["reason"] == "ok" and row["replies"] == 96
                        and row["last_reply_ms"] >= pair["authenticated_ms"], failure)
            else:
                require(row["outcome"] in ("closed", "interrupted") and row["replies"] < 96
                        and row["operation"] in ("read", "write")
                        and row["reason"] in ("timeout", "eof", "aborted", "reset", "pipe", "network", "socket", "io")
                        and (row["outcome"] != "interrupted" or row["reason"] == "timeout"), failure)
        require(pair["original"]["outcome"] == transition["original_tcp"], failure)
        transition["guest_timing"] = pair
    require(timeline == stages, failure)
    return dict(probe_sha256=timeline[0].split(b":")[-1].decode(), handovers=transitions)


def session_summary(output):
    """Validate the two in-place changes independently of fresh socket success."""
    lines = output.splitlines()
    digests = [line for line in lines if line.startswith(b"KNP:probe-sha256:")]
    markers = [line for line in lines if line.startswith(b"KNP:live-mode:")]
    error = "Missing or inconsistent live mode measurements"
    require(len(digests) == 1 and re.fullmatch(rb"KNP:probe-sha256:[0-9a-f]{64}", digests[0]), error)
    require(len(markers) == 3 and markers[-1] == b"KNP:live-mode:restored-normal", error)
    control = [line for line in lines if line.startswith(b"KNP:mode-control:")]
    require(len(control) == 1, error)
    baseline = re.fullmatch(rb"KNP:mode-control:([1-9]\d{0,2}):([1-9]\d{0,2}):([1-9]\d{0,2}):"
                            rb"(open|read|write):(ok|timeout|reset|network|socket|eof|aborted|pipe|io)", control[0])
    require(baseline, error)
    initial, hidden, resumed = map(int, baseline.groups()[:3])
    operation, cause = [x.decode() for x in baseline.groups()[3:]]
    require(2 <= initial <= hidden <= resumed < 720 and (operation == "open") == (cause == "ok")
            and (operation != "open" or resumed >= hidden + 2), error)
    timeline = [line for line in lines if line.startswith(
        (b"KNP:probe-sha256:", b"KNP:phase:session-", b"KNP:live-mode:", b"KNP:mode-control:"))]
    require(timeline == [digests[0], b"KNP:phase:session-start", b"KNP:phase:session-background", control[0],
                         b"KNP:phase:session-transfer", b"KNP:phase:session-switch", markers[0],
                         b"KNP:phase:session-switch", markers[1], b"KNP:phase:session-restore", markers[2]], error)
    results = []
    previous = peak = late = 0
    for line, mode in zip(markers[:2], ("Low Latency", "Economy")):
        match = re.fullmatch(rb"KNP:live-mode:" + mode.encode() +
                             rb":([1-9]\d{0,2}):([1-9]\d{0,2}):(0|[1-9]\d{0,4}):(0|[1-9]\d{0,2})", line)
        require(match, error)
        before, after, latency, delayed = map(int, match.groups())
        require(1 <= before <= after - 2 and previous <= before and after < 720
                and peak <= latency and late <= delayed <= late + after - previous
                and (latency > 3500) == (delayed > 0)
                and (latency <= 3500 or latency == peak or delayed > late), error)
        results.append(dict(mode=mode, exchanges_at_switch=before, exchanges_after=after,
                            peak_ms=latency, late_exchanges=delayed))
        previous, peak, late = after, latency, delayed
    return dict(probe_sha256=digests[0].split(b":")[-1].decode(), changes=results, restored="Normal",
                background_normal=dict(before=initial, hidden=hidden, after=resumed, operation=operation, cause=cause))


def notice_summary(output):
    """Require one matching background status per pair of routed socket controls."""
    rows = [line for line in output.splitlines() if line.startswith((
        b"KNP:paths:", b"KNP:notice:", b"KNP:phase:gateway-loss", b"KNP:phase:applications", b"KNP:phase:disconnect"))]
    require(rows == [
        b"KNP:paths:before", b"KNP:phase:applications", b"KNP:paths:active", b"KNP:notice:active",
        b"KNP:phase:gateway-loss", b"KNP:paths:gateway-down", b"KNP:notice:gateway-down",
        b"KNP:paths:recovered", b"KNP:notice:recovered", b"KNP:phase:disconnect", b"KNP:paths:after",
    ], "Incomplete Android background notifications")
    return ["active", "gateway-down", "recovered"]


def retry_summary(output):
    """Keep the second, automatic gateway recovery separate from the manual retry."""
    error = "Incomplete Android exit restart measurements"
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:battery:", b"KNP:phase:retry-", b"KNP:retry:", b"KNP:phase:applications",
        b"KNP:phase:gateway-loss"))]
    require(len(timeline) == 9 and timeline == [
        b"KNP:battery:normal-economy-normal", b"KNP:phase:retry-cancel", b"KNP:phase:retry-outage",
        b"KNP:phase:retry-guard", timeline[4], b"KNP:phase:retry-restore", b"KNP:retry:restored",
        b"KNP:phase:applications", b"KNP:phase:gateway-loss"], error)
    match = re.fullmatch(rb"KNP:retry:guard:" + rb"([1-9]\d{0,3}):" * 3 + rb"([1-9]\d{0,3})", timeline[4])
    require(match, error)
    before, started, after, peak = map(int, match.groups())
    require(5 <= before <= started <= after - 10 and after < 1200 and 90 <= peak <= 5000
            and all(count % 5 == 0 for count in (before, started, after)), error)
    return dict(pairs_before=before, pairs_at_restart=started, pairs_after=after, peak_gap_ms=peak,
                restored_mode="Low Latency")


def profile_summary(output):
    """Only four successful observations in the same multilingual scenario count."""
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:phase:profile-view-", b"KNP:session-profile:", b"KNP:route-report:", b"KNP:phase:language-switch",
        b"KNP:languages:", b"KNP:phase:retry-restore", b"KNP:retry:restored", b"KNP:phase:disconnect"))]
    expected = [
        b"KNP:phase:profile-view-en", b"KNP:route-report:en", b"KNP:session-profile:en", b"KNP:phase:language-switch",
        b"KNP:phase:profile-view-ru", b"KNP:route-report:ru", b"KNP:session-profile:ru", b"KNP:phase:language-switch",
        b"KNP:languages:en-ru-en", b"KNP:phase:retry-restore", b"KNP:phase:profile-view-retry",
        b"KNP:route-report:retry", b"KNP:session-profile:retry", b"KNP:retry:restored", b"KNP:phase:disconnect",
        b"KNP:phase:profile-view-stopped", b"KNP:session-profile:stopped"]
    require(timeline == expected, "Incomplete Android session profile verification")
    return ["en", "ru", "retry", "stopped"]


def approval_summary(output):
    steps = ["cancelled", "revoked", "reopened", "review-required"]
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:phase:disconnect", b"KNP:disconnect-review:", b"KNP:session-profile:stopped", b"KNP:phase:exit-approval",
        b"KNP:exit-approval:", b"Manual disconnect removed both VPN routes"))]
    expected = [b"KNP:phase:disconnect", b"KNP:disconnect-review:cancelled", b"KNP:disconnect-review:confirmed",
                b"KNP:session-profile:stopped", b"KNP:phase:exit-approval",
                *(b"KNP:exit-approval:" + step.encode() for step in steps),
                b"Manual disconnect removed both VPN routes and the underlay decoy became reachable again"]
    require(timeline == expected, "Incomplete Android exit approval verification")
    return steps


def backup_contact_summary(output):
    """Only expose the state of the first signed alternative, without addresses or pins."""
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:phase:profile-view-", b"KNP:session-profile:", b"KNP:route-report:", b"KNP:phase:gateway-loss",
        b"KNP:phase:applications", b"KNP:phase:lockdown", b"KNP:phase:backup-invitation",
        b"KNP:phase:exit-consent", b"KNP:backup-review:",
        b"Gateway loss kept both VPN default routes", b"PASS suite"))]
    require(timeline == [
        b"KNP:phase:backup-invitation", b"KNP:phase:exit-consent", b"KNP:backup-review:verified",
        b"KNP:phase:applications", b"PASS suite",
        b"KNP:phase:gateway-loss", b"KNP:phase:profile-view-backup-outage",
        b"KNP:route-report:backup-outage", b"KNP:session-profile:backup-connected", b"KNP:session-profile:backup-outage",
        b"Gateway loss kept both VPN default routes and blocked the directly reachable TCP decoy",
        b"PASS suite", b"KNP:phase:profile-view-backup-restored", b"KNP:route-report:backup-restored",
        b"KNP:session-profile:backup-restored",
        b"KNP:phase:lockdown", b"PASS suite", b"PASS suite",
    ], "Incomplete Android backup contact verification")
    return ["backup-1", "unconfirmed", "backup-1"]


def backup_dns_summary(output):
    """Require DNS recovery on the original boot and again after offline boot."""
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:paths:", b"KNP:dns:", b"KNP:dns-stop:", b"KNP:stopped-direct-dns:",
        b"KNP:phase:backup-invitation", b"KNP:phase:gateway-loss", b"KNP:phase:lockdown",
        b"Always-on VPN armed after offline boot", b"KNP:phase:disconnect", b"KNP:phase:revoke"))]
    require(timeline == [
        b"KNP:paths:before", b"KNP:dns:before", b"KNP:phase:backup-invitation",
        b"KNP:paths:active", b"KNP:dns:active", b"KNP:phase:gateway-loss",
        b"KNP:paths:gateway-down", b"KNP:dns:gateway-down", b"KNP:paths:recovered", b"KNP:dns:recovered",
        b"KNP:phase:lockdown", b"KNP:paths:forced-stop", b"KNP:paths:restarted", b"KNP:dns:restarted",
        b"Always-on VPN armed after offline boot; restored the fixture Wi-Fi underlay",
        b"KNP:paths:reboot", b"KNP:dns:reboot", b"KNP:phase:disconnect",
        b"KNP:paths:after", b"KNP:dns:after", b"KNP:phase:revoke",
    ], "Incomplete Android backup DNS recovery")
    return list(emulator_dns.BACKUP_STAGES)


def host_lookup_summary(output, scenario):
    """Pair each standard resolver result with the same stage's typed A and AAAA checks."""
    error = "Incomplete Android host lookup measurements"
    require(scenario in ("setup", "backup"), error)
    stages = emulator_dns.LOCKDOWN_STAGES if scenario == "setup" else emulator_dns.BACKUP_STAGES
    timeline = [line for line in output.splitlines() if line.startswith((
        b"KNP:host-lookup:", b"KNP:dns:", b"KNP:stopped-direct-dns:", b"KNP:stopped-host-dns:"))]
    results = {}
    for stage in stages:
        if stage == "forced-stop":
            require(timeline and timeline.pop(0) == b"KNP:stopped-host-dns:none", error)
        require(len(timeline) >= 2, error)
        marker = re.fullmatch(b"KNP:host-lookup:" + stage.encode() + rb":([a-z0-9]+)", timeline.pop(0))
        require(marker and emulator_dns.valid_lookup(stage, marker[1].decode()), error)
        require(timeline.pop(0) == b"KNP:dns:" + stage.encode(), error)
        results[stage] = marker[1].decode()
    require(not timeline, error)
    return results


def stopped_app_dns(output, kinds, host_types=None):
    """Distinguish a query seen by the listener from an answer returned to the probe."""
    stages = output.split(b"\nKNP:paths:forced-stop\n")
    if len(stages) != 2:
        return ""
    markers = []
    if kinds:
        markers.append(b"KNP:stopped-direct-dns:" + kinds)
    if host_types:
        markers.append(b"KNP:stopped-host-dns:" + host_types)
    before, marker, _ = stages[1].partition(b"\n" + b"\n".join(markers) + b"\n")
    rows = before.splitlines()
    count = 4 if host_types else 3
    if not marker or len(rows) < count or rows[-1] != b"PASS DNS paths" or any(
            line.startswith((b"DNS PATH ", b"DNS HOST ", b"PASS DNS paths", b"KNP:")) for line in rows[:-count]):
        return ""
    answers = []
    for row, kind in zip(rows[-count:], (b"A", b"AAAA")):
        match = re.fullmatch(rb"DNS PATH (none|wifi) " + kind + rb" (direct|timeout|denied|unreachable)", row)
        if not match or (match[2] == b"direct" and kind not in kinds.split(b"+")):
            return ""
        answers.append(match.groups())
    if answers[0][0] != answers[1][0]:
        return ""
    lookup = ""
    if host_types:
        host = re.fullmatch(rb"DNS HOST (none|wifi) (unresolved|direct(?:4|6|46))", rows[-2])
        if not host or host[1] != answers[0][0]:
            return ""
        if host[2] != b"unresolved":
            required = {b"direct4": {b"A"}, b"direct6": {b"AAAA"}, b"direct46": {b"A", b"AAAA"}}
            if not required[host[2]].issubset(host_types.split(b"+")):
                return ""
        lookup = " host=" + host[2].decode()
    # Never copy arbitrary probe text, names or addresses to CI.
    return f" · app network={answers[0][0].decode()} A={answers[0][1].decode()} AAAA={answers[1][1].decode()}" + lookup


def failure_hint(output):
    # Never forward a command, exception, Android log or identity from the child.
    if b"KNP:modem" not in output:
        return "Check user, PID and network namespace support and the runner's unshare profile"
    if b"KNP:boot" not in output:
        return "Check ADB setup, dummy link support, IPv6 and getent in the isolated namespace"
    if b"KNP:scenario" not in output:
        return "Check KVM access, ADB, the requested AOSP x86_64 image and emulator boot"
    if b"KNP:verify" in output:
        return "Check the installed APK digest and final network isolation"
    frames = re.findall(rb'File "[^"\n]*/(emulator_(?:smoke|internet|handover|peer|nearby|language|session|saver|'
                        rb'protection|retry|dns|profile|resume|tile)\.py)", line (\d{1,5})', output)
    location = " at " + " → ".join(f"{name.decode()} line {number.decode()}"
                                    for name, number in frames[-3:]) if frames else ""
    echo = re.search(rb"^RuntimeError: (peer echo (?:TCP|UDP) v[46] (?:empty|payload|timeout|command) "
                     rb"binding (?:unknown|same|absent|changed))$", output, re.M)
    if echo:
        return echo[1].decode() + location
    profile = re.search(rb"^TimeoutError: (Android session profile did not match the active exit "
                        rb"\((?:dialog|contact|vpn|ipv4-route|ipv6-route|dns-servers|private-dns|profile-dns|addresses|details)\))$",
                        output, re.M)
    if profile:
        return profile[1].decode() + location
    idle_check = re.search(
        rb"^ValueError: ((?:Economy|Normal|Low Latency): (?:unexpected run order|screen state|"
        rb"unexpected underlay|unexpected path events|path event during sample|invalid UI counter|"
        rb"non-idle accounting|missing RTT samples|invalid UI interval|wake echo failed|"
        rb"missing disconnect check|peer connection changed|wrong sample duration|missing peer traffic|"
        rb"IP bytes cannot carry this TCP payload|IP byte total differs|TCP byte total differs))$",
        output, re.M)
    if idle_check:
        return idle_check[1].decode() + location
    idle = re.search(rb"^RuntimeError: ((?:Economy|Normal|Low Latency): unexpected path event during sampling "
                     rb"\((?:metering|other)\))$", output, re.M)
    if idle:
        return idle[1].decode() + location
    disconnect = re.search(rb"^RuntimeError: (Android TUN routes after disconnect "
                           rb"\((?:v4|v6|v4\+v6), service=(?:absent|listed|unknown), "
                           rb"action=(?:connect|disconnect|unknown)\))$", output, re.M)
    if disconnect:
        return disconnect[1].decode() + location
    guard = re.search(rb"^RuntimeError: (Incomplete Android VPN guard observation "
                      rb"\((?:unavailable|callback|changed|send4|send6|expired|service|record|sequence|gap)\))$",
                      output, re.M)
    if guard:
        return guard[1].decode() + location
    tile = re.search(rb"^RuntimeError: (Android tile dialog (?:on opening|after reading|after action) "
                     rb"\((?:missing|multiple|unprotected|content)\))$", output, re.M)
    if tile:
        attempt = output.splitlines().count(b"KNP:phase:tile-dialog")
        suffix = f" on selection {attempt}" if 1 <= attempt <= 3 else ""
        return tile[1].decode() + suffix + location
    session = re.search(rb"^RuntimeError: (Missing continuous TCP session across the mode switch "
                        rb"\(replies=[0-9]{1,3}, (?:(?:read|write) (?:timeout|reset|network|socket|eof|aborted|pipe|io) "
                        rb"(?:same|absent|changed)|vpn (?:absent|changed)|mismatch|finished|state|unclassified)\))$",
                        output, re.M)
    if session:
        return session[1].decode() + location
    peer = re.search(rb"^RuntimeError: (Peer route missing UI (?:stopped|starting|recovering|interface|unavailable|hidden) "
                     rb"path ([A-Za-z-]+)(?: last-failure=([a-z-]+) dials=(?:0|[1-9][0-9]{0,2}|many))?)$",
                     output, re.M)
    if (peer and peer[2].decode() in PEER_STAGES | {"unknown"}
            and (not peer[3] or peer[3].decode() in PEER_DIAL_FAILURES)):
        return peer[1].decode() + location
    path = re.search(rb"^RuntimeError: (Unexpected Android direct path (?:traffic|result) for (?:TCP|UDP) v[46])$",
                     output, re.M)
    if path:
        return path[1].decode() + location
    if b"Unexpected Android routes around direct path controls" in output:
        return "Android VPN routes changed during direct path controls" + location
    if b"Expected Android lockdown without a VPN process during socket controls" in output:
        return "Unconfirmed Android force-stop or lockdown during direct socket controls" + location
    if b"Expected Android lockdown during restarted socket controls" in output:
        return "Lockdown missing during restarted socket controls" + location
    if any(e in output for e in (b"Unexpected direct Android DNS traffic", b"VPN routes changed during DNS control",
                                 b"Expected Android lockdown on restart",
                                 b"Missing independent Android DNS listener", b"Unexpected Android default DNS result",
                                 b"Unexpected Android host lookup result",
                                 b"probe missing 'PASS DNS paths'", b"Incomplete Android DNS controls",
                                 b"Expected Android lockdown with no VPN process", b"Expected Android lockdown on reboot")):
        stages = re.findall(rb"^KNP:paths:(before|active|gateway-down|wake-offline|recovered|forced-stop|restarted|reboot|after)$",
                            output, re.M)
        stage = stages[-1].decode() if stages else "initial"
        if b"Unexpected direct Android DNS traffic" in output:
            typed = re.findall(rb"^KNP:stopped-direct-dns:(.*)$", output, re.M)
            host = re.findall(rb"^KNP:stopped-host-dns:(.*)$", output, re.M)
            families = (b"A", b"AAAA", b"A+AAAA")
            if (stage == "forced-stop" and (not typed or len(typed) == 1 and typed[0] in families)
                    and (not host or len(host) == 1 and host[0] in (*families, b"none"))
                    and (typed or host and host[0] != b"none")):
                kinds = typed[0] if typed else b""
                listener = " (" + kinds.decode() + ")" if kinds else ""
                if host:
                    listener += " · host queries=" + host[0].decode()
                return ("Unexpected direct Android DNS traffic at forced-stop" + listener
                        + stopped_app_dns(output, kinds, host[0] if host else None) + location)
            return "Unexpected direct Android DNS traffic at " + stage + location
        return "Android DNS path check failed at " + stage + location
    controls = re.search(rb"^RuntimeError: (Incomplete Android direct path controls at ([a-z-]+) "
                         rb"\((?:invalid receipt|missing (?:TCP|UDP) v[46], "
                         rb"(?:timeout|socket|connect|eof|io|state|security|other))\))$", output, re.M)
    if controls and controls[2].decode() in (*emulator_controls.BACKUP_STAGES, *emulator_controls.DOZE_STAGES):
        return controls[1].decode() + location
    if b"RuntimeError: probe missing 'PASS controls'" in output or b"Incomplete Android direct path controls" in output:
        return "Direct TCP and UDP controls did not finish" + location
    if b"KNP:ui-reader-killed" in output and b"RuntimeError: fresh UI dump unavailable" in output:
        return "Android stopped the UI reader and no fresh screen was available" + location
    for detail in (b"Missing DNS disclosure before Android exit approval",
                   b"Android VPN shutdown not confirmed",
                   b"Missing DNS disclosure in Android VPN settings help",
                   b"code field did not match test input", b"verified setup code was rejected",
                   b"exit review omitted the identity, TLS contact or DNS", b"code field did not gain focus",
                   b"exit review omitted the assigned tunnel addresses", b"fresh UI dump unavailable",
                   b"profile field did not gain focus", b"profile field did not match test input",
                   b"Profile validation failed before the name prompt", b"Profile name prompt did not become editable",
                   b"Contact identity prompt did not become editable", b"Invalid fixture contact identity",
                   b"Contact identity changed before opening the file picker",
                   b"Expected a fresh emulator with notifications off", b"Unexpected Android notification prompt",
                   b"Android notification permission was not granted", b"Android app locale did not change",
                   b"Expected one active Android VPN interface", b"Notification grant changed during language check",
                   b"VPN changed during notification check", b"Probe Activity lost the foreground during notification check",
                   b"Background VPN notification did not match active", b"Background VPN notification did not match gateway-down",
                   b"Background VPN notification did not match recovered",
                   b"VPN routes changed during session check", b"VPN session restarted during language check",
                   b"Unexpected session mode dialog", b"Worker did not confirm the new session mode",
                   b"Missing continuous TCP session across the mode switch", b"Missing initial TCP reply",
                   b"Missing TCP replies after mode switch", b"VPN session restarted during mode switch",
                   b"Unexpected direct traffic during mode switch",
                   b"Android mode tile was not added", b"Android mode tile was not removed",
                   b"Missing active Android mode tile", b"Missing Android tile mode dialog",
                   b"Android tile dialog stayed open after action", b"Missing Android window report",
                   b"Missing or ambiguous Android window attributes",
                   b"Expected a secure Android Quick Settings dialog", b"Android tile selection changed",
                   b"Probe Activity lost the foreground", b"Missing original socket replies after tile action",
                   b"Android VPN changed during Quick Settings check", b"Android VPN changed after Quick Settings check",
                   b"Incomplete Android HTTPS range recovery",
                   b"Expected a powered, awake emulator before Doze",
                   b"Expected no Doze exemption for the VPN or application",
                   b"Screen did not sleep before Doze", b"Android did not enter deep Doze",
                   b"Android power state was not restored after Doze", b"Android left deep Doze early",
                   b"Missed a Doze observation", b"Doze observation overran its interval",
                   b"Unexpected Android policy during the Doze outage",
                   b"VPN session changed during the Doze outage", b"Direct traffic on wake with the gateway down",
                   b"Expected a powered guest without a Battery Saver override",
                   b"Emulator battery did not disconnect from power", b"Android did not enter Battery Saver",
                   b"Battery Saver ended before verification", b"Emulator battery state was not restored",
                   b"Android did not show the expected Battery Saver mode",
                   b"Unexpected direct traffic during Battery Saver", b"VPN session restarted during Battery Saver",
                   b"Missing or ambiguous Android disconnect button", b"Android disconnect button unstable",
                   b"Incomplete Android VPN guard observation", b"Unexpected Android exit restart",
                   b"Network changed during exit restart", b"Unexpected authentication after exit restart",
                   b"Missing Android exit restart control", b"Missing Android exit restart review",
                   b"Expected authenticated Wi-Fi before exit restart", b"Android replaced the VPN during exit restart",
                   b"Direct TCP during exit restart", b"Canceled Android restart changed the worker",
                   b"Gateway outage did not reach Android", b"Missing Android VPN guard traffic",
                   b"Exit worker did not restart", b"Android VPN guard traffic stopped",
                   b"Incomplete Android VPN guard traffic", b"Unexpected gateway after exit restart",
                   b"No new authentication after exit restart",
                   b"Editable draft visible during VPN session", b"Missing Android session profile",
                   b"Android session profile did not match the active exit", b"VPN restarted during profile review",
                   b"Android kept a stale verified contact during gateway loss",
                   b"Missing Android route confirmation on the main screen",
                   b"Android exit review did not match the saved backup contact",
                   b"Android exposed the previous VPN profile after disconnect",
                   b"Profile editor did not return after disconnect",
                   b"Android identity changed during language check", b"Localized VPN status did not become visible",
                   b"Localized service notification did not match",
                   b"profile keyboard did not close", b"guest did not reach Asleep before the sample",
                   b"guest was not asleep at the end of the sample",
                   b"no stable authenticated echo after underlay change",
                   b"requested underlay was not selected", b"no dial after underlay selection",
                   b"new underlay did not retain an authenticated path", b"radio changed before the recorded handover",
                   b"code input did not settle", b"profile not observed: Economy", b"profile not observed: Normal",
                   b"profile not observed: Low Latency"):
        if detail in output:
            return detail.decode() + location
    if b"guest Wi-Fi was not selected before VPN setup" in output:
        return "Guest did not select Wi-Fi before the direct control"
    if b"RuntimeError: probe missing 'PASS direct socket'" in output:
        if b"Direct control passed before VPN setup" not in output:
            stages = re.findall(rb"^FAIL java\.lang\.IllegalStateException: initial Wi-Fi unavailable to application "
                                rb"\((default|capabilities|transport|vpn|suspended|link|route|source|settling)\)$",
                                output, re.M)
            if len(stages) == 1:
                return "initial Wi-Fi unavailable to application (" + stages[0].decode() + ")"
            for reason in (b"initial Wi-Fi unavailable to application", b"initial Wi-Fi changed during direct control"):
                if b"FAIL java.lang.IllegalStateException: " + reason in output:
                    return reason.decode()
            connection = re.search(rb"^NO CONNECTION (timeout|unreachable|denied|refused)$", output, re.M)
            kind = " (" + connection[1].decode() + ")" if connection else ""
            return "Direct TCP control failed before VPN setup" + kind
        return "Direct TCP control failed after VPN teardown"
    if b"RuntimeError: Invalid Android suite receipt" in output:
        return "Invalid Android suite receipt" + location
    if b"RuntimeError: probe missing 'PASS suite'" in output or b"Incomplete Android application suite" in output:
        return "Application suite did not complete" + location
    if b"FAIL WebView renderer" in output:
        return "Android WebView renderer exited" + location
    if b"RuntimeError: probe missing 'PASS WebView HTTPS'" in output:
        return "Android WebView could not load the test page" + location
    if b"RuntimeError: probe missing 'NO CONNECTION" in output:
        return "Direct socket blocking was not verified" + location
    if b"RuntimeError: probe missing 'PASS load'" in output:
        return "TCP latency and HTTPS transfer did not complete" + location
    if b"RuntimeError: probe missing 'PASS upload'" in output:
        return "TCP latency and HTTPS upload did not complete" + location
    if b"TUN handoff failed" in output:
        return "Check nested user namespaces and TUN access" + location
    if b"probe/build.sh" in output:
        return "Check executable probe/build.sh, JDK 17, zip and Android build-tools 35.0.0" + location
    if b"nft" in output or b"veth" in output:
        return "Check nftables and veth support inside the private network namespace" + location
    return "Scenario failed. Inspect the corresponding assertion or UI step" + location


def boot_diagnostics(log, output):
    # Pre-boot output can contain paths, arguments or identities. Report only
    # fixed names and numeric process status, including early SDK failures.
    categories = {
        "disk": ("not enough disk space", "insufficient disk space", "no space left"),
        "permissions": ("permission denied", "operation not permitted"),
        "busy": ("another emulator", "multiple emulators", "already running", "already in use", "lock file"),
        "kvm": ("kvm is not installed", "no accelerator", "requires hardware acceleration"),
        "kvm_permissions": ("permissions to use kvm", "permission to use kvm", "access to /dev/kvm"),
        "kvm_driver": ("could not open /dev/kvm", "kvm module", "kvm driver"),
        "kvm_features": ("virtualization is disabled", "does not support required features",
                         "does not support virtualization", "does not support vt", "nested virtualization"),
        "init": ("failed to initialize", "invalid port", "unknown avd", "cannot bind", "failed to bind"),
        "adb": ("failed to connect to adb", "unable to connect to adb"),
        "modem": ("modem", "chardev", "could not resolve", "cannot resolve"),
        "renderer": ("initializing gfxstream", "startopenglesrenderer"),
        "system_check": ("system requirements to run avd",),
        "booted": ("boot completed",),
    }
    log = log.lower()
    result = {"kvm_access": b"KNP:kvm-access" in output,
              "boot_markers": [key for key, values in categories.items()
                               if any(s.encode() in log for s in values)]}
    # Restrict error details to a small vocabulary even on an unknown SDK.
    vocabulary = set(b"""
        failed error fatal panic cannot could not unable invalid no create open load
        read write access file system path emulator avd multiple same name running
        experimental feature enable use flag only lock snapshot port bind disk free
        space size memory inode image sdcard data userdata partition internal config
        network interface dns server address ipv4 ipv6 duplicate detected android adb
        console token host graphics hardware acceleration cpu kvm gpu mode directory
        permission denied required missing found support unsupported please qemu
        initialization library incompatible format arguments environment instance
    """.split())
    errors = [line for line in log.splitlines() if re.search(rb"\b(error|fatal|panic)\b", line)]
    result["boot_errors"] = [[s.decode() for s in re.findall(rb"[a-z]+", line) if s in vocabulary][:24]
                             for line in errors[-3:]]
    status = re.search(rb"KNP:emulator-exit=(-?\d{1,3})\b", output)
    if status:
        result["emulator_exit"] = int(status[1])
    if b"KNP:emulator-running" in output:
        result["emulator_running_at_timeout"] = True
    return result


def load_summary(output, *, upload=False):
    """Read only complete timed echo records, recomputing overlap and nearest-rank percentiles."""
    def check(value):
        if not value:
            raise ValueError("invalid Android load measurement")

    def time_ns(value):
        return type(value) is int and 0 < value <= 180_000_000_000

    def stats(values):
        check(len(values) == 24 and all(time_ns(v) for v in values))
        values = sorted(values)
        return dict(samples=len(values), p50_ms=round(values[11] / 1e6, 3),
                    p95_ms=round(values[22] / 1e6, 3), max_ms=round(values[-1] / 1e6, 3))

    tag, end_marker = (b"UPLOAD ", b"PASS upload") if upload else (b"LATENCY ", b"PASS load")
    records = [line for line in output.splitlines() if line.startswith((tag, end_marker))]
    check(len(records) == 3 and records[-1] == end_marker)
    result = []
    for family, line in zip(("v4", "v6"), records[:2]):
        prefix = tag + family.encode() + b" "
        check(line.startswith(prefix) and len(line) <= 4000)
        data = json.loads(line[len(prefix):])
        check(type(data) is list and len(data) == 2)
        idle, rounds = data
        check(type(idle) is list and type(rounds) is list and 1 <= len(rounds) <= 8)
        baseline = stats(idle)
        loaded, outside, windows = [], [], []
        for row in rounds:
            check(type(row) is list and len(row) == (3 if upload else 2) and len(loaded) < 24)
            duration, samples = row[:2]
            check(time_ns(duration) and type(samples) is list and len(samples) <= 24 - len(loaded))
            if upload:
                check(time_ns(row[2]) and row[2] > duration)
            before = len(loaded)
            previous = 0
            for sample in samples:
                check(type(sample) is list and len(sample) == 2)
                start, end = sample
                check(type(start) is int and time_ns(end) and previous <= start < end and previous <= duration)
                (loaded if end <= duration else outside).append(end - start)
                previous = end
            if upload:
                windows.append(dict(write_ms=duration / 1_000_000, receipt_ms=row[2] / 1_000_000,
                                    echoes=len(loaded) - before))
            else:
                windows.append(dict(body_ms=duration / 1_000_000, echoes=len(loaded) - before))
        result.append(dict(family=family, verified_mib=2 * len(rounds), idle=baseline, loaded=stats(loaded),
                           transfers=windows,
                           outside_window_ms=[round(v / 1e6, 3) for v in outside]))
    return result


def upload_summary(output, service_log):
    """Match every acknowledged Android POST to exactly one exit-side observation."""
    result = load_summary(output, upload=True)
    expected = [dict(service="https-upload", source=source)
                for row, source in zip(result, (NAT4, NAT6)) for _ in row["transfers"]]
    received = [json.loads(line) for line in service_log.splitlines() if b"https-upload" in line]
    if received != expected:
        raise ValueError("unexpected upload source or count")
    return result


def comparison_summary(output, *, upload=False):
    """Accept only one ordered set of pairs with a confirmed live mode after each."""
    result, pending = [], []
    measured = 0
    for line in output.splitlines():
        if line.startswith((b"UPLOAD ", b"PASS upload") if upload else (b"LATENCY ", b"PASS load")):
            pending.append(line)
        elif line.startswith(b"KNP:measured:"):
            if measured >= len(emulator_load.ORDER):
                raise ValueError("extra profile measurement")
            mode = emulator_load.ORDER[measured]
            if line != f"KNP:measured:{mode}".encode():
                raise ValueError("unexpected profile order")
            for row in load_summary(b"\n".join(pending), upload=upload):
                result.append(dict(run=measured + 1, mode=mode, **row))
            measured += 1
            pending.clear()
    if measured != len(emulator_load.ORDER) or pending:
        raise ValueError("incomplete profile measurements")
    return result


def observations(output):
    """Return only counts and enumerated outcomes, even after a failed guest."""
    markers = {
        "diagnostics": b"Diagnostics preview, field allowlist and saved JSON verified",
        "metered_economy": b"Same emulator Wi-Fi changed to metered: Economy active",
        "screen_wake": b"Emulator screen sleep/wake: fresh TCP/UDP requests succeeded",
        "cellular": b"Android default underlay moved to emulated cellular",
        "restored_wifi": b"Restored emulator Wi-Fi: new requests succeeded",
        "reboot": b"Emulator reboot: retained identity and pin",
        "initial_direct": b"Direct control passed before VPN setup",
        "notifications_denied": b"KNP:notifications:declined",
        "notifications_granted": b"KNP:notifications:granted",
        "languages": b"KNP:languages:en-ru-en",
        "battery_saver": b"KNP:battery:normal-economy-normal",
        "secure_windows": b"KNP:consent:secure-windows",
        "setup": b"Wrong-device and malformed setup codes rejected",
        "webview_https": b"PASS WebView HTTPS",
        "gateway_loss": b"Gateway loss kept both VPN default routes",
        "offline_boot": b"Always-on VPN armed after offline boot",
        "lockdown": b"Android Always-on restored the same gateway",
        "manual_disconnect": b"Manual disconnect removed both VPN routes",
        "permission_revocation": b"Android Forget VPN removed both default routes",
    }
    transitions = re.findall(
        rb"Handover (\d): selected (Cellular|Wifi), generation \d+, locked=(True|False), "
        rb"KNP verified in (\d+\.\d+)s, fresh TCP in (\d+\.\d+)s; HOLD (closed|interrupted|finished)"
        rb"[^\n]*, original socket replies before/after trigger=", output)
    profile = re.search(rb"last visible: ((?:Economy|Normal|Low Latency) \xc2\xb7 "
                        rb"(?:Wifi|Cellular|Unknown|Ethernet) \xc2\xb7 (?:metered|unmetered))", output)
    # A traceback includes the failing assertion and its expected text.
    # Only a complete probe line counts. Classify suite errors separately
    # from failures during direct socket, browser and handover checks.
    active = None
    failure = {}
    lines = output.splitlines()
    for line in lines:
        download = re.fullmatch(rb"STEP (https-v[46])-(open|first|body|eof|length|digest|close)", line)
        if download and active == download[1].decode():
            active += "-" + download[2].decode()
            continue
        step = re.fullmatch(rb"STEP ((?:dns|udp|tcp|https)-v[46]|doh|ca-scope|"
                            rb"doh-(?:aaaa-v4|a-v6)-(?:open|write|headers|body))", line)
        if step:
            active = step[1].decode()
        elif line == b"PASS suite":
            active = None
        elif active and line.startswith(b"FAIL "):
            category = re.match(rb"FAIL [a-z.]+\.(SocketTimeoutException|ConnectException|UnknownHostException|"
                                rb"SocketException|SSLHandshakeException|SSLException|EOFException|"
                                rb"IllegalStateException|IOException)\b", line)
            failure = {"suite_step": active, "suite_error": category[1].decode() if category else "other"}
            active = None
    phases = re.findall(rb"^KNP:phase:(notifications|setup-code|manual-profile|profile-restore|backup-invitation|file-picker|"
                        rb"file-(?:prefix|interrupted|resume)|language-(?:switch|ui|notification|session)|"
                        rb"session-(?:start|background|transfer|switch|restore)|"
                        rb"tile-(?:add|dialog)|"
                        rb"battery-(?:start|enable|restore)|"
                        rb"doze-(?:start|idle|wake|reconnect)|"
                        rb"retry-(?:cancel|outage|guard|restore)|"
                        rb"profile-view-(?:en|ru|retry|stopped|backup-outage|backup-restored)|"
                        rb"protection-(?:off|always|blocked|reboot)|"
                        rb"peer-(?:consent|authentication)|(?:initial|metered|wake|cellular|wifi|restart|reboot)-echo|"
                        rb"sleep-entry|idle-measurement|idle-wake|switch-[123]-(?:hold|bound|sleep|select|fresh|outcome)|"
                        rb"exit-consent|exit-approval|initial-route|handover|load|applications|gateway-loss|endurance|lockdown|disconnect|revoke)$",
                        output, re.M)
    path_labels = {b"KNP:paths:" + stage.encode(): stage
                   for stage in (*emulator_controls.BACKUP_STAGES, *emulator_controls.DOZE_STAGES)}
    paths = [path_labels.get(line, "invalid") for line in lines if line.startswith(b"KNP:paths:")]
    return dict(observed=[key for key, pattern in markers.items()
                          if (pattern in lines if key in ("webview_https", "notifications_denied", "secure_windows",
                                                         "notifications_granted", "languages", "battery_saver")
                              else any(line.startswith(pattern) for line in lines))],
                **({"last_phase": phases[-1].decode()} if phases else {}),
                **({"last_profile": profile[1].decode()} if profile else {}),
                authenticated_echoes=sum(line.endswith(b": authenticated peer returned test payload") for line in lines),
                direct_paths=paths,
                exit_suites=lines.count(b"PASS suite"), **failure,
                handovers=[dict(index=int(i), radio=radio.decode(), locked=locked == b"True",
                                verified_seconds=float(knp), fresh_tcp_seconds=float(tcp),
                                original_tcp=outcome.decode())
                           for i, radio, locked, knp, tcp, outcome in transitions])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    parser.add_argument("--setup-api", type=int, choices=(35, 36, 37),
                        help="Select the AOSP system for the complete setup and lockdown test (default 35)")
    parser.add_argument("--extended-document", action="store_true",
                        help="Run the document scenario for four hours and retain validated resource counters")
    for name in ("apk", "binary", "sdk", "evidence"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.setup_api is not None and args.scenario != "setup":
        parser.error("--setup-api requires --scenario setup")
    if args.extended_document and args.scenario != "document":
        parser.error("--extended-document requires --scenario document")
    os.umask(0o077)
    if args.inside:
        return run_guest(args)
    api = scenario_api(args.scenario, args.setup_api)
    if not (args.sdk / system_image(api) / "system.img").is_file() or not (args.sdk / "platform-tools/adb").is_file():
        parser.error(f"expected AOSP API {api} default x86_64 and platform-tools in --sdk")
    if not args.apk.is_file() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error("supply a regular APK and executable Linux worker")
    if not os.environ.get("JAVA_HOME"):
        parser.error("set JAVA_HOME for JDK 17")
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    sdk, java = str(args.sdk.resolve()), os.environ["JAVA_HOME"]
    result = dict(scenario=args.scenario, android_api=api, apk_sha256=digest(args.apk),
                  binary_sha256=digest(args.binary), checks=scenario_checks(args.scenario, args.extended_document))
    duration = {"document": EXTENDED_DOCUMENT_MINUTES if args.extended_document else DOCUMENT_MINUTES,
                "preview36": PREVIEW_MINUTES}.get(args.scenario, 0)
    start = time.monotonic()
    # Scratch space is separate from the artifact directory, even on timeout.
    with tempfile.TemporaryDirectory(prefix="avd-", dir=args.evidence.resolve().parent) as home:
        env = dict(PATH=f"{sdk}/platform-tools:{java}/bin:{os.environ['PATH']}", LANG="C.UTF-8",
                   HOME=home, TMPDIR=home, XDG_RUNTIME_DIR=home, PYTHONDONTWRITEBYTECODE="1",
                   JAVA_HOME=java,
                   ANDROID_HOME=sdk, ANDROID_SDK_ROOT=sdk, ANDROID_USER_HOME=f"{home}/.android",
                   ANDROID_EMULATOR_HOME=f"{home}/.android", ANDROID_AVD_HOME=f"{home}/.android/avd",
                   ANDROID_ADB_SERVER_PORT=ADB_PORT, ADB_LOCAL_TRANSPORT_MAX_PORT=str(int(SERIAL.split("-")[1]) + 1),
                   ADB_MDNS_AUTO_CONNECT="0", KNP_OUTER_NETNS=os.readlink("/proc/self/ns/net"))
        output = b""
        try:
            child = subprocess.run([
                "unshare", "-Urnpf", "--kill-child", "--mount-proc", "--", sys.executable, "-IB",
                Path(__file__).resolve(), "--inside", "--scenario", args.scenario, "--sdk", sdk,
                *(["--setup-api", str(api)] if args.setup_api is not None else []),
                *(["--extended-document"] if args.extended_document else []),
                "--apk", args.apk.resolve(), "--binary", args.binary.resolve(), "--evidence", args.evidence.resolve(),
            ], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=(17 + duration + (3 if "--check-doze-outage" in result["checks"] else 0)) * 60)
            output = child.stdout
            result.update(observations(output))
            if child.returncode or child.stdout.splitlines().count(b"KNP:passed") != 1:
                result["hint"] = failure_hint(child.stdout)
                if b"KNP:scenario" not in child.stdout:
                    boot = Path(home) / "boot.log"
                    log = boot.read_bytes().lower() if boot.is_file() else b""
                    result.update(boot_diagnostics(log, child.stdout))
                    result["free_mib"] = shutil.disk_usage(home).free // 2**20
            elif args.scenario in ("setup", "document"):
                try:
                    reader = comparison_summary if args.scenario == "document" else load_summary
                    result["load"] = reader(child.stdout)
                except (ValueError, RecursionError):
                    result["hint"] = "Missing, inconsistent or incomplete Android load timings"
        except subprocess.TimeoutExpired as error:
            output = error.stdout or b""
            result.update(observations(output))
            result["hint"] = "Time limit exceeded. " + failure_hint(output)
        except OSError:
            result["hint"] = "Check permissions and availability of unshare on the runner PATH"
        # The paired measurement finishes before reboot and lockdown. Keep
        # its typed offsets if a later check fails, preserving the failure.
        if args.scenario == "backup":
            path = Path(home) / "private-exit/paired-timing.json"
            if path.is_file():
                try:
                    result.update(handover_summary(output, path))
                except (OSError, ValueError, TypeError, RuntimeError, RecursionError, OverflowError):
                    result.setdefault("hint", "Unexpected paired handover results")
            else:
                result.setdefault("hint", "Missing paired handover results")
            if "hint" not in result:
                try:
                    result["backup_contact"] = backup_contact_summary(output)
                    result["backup_review"] = "verified"
                except RuntimeError:
                    result["hint"] = "Incomplete Android backup contact verification"
            if "hint" not in result:
                try:
                    result["backup_dns"] = backup_dns_summary(output)
                except RuntimeError:
                    result["hint"] = "Incomplete Android backup DNS recovery"
        if args.scenario == "setup" and "notifications_denied" not in result.get("observed", []):
            result.setdefault("hint", "Expected the optional Android notification request to be declined")
        if args.scenario in ("setup", "document", "preview36", "languages") and "hint" not in result:
            try:
                result["dns_disclosure"] = disclosure_summary(output, args.scenario)
            except RuntimeError:
                result["hint"] = "Missing or inconsistent Android DNS disclosure"
        if args.scenario in ("setup", "backup") and "hint" not in result:
            try:
                result["host_lookup"] = host_lookup_summary(output, args.scenario)
            except RuntimeError:
                result["hint"] = "Incomplete Android host lookup measurements"
        if args.scenario == "setup" and "hint" not in result:
            try:
                result["vpn_protection"] = protection_summary(output)
            except RuntimeError:
                result["hint"] = "Incomplete Android VPN protection measurements"
        if args.scenario == "languages":
            expected = {"notifications_granted", "languages", "battery_saver", "webview_https",
                        "gateway_loss", "manual_disconnect"}
            if result.get("exit_suites") != 2 or not expected.issubset(result.get("observed", [])):
                result.setdefault("hint", "Expected language, Battery Saver and both application suites")
            if "hint" not in result:
                try:
                    result["session_modes"] = session_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Missing or inconsistent live mode measurements"
            if "hint" not in result:
                from emulator_tile import summary as tile_summary
                try:
                    result["mode_tile"] = tile_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Incomplete Android Quick Settings verification"
            if "hint" not in result:
                try:
                    result["exit_retry"] = retry_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Incomplete Android exit restart measurements"
            if "hint" not in result:
                try:
                    result["profile_views"] = profile_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Incomplete Android session profile verification"
            if "hint" not in result:
                try:
                    result["exit_approval"] = approval_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Incomplete Android exit approval verification"
            if "hint" not in result:
                try:
                    result["background_notifications"] = notice_summary(child.stdout)
                except RuntimeError:
                    result["hint"] = "Incomplete Android background notifications"
        if args.scenario in ("setup", "document") and "secure_windows" not in result.get("observed", []):
            result.setdefault("hint", "Expected secure Android activity and consent windows")
        if args.scenario in ("setup", "backup") and result.get("exit_suites") != 4:
            result.setdefault("hint", "Expected four complete application suites")
        if args.scenario == "preview36" and not preview_checks(output, result.get("observed", [])):
            result.setdefault("hint", "Expected Preview approval, installer refusal, recovery and disconnect")
        if "--check-upload" in result["checks"] and "hint" not in result:
            try:
                services = Path(home) / "private-exit/exit-services.jsonl"
                result["upload"] = upload_summary(output, services.read_bytes())
            except (OSError, ValueError, RecursionError):
                result["hint"] = "Missing or inconsistent Android upload timings or exit observations"
        if "--check-doze-outage" in result["checks"] and "hint" not in result:
            try:
                result["doze_outage"] = emulator_doze.summary(output)
            except RuntimeError:
                result["hint"] = "Missing or inconsistent Android Doze observations"
        if "--resume-download" in result["checks"] and "hint" not in result:
            try:
                services = Path(home) / "private-exit/exit-services.jsonl"
                family = "v6" if args.scenario == "preview36" else "v4"
                result["resumed_file"] = emulator_resume.summary(output, services.read_bytes(), family)
            except (OSError, ValueError, RuntimeError, RecursionError):
                result["hint"] = emulator_resume.FAILURE
        if args.scenario in ("document", "preview36") and "hint" not in result:
            try:
                result["endurance"] = endurance_summary(
                    Path(home) / "private-exit/android-endurance.json", child.stdout,
                    result["apk_sha256"], result["binary_sha256"], extended=args.extended_document,
                    preview=args.scenario == "preview36",
                    counters=args.evidence / "android-endurance.json" if args.extended_document else None)
                if result.get("exit_suites") != 2 + result["endurance"]["suites"]:
                    result["hint"] = "Expected both gateway checks and all scheduled application suites"
            except (KeyError, OSError, ValueError, TypeError, RuntimeError, OverflowError, RecursionError):
                result["hint"] = "Missing, inconsistent or incomplete Android resource measurement"
        if args.scenario in ("setup", "backup", "document") and "webview_https" not in result.get("observed", []):
            result.setdefault("hint", "Expected a complete Android WebView HTTPS check")
        if "--check-direct-families" in SCENARIOS[args.scenario]:
            expected = [stage for stage in emulator_controls.STAGES
                        if "--check-lockdown" in result["checks"] or stage not in ("forced-stop", "reboot")]
            if "--check-doze-outage" in result["checks"]:
                expected = list(emulator_controls.DOZE_STAGES)
            elif "--check-backup-dns" in result["checks"]:
                expected = list(emulator_controls.BACKUP_STAGES)
            if result.get("direct_paths") != expected:
                result.setdefault("hint", "Expected all IPv4 and IPv6 direct TCP and UDP controls")
        if args.scenario == "radio" and result.get("authenticated_echoes") != 28:
            result.setdefault("hint", "Expected 28 authenticated radio exchanges")
        if args.scenario == "idle" and "hint" not in result:
            # Four echoes on each of the initial and restarted connections,
            # then four more on waking after each of three idle windows.
            if result.get("authenticated_echoes") != 20:
                result["hint"] = "Expected 20 authenticated idle-scenario exchanges"
            else:
                try:
                    result["modes"] = idle_summary(Path(home) / "idle.json", result["apk_sha256"],
                                                   result["binary_sha256"])
                except (KeyError, OSError, ValueError, TypeError, OverflowError):
                    result["hint"] = "Missing, inconsistent or incomplete idle counters"
    result.update(passed="hint" not in result, elapsed_seconds=round(time.monotonic() - start, 1))
    summary = json.dumps(result, indent=2) + "\n"
    (args.evidence / "summary.json").write_text(summary)
    print(summary, end="")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
