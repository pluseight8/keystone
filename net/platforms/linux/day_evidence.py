#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Cross-check one terminal mixed run and export only digests and aggregate measurements."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

from day_run import FIXTURE_FILES, STALL, decode_record, number, read_json
from public_day_status import public_status


def require(condition):
    if not condition:
        raise ValueError("inconsistent evidence")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def journal(directory, name, hashes):
    checksum = hashlib.sha256()
    with (directory / f"mixed.{name}.jsonl").open("rb") as stream:
        while line := stream.readline(16385):
            require(len(line) <= 16384 and line.endswith(b"\n"))
            checksum.update(line)
            yield decode_record(line)
    hashes[name] = checksum.hexdigest()


def loss_windows(events, receipt):
    # Independent faults may overlap. Each must still have its own matching
    # completion, and the number of completed pairs must match the receipt.
    pairs = {
        "induced_loss_periods": ("outer_loss_started", "outer_loss_cleared"),
        "transit_policy_cycles": ("relay_metered", "relay_unmetered"),
        "relay_failovers": ("relay_failovers_started", "relay_failovers_verified"),
        "worker_restarts": ("worker_restarts_started", "worker_restarts_verified"),
    }
    starts = {begin: field for field, (begin, _) in pairs.items()}
    ends = {end: field for field, (_, end) in pairs.items()}
    counts = Counter()
    windows = []
    opened = {}
    previous = 0
    for event in events:
        now = number(event, "monotonic_ns", previous)
        previous = now
        kind = event["event"]
        if kind in starts:
            field = starts[kind]
            require(field not in opened)
            opened[field] = now
        else:
            require(kind in ends)
            field = ends[kind]
            require(field in opened and opened[field] < now)
            began = opened.pop(field)
            counts[field] += 1
            require(counts[field] <= number(receipt, field))
            if field == "induced_loss_periods":
                windows.append((began, now))
    require(not opened and all(counts[field] == number(receipt, field) for field in pairs))
    return windows


def udp_report(rows, errors, windows, receipt):
    require(len(rows) == receipt["sets"])
    require(sum(number(r, "bytes", 1) for r in rows) == receipt["https_bytes"])
    failed = Counter()
    for error in errors:
        key = (number(error, "sequence", 1), error["family"])
        failed[key] += 1
        require(failed[key] == number(error, "attempt", 1))
    previous = 0
    for row in rows:
        udp6 = number(row, "udp_verified_monotonic_ns", previous)
        # Older fixtures recorded only the first (IPv6) completion clock.
        udp4 = (number(row, "udp_ipv4_verified_monotonic_ns", udp6)
                if "udp_ipv4_verified_monotonic_ns" in row else udp6)
        previous = number(row, "set_verified_monotonic_ns", udp4)
    result = {}
    for family, prefix in (("ipv4", "udp_ipv4"), ("ipv6", "udp")):
        durations, retries = [], []
        clock = prefix + "_verified_monotonic_ns"
        known = clock in rows[0]
        overlap = 0
        for seq, row in enumerate(rows, 1):
            require((clock in row) == known)
            elapsed = number(row, prefix + "_ms_including_retries", integer=False)
            attempts = number(row, prefix + "_timeouts")
            require(failed.pop((seq, family), 0) == attempts)
            durations.append(elapsed)
            retries.append(attempts)
            if attempts and known:
                end = row[clock]
                start = end - round(elapsed * 1_000_000)
                overlap += any(start < cleared and end > began for began, cleared in windows)
        require(sum(retries) == receipt[f"udp_{family}_timeouts"])
        durations.sort()
        result[family] = {
            "retried_sets": sum(n > 0 for n in retries),
            "retried_sets_overlapping_loss": overlap if known else None,
            "max_attempt_failures": max(retries),
            "median_ms": round(statistics.median(durations), 3),
            "p99_ms": durations[(len(rows) * 99 - 1) // 100],
        }
    require(not failed)
    return result


def windows(values):
    # Compare equal windows of observed samples. This is descriptive, not a leak detector.
    count = len(values["rss_kib"])
    size = min(60, count // 2)
    if not size:
        return None
    return {"samples": count, "samples_per_window": size,
            "first_median": {k: statistics.median(v[:size]) for k, v in values.items()},
            "last_median": {k: statistics.median(v[-size:]) for k, v in values.items()}}


def resources(samples, planned, receipt):
    peaks = {"rss_kib": "peak_rss_kib", "fds": "peak_worker_fds",
             "threads": "peak_worker_threads", "sockets": "peak_worker_sockets"}
    values = {k: [] for k in peaks}
    cumulative = dict.fromkeys((*peaks.values(), "worker_cpu_ms", "peak_scheduler_bytes",
                                "observed_epoch_steps", "worker_restarts",
                                "sampled_knp_overhead_bytes", "sampled_knp_path_maintenance_bytes"), 0)
    previous = count = longest_gap = 0
    after_restart = None
    for sample in samples:
        require(number(sample, "planned_seconds") == planned)
        now = number(sample, "monotonic_ns", previous + 1)
        if count:
            longest_gap = max(longest_gap, now - previous)
            require(longest_gap <= STALL * 1_000_000_000)
        previous = now
        # A status snapshot is written at worker observations 1, 6, 11, ...
        require(number(sample, "worker_samples") == 5 * count + 1)
        for field in cumulative:
            value = number(sample, field, cumulative[field])
            final = "peak_worker_rss_kib" if field == "peak_rss_kib" else field
            require(value <= number(receipt, final))
            cumulative[field] = value
        queued = sum(number(sample["scheduler_queue_bytes"], k) for k in ("control", "own", "transit"))
        require(queued <= cumulative["peak_scheduler_bytes"])
        if after_restart is None and 0 < cumulative["worker_restarts"] == receipt["worker_restarts"]:
            after_restart = count
        count += 1
        if "worker" in sample:
            for field, peak in peaks.items():
                value = number(sample["worker"], field)
                require(value <= cumulative[peak])
                values[field].append(value)
    require(count > 0 and count == (number(receipt, "worker_samples", 1) + 4) // 5)
    require(len(values["rss_kib"]) in (0, count))
    result = windows(values)
    if result:
        result["longest_sample_gap_ms"] = round(longest_gap / 1_000_000, 3)
    if result and after_restart is not None:
        result["after_last_verified_restart"] = windows(
            {k: v[after_restart:] for k, v in values.items()})
    return result


def report(directory, expected):
    require(re.fullmatch("[0-9a-f]{64}", expected))
    result, status = public_status(directory, expected)
    if status:
        return result, status
    manifest = read_json(directory / "lifecycle.json")["fixture_sha256"]
    require(digest(directory / "keystone-node") == expected)
    require({name: digest(directory / "fixture" / name) for name in FIXTURE_FILES} == manifest)
    hashes = {}
    summary = result["verified_workload"]
    require(summary["sets"] >= 1)
    windows = loss_windows(journal(directory, "events", hashes), summary)
    result["udp_including_retries"] = udp_report(
        list(journal(directory, "transactions", hashes)),
        journal(directory, "udp-errors", hashes), windows, summary)
    result["worker_windows"] = resources(journal(directory, "samples", hashes),
                                         result["planned_seconds"], summary)
    result["journal_sha256"] = hashes
    return result, 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary-sha256", required=True)
    args = parser.parse_args()
    try:
        evidence, code = report(args.output, args.binary_sha256)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        sys.exit("Unable to validate this run and its journals.")
    print(json.dumps(evidence, indent=2))
    sys.exit(code)
