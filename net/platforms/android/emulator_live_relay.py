#!/usr/bin/env python3
"""Exercise Android exit recovery through two approved relays in a private emulator lab."""

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import json
from pathlib import Path
import re
import selectors
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

import emulator_internet as lab
from cli_lab import control, process, read_node

WAIT = lab.ExitFixture.wait
ECHO_TIMES = (4, 12, 22, 32, 45, 60, 78, 97, 117, 127)
WINDOW = 130


class Leg(socketserver.BaseRequestHandler):
    """Keep an idle gateway connection open until explicitly cut, including on standby B."""

    def handle(self):
        if self.server.cut.is_set():
            return
        try:
            with lab.inside(self.server.gateway):
                upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            with upstream, selectors.DefaultSelector() as sel:
                upstream.settimeout(4)
                upstream.connect(self.server.target)
                self.request.settimeout(4)
                sel.register(self.request, selectors.EVENT_READ, upstream)
                sel.register(upstream, selectors.EVENT_READ, self.request)
                while not self.server.cut.is_set():
                    for key, _ in sel.select(0.1):
                        data = key.fileobj.recv(65536)
                        if not data or self.server.cut.is_set():
                            return
                        key.data.sendall(data)
        except OSError:
            return


def bridge(stack, fixture):
    server = stack.enter_context(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Leg))
    server.daemon_threads = True
    server.gateway = fixture.gw
    server.target = ("127.0.0.1", fixture.gateway_port)
    server.cut = threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    stack.callback(server.cut.set)
    return server


class Relay:
    def __init__(self, stack, fixture, name, port):
        self.state = fixture.work / name
        self.proc = stack.enter_context(process([
            fixture.binary, "start", "--state-dir", self.state, "--relay",
            "--contact", f"{fixture.pin}@-,127.0.0.1:{port}",
        ]))
        self.config = read_node(self.proc)
        self.pin = self.config["node_id"]
        self.port = self.config["tls_tcp_addr"].rsplit(":", 1)[1]
        self.endpoint = "10.0.2.2:" + self.port
        underlay = control(self.config, "status")["underlay"]
        underlay.update(link_type="Ethernet", interface_id="fixture", metered=False,
                        battery_percent=100, charging=True)
        control(self.config, "underlay", underlay)
        WAIT(lambda: fixture.pin in self.neighbors(), 20)

    def neighbors(self):
        return control(self.config, "status")["neighbors"]

    def client_socket(self):
        # Only the emulator can connect to this dedicated loopback listener.
        result = subprocess.check_output(
            ["ss", "-Htne", "state", "established", "sport", "=", ":" + self.port], text=True
        )
        sockets = re.findall(r"\bino:(\d+)", result)
        assert len(sockets) == 1, "expected one Android TLS connection"
        return sockets[0]


def pair(guest, fixture, primary, backup):
    guest.start_app()
    guest.click("Internet through a chosen exit")
    for label, value in (
        ("64 hexadecimal digits", fixture.pin),
        ("Numeric IP and port", primary.endpoint),
        ("Leave empty for direct exit", primary.pin),
        ("IPv4 from exit operator", lab.LOCAL4),
        ("IPv6 from exit operator", lab.LOCAL6),
        ("One or two numeric IPs, comma-separated", lab.SERVICE4 + "," + lab.SERVICE6),
    ):
        guest.enter(label, value)

    invite = fixture.work / "keystone-approved.json"
    pin = subprocess.check_output([
        fixture.binary, "invite", "--state-dir", backup.state,
        "--tls-endpoint", backup.endpoint, "--output", invite,
    ], text=True).strip()
    assert pin == backup.pin
    remote = "/sdcard/Download/" + invite.name
    if guest.shell("test -e " + remote + " && echo taken || echo free").strip() != "free":
        raise RuntimeError("expected an unused fixture path on a disposable emulator")
    guest.run("push", str(invite), remote)
    try:
        guest.click("Manage backup contacts", scroll=True)
        guest.click("Import signed invitation…")
        guest.enter("Full NodeId from the operator", pin)
        guest.click("Choose file")
        tree = guest.nodes()
        if not any(n.get("text") == invite.name for n in tree):
            guest.tap(next(n for n in tree if n.get("content-desc") in ("Show roots", "Open navigation drawer")))
            guest.click("Downloads")
        guest.click(invite.name)
        lines = next(n.get("text") for n in guest.nodes() if n.get("resource-id") == "android:id/message")
        assert all(value in lines.splitlines() for value in (pin, backup.endpoint, fixture.pin))
        guest.click("Allow contact")
    finally:
        guest.shell("rm", "-f", remote)
    guest.reconnect(fixture.pin)
    guest.tunnel(True)
    guest.ready()
    assert fixture.node_id in primary.neighbors() and fixture.node_id not in backup.neighbors()


def path_events(guest):
    log = guest.run("logcat", "-d", "-s", "KeystonePath:I")
    return re.findall(r"gen=(\d+) stage=([a-zA-Z0-9-]+)", log)


def echo(guest):
    record = guest.probe_start("ready")

    def result():
        for row in guest.probe_rows(record):
            if row == "PASS exit ready":
                return "pass"
            if row.startswith("FAIL"):
                return "timeout" if "Timeout" in row else "error"
        return None

    return WAIT(result, 9)


def direct(guest, fixture, allowed):
    before = len(fixture.direct_connections), len(fixture.direct_bytes)
    guest.probe("socket", "PASS direct socket" if allowed else "FAIL", fixture.direct_port)
    delta = (len(fixture.direct_connections) - before[0], len(fixture.direct_bytes) - before[1])
    assert delta == (int(allowed), int(allowed)), "unexpected direct listener result"
    return dict(connections=delta[0], bytes=delta[1])


def observations(fixture):
    lines = fixture.evidence.read_text().splitlines()
    assert lines[0] == "SERVICE READY"
    rows = [json.loads(line) for line in lines[1:]]
    assert all(r["source"] in (lab.NAT4, lab.NAT6, "::ffff:" + lab.NAT4) for r in rows)
    return [r["service"] + ("_v6" if r["source"] == lab.NAT6 else "_v4") for r in rows]


def suite(guest, fixture):
    previous = len(observations(fixture))
    guest.tunnel(True)
    guest.probe("suite", "PASS suite", timeout=95)
    counts = collections.Counter(observations(fixture)[previous:])
    for family in ("v4", "v6"):
        for protocol in ("udp", "tcp", "https-bulk"):
            assert counts[protocol + "_" + family] >= 1
    assert counts["doh_v6"] >= 1
    return dict(services=counts, direct=direct(guest, fixture, False))


def switch_observation(guest, fixture, backup, before, elapsed, stop):
    """Match relay B's authenticated client with the new Android exit authentication."""
    generation = next(gen for gen, stage in reversed(before) if stage == "authenticated")
    timing = {"last_unconfirmed_s": 0.0, "last_backup_absent_s": 0.0}
    while not stop.is_set():
        neighbors = backup.neighbors()
        if fixture.node_id in neighbors:
            timing.setdefault("backup_client_observed_s", elapsed())
        else:
            timing["last_backup_absent_s"] = elapsed()
        events = path_events(guest)[len(before):]
        authenticated = [gen for gen, stage in events if stage == "authenticated"]
        if authenticated and fixture.node_id in neighbors and fixture.pin in neighbors:
            assert authenticated == [generation], "unexpected radio change or repeated authentication"
            timing["android_authenticated_s"] = elapsed()
            timing["same_underlay_generation"] = True
            return timing
        timing["last_unconfirmed_s"] = elapsed()
        stop.wait(0.08)
    return None


def window(guest, fixture, primary, backup, cut, stalled):
    """Compare the same ten fresh echoes during the outage and on the intact backup."""
    client = fixture.node_id
    before = path_events(guest)
    offset = len(observations(fixture))
    primary_socket = primary.client_socket() if cut else None
    backup_socket = None if cut else backup.client_socket()
    echoes = []
    report = {"echoes": echoes, "checkpoints": 0, "backup_gateway_absent_samples": 0}
    start = time.monotonic()

    def elapsed():
        return round(time.monotonic() - start, 4)

    def fresh_echo():
        at = elapsed()
        result = echo(guest)
        return dict(start_s=at, completed_s=elapsed(), result=result)

    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool, contextlib.ExitStack() as cleanup:
        cleanup.callback(stop.set)
        switch = None
        if cut:
            start = time.monotonic()
            cut.set()
            WAIT(lambda: fixture.pin not in primary.neighbors(), 12)
            report["loss_confirmed_s"] = elapsed()
            if not stalled:
                switch = pool.submit(switch_observation, guest, fixture, backup, before, elapsed, stop)
        while elapsed() < WINDOW:
            if switch and switch.done():
                timing = switch.result()
                assert timing, "missing authentication event"
                assert client not in primary.neighbors() and client in backup.neighbors()
                backup_socket = backup.client_socket()
                previous = len(observations(fixture))
                timing["fresh_echo"] = fresh_echo()
                assert timing["fresh_echo"]["result"] == "pass"
                assert "tcp_v4" in observations(fixture)[previous:]
                report["switch"] = timing
                print("Verified switch and first fresh response", timing, flush=True)
                switch = None
            peers = backup.neighbors()
            if fixture.pin not in peers:
                report["backup_gateway_absent_samples"] += 1
            if cut or not stalled:
                assert fixture.pin not in primary.neighbors(), "lost isolation of the first leg"
            if cut and stalled:
                assert client in primary.neighbors() and client not in peers
                assert primary.client_socket() == primary_socket
            if backup_socket:
                assert client in peers and backup.client_socket() == backup_socket
            report["checkpoints"] += 1
            if len(echoes) < len(ECHO_TIMES) and elapsed() >= ECHO_TIMES[len(echoes)]:
                assert all(guest.tunnel_routes()), "VPN default route missing"
                echoes.append(fresh_echo())
            if elapsed() >= 36 and "direct" not in report:
                report["direct"] = direct(guest, fixture, False)
            interval = max(0, min(0.9, WINDOW - elapsed()))
            time.sleep(min(0.08, interval) if switch else interval)

    report["seconds"] = elapsed()
    report["events"] = collections.Counter(stage for _, stage in path_events(guest)[len(before):])
    report["services"] = collections.Counter(observations(fixture)[offset:])
    assert len(echoes) == len(ECHO_TIMES) and report["checkpoints"] >= 50
    assert "direct" in report
    assert not report["backup_gateway_absent_samples"], "unstable backup gateway leg"
    if cut and stalled:
        assert all(r["result"] == "timeout" for r in echoes)
        assert not report["services"] and not report["events"]["dial"]
    elif cut:
        assert "switch" in report, "exit remained unreachable while the primary relay was alive"
        assert report["events"]["authenticated"] == report["events"]["dial"] == 1
        completed = report["switch"]["fresh_echo"]["completed_s"]
        assert all(r["result"] == "pass" for r in echoes if r["start_s"] > completed)
    else:
        assert all(r["result"] == "pass" for r in echoes)
    print("Window complete", report["seconds"], "seconds,",
          sum(r["result"] == "pass" for r in echoes), "of", len(echoes), "scheduled echoes passed", flush=True)
    return report


def run(args, guest, node):
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        fixture = stack.enter_context(lab.ExitFixture(args.binary.resolve(), node, Path(work), Path(work, "events")))
        leg = bridge(stack, fixture)
        standby = bridge(stack, fixture)
        primary = Relay(stack, fixture, "A", leg.server_address[1])
        backup = Relay(stack, fixture, "B", standby.server_address[1])
        assert len({node, fixture.pin, primary.pin, backup.pin}) == 4
        probe = Path(work, "probe.apk")
        lab.run(Path(__file__).parent / "probe/build.sh", fixture.ca, probe)
        guest.run("install", str(probe))
        result = dict(apk_sha256=hashlib.sha256(args.apk.read_bytes()).hexdigest(),
                      worker_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                      expect_stalled=args.expect_stalled, before_connect=direct(guest, fixture, True))
        pair(guest, fixture, primary, backup)
        result["primary"] = suite(guest, fixture)
        WAIT(lambda: fixture.pin in primary.neighbors() and fixture.pin in backup.neighbors(), 20)
        print("Primary ready. Closing only its gateway leg.", flush=True)
        result["outage"] = window(guest, fixture, primary, backup, leg.cut, args.expect_stalled)
        assert primary.proc.poll() is None
        if args.expect_stalled:
            print("Historical control. Stopping the isolated primary relay.", flush=True)
            primary.proc.terminate()
            primary.proc.wait(8)
            start = time.monotonic()
            guest.ready()
            result["after_primary_stop_ready_s"] = round(time.monotonic() - start, 4)
        assert node in backup.neighbors()
        result["backup"] = suite(guest, fixture)
        result["control"] = window(guest, fixture, primary, backup, None, args.expect_stalled)
        result["primary_alive_at_end"] = primary.proc.poll() is None
        assert result["primary_alive_at_end"] != args.expect_stalled
        guest.start_app()
        guest.click("Disconnect", scroll=True)
        guest.tunnel(False)
        result["after_disconnect"] = direct(guest, fixture, True)
        assert len(fixture.direct_connections) == len(fixture.direct_bytes) == 2
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True, help="new directory for aggregate results")
    parser.add_argument("--expect-stalled", action="store_true", help="reproduce the old code 11 failure")
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions are required")
    if any(subprocess.check_output(["ip", family, "route", "show", "default"]) for family in ("-4", "-6")):
        parser.error("use an isolated host network namespace with no default routes")
    guest = lab.Emulator(["adb", "-P", str(args.adb_port), "-s", args.serial])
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
    print("Both intervals, direct controls and manual disconnect verified.", flush=True)


if __name__ == "__main__":
    main()
