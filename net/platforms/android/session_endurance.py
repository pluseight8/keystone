#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Sustain the Android native policy test over Linux TUNs and replay its process counters."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from session_lab import TRANSITIONS, require, verify


ROLES = ("client", "exit")
COUNTERS = ("cpu_ns", "rss_kib", "threads", "open_fds")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def sample(proc, binary):
    root = Path("/proc") / str(proc.pid)
    require(proc.poll() is None and (root / "exe").samefile(binary), "Native test process changed")
    # Linux process clocks include all worker threads. Preserve nanoseconds,
    # since a short exchange may consume less than one scheduler tick.
    clock = ctypes.c_int()
    getclock = ctypes.CDLL(None).clock_getcpuclockid
    getclock.argtypes = (ctypes.c_int, ctypes.POINTER(ctypes.c_int))
    require(getclock(proc.pid, ctypes.byref(clock)) == 0, "Process CPU clock unavailable")
    cpu = time.clock_gettime_ns(clock.value)
    # Walk the process mappings rather than inferring a lifetime high-water
    # mark from the approximate counters in /proc/PID/status.
    rss, = re.findall(rb"^Rss:\s+([0-9]+) kB$", (root / "smaps_rollup").read_bytes(), re.M)
    threads, = re.findall(rb"^Threads:\s+([0-9]+)$", (root / "status").read_bytes(), re.M)
    return [cpu, int(rss), int(threads), len(list((root / "fd").iterdir()))]


def plan(cycles, period):
    require(type(period) is int and 5 <= period <= 45 and type(cycles) is int and cycles > 0,
            "Use whole cycles and a 5–45 second period")
    intervals = cycles * len(TRANSITIONS)
    require(intervals * period <= 86400, "Limit the test to 24 hours")
    return intervals + 1  # include the first exchange and the full-duration endpoint


def summarize(record):
    require(type(record) is dict and set(record) == {
                "format", "binary_sha256", "tls_family", "cycles", "period_seconds",
                "transitions", "columns", "process_columns", "samples", "clean_shutdown"}
            and record["format"] == "android-policy-tun/2" and record["clean_shutdown"] is True
            and type(record["binary_sha256"]) is str
            and re.fullmatch("[0-9a-f]{64}", record["binary_sha256"])
            and type(record["tls_family"]) is int and record["tls_family"] in (4, 6)
            and record["transitions"] == [[mode, next(iter(limits), None), result]
                                          for mode, limits, result in TRANSITIONS]
            and record["columns"] == ["start_ms", "end_ms", *ROLES]
            and record["process_columns"] == list(COUNTERS),
            "Unexpected native policy trial")
    period = record["period_seconds"]
    rows = record["samples"]
    require(type(rows) is list and len(rows) == plan(record["cycles"], period), "Missing exchanges")
    for i, row in enumerate(rows):
        require(type(row) is list and len(row) == 4 and type(row[0]) is int and type(row[1]) is int
                and i * period * 1000 <= row[0] <= row[1] < (i + 1) * period * 1000,
                "Missed or overran a scheduled Android policy exchange")
    result = dict(binary_sha256=record["binary_sha256"], tls_family=record["tls_family"],
                  elapsed_ms=rows[-1][1], exchanges=len(rows), cycles=record["cycles"],
                  period_seconds=period, verified_bytes=len(rows) * 2 * 2 * 2 * 8192,
                  peak_exchange_ms=max(row[1] - row[0] for row in rows))
    window = min(10, len(rows) // 2)
    for column, role in enumerate(ROLES, 2):
        values = [row[column] for row in rows]
        require(all(type(v) is list and len(v) == len(COUNTERS)
                    and all(type(n) is int and n > 0 for n in v) for v in values),
                "Invalid process counters")
        require(all(a[0] < b[0] for a, b in zip(values, values[1:])), "Process CPU did not advance")
        stats = dict(cpu_seconds=(values[-1][0] - values[0][0]) / 1e9, window=window)
        for name, sequence in zip(COUNTERS[1:], list(zip(*values))[1:]):
            stats[name] = dict(first_median=statistics.median(sequence[:window]),
                               last_median=statistics.median(sequence[-window:]), peak=max(sequence))
        result[role] = stats
    return result


def exercise(binary, outer, cycles, period):
    count = plan(cycles, period)
    expected = digest(binary)
    rows = []

    def schedule(transitions, workers):
        require(set(workers) == set(ROLES), "Missing client or exit")
        start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        for i in range(count):
            due = i * period * 1_000_000_000
            time.sleep(max(0, (start + due - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 1e9))
            before = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - start
            require(due <= before < due + period * 1_000_000_000, "Missed session interval")
            yield transitions[i % len(transitions)]
            counters = [sample(workers[role], binary) for role in ROLES]
            after = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - start
            require(after < due + period * 1_000_000_000, "Session exchange exceeded its interval")
            rows.append([before // 1_000_000, after // 1_000_000, *counters])
            if i % len(transitions) == 0:
                print(f"TLS v{outer} · {len(rows)} exchanges verified at {i * period}s", flush=True)

    verify(binary, outer, schedule=schedule)
    require(digest(binary) == expected, "Native test executable changed")
    return dict(format="android-policy-tun/2", binary_sha256=expected, tls_family=outer,
                cycles=cycles, period_seconds=period,
                transitions=[[m, next(iter(limits), None), result] for m, limits, result in TRANSITIONS],
                columns=["start_ms", "end_ms", *ROLES], process_columns=list(COUNTERS),
                samples=rows, clean_shutdown=True)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate evidence key")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="action", required=True)
    run = modes.add_parser("run")
    run.add_argument("--test-binary", required=True, type=Path)
    run.add_argument("--tls-family", required=True, type=int, choices=(4, 6))
    run.add_argument("--cycles", required=True, type=int)
    run.add_argument("--period-seconds", required=True, type=int)
    run.add_argument("--output", required=True, type=Path)
    modes.add_parser("check").add_argument("file", type=Path)
    args = parser.parse_args()
    if args.action == "check":
        require(args.file.stat().st_size <= 8 * 1024 * 1024, "Unexpected evidence size")
        summary = summarize(json.loads(args.file.read_bytes(), object_pairs_hook=unique))
    else:
        require(os.getpid() == 1 and os.geteuid() == 0 and os.environ.get("KNP_OUTER_NETNS")
                and os.readlink("/proc/self/ns/net") != os.environ["KNP_OUTER_NETNS"],
                "Run in the isolated check_session.sh namespace")
        require(not args.output.exists() and not args.output.is_symlink(), "Choose a fresh evidence file")
        with tempfile.TemporaryFile(dir=args.output.parent):
            pass
        record = exercise(args.test_binary.resolve(strict=True), args.tls_family, args.cycles, args.period_seconds)
        summary = summarize(record)
        with args.output.open("x") as stream:
            json.dump(record, stream, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
    print(json.dumps(summary, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
