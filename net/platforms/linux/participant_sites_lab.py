#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Two isolated three-host LANs and one explicit, mutually pinned TCP link.

unshare -Urn python3 -B net/platforms/linux/participant_sites_lab.py --binary PATH --output NEW.json

No uplink, default route, external service, or pre-existing participant state.
"""

import argparse
import contextlib
import json
import os
import selectors
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import participant
from netns_lab import inside, make_namespace, run
from participant_graph_lab import digest, host_addresses, require_isolation


HOSTS = range(6)
LINK = {2: 5, 5: 2}
LOCAL = {(i, j) for i in HOSTS for j in HOSTS if i != j and i // 3 == j // 3}
HOLD = 6
ONE_SIDED_HOLD = 14  # Longer than the 12-second steady announcement interval.
TIMEOUT = 100


def address(index):
    return f"10.77.{31 + index // 3}.{index % 3 + 1}"


def forward(router, enabled):
    # This switch lives only in the fixture's separate router namespace.
    with inside(router):
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1" if enabled else "0")


@contextlib.contextmanager
def sites(site_count=2):
    if not 2 <= site_count <= 3:
        raise ValueError("expected two or three isolated sites")
    with contextlib.ExitStack() as stack:
        router = make_namespace()
        stack.callback(os.close, router)
        hosts = []
        with inside(router):
            for site in range(site_count):
                lan = f"lan{site}"
                gateway = f"10.77.{31 + site}.254"
                run("ip", "link", "add", lan, "type", "bridge", "mcast_snooping", "0")
                run("ip", "addr", "add", gateway + "/24", "dev", lan)
                run("ip", "link", "set", lan, "up")
                for index in range(3 * site, 3 * site + 3):
                    ns = make_namespace()
                    stack.callback(os.close, ns)
                    hosts.append(ns)
                    port = f"port{index}"
                    run("ip", "link", "add", port, "type", "veth", "peer", "name", "eth0")
                    run("ip", "link", "set", "eth0", "netns", f"/proc/{os.getpid()}/fd/{ns}")
                    run("ip", "link", "set", port, "master", lan, "up")
                    with inside(ns):
                        run("ip", "addr", "add", address(index) + "/24", "dev", "eth0")
                        run("ip", "link", "set", "eth0", "up")
                        run("ip", "route", "add", "224.0.0.0/4", "dev", "eth0", "scope", "link")
                        for other in range(site_count):
                            if other != site:
                                run("ip", "route", "add", f"10.77.{31 + other}.0/24", "via", gateway)
        forward(router, True)
        yield router, hosts


def tcp_endpoints(hosts, addresses):
    """Read only the fixture. Return both TCP ports to allow exact reverse matching."""
    endpoints = []
    for index, ns in enumerate(hosts):
        with inside(ns):
            for name in ("tcp", "tcp6"):
                path = Path("/proc/thread-self/net") / name
                if name == "tcp6" and not path.exists():
                    continue
                for row in path.read_text().splitlines()[1:]:
                    _, local, remote, state, *_ = row.split()
                    if state != "01":
                        continue
                    src, sport = (int(value, 16) for value in local.split(":"))
                    dst, dport = (int(value, 16) for value in remote.split(":"))
                    peer = addresses.get(dst)
                    if (name != "tcp" or addresses.get(src) != index or peer is None or
                            45718 not in (sport, dport)):
                        raise RuntimeError("unexpected TCP connection in fixture")
                    endpoints.append((index, sport, peer, dport))
    return endpoints


def tcp_matches(hosts, addresses, expected, forbid_cross, retain_local):
    edges = [(i, j) for i, _, j, _ in tcp_endpoints(hosts, addresses)]
    if any(edge not in LOCAL and (forbid_cross or edge not in LINK.items()) for edge in edges):
        raise RuntimeError("unexpected TCP connection in fixture")
    if retain_local and not LOCAL.issubset(edges):
        raise RuntimeError("local TCP connection lost during router change")
    return len(edges) == len(expected) and set(edges) == expected


class Fleet(contextlib.ExitStack):
    """One disposable identity per namespace, reused across worker restarts."""

    def __init__(self, binary, root, hosts, links):
        super().__init__()
        self.binary, self.hosts, self.links = binary, hosts, links
        self.states = [root / f"host{i}" for i in range(len(hosts))]
        self.pins = [participant._device(binary, "keygen", state) for state in self.states]
        if len(set(self.pins)) != len(hosts):
            raise RuntimeError("expected distinct fixture identities")
        self.active = {}
        self.selector = self.enter_context(selectors.DefaultSelector())
        for index in range(len(hosts)):
            self.callback(self.stop, index)

    def verify_identities(self):
        if self.pins != [participant._device(self.binary, "device-id", state) for state in self.states]:
            raise RuntimeError("fixture identity changed")

    def start(self, index, linked=False):
        if index in self.active:
            raise RuntimeError("participant already running")
        cmd = [self.binary, "join", "--state-dir", self.states[index]]
        if linked:
            remote = self.links[index]
            cmd += ["--link-peer", f"{self.pins[remote]}@{address(remote)}:45718"]
        with inside(self.hosts[index]):
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True)
        self.active[index] = proc
        self.selector.register(proc.stdout, selectors.EVENT_READ, index)

    def stop(self, index):
        proc = self.active.pop(index, None)
        if proc is None:
            return
        self.selector.unregister(proc.stdout)
        with proc:
            proc.send_signal(signal.SIGINT)
            try:
                code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise RuntimeError("participant stop timed out") from None
        if code != 0:
            raise RuntimeError(f"participant {index} exited with status {code}")

    def updates(self, timeout=0.25):
        for key, _ in self.selector.select(timeout):
            line = key.fileobj.readline(1024)
            if not line:
                raise RuntimeError(f"participant {key.data} stopped")
            yield key.data, participant._status(line)[1]


def exercise(binary, root, router, hosts, phases, local_only):
    addresses = host_addresses(hosts)

    def measure(event, linked, started, hold=HOLD):
        retain_local = event in ("partition", "restored")
        forbid_cross = not linked and not retain_local
        expected = LOCAL | set(LINK.items()) if linked else LOCAL
        target = [sum(i == host for i, _ in expected) for host in HOSTS]
        counts = [-1] * len(HOSTS)
        last = [0.0] * len(HOSTS)
        row = {"event": event, "expected": target, "observed": counts, "checks": 0, "passed": False}
        phases.append(row)
        since = None
        checked = 0.0
        while time.monotonic() - started < TIMEOUT:
            for index, count in fleet.updates():
                if retain_local and count < 2:
                    raise RuntimeError("missing local neighbor during router change")
                if count > 2 and (forbid_cross or index not in LINK or count > 3):
                    raise RuntimeError("unexpected authenticated neighbor count")
                if counts[index] != count:
                    since = None
                counts[index] = count
                last[index] = time.monotonic()
            now = time.monotonic()
            if now - checked < 0.5:
                continue
            if now - checked > 1.5:
                since = None
            checked = now
            matched = tcp_matches(hosts, addresses, expected, forbid_cross, retain_local)
            if counts != target or now - min(last) > 5 or not matched:
                since = None
                continue
            row["checks"] += 1
            if since is None:
                since = now
            if now - since >= hold:
                row.update(converged_ms=round((since - started) * 1000), stable_ms=round((now - since) * 1000),
                           local_edges=len(LOCAL) // 2, cross_edges=int(linked), passed=True)
                print(f"{event}: {counts}, {len(expected) // 2} TCP links, stable {row['stable_ms']} ms", flush=True)
                return
        raise TimeoutError(f"{event} failed to converge, last degrees {counts}")

    with Fleet(binary, root, hosts, LINK) as fleet:
        start, stop = fleet.start, fleet.stop
        started = time.monotonic()
        for index in HOSTS:
            start(index)
        measure("no_contacts", False, started)
        if not local_only:
            # Only the two endpoints restart to change their explicit contacts.
            # The four ordinary hosts remain up from the initial control onward.
            started = time.monotonic()
            stop(2)
            start(2, linked=True)
            measure("left_only", False, started, ONE_SIDED_HOLD)
            started = time.monotonic()
            stop(2)
            start(2)
            stop(5)
            start(5, linked=True)
            measure("right_only", False, started, ONE_SIDED_HOLD)
            started = time.monotonic()
            stop(2)
            start(2, linked=True)
            measure("paired", True, started)
            # No process restart for the partition or recovery.
            started = time.monotonic()
            forward(router, False)
            measure("partition", False, started)
            started = time.monotonic()
            forward(router, True)
            measure("restored", True, started)
    fleet.verify_identities()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--local-only", action="store_true", help="control phase only")
    args = parser.parse_args()
    require_isolation()
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    binary = args.binary.absolute()
    modules = ("participant.py", "participant_graph_lab.py", "participant_lab.py", "netns_lab.py")
    report = {"version": 1, "worker_sha256": digest(binary), "script_sha256": digest(Path(__file__)),
              "module_sha256": {name: digest(Path(__file__).with_name(name)) for name in modules},
              "local_only": args.local_only, "hold_s": HOLD, "timeout_s": TIMEOUT,
              "one_sided_hold_s": ONE_SIDED_HOLD,
              "phases": [], "passed": False}
    with args.output.open("x", encoding="utf-8") as output:
        try:
            with sites() as (router, hosts), tempfile.TemporaryDirectory() as root:
                exercise(binary, Path(root), router, hosts, report["phases"], args.local_only)
            report["passed"] = report["worker_sha256"] == digest(binary)
        finally:
            json.dump(report, output, separators=(",", ":"))
            output.write("\n")
    if not report["passed"]:
        raise SystemExit("worker changed during test")


if __name__ == "__main__":
    main()
