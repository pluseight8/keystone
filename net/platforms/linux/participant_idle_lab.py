#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Observe three real local join workers with no application workload.

unshare -Urn python3 -B participant_idle_lab.py --binary PATH --sha256 HASH --seconds 1800 --output NEW.json
"""

import argparse
import contextlib
import json
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import participant
import participant_graph_lab as graph
from netns_lab import child_pids
from participant_lab import inside, network


HOSTS = 3
CONNECTED = ("connected", HOSTS - 1)
MAX_REPORT_GAP = 3.5
MAX_SAMPLE_GAP = 2.5
TICKS = os.sysconf("SC_CLK_TCK")
FAILURE_REASONS = frozenset({
    "expected the local route observer", "process ended", "process changed",
    "worker failed to exit cleanly", "worker ended", "lost neighbor", "late heartbeat",
    "unexpected report length", "worker executable changed", "worker stopped reporting",
    "interface counters reset", "expected a complete graph", "no stable initial graph",
    "unexpected TCP graph", "sampling gap", "incomplete interval", "idle comparison failed",
})


@contextlib.contextmanager
def capture_failure(result, start=None, boot=None):
    """Keep the first failure separate from the last successful observation."""
    try:
        yield
    except BaseException as error:
        if "failure" not in result:
            # Never export arbitrary exception text, paths or child command lines.
            reason = error.args[0] if len(error.args) == 1 else None
            if type(reason) is not str or reason not in FAILURE_REASONS:
                reason = "fixture error"
            failure = {"reason": reason, "at_utc": datetime.now(UTC).isoformat()}
            if start is not None:
                active = time.monotonic() - start
                elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - boot
                failure.update(active_ms=round(1000 * active), elapsed_ms=round(1000 * elapsed),
                               suspended_ms=round(1000 * max(0, elapsed - active)))
            result["failure"] = failure
        raise


def transmitted(ns):
    # Per dedicated host, including OS overhead. No per-PID TX attribution.
    with inside(ns):
        rows = Path("/proc/thread-self/net/dev").read_text().splitlines()
    [tx] = [row.split()[9:11] for row in rows if row.split()[:1] == ["eth0:"]]
    return int(tx[0]), int(tx[1])


def monitor(worker, ip):
    [child] = child_pids(int(worker.name))
    proc = worker.parent / str(child)
    if (not (proc / "exe").samefile(ip) or
            (proc / "cmdline").read_bytes().split(b"\0")[1:] !=
            [b"monitor", b"link", b"address", b"route", b""]):
        raise RuntimeError("expected the local route observer")
    return proc


def process_sample(proc):
    fields = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
    if fields[0] == "Z":
        raise RuntimeError("process ended")
    ticks = int(fields[11]) + int(fields[12])
    status = (proc / "status").read_text().splitlines()
    rss = int(next(line for line in status if line.startswith("VmRSS:")).split()[1])
    descriptors = list((proc / "fd").iterdir())
    sockets = 0
    for descriptor in descriptors:
        # The two-second route check briefly opens a socket.
        with contextlib.suppress(FileNotFoundError):
            sockets += os.readlink(descriptor).startswith("socket:[")
    return fields[19], ticks, {"rss_kib": rss, "fds": len(descriptors),
                               "sockets": sockets, "threads": int(fields[17])}


class Usage:
    def __init__(self, path):
        self.path = path
        self.start, self.ticks, initial = process_sample(path)
        self.data = {"initial": initial, "peak": initial.copy(), "final": initial, "cpu_ms": 0}

    def update(self):
        start, ticks, values = process_sample(self.path)
        if start != self.start or ticks < self.ticks:
            raise RuntimeError("process changed")
        peak = self.data["peak"]
        for key, value in values.items():
            peak[key] = max(peak[key], value)
        self.data.update(cpu_ms=round((ticks - self.ticks) * 1000 / TICKS, 3), final=values)


class Worker:
    def __init__(self, binary, state, ns, selector, stack):
        self.ns = ns
        self.buffer = b""
        self.last = self.status = self.data = None
        with inside(ns):
            participant._enroll(binary, state, None, None, None)
            self.proc = stack.enter_context(subprocess.Popen(
                [binary, "join", "--state-dir", state], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True))
            stack.callback(self.stop)
            selector.register(self.proc.stdout, selectors.EVENT_READ, self)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.proc.returncode != 0:
            raise RuntimeError("worker failed to exit cleanly")

    def read_reports(self):
        # The GTK callback suppresses unchanged reports. Read every heartbeat.
        chunk = os.read(self.proc.stdout.fileno(), 4096)
        if not chunk:
            raise RuntimeError("worker ended")
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            self.status = participant._status(line)
            now = time.monotonic()
            if self.data is not None:
                gap = now - self.last
                if self.status != CONNECTED:
                    raise RuntimeError("lost neighbor")
                if gap > MAX_REPORT_GAP:
                    raise RuntimeError("late heartbeat")
                self.data["reports"] += 1
                self.data["max_report_gap_ms"] = max(self.data["max_report_gap_ms"], round(1000 * gap))
            self.last = now
        if len(self.buffer) > 1024:
            raise RuntimeError("unexpected report length")

    def begin(self, binary, ip):
        proc = Path("/proc") / str(self.proc.pid)
        if not (proc / "exe").samefile(binary):
            raise RuntimeError("worker executable changed")
        self.worker = Usage(proc)
        self.observer = Usage(monitor(proc, ip))
        self.tx = transmitted(self.ns)
        self.data = {"worker": self.worker.data, "observer": self.observer.data,
                     "reports": 0, "max_report_gap_ms": 0}
        return self.data

    def update(self):
        if self.proc.poll() is not None or time.monotonic() - self.last > MAX_REPORT_GAP:
            raise RuntimeError("worker stopped reporting")
        self.worker.update()
        self.observer.update()
        total, packets = transmitted(self.ns)
        if total < self.tx[0] or packets < self.tx[1]:
            raise RuntimeError("interface counters reset")
        self.data.update(tx_bytes=total - self.tx[0], tx_packets=packets - self.tx[1],
                         last_report_age_ms=round(1000 * (time.monotonic() - self.last)))


def receive_until(selector, until):
    while True:
        ready = selector.select(max(0, until - time.monotonic()))
        if not ready:
            return
        for key, _ in ready:
            key.data.read_reports()
        if time.monotonic() >= until:
            return


def idle(binary, ip, seconds, result, root, hosts):
    addresses = graph.host_addresses(hosts)
    with selectors.DefaultSelector() as selector, contextlib.ExitStack() as stack:
        workers = [Worker(binary, root / f"host{i}", ns, selector, stack)
                   for i, ns in enumerate(hosts)]
        edges = graph.expected_graph(root, HOSTS)
        if len(edges) != HOSTS * (HOSTS - 1):
            raise RuntimeError("expected a complete graph")
        # Exclude the initial burst of discovery messages and connection setup.
        warmup = time.monotonic()
        stable = None
        while time.monotonic() - warmup < 90:
            receive_until(selector, time.monotonic() + 1)
            now = time.monotonic()
            if (all(w.status == CONNECTED and now - w.last <= MAX_REPORT_GAP for w in workers)
                    and graph.graph_matches(hosts, addresses, edges)):
                stable = stable or now
                if now - stable >= graph.HOLD and now - warmup >= 14:
                    break
            else:
                stable = None
        else:
            raise TimeoutError("no stable initial graph")

        result["hosts"] = [w.begin(binary, ip) for w in workers]
        start = previous = time.monotonic()
        boot = time.clock_gettime(time.CLOCK_BOOTTIME)
        # Record the observed failure before worker shutdown can delay or mask it.
        stack.enter_context(capture_failure(result, start, boot))
        result.update(started_utc=datetime.now(UTC).isoformat(), warmup_ms=round(1000 * (start - warmup)),
                      graph_checks=1, max_sample_gap_ms=0)
        print("Stable graph, measuring idle traffic", flush=True)
        for second in range(1, seconds + 1):
            receive_until(selector, start + second)
            if not graph.graph_matches(hosts, addresses, edges):
                raise RuntimeError("unexpected TCP graph")
            for worker in workers:
                worker.update()
            now = time.monotonic()
            elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - boot
            gap = now - previous
            result["graph_checks"] += 1
            result.update(active_ms=round(1000 * (now - start)), elapsed_ms=round(1000 * elapsed),
                          suspended_ms=round(1000 * max(0, elapsed - (now - start))),
                          max_sample_gap_ms=max(result["max_sample_gap_ms"], round(1000 * gap)))
            if gap > MAX_SAMPLE_GAP:
                raise RuntimeError("sampling gap")
            if second % 60 == 0:
                print(f"{second} active seconds, {result['graph_checks']} complete graph checks",
                      flush=True)
            previous = now
        result["finished_utc"] = datetime.now(UTC).isoformat()
        if now - start < seconds or any(w.data["reports"] == 0 for w in workers):
            raise RuntimeError("incomplete interval")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        graph.require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    if not 10 <= args.seconds <= 86400:
        parser.error("choose 10 to 86400 active seconds")
    binary = args.binary.absolute()
    if not binary.is_file() or not os.access(binary, os.X_OK) or graph.digest(binary) != args.sha256:
        parser.error("provide the expected executable worker")
    ip = Path(shutil.which("ip"))
    files = {"worker": binary, "ip": ip, "participant_idle_lab.py": Path(__file__)}
    for name in ("participant.py", "participant_graph_lab.py", "participant_lab.py", "netns_lab.py"):
        files[name] = Path(graph.__file__).with_name(name)
    hashes = {k: graph.digest(p) for k, p in files.items()}
    result = {
        "version": 1, "sha256": hashes, "requested_active_s": args.seconds, "tokio_threads": 2,
        "cpu_ticks_per_s": TICKS, "expected_edges": 3, "sample_interval_ms": 1000,
        "sample_gap_limit_ms": round(MAX_SAMPLE_GAP * 1000), "worker_heartbeat_ms": 2000,
        "report_gap_limit_ms": round(MAX_REPORT_GAP * 1000),
        "tx_scope": "per isolated host interface including operating system traffic",
        "passed": False,
    }
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    try:
        output = args.output.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("choose a new output file")
    with output:
        try:
            with capture_failure(result):
                with network(HOSTS) as hosts, tempfile.TemporaryDirectory() as work:
                    idle(binary, ip, args.seconds, result, Path(work), hosts)
                result["passed"] = all(graph.digest(p) == hashes[k] for k, p in files.items())
                if not result["passed"]:
                    raise SystemExit("idle comparison failed")
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError,
            participant.IdentityError, participant.WorkerError) as error:
        raise SystemExit(f"idle check failed ({type(error).__name__})") from None
