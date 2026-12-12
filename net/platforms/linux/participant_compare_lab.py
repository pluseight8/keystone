#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare old, new and mixed local KNP graphs on the same disposable identities.

unshare -Urn python3 -B participant_compare_lab.py --baseline OLD --candidate NEW --output NEW.json
"""

import argparse
import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import participant
import participant_graph_lab as graph


def transmitted(hosts):
    """Sum interface TX including control traffic on the isolated virtual LAN."""
    packets = total = 0
    for ns in hosts:
        with graph.inside(ns):
            lines = Path("/proc/thread-self/net/dev").read_text().splitlines()
        [tx] = [row.split()[9:11] for row in lines if row.split()[:1] == ["eth0:"]]
        total += int(tx[0])
        packets += int(tx[1])
    return packets, total


def trial(name, binaries, states, root):
    # With complete views, the two rules would both wait on three wraparound
    # edges if the lower four ranks never tried the reverse direction.
    upgraded = {"mixed": 4, "candidate": graph.HOSTS, "baseline": 0}[name]
    chosen = set(states[:upgraded])
    run_worker = participant.run

    def select_worker(baseline, state, *args, **kwargs):
        binary = binaries["candidate"] if state in chosen else baseline
        return run_worker(binary, state, *args, **kwargs)

    phases = []
    # Route each launch to a real worker. Reuse the full live TCP graph test,
    # including hold, departure, restart and cleanup, unchanged for all runs.
    with (graph.network(graph.HOSTS) as hosts, ThreadPoolExecutor(graph.HOSTS) as pool,
          patch.object(participant, "run", select_worker)):
        before_packets, before_bytes = transmitted(hosts)
        start = time.monotonic()
        same = graph.exercise(binaries["baseline"], root, hosts, pool, phases)
        duration = time.monotonic() - start
        packets, total = transmitted(hosts)
    return {
        "build": name, "candidate_lowest_ranks": upgraded, "phases": phases,
        "same_enrollment_on_return": same, "total_ms": round(duration * 1000),
        "tx_packets": packets - before_packets, "tx_bytes": total - before_bytes,
        "passed": same and len(phases) == 3 and all(p["passed"] for p in phases),
    }


def compare(binaries, root, result):
    hosts = [root / f"host{i}" for i in range(graph.HOSTS)]
    for state in hosts:
        participant._enroll(binaries["baseline"], state, None, None, None)
    records = {state: participant._registered(state) for state in hosts}
    ordered = sorted(hosts, key=lambda state: records[state]["node"])
    result["departing_rank_zero_based"] = ordered.index(hosts[-1])
    for name in ("mixed", "candidate", "baseline"):
        print(name, flush=True)
        row = trial(name, binaries, ordered, root)
        result["runs"].append(row)
        if any(participant._registered(state) != records[state] for state in hosts):
            raise RuntimeError("participant registration changed")
        print(f"TX {row['tx_packets']} packets, {row['tx_bytes']} bytes "
              f"in {row['total_ms']} ms", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        graph.require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    binaries = {"baseline": args.baseline.absolute(), "candidate": args.candidate.absolute()}
    if not all(p.is_file() and os.access(p, os.X_OK) for p in binaries.values()):
        parser.error("provide two executable Linux workers with join support")
    modules = [Path(__file__), Path(graph.__file__), Path(participant.__file__)]
    modules.extend(modules[1].with_name(name) for name in ("participant_lab.py", "netns_lab.py"))
    files = {**binaries, **{p.name: p for p in modules}}
    hashes = {key: graph.digest(path) for key, path in files.items()}
    if hashes["baseline"] == hashes["candidate"]:
        parser.error("provide distinct builds")
    result = {
        "version": 1, "sha256": hashes, "tokio_threads": 2, "hold_required_s": graph.HOLD,
        "timeout_per_phase_s": graph.PHASE_TIMEOUT, "sampling_interval_ms": round(graph.POLL * 1000),
        "runs": [], "passed": False,
    }
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    try:
        output = args.output.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("choose a new output file")
    with output:
        try:
            with tempfile.TemporaryDirectory() as work:
                compare(binaries, Path(work), result)
            result["passed"] = (all(row["passed"] for row in result["runs"])
                                and all(graph.digest(p) == hashes[k] for k, p in files.items()))
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("graph comparison failed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError,
            participant.IdentityError, participant.WorkerError) as error:
        raise SystemExit(f"graph comparison failed ({type(error).__name__})") from None
