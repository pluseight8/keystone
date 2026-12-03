#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Measure clock discontinuities in disposable worker processes on one private fixture."""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from full_ip_lab import publish, wait_for


def records(path):
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_bytes().splitlines(keepends=True)
            if line.endswith(b"\n")]


def clock_witness(env):
    before = time.time()
    result = subprocess.check_output(
        [sys.executable, "-c", "import time; print(time.time(), time.monotonic())"],
        text=True, env=env)
    utc, monotonic = map(float, result.split())
    return round(utc - before), round(monotonic - time.monotonic(), 2)


def instrumented_roles(worker, library):
    roles = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.joinpath("exe").resolve() != worker:
                continue
            cmd = proc.joinpath("cmdline").read_bytes().split(b"\0")
            maps = proc.joinpath("maps").read_text()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if str(library) in maps:
            roles.append(cmd[1].decode())
    return sorted(roles)


def recovery_result(out, changed, minimum_span):
    from udp_clock_recovery import PATHS

    probes = records(out / "probes.jsonl")
    routes = records(out / "routes.jsonl")
    after = [item for item in probes if item["began_ns"] >= changed]
    before = [item for item in probes if item["ended_ns"] < changed]
    assert len(before) >= 3 and all(all(row[k] == "ok" for k in PATHS) for row in before)
    span = (after[-1]["ended_ns"] - changed) / 1e9 if after else 0
    assert span >= minimum_span, "insufficient measured post-change observation"
    assert len(after) >= 24, "insufficient observations within the measured window"

    def delay(ns):
        return round((ns - changed) / 1e9, 3)

    paths = {}
    for key in PATHS:
        failed = [row for row in after if row[key] != "ok"]
        resumed = [row for row in after if failed and row["began_ns"] > failed[-1]["began_ns"]]
        before_failure = [row for row in after if failed and row["began_ns"] < failed[0]["began_ns"]]
        paths[key] = {"last_verified_before_failure_seconds":
                          delay(before_failure[-1]["ended_ns"]) if before_failure else None,
                      "failed_probes": len(failed), "verified_probes": len(after) - len(failed),
                      "first_failure_seconds": delay(failed[0]["ended_ns"]) if failed else None,
                      "last_failure_seconds": delay(failed[-1]["ended_ns"]) if failed else None,
                      "first_verified_after_last_failure_seconds":
                          delay(resumed[0]["ended_ns"]) if resumed else None}
    old = [row for row in routes if row["monotonic_ns"] < changed][-1]
    stopped = [row for row in routes if row["monotonic_ns"] >= changed and not row["selected"]]
    selected = [row for row in routes if stopped and row["selected"] and
                row["monotonic_ns"] > stopped[-1]["monotonic_ns"]]
    advanced = [row for row in routes if old["announcements"] and row["monotonic_ns"] >= changed
                and row["announcements"]["rx_bytes"] > old["announcements"]["rx_bytes"]]
    day_change = next((row["monotonic_ns"] for row in routes
                       if row["monotonic_ns"] >= changed and row["day"] != old["day"]), None)
    edge_result = None
    if (out / "edge.jsonl").is_file():
        edge = records(out / "edge.jsonl")
        assert any(row["verified"] for row in edge), "edge probe missing a positive control"
        post = [row for row in edge if row["began_ns"] >= changed]
        failed = [row for row in post if not row["verified"]]
        good_after = [row for row in post if row["verified"] and failed and
                      row["began_ns"] > failed[-1]["began_ns"]]
        good_before = [row for row in post if row["verified"] and failed and
                       row["began_ns"] < failed[0]["began_ns"]]
        edge_result = {
            "first_probe_seconds_after_step": delay(edge[0]["began_ns"]),
            "measured_seconds_after_step": delay(post[-1]["ended_ns"]),
            "verified": len(post) - len(failed), "failed": len(failed),
            "verified_after_client_day_change_before_first_failure":
                sum(row["began_ns"] >= day_change for row in good_before) if day_change and failed else None,
            "last_verified_before_failure_seconds": delay(good_before[-1]["ended_ns"]) if good_before else None,
            "first_failed_seconds": delay(failed[0]["ended_ns"]) if failed else None,
            "first_verified_after_last_failure_seconds": delay(good_after[0]["ended_ns"]) if good_after else None,
        }
    receipt = json.loads((out / "mixed.json").read_text())
    return {"pre_step_verified_sets": len(before), "post_step_sets": len(after),
            "measured_seconds_after_step": round(span, 3),
            "first_client_utc_day_change_seconds": delay(day_change) if day_change else None,
            "connected_udp6_edge": edge_result,
            "speaker_utc_day_deltas_gateway_relay_a_b":
                [b - a for a, b in zip(old.get("speaker_days", []), routes[-1].get("speaker_days", []), strict=True)],
            "paths": paths, "min_authenticated_neighbors": min(row["neighbors"] for row in routes),
            "first_path_absent_seconds": delay(stopped[0]["monotonic_ns"]) if stopped else None,
            "first_restored_selection_seconds": delay(selected[0]["monotonic_ns"]) if selected else None,
            "first_announcement_rx_increase_seconds": delay(advanced[0]["monotonic_ns"]) if advanced else None,
            "utc_accounting_days_advanced": routes[-1]["day"] - old["day"],
            "observed_states": sorted({row["state"] for row in routes}),
            "clock_statuses": sorted({row["clock_status"] for row in routes}),
            "final_clock_status": routes[-1]["clock_status"],
            "direct_packets": receipt["plain_outer_service_packets"],
            "capture_drops": receipt["capture_dropped_packets"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--clock-library", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--step", type=int, choices=[-35712, 0, 35712], required=True)
    parser.add_argument("--restore-after", type=int, choices=[30],
                        help="remove the worker UTC offset after 30 active seconds")
    parser.add_argument("--edge-probe", action="store_true", help="sample a single held UDP6 tuple four times a second near the step")
    parser.add_argument("--scope", choices=["all", "client", "speakers"], default="all",
                        help="which private worker processes receive the UTC offset")
    parser.add_argument("--recovery", action="store_true", help="continue all five independent probes past 120 seconds")
    parser.add_argument("--after", type=int, choices=[20, 90], default=20, help="active seconds before the recovery clock step")
    parser.add_argument("--refresh", choices=["relays", "speakers"], help="reapply the same local speaker profile twelve seconds after the step")
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (args.refresh or args.edge_probe) and not args.recovery:
        parser.error("--refresh and --edge-probe require --recovery")
    if args.restore_after and (not args.recovery or not args.step):
        parser.error("--restore-after requires --recovery and a nonzero step")
    if not args.isolated:
        os.execvp("unshare", ["unshare", "-Urnpf", "--kill-child", "--mount-proc",
                              sys.executable, __file__, "--isolated", *sys.argv[1:]])
    worker = args.binary.resolve(strict=True)
    library = args.clock_library.resolve(strict=True)
    out = args.output.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    clock_file = out / "utc-offset"
    clock_file.write_text("+0\n")
    env = {"LD_PRELOAD": str(library), "FAKETIME_TIMESTAMP_FILE": str(clock_file),
           "FAKETIME_CACHE_DURATION": "1", "FAKETIME_DONT_FAKE_MONOTONIC": "1",
           "NO_FAKE_STAT": "1"}
    witness_env = {**os.environ, **env}
    wrapper = out / "test-worker"
    command = ["env", *(f"{k}={v}" for k, v in env.items()), str(worker)]
    roles = {"all": "ip-client|ip-gateway|start", "client": "ip-client", "speakers": "ip-gateway|start"}
    wrapper.write_text(
        '#!/bin/sh\ncase "$1" in\n'
        + roles[args.scope] + ') exec ' + shlex.join(command) + ' "$@" ;;\n'
        + '*) exec ' + shlex.quote(str(worker)) + ' "$@" ;;\nesac\n'
    )
    wrapper.chmod(0o700)
    result = {"worker_sha256": hashlib.sha256(worker.read_bytes()).hexdigest(),
              "clock_library_sha256": hashlib.sha256(library.read_bytes()).hexdigest(),
              "requested_utc_step_seconds": args.step, "worker_clock_scope": args.scope,
              "observation_mode": "independent_probes" if args.recovery else "canonical_mixed_workload"}
    result["intervention"] = "permanent worker UTC offset, clocks continue advancing"
    journal = out / "mixed.transactions.jsonl"
    fixture_name = "udp_clock_recovery.py" if args.recovery else "full_ip_lab.py"
    # Inverted skew leaves the slow client with a still-valid local statement
    # until its original 300-second expiry. Observe beyond that point.
    followup = 345 if args.scope == "speakers" else 145
    duration = args.after + followup if args.recovery else 80
    fixture_args = ["--isolated"] if args.recovery else []
    fixture_env = {**os.environ, "KNP_CLOCK_REPORT_DIR": str(out)}
    if args.edge_probe:
        # A slow client will use its original locally valid statements until
        # their 300-second expiry. Sample that transition in the inverted case.
        fixture_env["KNP_CLOCK_EDGE_AFTER"] = str(285 if args.scope == "speakers" else args.after)
    with (out / "mixed.log").open("w") as log, subprocess.Popen(
        [sys.executable, Path(__file__).with_name(fixture_name), *fixture_args, "--binary", wrapper,
         "--soak", str(duration), "--soak-only", "--result", out / "mixed.json"],
        stdout=log, stderr=subprocess.STDOUT, env=fixture_env,
    ) as fixture:
        try:
            def baseline_ready():
                if fixture.poll() is not None:
                    raise RuntimeError(f"fixture exited before clock step, status {fixture.returncode}")
                if args.recovery:
                    probes = records(out / "probes.jsonl")
                    return len(probes) >= 3 and probes[-1]["elapsed"] >= args.after
                return len(records(journal)) >= 3

            wait_for(baseline_ready, args.after + 70)
            roles = instrumented_roles(worker, library)
            expected = {
                "all": ["ip-client", "ip-gateway", "start", "start"],
                "client": ["ip-client"],
                "speakers": ["ip-gateway", "start", "start"],
            }[args.scope]
            if roles != expected:
                raise RuntimeError(f"unexpected instrumented worker roles {roles}")
            result["instrumented_roles"] = roles
            result["before_clock_witness"] = clock_witness(witness_env)
            if any(abs(value) > 1 for value in result["before_clock_witness"]):
                raise RuntimeError("baseline clock witness failed")
            staging = out / "new-offset"
            staging.write_text(f"{args.step:+d}\n")
            changed = time.monotonic_ns()
            staging.replace(clock_file)
            result["changed_monotonic_ns"] = changed
            time.sleep(2)
            result["after_clock_witness"] = clock_witness(witness_env)
            if abs(result["after_clock_witness"][0] - args.step) > 1 or abs(result["after_clock_witness"][1]) > 1:
                raise RuntimeError("clock witness failed")
            if args.refresh:
                time.sleep(max(0, changed / 1e9 + 12 - time.monotonic()))
                (out / "request-profile-republish").write_text(args.refresh)
                issued = out / "profile-republished.json"
                wait_for(issued.is_file, 10)
                metadata = json.loads(issued.read_text())
                result["same_profile_republished"] = {
                    "roles": metadata["roles"], "seconds_after_step": round((metadata["ended_ns"] - changed) / 1e9, 3)}
            if args.restore_after:
                time.sleep(max(0, changed / 1e9 + args.restore_after - time.monotonic()))
                staging.write_text("+0\n")
                staging.replace(clock_file)
                result["intervention"] = "temporary worker UTC offset, clocks continue advancing"
                result["restored_after_seconds"] = round((time.monotonic_ns() - changed) / 1e9, 3)
                result["restored_clock_witness"] = clock_witness(witness_env)
                if any(abs(value) > 1 for value in result["restored_clock_witness"]):
                    raise RuntimeError("restored clock witness failed")
            result["fixture_exit"] = fixture.wait(followup + 20 if args.recovery else 90)
            if args.recovery:
                if result["fixture_exit"]:
                    raise RuntimeError("recovery fixture failed")
                result["recovery"] = recovery_result(out, changed, followup - 10)
                result["recovery"]["final_clock_offset_seconds"] = clock_witness(witness_env)[0]
                return result["fixture_exit"]
            after = [row for row in records(journal) if row["udp_verified_monotonic_ns"] > changed]
            result["completed_sets_after_step"] = len(after)
            if after:
                result["first_ipv6_reply_after_step_seconds"] = round(
                    (after[0]["udp_verified_monotonic_ns"] - changed) / 1e9, 3)
            errors = records(out / "mixed.udp-errors.jsonl")
            result["ipv6_attempt_errors"] = sum(row["family"] == "ipv6" for row in errors)
            result["ipv4_attempt_errors"] = sum(row["family"] == "ipv4" for row in errors)
        finally:
            if fixture.poll() is None:
                fixture.kill()
                fixture.wait()
            same_worker = hashlib.sha256(worker.read_bytes()).hexdigest() == result["worker_sha256"]
            result["worker_hash_stable"] = same_worker
            publish(out / "clock-result.json", result)
            if not same_worker:
                raise RuntimeError("worker executable changed during the experiment")
    return result["fixture_exit"]


if __name__ == "__main__":
    sys.exit(main())
