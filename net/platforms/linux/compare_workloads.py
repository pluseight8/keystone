#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Alternate two local tun_lab executables on the same isolated packet workload."""
import argparse
import hashlib
import json
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def trial(binary, tls, impaired):
    fixture = Path(__file__).with_name("netns_lab.py")
    args = [sys.executable, fixture, "--binary", binary, "--benchmark"]
    if tls:
        args.append("--tls")
    if impaired:
        args.append("--netem")
    begin = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    run = subprocess.run(args, text=True, capture_output=True, timeout=60, check=True)
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    samples = [json.loads(line) for line in run.stdout.splitlines() if line.startswith('{"samples":')]
    if len(samples) != 1 or samples[0]["samples"] != 64:
        raise ValueError("fixture must produce one complete application measurement")
    return dict(**samples[0], fixture_wall_s=round(time.monotonic() - start, 4),
                fixture_cpu_s=round(end.ru_utime + end.ru_stime - begin.ru_utime - begin.ru_stime, 4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=4, choices=range(2, 17))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    binaries = {"before": args.before.resolve(), "after": args.after.resolve()}
    result = {"sha256": {label: digest(path) for label, path in binaries.items()},
              "kernel": platform.release(), "fixture_sha256": digest(Path(__file__).with_name("netns_lab.py")),
              "trials": [], "complete": False}
    # Reserve the result filename before starting to avoid replacing an earlier measurement.
    with args.output.open("x") as out:
        json.dump(result, out)
    for pair in range(args.pairs):
        for tls, impaired in ((True, False), (False, True)):
            for label in (("after", "before") if pair % 2 else ("before", "after")):
                sample = trial(binaries[label], tls, impaired)
                result["trials"].append(dict(pair=pair + 1, build=label, tls=tls, impaired=impaired, **sample))
                args.output.write_text(json.dumps(result, indent=2) + "\n")
    result["complete"] = True
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
