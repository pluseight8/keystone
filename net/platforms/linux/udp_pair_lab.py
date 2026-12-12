#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare UDP probe order during two-second outages on the private KNP underlay."""

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import full_ip_lab as lab
import udp_diagnostic_lab as diagnostic


ORDERS = ("ipv6", "ipv4", "paired")
CASES = ("before", *ORDERS, *reversed(ORDERS), "after")
HOSTS = {"ipv4": lab.SERVICE4, "ipv6": lab.SERVICE6}


def probe(family, sequence, barrier=None):
    log = io.StringIO()
    if barrier is not None:
        barrier.wait(timeout=3)
    start = time.monotonic_ns()
    verified, _, failures = lab.retry_udp(HOSTS[family], log, start / 1e9, sequence)
    errors = [json.loads(line) for line in log.getvalue().splitlines()]
    if len(errors) != failures or any(row["error"] != "TimeoutError" for row in errors):
        raise RuntimeError("unexpected error during UDP probe")
    return {"start": start, "verified": verified, "timeouts": failures}


def application(work):
    with ThreadPoolExecutor(max_workers=2) as pool:
        (work / "pair-ready").touch()
        for i, case in enumerate(CASES):
            lab.wait_signal(work, f"pair-start-{i}")
            if case in HOSTS:
                second = "ipv4" if case == "ipv6" else "ipv6"
                result = {family: probe(family, i) for family in (case, second)}
            else:
                barrier = threading.Barrier(2)
                pending = {family: pool.submit(probe, family, i, barrier) for family in HOSTS}
                result = {family: task.result() for family, task in pending.items()}
            lab.publish(work / f"pair-result-{i}", result)


def summarize(case, result, start, removing, restored):
    def milliseconds(timestamp):
        return round((timestamp - start) / 1e6, 3)

    fault = case in ORDERS
    row = {"case": case, "loss_ms": milliseconds(removing) if fault else 0}
    for family in HOSTS:
        item = result[family]
        began, verified = item["start"], item["verified"]
        overlaps = fault and case in (family, "paired")
        if not start <= began <= verified:
            raise RuntimeError("inconsistent monotonic probe times")
        if overlaps:
            if not (began + 750_000_000 <= removing and verified >= restored and item["timeouts"]):
                raise RuntimeError("first attempt did not span a full timeout under loss")
        elif fault:
            if began < max(restored, result[case]["verified"]):
                raise RuntimeError("sequential control started before recovery")
        elif item["timeouts"]:
            raise RuntimeError("timeout without induced loss")
        row[family] = {"start_ms": milliseconds(began), "verified_ms": milliseconds(verified),
                       "timeouts": item["timeouts"]}
    if case not in HOSTS and abs(result["ipv4"]["start"] - result["ipv6"]["start"]) > 100_000_000:
        raise RuntimeError("paired starts separated by over 100 ms")
    return row


def supervise(work, _gateway):
    lab.wait_signal(work, "pair-ready")
    rows = []
    for i, case in enumerate(CASES):
        fault = case in ORDERS
        if fault:
            lab.run("tc", "qdisc", "replace", "dev", "under0", "root", "netem", "loss", "100%")
        start = time.monotonic_ns()
        try:
            (work / f"pair-start-{i}").touch()
            if fault:
                time.sleep(2)
        finally:
            removing = time.monotonic_ns()
            if fault:
                lab.run("tc", "qdisc", "del", "dev", "under0", "root")
        restored = time.monotonic_ns()
        name = f"pair-result-{i}"
        lab.wait_signal(work, name, 65)
        result = json.loads((work / name).read_text())
        rows.append(summarize(case, result, start, removing, restored))
    return rows


def run_diagnostic(script, app, supervisor, description=__doc__, configure_transport=None):
    if not __debug__:
        raise RuntimeError("the private fixture requires Python assertions")
    # As in udp_clock_recovery, substitute only this process's diagnostic
    # callbacks. Keep the qualification workload and its CLI unchanged.
    lab.SCRIPT = Path(script).resolve()
    diagnostic.application, diagnostic.supervise = app, supervisor
    if "--app" in sys.argv:
        return lab.main()
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--binary", type=Path, required=True)
    if configure_transport:
        parser.add_argument("--transport", choices=("tls", "quic"), default="tls",
                            help="offer only this transport on both hops (default: tls)")
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.isolated:
        os.execvp("unshare", ["unshare", "-Urnpf", "--kill-child", "--mount-proc",
                              sys.executable, script, "--isolated", *sys.argv[1:]])
    worker = args.binary.resolve(strict=True)
    digest = hashlib.sha256(worker.read_bytes()).hexdigest()
    options = {}
    if configure_transport:
        configure_transport(args.transport)
        options["contact_transport"] = args.transport
    sys.argv = [script, "--isolated", "--binary", str(worker), "--udp-diagnose"]
    with contextlib.redirect_stdout(io.StringIO()) as output:
        lab.main()
    summary = json.loads(output.getvalue())
    if hashlib.sha256(worker.read_bytes()).hexdigest() != digest:
        raise RuntimeError("worker changed during trial")
    print(json.dumps({"worker_sha256": digest, **options, **{key: summary[key] for key in (
        "underlay_capture_packets", "capture_dropped_packets", "plain_outer_service_packets", "udp_diagnosis"
    )}}, indent=2))


def main():
    run_diagnostic(__file__, application, supervise)


if __name__ == "__main__":
    main()
