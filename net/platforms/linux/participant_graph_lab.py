#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify local KNP graph convergence with eight independent real workers.

unshare -Urn python3 -B net/platforms/linux/participant_graph_lab.py --binary PATH --output NEW.json

The private bridge has no uplink. Each vertex gets its own namespace and
disposable identity. Only anonymous counts, timings and build hashes leave it.
"""

import argparse
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import participant
from participant_lab import inside, network


HOSTS = 8
HOLD = 10
PHASE_TIMEOUT = 125
POLL = 0.1
NS_GET_USERNS = 0xB701  # Linux nsfs.h, _IO(0xb7, 1)


def require_isolation():
    """Require a private network owned by our single-ID user namespace."""
    for kind in ("uid", "gid"):
        mapping = Path(f"/proc/self/{kind}_map").read_text().split()
        if len(mapping) != 3 or mapping[0] != "0" or mapping[2] != "1":
            raise RuntimeError("run in a private user namespace with unshare -Urn")
    net = os.open("/proc/self/ns/net", os.O_RDONLY)
    try:
        owner = fcntl.ioctl(net, NS_GET_USERNS)
        try:
            if not os.path.samefile(owner, "/proc/self/ns/user"):
                raise RuntimeError("network belongs to another user namespace")
        finally:
            os.close(owner)
    finally:
        os.close(net)
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("expected a fresh network namespace")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def host_addresses(hosts):
    """Map Linux /proc TCP address words to anonymous fixture indices."""
    addresses = {}
    for index, ns in enumerate(hosts):
        with inside(ns):
            if {name for _, name in socket.if_nameindex()} != {"lo", "eth0"}:
                raise RuntimeError("unexpected test interface")
            for family in ("-4", "-6"):
                if subprocess.check_output(["ip", family, "route", "show", "default"]).strip():
                    raise RuntimeError("unexpected test route")
            info = subprocess.check_output(["ip", "-j", "-4", "address", "show", "dev", "eth0"])
            [address] = json.loads(info)[0]["addr_info"]
            addresses[int.from_bytes(socket.inet_aton(address["local"]), sys.byteorder)] = index
    if len(addresses) != len(hosts):
        raise RuntimeError("expected distinct fixture addresses")
    return addresses


def expected_graph(root, count):
    # In NodeId order, each host keeps its nearest two on either side and
    # the farthest host(s). Seven hosts form a complete graph, eight do not.
    ids = [participant._registered(root / f"host{i}")["node"] for i in range(count)]
    if len(set(ids)) != count:
        raise RuntimeError("expected distinct test identities")
    order = sorted(range(count), key=ids.__getitem__)
    offsets = {1, -1, 2, -2, count // 2, -(count // 2)}
    return {(host, order[(pos + delta) % count])
            for pos, host in enumerate(order) for delta in offsets}


def graph_matches(hosts, addresses, expected):
    # Only the disposable join workers have TCP connections in these namespaces.
    # Check both directions of every edge, including absence of duplicate links.
    observed = []
    for index, ns in enumerate(hosts):
        with inside(ns):
            rows = Path("/proc/thread-self/net/tcp").read_text().splitlines()[1:]
        for row in rows:
            _, local, remote, state, *_ = row.split()
            if state == "01":  # TCP_ESTABLISHED
                if addresses.get(int(local.split(":")[0], 16)) != index:
                    return False
                peer = addresses.get(int(remote.split(":")[0], 16))
                observed.append((index, peer))
    return len(observed) == len(expected) and set(observed) == expected


def exercise(binary, root, hosts, pool, phases):
    addresses = host_addresses(hosts)
    active = {}
    counts = [-1] * HOSTS
    lock = threading.Lock()
    revision = 0

    def start(index):
        stop = threading.Event()

        def deliver(_state, count):
            nonlocal revision
            with lock:
                counts[index] = count
                revision += 1

        def task():
            with inside(hosts[index]):
                participant.run(binary, root / f"host{index}", None, stop, deliver)

        active[index] = stop, pool.submit(task)

    def measure(event, degree, started):
        size = len(active)
        history = []
        row = {"event": event, "hosts": size, "expected_degree": degree,
               "changes_ms_degrees": history, "first_all_expected_ms": None,
               "converged_ms": None, "stable_ms": 0, "graph_checks": 0,
               "graph_mismatches": 0, "passed": False}
        phases.append(row)
        since = graph = None
        last_revision = -1
        checked = 0
        while time.monotonic() - started < PHASE_TIMEOUT:
            for _, future in active.values():
                if future.done():
                    future.result()
                    raise RuntimeError("participant stopped unexpectedly")
            with lock:
                current, version = counts[:size], revision
            now = time.monotonic()
            elapsed = round((now - started) * 1000)
            if version != last_revision:
                history.append([elapsed, current])
                last_revision = version
                # Even a transition back to the same degree breaks the hold.
                since = None
            if current == [degree] * size:
                if graph is None:
                    row["first_all_expected_ms"] = elapsed
                    graph = expected_graph(root, size)
                if now - checked >= 1:
                    if now - checked > 2.5:
                        since = None
                    matched = graph_matches(hosts[:size], addresses, graph)
                    checked = time.monotonic()
                    row["graph_checks"] += 1
                    with lock:
                        unchanged = revision == version
                    if not matched or not unchanged:
                        row["graph_mismatches"] += int(not matched)
                        since = None
                    elif since is None:
                        since = checked
                    elif now - since >= HOLD:
                        row.update(converged_ms=round((since - started) * 1000),
                                   stable_ms=round((checked - since) * 1000),
                                   edges=len(graph) // 2, passed=True)
                        break
            time.sleep(POLL)
        row["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        row["peak_degree"] = max((max(values) for _, values in history), default=-1)
        if row["passed"]:
            print(f"{event} converged in {row['converged_ms']} ms and held for "
                  f"{row['stable_ms']} ms", flush=True)
        else:
            print(f"{event} did not converge within {PHASE_TIMEOUT} s", flush=True)

    try:
        started = time.monotonic()
        for index in range(HOSTS):
            start(index)
        measure("cold", 5, started)
        last = HOSTS - 1
        original = participant._registered(root / f"host{last}")
        started = time.monotonic()
        stop, future = active.pop(last)
        stop.set()
        future.result(timeout=12)
        counts[last] = -1
        measure("leave", 6, started)
        started = time.monotonic()
        start(last)
        measure("return", 5, started)
        return original == participant._registered(root / f"host{last}")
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
    modules = ("participant.py", "participant_lab.py", "netns_lab.py")
    result = {
        "version": 1, "worker_sha256": digest(binary), "script_sha256": digest(Path(__file__)),
        "module_sha256": {name: digest(Path(__file__).with_name(name)) for name in modules},
        "tokio_threads": 2, "hold_required_s": HOLD, "timeout_per_phase_s": PHASE_TIMEOUT,
        "sampling_interval_ms": round(POLL * 1000), "worker_heartbeat_ms": 2000,
        "events": "Milliseconds from start or stop request. -1 precedes the first status.",
        "graph_check": "Every established TCP link on the isolated hosts must match the "
                       "expected neighbors in NodeId order, in both directions.",
        "phases": [], "passed": False,
    }
    try:
        output = args.output.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("choose a new output file")
    with output:
        try:
            with (network(HOSTS) as hosts, tempfile.TemporaryDirectory() as work,
                  ThreadPoolExecutor(max_workers=HOSTS) as pool):
                result["same_enrollment_on_return"] = exercise(
                    binary, Path(work), hosts, pool, result["phases"])
            result["passed"] = (digest(binary) == result["worker_sha256"]
                                and result["same_enrollment_on_return"]
                                and all(row["passed"] for row in result["phases"]))
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("graph acceptance failed")


if __name__ == "__main__":
    main()
