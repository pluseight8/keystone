#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Export aggregate evidence from one supervised run; preserve the supervisor's status code."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import day_run


def counters(record, fields):
    return {key: value for key in fields if type(value := record.get(key)) in (int, float)
            and math.isfinite(value) and value >= 0}


def utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("unqualified observation time")
    return parsed.astimezone(timezone.utc).isoformat()


def public_status(directory, expected):
    receipt, code = day_run.status(directory)
    state = receipt["status"]
    output = {"status": state}
    if state == "starting":
        return output, code
    output["planned_seconds"] = day_run.number(receipt, "planned_seconds", 1)
    if output["planned_seconds"] > day_run.MAX_SECONDS:
        raise ValueError("unrecognized duration")
    if receipt.get("binary_sha256") != expected:
        raise ValueError("receipt does not identify the expected binary")
    output["binary_sha256"] = expected
    files = receipt.get("fixture_sha256", {})
    if set(files) == set(day_run.FIXTURE_FILES) and all(re.fullmatch("[0-9a-f]{64}", v) for v in files.values()):
        output["fixture_manifest_sha256"] = hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
        ).hexdigest()
    for field in ("started_at_utc", "finished_at_utc", "last_heartbeat_utc", "reconciled_at_utc"):
        if field in receipt:
            output[field] = utc(receipt[field])
    output.update(counters(receipt, ("exit_code", "fixture_exit_code")))
    if state == "interrupted" and receipt.get("reason") == "boot changed":
        output["interruption"] = "boot_changed"
    if "elapsed_seconds" in receipt:
        output["controller_elapsed_seconds"] = day_run.number(receipt, "elapsed_seconds", integer=False)
    if state == "completed":
        result = receipt["result"]  # status() has checked it against mixed.json.
        workload = result["soak"]
        output["verified_workload"] = counters(workload, (
            "seconds", "sets", "idle_intervals", "tcp_echoes", "udp_ipv4_echoes", "udp_ipv6_echoes",
            "udp_ipv4_timeouts", "udp_ipv6_timeouts", "observed_epoch_steps", "transit_policy_cycles",
            "peak_neighbors", "peak_worker_rss_kib", "peak_worker_fds", "peak_worker_threads",
            "peak_worker_sockets", "peak_scheduler_bytes", "worker_samples", "worker_cpu_ms",
            "sampled_knp_overhead_bytes", "sampled_knp_path_maintenance_bytes", "https_bytes",
            "relay_failovers", "worker_restarts", "induced_loss_periods", "recovered_loss_periods",
            "last_underlay_recovery_ms", "max_underlay_recovery_ms", "host_suspended_seconds",
        ))
        output["verified_workload"].update(counters(result, (
            "plain_outer_service_packets", "underlay_capture_packets", "capture_dropped_packets",
        )))
        output["service_observations"] = counters(result["service_observations"], (
            "tcp", "udp", "dns", "doh", "https", "https-bulk",
        ))
    elif (directory / "mixed.status.json").is_file():
        # A reboot may leave an empty or torn progress file next to a durable
        # nonzero receipt. Preserve that failure without claiming any progress.
        try:
            sample = day_run.read_json(directory / "mixed.status.json")
            if day_run.number(sample, "planned_seconds", 1) != receipt["planned_seconds"]:
                raise ValueError("checkpoint duration mismatch")
            sampled_at = utc(sample["last_sample_at_utc"])
        except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            if state not in ("interrupted", "failed") or not code:
                raise
            output["checkpoint"] = "unreadable"
            return output, code
        output["last_workload_sample"] = counters(sample, (
            "elapsed_seconds", "observed_epoch_steps", "outer_loss_periods", "recovered_loss_periods",
            "transit_policy_cycles", "relay_failovers", "worker_restarts", "peak_rss_kib",
            "peak_worker_fds", "peak_worker_sockets", "worker_cpu_ms", "host_suspended_seconds",
        ))
        output["last_workload_sample"]["at_utc"] = sampled_at
    return output, code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="existing private run directory")
    parser.add_argument("--binary-sha256", required=True, help="expected digest from the build receipt")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{64}", args.binary_sha256):
        parser.error("supply the lowercase SHA-256 digest")
    try:
        snapshot, status = public_status(args.output, args.binary_sha256)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        sys.exit("Unable to validate this run for publication.")
    print(json.dumps(snapshot, indent=2))
    sys.exit(status)
