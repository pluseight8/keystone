#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify a solo KNP host, independent groups, automatic merges and departure.

unshare -Urn python3 -B net/platforms/linux/participant_merge_lab.py --binary PATH --output NEW.json

Only the two virtual cables between private Ethernet bridges change state.
The six workers keep their interfaces, addresses and listeners throughout.
No application-level coordinator, preconfigured peer or external link is used.
"""

import argparse
import contextlib
import json
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import participant
from netns_lab import inside, make_namespace, run
from participant_graph_lab import (HOLD, PHASE_TIMEOUT, POLL, digest, graph_matches,
                                   host_addresses, require_isolation)


HOSTS = 6
PORT = 45718


@contextlib.contextmanager
def network():
    """Three bridges, one IPv4 subnet. [0] --solo-- [1,2] --span-- [3,4,5]."""
    with contextlib.ExitStack() as stack:
        switch = make_namespace()
        stack.callback(os.close, switch)
        hosts = []
        with inside(switch):
            for name in ("left", "middle", "right"):
                run("ip", "link", "add", name, "type", "bridge", "mcast_snooping", "0")
                run("ip", "link", "set", name, "up")
            for link, a, b in (("solo", "left", "middle"), ("span", "middle", "right")):
                run("ip", "link", "add", link, "type", "veth", "peer", "name", link + "-end")
                run("ip", "link", "set", link, "master", a)
                run("ip", "link", "set", link + "-end", "master", b, "up")
            run("ip", "link", "set", "solo", "up")
            for index in range(HOSTS):
                ns = make_namespace()
                stack.callback(os.close, ns)
                hosts.append(ns)
                port = f"port{index}"
                bridge = "left" if index == 0 else "middle" if index < 3 else "right"
                run("ip", "link", "add", port, "type", "veth", "peer", "name", "eth0")
                run("ip", "link", "set", "eth0", "netns", f"/proc/{os.getpid()}/fd/{ns}")
                run("ip", "link", "set", port, "master", bridge, "up")
                with inside(ns):
                    run("ip", "addr", "add", f"10.77.31.{index + 1}/24", "dev", "eth0")
                    run("ip", "link", "set", "eth0", "up")
                    run("ip", "route", "add", "224.0.0.0/4", "dev", "eth0", "scope", "link")
        yield switch, hosts


def listeners(ns):
    """Keep socket inodes private. Require the TLS listener and both discovery sockets."""
    sockets = set()
    with inside(ns):
        for protocol, state, count in (("tcp", "0A", 1), ("udp", "07", 2)):
            rows = Path("/proc/thread-self/net", protocol).read_text().splitlines()[1:]
            matching = set()
            for line in rows:
                fields = line.split()
                if fields[3] == state and int(fields[1].split(":")[1], 16) == PORT:
                    matching.add(fields[9])
            if len(matching) != count or "0" in matching:
                raise RuntimeError("expected local participant sockets")
            sockets.update(matching)
    return sockets


def exercise(binary, root, switch, hosts, pool, phases):
    addresses = host_addresses(hosts)
    active, identities, sockets = {}, {}, {}
    latest = {}
    revision = 0
    lock = threading.Lock()

    def start(index):
        stop = threading.Event()

        def deliver(state, count):
            nonlocal revision
            with lock:
                latest[index] = (state, count)
                revision += 1

        def task():
            with inside(hosts[index]):
                participant.run(binary, root / f"host{index}", None, stop, deliver)

        active[index] = stop, pool.submit(task)

    def check_hosts():
        for index, (_, future) in active.items():
            if future.done():
                future.result()
                raise RuntimeError("participant stopped unexpectedly")
            saved = participant._registered(root / f"host{index}")
            if not saved or saved["peer"] is not None or saved != identities.setdefault(index, saved):
                raise RuntimeError("unexpected registration or manual contact")
            current = listeners(hosts[index])
            if current != sockets.setdefault(index, current):
                raise RuntimeError("a participant replaced its original sockets")
        if len({record["node"] for record in identities.values()}) != len(identities):
            raise RuntimeError("expected distinct participants")

    def measure(event, groups, started):
        # Up to six members, the local ring selects every other member.
        edges = {(a, b) for group in groups for a in group for b in group if a != b}
        alone = "connecting" if event == "solo" else "reconnecting"
        expected = {i: ("connected" if len(group) > 1 else alone, len(group) - 1)
                    for group in groups for i in group}
        if expected.keys() != active.keys():
            raise RuntimeError("invalid test groups")
        row = {"event": event, "groups": list(map(len, groups)), "expected_edges": len(edges) // 2,
               "graph_checks": 0, "graph_mismatches": 0, "passed": False}
        phases.append(row)
        since = last_check = version = None
        while time.monotonic() - started < PHASE_TIMEOUT:
            for _, future in active.values():
                if future.done():
                    future.result()
                    raise RuntimeError("participant stopped unexpectedly")
            with lock:
                current = {i: latest.get(i) for i in active}
                if revision != version:
                    since = None
                    version = revision
            now = time.monotonic()
            if event == "solo" and current[0] is not None and current != expected:
                raise RuntimeError("a lone participant reported a neighbor")
            if current == expected and (last_check is None or now - last_check >= 1):
                if last_check is not None and now - last_check > 2.5:
                    since = None
                check_hosts()
                matched = graph_matches(hosts, addresses, edges)
                row["graph_checks"] += 1
                row["graph_mismatches"] += int(not matched)
                last_check = time.monotonic()
                with lock:
                    unchanged = version == revision
                if not matched or not unchanged:
                    since = None
                elif since is None:
                    since = last_check
                elif last_check - since >= HOLD:
                    row.update(converged_ms=round((since - started) * 1000),
                               stable_ms=round((last_check - since) * 1000), passed=True)
                    print(f"{event} verified in {row['converged_ms']} ms, held {row['stable_ms']} ms",
                          flush=True)
                    return
            time.sleep(POLL)
        raise TimeoutError(f"{event} did not converge within {PHASE_TIMEOUT} s")

    full = [range(HOSTS)]
    halves = [range(3), range(3, HOSTS)]
    others = range(1, HOSTS)
    try:
        started = time.monotonic()
        start(0)
        measure("solo", [[0]], started)
        started = time.monotonic()
        for index in others:
            start(index)
        measure("independent", halves, started)
        for event, link, state, groups in (
                ("merge", "span", "up", full),
                ("split", "span", "down", halves),
                ("rejoin", "span", "up", full),
                ("isolate_first", "solo", "down", [[0], others]),
                ("restore_first", "solo", "up", full)):
            started = time.monotonic()
            with inside(switch):
                run("ip", "link", "set", link, state)
            measure(event, groups, started)
        started = time.monotonic()
        stop, future = active.pop(0)
        stop.set()
        future.result(timeout=12)
        measure("first_leaves", [others], started)
    finally:
        for stop, _ in active.values():
            stop.set()
        for _, future in active.values():
            future.result(timeout=12)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    binary = args.binary.absolute()
    try:
        require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    if not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error("provide an executable Linux worker with join support")
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    modules = ("participant.py", "participant_graph_lab.py", "netns_lab.py")
    files = {"worker": binary, "participant_merge_lab.py": Path(__file__)}
    files.update({name: Path(__file__).with_name(name) for name in modules})
    hashes = {name: digest(path) for name, path in files.items()}
    result = {"version": 1, "sha256": hashes, "hold_required_s": HOLD,
              "timeout_per_phase_s": PHASE_TIMEOUT, "phases": [], "passed": False}
    try:
        output = args.output.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("choose a new output file")
    with output:
        try:
            with (network() as (switch, hosts), tempfile.TemporaryDirectory() as work,
                  ThreadPoolExecutor(max_workers=HOSTS) as pool):
                exercise(binary, Path(work), switch, hosts, pool, result["phases"])
            result.update(same_listeners=True, same_identities=True, manual_contacts=0,
                          passed=all(digest(path) == hashes[name] for name, path in files.items()))
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("test files changed during the run")


if __name__ == "__main__":
    main()
