#!/usr/bin/env python3
"""One relay shares its shaped exit link between own traffic and two transit clients."""

import argparse
import contextlib
import hashlib
import json
import os
import selectors
import subprocess
import sys
from pathlib import Path

from netns_lab import inside, run
from transport_lab import bounded_memory, network_pair


def read_marker(child, name):
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        if not selector.select(10):
            raise TimeoutError("fixture startup timed out")
        fields = child.stdout.readline().split()
        if not fields or fields[0] != name:
            raise RuntimeError("participant failed to start")
        return " ".join(fields[1:]) + "\n"


@contextlib.contextmanager
def participant(cmd):
    with subprocess.Popen(cmd, env={**os.environ, "MALLOC_ARENA_MAX": "2"}, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, preexec_fn=bounded_memory) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)


def validate_inflight(data, seconds, rate, inflight):
    if data.get("transit_inflight") != inflight:
        raise ValueError("missing or mismatched transit inflight limit")
    if inflight is None:
        return
    if not isinstance(data.get("transit"), list) or len(data["transit"]) != 2:
        raise ValueError("expected two transit clients")
    fields = ("offered", "attempted", "verified", "by_due_plus_150ms", "inflight_limit",
              "peak_inflight", "skipped_at_capacity", "skipped_after_end", "timed_out",
              "request_failed", "payload_bytes", "returned_bytes_in_window")
    for index, flow in enumerate([data.get("own"), *data["transit"]]):
        if not isinstance(flow, dict) or any(
                type(flow.get(k)) is not int or flow[k] < 0 for k in fields):
            raise ValueError("missing or invalid flow counter")
        limit = inflight if index else 96
        payload = 768 if index else 96
        offered = seconds * (rate if index else 50)
        attempted, peak = flow["attempted"], flow["peak_inflight"]
        delivered, remainder = divmod(flow["returned_bytes_in_window"], payload)
        if (flow["offered"] != offered or flow["payload_bytes"] != payload
                or flow["inflight_limit"] != limit or peak > min(limit, attempted)
                or bool(peak) != bool(attempted) or (flow["skipped_at_capacity"] and peak != limit)
                or attempted + flow["skipped_at_capacity"] + flow["skipped_after_end"] != offered
                or flow["verified"] + flow["timed_out"] + flow["request_failed"] != attempted
                or flow["by_due_plus_150ms"] > flow["verified"]
                or remainder or delivered > flow["verified"]):
            raise ValueError("inconsistent per-origin inflight or delivery counts")


def trial(binary, mode, profile, seed, seconds, rate, hops, transit_cap=None, schedule=None, inflight=None):
    with network_pair(profile, seed) as peer, contextlib.ExitStack() as stack:
        command = [binary, "probe", mode, str(seconds), str(rate), str(hops)]
        if transit_cap is not None:
            command.append(str(transit_cap))
        if schedule is not None:
            command.extend(["--transit-schedule", schedule])
        if inflight is not None:
            command.extend(["--transit-inflight", str(inflight)])
        probe = stack.enter_context(participant(command))
        pins = read_marker(probe, "PINS")
        with inside(peer):
            server = stack.enter_context(participant([binary, "serve", mode]))
        server.stdin.write(pins)
        server.stdin.flush()
        response, _ = probe.communicate(read_marker(server, "READY"), timeout=seconds + 35)
        if probe.returncode:
            raise RuntimeError(f"relay workload exit {probe.returncode}")
        data = json.loads(response)
        validate_inflight(data, seconds, rate, inflight)
        # Older binaries have no budget or deadline fields. Never attribute
        # an explicit cap to one of those measurements.
        reported_cap = data.get("transit_cap_Bps")
        if transit_cap is not None and reported_cap != transit_cap:
            raise ValueError("missing or mismatched transit cap")
        if reported_cap is not None and not 0 < data.get("transit_effective_Bps", 0) <= reported_cap:
            raise ValueError("invalid effective transit budget")
        if data.get("transit_schedule") != schedule:
            raise ValueError("missing or mismatched transit schedule")
        if schedule is not None:
            for client in data["transit"]:
                gaps = client.get("launch_gaps_below_half_period", -1)
                skipped = client.get("skipped_at_capacity", -1), client.get("skipped_after_end", -1)
                if (client["offered"] != rate * seconds or min(skipped) < 0
                        or client["attempted"] + sum(skipped) != client["offered"]
                        or not 0 <= gaps <= max(0, client["attempted"] - 1)
                        or (schedule == "paced" and gaps)):
                    raise ValueError("invalid synthetic transit launch counts")
        for flow in [data["own"], *data["transit"]]:
            if not 0 <= flow["verified"] <= flow["attempted"] <= flow["offered"]:
                raise ValueError("invalid delivery counts")
            if reported_cap is not None and not 0 <= flow.get("by_due_plus_150ms", -1) <= flow["verified"]:
                raise ValueError("invalid deadline count")
        a, b = [flow["returned_bytes_in_window"] for flow in data["transit"]]
        data["transit_fairness"] = round((a + b)**2 / (2 * (a*a + b*b)), 5) if a + b else None
        return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--seconds", type=int, default=15)
    p.add_argument("--hops", type=int, choices=(1, 2), default=1)
    p.add_argument("--seed", type=int, default=311)
    p.add_argument("--profiles", nargs="+", choices=("clean", "rate-only", "burst"), default=["rate-only"])
    p.add_argument("--modes", nargs="+", choices=("quic", "tls"), default=["tls", "quic"])
    p.add_argument("--rates", nargs="+", type=int, default=[0, 120, 300])
    p.add_argument("--transit-bytes-per-sec", type=int,
                   help="shared relay ceiling before the own-load reduction (default: policy setting)")
    p.add_argument("--transit-schedule", choices=("aligned", "staggered", "paced"),
                   help="observe aligned clients, offset the second, or also limit catch-up bursts")
    p.add_argument("--transit-inflight", type=int, choices=(32, 64, 96),
                   help="maximum outstanding requests per transit client, own limit stays at 96")
    p.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    if not (1 <= args.seconds <= 90 and 0 <= args.seed < 2**32 - 1
            and all(0 <= rate <= 500 for rate in args.rates)):
        p.error("trial outside fixture bounds")
    if args.transit_bytes_per_sec is not None and not 0 < args.transit_bytes_per_sec < 2**64:
        p.error("transit ceiling must be a positive unsigned 64-bit byte rate")
    if not args.isolated:
        os.execvp("unshare", ["unshare", "-Urnpf", "--kill-child", "--mount-proc",
                              sys.executable, __file__, "--isolated", *sys.argv[1:]])
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    binary = args.binary.resolve(strict=True)
    with binary.open("rb") as exe:
        digest = hashlib.file_digest(exe, "sha256").hexdigest()
    failed = False
    with args.output.open("x", buffering=1) as out:
        for profile in args.profiles:
            for mode in args.modes:
                for rate in args.rates:
                    row = {"binary_sha256": digest, "profile": profile, "mode": mode, "hops": args.hops,
                           "seed": args.seed, "seconds": args.seconds, "rate_per_transit_client": rate}
                    try:
                        row.update(trial(binary, mode, profile, args.seed, args.seconds, rate, args.hops,
                                         args.transit_bytes_per_sec, args.transit_schedule, args.transit_inflight))
                    except (RuntimeError, TimeoutError, subprocess.SubprocessError, ValueError) as error:
                        # A subprocess exception can include a temporary participant pin.
                        row["error"] = type(error).__name__
                        failed = True
                    out.write(json.dumps(row) + "\n")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
