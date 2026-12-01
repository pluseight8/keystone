#!/usr/bin/env python3
"""Run the isolated mixed workload and persist a timestamped progress receipt."""

import argparse
import hashlib
import json
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from full_ip_lab import publish


def timestamp():
    return datetime.now(UTC).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=86400)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 86400:
        parser.error("--seconds must be 1..86400")
    out = args.output.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    result = out / "mixed.json"
    lifecycle = out / "lifecycle.json"
    if lifecycle.exists():
        parser.error("use an unused output directory for each run")
    binary = args.binary.resolve(strict=True)
    started = time.monotonic()
    record = {
        "status": "running",
        "started_at_utc": timestamp(),
        "planned_seconds": args.seconds,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    }
    publish(lifecycle, record)
    log = (out / "mixed.log").open("w", buffering=1)
    args_run = [
        sys.executable,
        Path(__file__).with_name("full_ip_lab.py").resolve(),
        "--binary",
        binary,
        "--soak",
        str(args.seconds),
        "--soak-only",
        "--result",
        result,
    ]
    with (
        log,
        subprocess.Popen(
            args_run, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        ) as child,
    ):
        interrupted = False

        def stop(_signal, _frame):
            nonlocal interrupted
            interrupted = True
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        code = child.wait()
    summary = json.loads(result.read_text()) if code == 0 and result.is_file() else {}
    record.update(
        status="interrupted" if interrupted else "completed" if summary else "failed",
        finished_at_utc=timestamp(),
        elapsed_seconds=round(time.monotonic() - started, 3),
        fixture_exit_code=code,
    )
    if summary:
        record["result"] = summary
    publish(lifecycle, record)
    return code


if __name__ == "__main__":
    sys.exit(main())
