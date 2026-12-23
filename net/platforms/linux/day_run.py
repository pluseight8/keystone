#!/usr/bin/env python3
"""Supervise the isolated mixed workload and validate its final acceptance receipt."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = 2
MAX_SECONDS = 72 * 3600
STARTUP = 180
STALL = 60
TEARDOWN = 60
LEASE = 10
RUNNING = 3
STALLED = 4
FIXTURE_FILES = (
    "app_profile.py",
    "cli_lab.py",
    "day_run.py",
    "full_ip_lab.py",
    "internet_fixture.py",
    "ip_client.py",
    "vpn_underlay.py",
    "ip_gateway.py",
    "netns_lab.py",
    "killswitch.nft",
)


def timestamp():
    return datetime.now(UTC).isoformat()


def boot_fingerprint(nonce):
    # Private run-specific value, so receipts do not share a host identifier.
    raw = Path("/proc/sys/kernel/random/boot_id").read_bytes()
    return hashlib.sha256(nonce.encode() + raw).hexdigest()


def read_json(path):
    with path.open("rb") as f:
        data = f.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError(f"{path.name} exceeds receipt size bound")
    return decode_record(data)


def decode_record(data):
    """Apply the same unambiguous JSON rules to receipts and journal records."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate receipt key")
        return obj

    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("nonfinite JSON value")
        return value

    try:
        obj = json.loads(data, object_pairs_hook=unique, parse_float=finite, parse_constant=reject_constant)
    except RecursionError:
        raise ValueError("receipt nesting exceeds decoder limit") from None
    if not isinstance(obj, dict):
        raise TypeError("expected a JSON object")
    return obj


def reject_constant(_value):
    raise ValueError("nonfinite JSON value")


def durable(path, obj):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


def number(obj, field, minimum=0, integer=True):
    v = obj.get(field)
    if (
        (type(v) is not int if integer else type(v) not in (int, float))
        or not math.isfinite(v)
        or v < minimum
    ):
        raise ValueError(f"invalid or missing {field}")
    return v


def validate(summary, planned, elapsed):
    if (
        type(planned) is not int
        or not 1 <= planned <= MAX_SECONDS
        or type(elapsed) not in (int, float)
        or not math.isfinite(elapsed)
    ):
        raise ValueError("invalid controller timing")
    soak = summary["soak"]
    seconds = number(soak, "seconds", planned, integer=False)
    if seconds > planned + TEARDOWN or elapsed < planned or seconds > elapsed + 0.01:
        raise ValueError("inconsistent monotonic workload and controller duration")
    for field in ("started_at_utc", "finished_at_utc"):
        dt = datetime.fromisoformat(soak[field])
        if dt.utcoffset() is None or dt.utcoffset().total_seconds() != 0:
            raise ValueError(f"invalid UTC {field}")
    if (
        summary["status"].get("initial"),
        summary["status"].get("initial_external"),
    ) != ("Connected", "observed"):
        raise ValueError("missing authenticated path and external observation")
    for host in ("v4.knp.test", "v6.knp.test"):
        if number(summary["traffic"][host], "https_bytes") != 2 * 1024 * 1024:
            raise ValueError("missing complete dual-stack HTTPS setup")
    for kind in ("tcp", "udp", "dns", "doh", "https", "https-bulk"):
        number(summary["service_observations"], kind, 1)
    number(summary, "underlay_capture_packets", 1)
    for field in ("plain_outer_service_packets", "capture_dropped_packets"):
        if number(summary, field) != 0:
            raise ValueError(f"non-zero {field}")
    sets = number(soak, "sets", 1)
    for field in ("tcp_echoes", "udp_ipv4_echoes", "udp_ipv6_echoes"):
        if number(soak, field) != sets:
            raise ValueError(f"{field} inconsistent with application transactions")
    for field in (
        "https_bytes",
        "worker_samples",
        "peak_worker_rss_kib",
        "peak_neighbors",
        "peak_worker_threads",
        "peak_worker_sockets",
        "peak_worker_fds",
    ):
        number(soak, field, 1)
    for field in (
        "udp_timeouts",
        "peak_scheduler_bytes",
        "sampled_knp_overhead_bytes",
        "sampled_knp_path_maintenance_bytes",
        "worker_cpu_ms",
    ):
        number(soak, field)
    number(soak, "udp_median_ms", integer=False)
    number(soak, "idle_intervals", int(planned >= 30))
    number(soak, "observed_epoch_steps", 2 if planned >= 7500 else 0)
    for field in ("relay_failovers", "worker_restarts", "transit_policy_cycles"):
        number(soak, field, int(planned >= 300))
    if planned >= 300:
        for field in ("relay_failovers", "worker_restarts"):
            number(soak["first_verified_udp_after_fault_ms"], field, integer=False)
    losses = number(soak, "induced_loss_periods", int(planned >= 300))
    if (
        number(soak, "recovered_loss_periods") != losses
        or soak.get("underlay_recovery_pending") is not False
    ):
        raise ValueError("incomplete loss recovery")
    if losses:
        last = number(soak, "last_underlay_recovery_ms", integer=False)
        if number(soak, "max_underlay_recovery_ms", integer=False) < last:
            raise ValueError("inconsistent recovery maxima")


def guard(parent, argv):
    # util-linux kills the namespace init when its wrapper dies. Killing PID 1
    # then kills even fixture descendants that changed session/process group.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
        return 1
    os.execvp(
        "unshare",
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--pid",
            "--fork",
            "--kill-child=KILL",
            "--mount-proc",
            *argv,
        ],
    )


def freeze(binary, path, mode=0o500):
    with binary.open("rb") as src, path.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
        os.fchmod(dst.fileno(), mode)
        dst.flush()
        os.fsync(dst.fileno())
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def snapshot_fixture(out, source):
    dest = out / "fixture"
    dest.mkdir(mode=0o700)
    hashes = {name: freeze(source / name, dest / name, 0o400) for name in FIXTURE_FILES}
    fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashes


def stop_tree(child, grace):
    # Signal the outer namespace owner even if the workload created new sessions.
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(grace)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def supervise(
    binary,
    out,
    seconds,
    *,
    fixture=None,
    startup=STARTUP,
    stall=STALL,
    teardown=TEARDOWN,
    grace=3,
    poll=0.5,
):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(out.iterdir()):
            raise ValueError("use an unused output directory for each run")
        if os.fstat(fd).st_uid != os.geteuid() or os.fstat(fd).st_mode & 0o077:
            raise ValueError("use an owner-only output directory (0700)")
        return run_locked(
            binary,
            out,
            seconds,
            fixture,
            startup,
            stall,
            teardown,
            grace,
            poll,
        )
    finally:
        os.close(fd)


def run_locked(binary, out, seconds, fixture, startup, stall, teardown, grace, poll):
    start = time.monotonic()
    run_id = uuid.uuid4().hex
    rec = {
        "schema": SCHEMA,
        "run_id": run_id,
        "boot_fingerprint": boot_fingerprint(run_id),
        "planned_seconds": seconds,
        "started_at_utc": timestamp(),
        "status": "running",
    }
    path = out / "lifecycle.json"
    frozen = out / "keystone-node"
    interrupted = 0

    def stop(signum, _frame):
        nonlocal interrupted
        interrupted = signum

    handlers = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    child = None
    code = 1
    try:
        rec.update(
            phase="preparing", last_tick_monotonic=start, last_heartbeat_utc=timestamp()
        )
        durable(path, rec)
        rec["binary_sha256"] = freeze(binary, frozen)
        controller = Path(__file__).resolve()
        if fixture is None:
            rec["fixture_sha256"] = snapshot_fixture(out, controller.parent)
            controller = out / "fixture" / "day_run.py"
            fixture = out / "fixture" / "full_ip_lab.py"
        if interrupted:
            raise InterruptedError()
        rec.update(
            phase="workload",
            last_tick_monotonic=time.monotonic(),
            last_heartbeat_utc=timestamp(),
        )
        durable(path, rec)
        # An independent hard deadline remains inside the PID namespace if
        # the controller is paused. The shorter progress watchdog is external.
        cmd = [
            sys.executable,
            controller,
            "--guard",
            str(os.getpid()),
            "timeout",
            "-k",
            "3",
            str(seconds + startup + teardown),
            sys.executable,
            fixture.resolve(),
            "--binary",
            frozen,
            "--soak",
            str(seconds),
            "--soak-only",
            "--result",
            out / "mixed.json",
        ]
        with (out / "mixed.log").open("x") as log:
            child = subprocess.Popen(
                cmd,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={
                    **os.environ,
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONOPTIMIZE": "",
                },
            )
            progress = out / "mixed.status.json"
            last_sample = -1
            tick = start
            next_heartbeat = start + LEASE
            while True:
                if interrupted:
                    raise InterruptedError()
                finished = child.poll() is not None
                now = time.monotonic()
                # Check the previous deadline before accepting fresh progress.
                # A stalled host can resume the fixture before the supervisor.
                if now > start + seconds + startup + teardown:
                    raise TimeoutError("absolute fixture deadline exceeded")
                if now - tick > (startup if last_sample < 0 else stall):
                    raise TimeoutError("fixture progress watchdog expired")
                if finished:
                    break
                if progress.exists():
                    snapshot = read_json(progress)
                    sample = number(snapshot, "elapsed_seconds")
                    if (
                        snapshot.get("status") != "running"
                        or snapshot.get("planned_seconds") != seconds
                        or sample < last_sample
                    ):
                        raise ValueError("inconsistent fixture progress")
                    if sample > last_sample:
                        tick, last_sample = now, sample
                if now >= next_heartbeat:
                    rec.update(last_tick_monotonic=now, last_heartbeat_utc=timestamp())
                    durable(path, rec)
                    next_heartbeat = now + LEASE
                time.sleep(poll)
            log.flush()
            os.fsync(log.fileno())
        if interrupted:
            raise InterruptedError()
        if child.returncode != 0:
            raise ValueError("fixture exited unsuccessfully")
        result = read_json(out / "mixed.json")
        validate(result, seconds, time.monotonic() - start)
        rec.update(status="completed", result=result)
        code = 0
    except InterruptedError:
        rec.update(status="interrupted", reason="controller received signal")
        code = 128 + interrupted if interrupted else 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        AttributeError,
    ) as error:
        rec.update(status="failed", reason=str(error)[:400])
    finally:
        try:
            if child is not None:
                stop_tree(child, grace)
                rec["fixture_exit_code"] = child.returncode
            if interrupted:
                rec.update(status="interrupted", reason="controller received signal")
                rec.pop("result", None)
                code = 128 + interrupted
            rec.update(
                exit_code=code,
                elapsed_seconds=round(time.monotonic() - start, 3),
                finished_at_utc=timestamp(),
            )
            try:
                durable(path, rec)
            except OSError:
                # A failed directory fsync can happen after rename. Where the
                # volume still permits writes, invalidate any visible success.
                if code == 0:
                    rec.update(
                        status="failed", exit_code=1, reason="terminal write failed"
                    )
                    rec.pop("result", None)
                    durable(path, rec)
                raise
        finally:
            for sig, previous in handlers.items():
                signal.signal(sig, previous)
    return code


def status(out):
    path = out / "lifecycle.json"
    fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            owned = False
        except BlockingIOError:
            owned = True
        if owned and not path.exists():
            return {"status": "starting"}, RUNNING
        rec = read_json(path)
        if rec.get("schema") != SCHEMA:
            return {
                "status": "unverified",
                "reason": "legacy lifecycle without controller lease",
            }, 1
        if rec["status"] == "running":
            if not owned:
                rebooted = boot_fingerprint(rec["run_id"]) != rec["boot_fingerprint"]
                rec.update(
                    status="interrupted",
                    exit_code=1,
                    reconciled_at_utc=timestamp(),
                    reason="boot changed"
                    if rebooted
                    else "controller exited without final receipt",
                )
                durable(path, rec)
            else:
                age = time.monotonic() - rec["last_tick_monotonic"]
                if age < 0 or age > 3 * LEASE:
                    return {
                        **rec,
                        "status": "stalled",
                        "reason": "controller heartbeat expired",
                    }, STALLED
                return rec, RUNNING
        if rec["status"] == "completed":
            result = read_json(out / "mixed.json")
            validate(result, rec["planned_seconds"], rec["elapsed_seconds"])
            if (
                type(rec["fixture_exit_code"]) is not int
                or rec["fixture_exit_code"] != 0
                or type(rec["exit_code"]) is not int
                or rec["exit_code"] != 0
                or rec.get("result") != result
            ):
                raise ValueError("inconsistent final receipt")
            return rec, 0
        if (
            rec["status"] not in ("interrupted", "failed")
            or type(rec.get("exit_code")) is not int
            or not 1 <= rec["exit_code"] <= 255
        ):
            raise ValueError("invalid terminal state")
        return rec, rec["exit_code"]
    finally:
        os.close(fd)


def main():
    if len(sys.argv) >= 5 and sys.argv[1] == "--guard":
        return guard(int(sys.argv[2]), sys.argv[3:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=86400)
    parser.add_argument(
        "--status", action="store_true", help="inspect and reconcile this single run"
    )
    args = parser.parse_args()
    if not 1 <= args.seconds <= MAX_SECONDS:
        parser.error("--seconds must be 1..259200")
    out = args.output.absolute()
    try:
        if args.status:
            rec, code = status(out)
            print(json.dumps(rec))
            return code
        if args.binary is None:
            parser.error("--binary is required to run the fixture")
        # A long run requires actual loss injection. A service can have a
        # different PATH from the interactive shell that started it.
        if args.seconds >= 300 and not shutil.which("tc"):
            parser.error("loss recovery requires tc on the supervisor PATH")
        return supervise(args.binary, out, args.seconds)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        AttributeError,
    ) as error:
        print(
            json.dumps({"status": "failed", "reason": str(error)[:400]}),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
