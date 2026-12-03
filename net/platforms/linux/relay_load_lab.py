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


def trial(binary, mode, profile, seed, seconds, rate, hops):
    with network_pair(profile, seed) as peer, contextlib.ExitStack() as stack:
        probe = stack.enter_context(participant([binary, "probe", mode, str(seconds), str(rate), str(hops)]))
        pins = read_marker(probe, "PINS")
        with inside(peer):
            server = stack.enter_context(participant([binary, "serve", mode]))
        server.stdin.write(pins)
        server.stdin.flush()
        response, _ = probe.communicate(read_marker(server, "READY"), timeout=seconds + 35)
        if probe.returncode:
            raise RuntimeError(f"relay workload exit {probe.returncode}")
        data = json.loads(response)
        for flow in [data["own"], *data["transit"]]:
            assert 0 <= flow["verified"] <= flow["attempted"] <= flow["offered"]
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
    p.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    if not (1 <= args.seconds <= 90 and 0 <= args.seed < 2**32 - 1
            and all(0 <= rate <= 500 for rate in args.rates)):
        p.error("trial outside fixture bounds")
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
                        row.update(trial(binary, mode, profile, args.seed, args.seconds, rate, args.hops))
                    except (RuntimeError, TimeoutError, subprocess.SubprocessError, ValueError) as error:
                        # A subprocess exception can include a temporary participant pin.
                        row["error"] = type(error).__name__
                        failed = True
                    out.write(json.dumps(row) + "\n")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
