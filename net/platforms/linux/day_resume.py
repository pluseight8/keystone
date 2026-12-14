#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify complete mixed transactions after sampled suspend-counter increases.

Read two private journals against an existing public day_evidence receipt.
Intervals use active monotonic time from a sample, never an inferred wake time.
"""

import argparse
from bisect import bisect_left
import json
from pathlib import Path
import sys

from day_evidence import digest, journal, require
from day_run import MAX_SECONDS, STALL, TEARDOWN, number, read_json


TOLERANCE_MS = 2  # full_ip_lab rounds two separately read clock differences to milliseconds.
MAX_DETAILS = 32
NS = 1_000_000_000


def suspended_ms(row):
    value = number(row, "host_suspended_seconds", integer=False) * 1000
    require(abs(value - round(value)) < 0.0001)
    return round(value)


def transactions(rows, workload):
    count = number(workload, "sets", 1)
    require(count <= (MAX_SECONDS + 9) // 10)
    for field in ("tcp_echoes", "udp_ipv4_echoes", "udp_ipv6_echoes"):
        require(number(workload, field) == count)
    ends, retries = [], []
    first = previous = total = 0
    for row in rows:
        require(len(ends) < count)
        udp6 = number(row, "udp_verified_monotonic_ns", previous + 1)
        if not ends:
            first = udp6
        udp4 = number(row, "udp_ipv4_verified_monotonic_ns", udp6 + 1)
        previous = number(row, "set_verified_monotonic_ns", udp4 + 1)
        ends.append(previous)
        retries.append((number(row, "udp_ipv4_timeouts"), number(row, "udp_timeouts")))
        total += number(row, "bytes", 1)
    require(len(ends) == count and total == number(workload, "https_bytes"))
    require(sum(v4 for v4, _ in retries) == number(workload, "udp_ipv4_timeouts"))
    require(sum(v6 for _, v6 in retries) == number(workload, "udp_ipv6_timeouts"))
    return first, ends, retries


def increases(rows, planned, workload, first, last, limit):
    """Close each interval at the last sample before another detected increase."""
    expected = (number(workload, "worker_samples", 1) + 4) // 5
    final = suspended_ms(workload)
    pending = None
    previous = peak = baseline = count = 0
    for sample in rows:
        require(count < expected and number(sample, "worker_samples") == 5 * count + 1)
        require(number(sample, "planned_seconds") == planned)
        now = number(sample, "monotonic_ns", previous + 1)
        first, last = min(first, now), max(last, now)
        require(last - first <= limit)
        require(not previous or now - previous <= STALL * NS)
        value = suspended_ms(sample)
        require(peak - TOLERANCE_MS <= value <= final + TOLERANCE_MS)
        if value > baseline + TOLERANCE_MS:
            if pending:
                yield (*pending, previous)
            pending = (value - baseline, now)
            baseline = value
        peak = max(peak, value)
        previous = now
        count += 1
    require(count == expected)
    tail = final > baseline + TOLERANCE_MS
    if pending:
        yield (*pending, previous if tail else None)
    if tail:
        # A terminal counter alone supplies no sample from which to time a set.
        yield (final - baseline, None, None)


def report(directory, receipt):
    public = read_json(receipt)
    require(public["status"] == "completed")
    require(number(public, "exit_code") == number(public, "fixture_exit_code") == 0)
    workload = public["verified_workload"]
    planned = number(public, "planned_seconds", 1)
    duration = number(workload, "seconds", planned, integer=False)
    elapsed = number(public, "controller_elapsed_seconds", planned, integer=False)
    require(planned <= MAX_SECONDS and duration <= min(planned + TEARDOWN, elapsed + 0.01))
    hashes = {}
    first, ends, retries = transactions(journal(directory, "transactions", hashes), workload)
    # Both processes use the same monotonic clock within the supervised run.
    limit = round((elapsed + 0.01) * NS)
    observed = total = 0
    details = []
    longest = None
    rows = journal(directory, "samples", hashes)
    for delta, sample, cutoff in increases(rows, planned, workload, first, ends[-1], limit):
        total += 1
        detail = {"counter_increase_ms": delta, "result": "unobserved"}
        # app_soak runs sets serially. Only the set AFTER a completion at or
        # beyond the sample is guaranteed to have started after that sample.
        index = bisect_left(ends, sample) + 1 if sample is not None else len(ends)
        if index < len(ends) and (cutoff is None or ends[index] <= cutoff):
            elapsed_ms = round((ends[index] - sample) / 1_000_000, 3)
            longest = max(longest or 0, elapsed_ms)
            observed += 1
            detail.update(result="observed", sample_to_complete_set_ms=elapsed_ms,
                          udp_ipv4_timeouts=retries[index][0], udp_ipv6_timeouts=retries[index][1])
        else:
            detail["reason"] = "no_full_set_in_window" if sample is not None else "no_post_sample"
        if len(details) < MAX_DETAILS:
            details.append(detail)
    require(all(public["journal_sha256"][name] == hashes[name] for name in ("samples", "transactions")))
    return {"version": 1, "receipt_sha256": digest(receipt), "journal_sha256": hashes,
            "host_suspended_seconds": workload["host_suspended_seconds"],
            "counter_tolerance_ms": TOLERANCE_MS, "counter_increases": total,
            "observed": observed, "unobserved": total - observed,
            "max_sample_to_complete_set_ms": longest, "details": details,
            "omitted_details": total - len(details)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="existing private run directory")
    parser.add_argument("--receipt", type=Path, required=True, help="completed public day_evidence JSON")
    args = parser.parse_args()
    try:
        print(json.dumps(report(args.output, args.receipt), indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        sys.exit("Unable to validate the completed receipt and its sample and transaction journals.")
