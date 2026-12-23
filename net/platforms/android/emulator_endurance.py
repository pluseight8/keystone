# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Measure the Android VPN process while a separate app exercises the private exit."""

import argparse
import ipaddress
import json
from pathlib import Path
import re
import statistics
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from idle_counters import unique_fields


INTERVAL = 120
INTERVALS = (INTERVAL, 300, 600)
STEPS = [f"STEP {protocol}-{family}" for family in ("v4", "v6")
         for protocol in ("dns", "udp", "tcp", "https")] + ["STEP doh", "STEP ca-scope"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def process_sample(guest, page_size):
    pid = guest.shell("pidof", guest.app).strip()
    require(re.fullmatch("[1-9][0-9]{0,8}", pid), "Expected one Android VPN process")
    # Android's shell may read stat on AOSP guests. Do not request root or
    # change procfs policy on images that restrict this information.
    raw = guest.shell("cat", f"/proc/{pid}/stat").strip()
    name, end, record = raw.rpartition(") ")
    fields = record.split()
    require(end and name.startswith(pid + " (") and len(fields) >= 22 and fields[0] not in ("X", "Z"),
            "Invalid Android process sample")
    # The suffix starts at field 3. Linux stat uses clock ticks for CPU
    # and start time, bytes for virtual size and pages for resident size.
    user, system, threads, start, virtual, pages = (int(fields[i - 3]) for i in (14, 15, 20, 22, 23, 24))
    require(user >= 0 and system >= 0 and min(threads, start, pages) > 0 and virtual >= pages * page_size,
            "Missing Android resource counters")
    return (pid, start), dict(cpu_ticks=user + system, threads=threads, rss_kib=pages * page_size // 1024,
                              virtual_kib=virtual // 1024)


def check_suite(rows):
    error = "Incomplete Android application suite"
    require(len(rows) == 21 and rows[:-1:2] == STEPS and rows[-5:] == [
        "STEP doh", "DoH A and AAAA with server certificate verification", "STEP ca-scope",
        "Rejected test certificate outside its explicit name scope", "PASS suite",
    ], error)
    # A repeated IPv4 download cannot stand in for a missing IPv6 result.
    for offset, target in ((0, "11.77.0.10"), (8, "2001:4860:fe::10")):
        host = rows[offset + 1].removeprefix("DNS ")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise RuntimeError(error) from None
        require(ip == ipaddress.ip_address(target)
                and rows[offset + 1:offset + 8:2] == [
                    f"DNS {host}", f"UDP {host}", f"TCP held 5 seconds {host}", f"HTTPS 2 MiB SHA-256 {host}",
                ], error)


def suite_receipt(records):
    """Decode one terminal log record. Partial, duplicate or mixed reports fail."""
    prefix = "SUITE/1 "
    error = "Invalid Android suite receipt"
    require(len(records) == 1 and records[0].startswith(prefix) and len(records[0]) <= 3000, error)
    try:
        rows = json.loads(records[0][len(prefix):])
    except (ValueError, RecursionError):
        raise RuntimeError(error) from None
    require(isinstance(rows, list) and 1 <= len(rows) <= 21
            and all(isinstance(s, str) and s and s.isascii() and s.isprintable() for s in rows)
            and not any(s.startswith(("PASS ", "FAIL ", "NO CONNECTION")) for s in rows[:-1]), error)
    if rows[-1] == "PASS suite":
        check_suite(rows)
    else:
        # Preserve the failing step and exception type for the private
        # controller. A failed attempt never satisfies check_suite().
        require(re.fullmatch(r"FAIL [A-Za-z0-9_.$]+", rows[-1]), error)
    return rows


def measure(guest, fixture, minutes, interval=INTERVAL):
    """Run to an absolute deadline. Missed intervals and restarted processes fail the trial."""
    require(interval in INTERVALS and 2 <= minutes <= 1440 and minutes * 60 % interval == 0,
            "Duration must contain a whole number of Android endurance intervals")
    pages = int(guest.shell("getconf", "PAGESIZE"))
    ticks = int(guest.shell("getconf", "CLK_TCK"))
    require(pages in (4096, 16384, 65536) and ticks > 0, "Unexpected Android kernel units")
    identity, initial = process_sample(guest, pages)
    previous_cpu = initial["cpu_ticks"]
    samples = []
    started = time.monotonic()
    for target in range(0, minutes * 60 + 1, interval):
        deadline = started + target
        while (delay := deadline - time.monotonic()) > 0:
            time.sleep(delay)
        elapsed = time.monotonic() - started
        require(0 <= elapsed - target < 30, "Android endurance interval missed")
        require(guest.tunnel_routes() == (True, True), "Android lost a default VPN route")
        check_suite(guest.probe("suite", "PASS suite", timeout=interval - 30))
        current, sample = process_sample(guest, pages)
        require(current == identity and sample["cpu_ticks"] >= previous_cpu,
                "Android VPN process changed or CPU counters reset")
        previous_cpu = sample["cpu_ticks"]
        require(guest.tunnel_routes() == (True, True) and len(fixture.direct_connections) == len(fixture.direct_bytes) == 1,
                "Unexpected routing or direct traffic during Android endurance run")
        finished = time.monotonic() - started
        require(finished - target < interval, "Android endurance suite overran its interval")
        samples.append(dict(start_ms=int(elapsed * 1000), end_ms=int(finished * 1000), **sample))
        print(f"Android endurance {target}s · {len(samples)} verified suites", flush=True)
    return dict(duration_seconds=minutes * 60, interval_seconds=interval, page_bytes=pages,
                ticks_per_second=ticks, initial=initial, samples=samples, verified_https_mib=4 * len(samples))


def summarize(report):
    """Validate a finished receipt before writing or publishing counters."""
    fields = {"duration_seconds", "interval_seconds", "page_bytes", "ticks_per_second", "verified_https_mib",
              "webview", "android_api", "package", "apk_sha256", "probe_sha256", "worker_sha256", "initial", "samples"}
    require(isinstance(report, dict) and set(report) == fields, "Unexpected Android endurance fields")
    require(report["webview"] in ("passed", "excluded"), "Missing Android WebView coverage")
    require(report["package"] in ("org.keystone.net", "org.keystone.net.preview"), "Unexpected package")
    for item in ("apk_sha256", "probe_sha256", "worker_sha256"):
        require(isinstance(report[item], str) and re.fullmatch("[0-9a-f]{64}", report[item]), "Missing digest")
    for item in ("duration_seconds", "interval_seconds", "page_bytes", "ticks_per_second", "verified_https_mib",
                 "android_api"):
        require(type(report[item]) is int and report[item] > 0, "Missing Android measurement metadata")
    duration = report["duration_seconds"]
    interval = report["interval_seconds"]
    rows = report["samples"]
    require(interval in INTERVALS and duration <= 86400 and duration % interval == 0
            and 29 <= report["android_api"] <= 100 and report["page_bytes"] in (4096, 16384, 65536)
            and report["ticks_per_second"] <= 1_000_000
            and isinstance(rows, list) and len(rows) == 1 + duration // interval
            and report["verified_https_mib"] == 4 * len(rows), "Incomplete Android endurance result")
    counters = {"cpu_ticks", "threads", "rss_kib", "virtual_kib"}
    previous = 0
    for i, row in enumerate([report["initial"], *rows]):
        keys = counters if i == 0 else counters | {"start_ms", "end_ms"}
        require(isinstance(row, dict) and set(row) == keys and all(type(n) is int for n in row.values())
                and previous <= row["cpu_ticks"] < 2**63 and 0 < row["threads"] < 2**31
                and 2**54 > row["virtual_kib"] >= row["rss_kib"] > 0,
                "Invalid Android resource sample")
        if i:
            target = (i - 1) * interval * 1000
            require(target <= row["start_ms"] < target + 30_000
                    and row["start_ms"] < row["end_ms"] < target + interval * 1000,
                    "Invalid Android endurance cadence")
        previous = row["cpu_ticks"]
    window = min(10, len(rows) // 2)
    rss = [s["rss_kib"] for s in rows]
    return dict(webview=report["webview"], interval_seconds=interval, suites=len(rows),
                verified_https_mib=report["verified_https_mib"],
                elapsed_ms=rows[-1]["end_ms"], cpu_seconds=(previous - report["initial"]["cpu_ticks"]) /
                report["ticks_per_second"], peak_threads=max(s["threads"] for s in rows),
                peak_rss_kib=max(rss), window=window, first_median_rss_kib=statistics.median(rss[:window]),
                last_median_rss_kib=statistics.median(rss[-window:]))


def read_report(path):
    return json.loads(path.read_text(), object_pairs_hook=unique_fields)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    print(json.dumps(summarize(read_report(parser.parse_args().receipt)), indent=2))
