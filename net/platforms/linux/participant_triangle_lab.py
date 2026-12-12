#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Three private three-host LANs, three pinned pairs, one participant down at a time.

unshare -Urn python3 -B net/platforms/linux/participant_triangle_lab.py --binary PATH --output NEW.json

This measures adjacency only. No application traffic, transit or exit service.
"""

import argparse
import itertools
import json
import os
import resource
import tempfile
import time
from pathlib import Path

from participant_graph_lab import digest, host_addresses, require_isolation
from participant_sites_lab import Fleet, HOLD, TIMEOUT, sites, tcp_endpoints


HOSTS = range(9)
LINKS = {(0, 3), (4, 6), (1, 7)}
PEERS = dict(LINKS | {(j, i) for i, j in LINKS})
GRAPH = LINKS | {(i, j) for i, j in itertools.combinations(HOSTS, 2) if i // 3 == j // 3}
PERIOD = 0.5
MAX_GAP = 1.5
FRESH = 5


def limits():
    # Bound this process and its own children only, respecting lower inherited limits.
    def cap(key, ceiling):
        soft, _ = resource.getrlimit(key)
        value = ceiling if soft == resource.RLIM_INFINITY else min(soft, ceiling)
        resource.setrlimit(key, (value, value))
        return value

    cpus = sorted(os.sched_getaffinity(0))[:2]
    os.sched_setaffinity(0, cpus)
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    return dict(cpu_affinity_size=len(cpus), tokio_threads_per_worker=2, max_workers=len(HOSTS),
                per_process_address_space_bytes=cap(resource.RLIMIT_AS, 1 << 30),
                per_process_open_files=cap(resource.RLIMIT_NOFILE, 128),
                core_dump_bytes=cap(resource.RLIMIT_CORE, 0))


def sample_workers(active, peaks):
    # Direct join processes only. RSS sums can include shared pages more than once.
    total = 0
    for proc in active.values():
        if proc.poll() is not None:
            raise RuntimeError("unexpected participant exit")
        rows = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        rss = int(next(row.split()[1] for row in rows if row.startswith("VmRSS:")))
        total += rss
        peaks["one_rss_kib"] = max(peaks["one_rss_kib"], rss)
    peaks["sum_rss_kib"] = max(peaks["sum_rss_kib"], total)


def connected(vertices, edges):
    reached = {min(vertices)}
    while True:
        previous = len(reached)
        for i, j in edges:
            if i in vertices and j in vertices and (i in reached or j in reached):
                reached.update((i, j))
        if len(reached) == previous:
            return reached == vertices


def snapshot(hosts, addresses):
    ends = tcp_endpoints(hosts, addresses)
    observed = set(ends)
    paired = set()
    for i, src, j, dst in observed:
        if (min(i, j), max(i, j)) not in GRAPH:
            raise RuntimeError("unexpected TCP adjacency")
        if i < j and (j, dst, i, src) in observed:
            paired.add((i, src, j, dst))
    return paired, len(ends)


def degrees(active, edges):
    return [sum(i in edge for edge in edges) if i in active else None for i in HOSTS]


def measure(fleet, addresses, report, event, changed, started, previous):
    active = set(fleet.active)
    survivors = active - {changed}
    retained = {end for end in previous if changed not in (end[0], end[2])}
    expected = {(i, j) for i, j in GRAPH if i in active and j in active}
    target = degrees(active, expected)
    required = degrees(survivors, {(i, j) for i, j in expected if i in survivors and j in survivors})
    counts, last = [None] * len(HOSTS), [0.0] * len(HOSTS)
    row = dict(event=event, participant=changed, hosts=len(active), expected_degree=target,
               retained_links=len(retained), snapshots=0, connected_snapshots=0, passed=False)
    report["phases"].append(row)
    since = checked = None
    due = started
    while time.monotonic() - started < TIMEOUT:
        for i, count in fleet.updates(min(0.25, max(0, due - time.monotonic()))):
            if count > 2 + int(i in PEERS):
                raise RuntimeError("unexpected neighbor count")
            if changed is not None and i in survivors and count < required[i]:
                raise RuntimeError("missing retained neighbor")
            if count != counts[i]:
                since = None
            counts[i], last[i] = count, time.monotonic()
        if time.monotonic() < due:
            continue
        paired, ends = snapshot(fleet.hosts, addresses)
        edges = {(i, j) for i, _, j, _ in paired}
        sample_workers(fleet.active, report["peak_join_processes"])
        now = time.monotonic()
        if now - started >= TIMEOUT:
            break
        if not retained.issubset(paired) or (changed is not None and not connected(survivors, edges)):
            raise RuntimeError("surviving participants lost their original connected graph")
        row["snapshots"] += 1
        joined = connected(active, edges)
        row["connected_snapshots"] += int(joined)
        if checked is not None and now - checked > MAX_GAP:
            since = None
        checked, due = now, now + PERIOD
        # An incomplete pair or a parallel socket cannot satisfy the hold.
        if (not joined or edges != expected or ends != 2 * len(paired) or len(paired) != len(edges)
                or counts != degrees(active, edges) or now - min(last[i] for i in active) > FRESH):
            since = None
            continue
        if since is None:
            since, checks = now, 0
        checks += 1
        if now - since >= HOLD:
            row.update(converged_ms=round((since-started)*1000), stable_ms=round((now-since)*1000),
                       stable_checks=checks, observed_degree=counts, tcp_ends=ends, edges=sorted(edges),
                       cross_edges=len(edges & LINKS), passed=True)
            print(event, changed, "links", len(edges), "stable_ms", row["stable_ms"], flush=True)
            return paired
    raise TimeoutError(f"{event} failed to converge, last degrees {counts}")


def exercise(binary, root, report):
    with sites(3) as (_, hosts), Fleet(binary, root, hosts, PEERS) as fleet:
        addresses = host_addresses(hosts)
        started = time.monotonic()
        for i in HOSTS:
            fleet.start(i, linked=i in PEERS)
        previous = measure(fleet, addresses, report, "cold", None, started, set())
        for i in sorted(PEERS):
            started = time.monotonic()
            fleet.stop(i)
            previous = measure(fleet, addresses, report, "leave", i, started, previous)
            started = time.monotonic()
            fleet.start(i, linked=True)
            previous = measure(fleet, addresses, report, "return", i, started, previous)
    fleet.verify_identities()
    report["all_identities_preserved"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    require_isolation()
    os.umask(0o077)
    binary = args.binary.absolute()
    modules = ("participant.py", "participant_graph_lab.py", "participant_sites_lab.py",
               "participant_lab.py", "netns_lab.py")
    report = dict(version=1, worker_sha256=digest(binary), script_sha256=digest(Path(__file__)),
                  module_sha256={name: digest(Path(__file__).with_name(name)) for name in modules},
                  limits=limits(), peak_join_processes=dict(one_rss_kib=0, sum_rss_kib=0),
                  sites=[list(range(i, i + 3)) for i in (0, 3, 6)], mutual_pairs=sorted(LINKS),
                  hold_s=HOLD, phase_timeout_s=TIMEOUT, sample_interval_s=PERIOD,
                  max_hold_gap_s=MAX_GAP, max_counter_age_s=FRESH, phases=[], passed=False)
    started = time.monotonic()
    with args.output.open("x", encoding="utf-8") as output:
        try:
            with tempfile.TemporaryDirectory(dir=args.output.parent) as root:
                exercise(binary, Path(root).absolute(), report)
            report["passed"] = report["worker_sha256"] == digest(binary)
        finally:
            report["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            json.dump(report, output, separators=(",", ":"))
            output.write("\n")
    if not report["passed"]:
        raise SystemExit("worker changed during test")


if __name__ == "__main__":
    main()
