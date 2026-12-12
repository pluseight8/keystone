#!/usr/bin/env python3
"""Measure Keystone neighbor links on a private shaped veth pair."""

import argparse
import contextlib
import hashlib
import json
import os
import re
import resource
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from netns_lab import inside, make_namespace, run


PROFILES = {
    # Loss model, one-way delay, rate, queue limits, application rate and size, echo delay.
    "clean": ([], "1ms", "20mbit", 128, 600, 900, 0),
    "random": (["loss", "random", "1%"], "8ms", "8mbit", 128, 600, 900, 0),
    "burst": (["loss", "gemodel", "1%", "25%", "80%", "0.1%"], "12ms", "4mbit", 64, 600, 900, 0),
    "slow": ([], "2ms", "20mbit", 64, 300, 8192, 4000),
}
DEFAULT_PROFILES = tuple(PROFILES)
PROFILES.update({
    "wide": ([], "25ms", "50mbit", 256, 600, 8192, 0),
    "burst-low": (*PROFILES["burst"][:4], 120, 900, 0),
    "burst-near": (*PROFILES["burst"][:4], 500, 900, 0),
    "rate-only": ([], "12ms", "4mbit", 64, 600, 900, 0),
    "game": (["5ms", "loss", "random", "0.5%"], "20ms", "4mbit", 64, 60, 96, 0),
    "voice": (["5ms", "loss", "random", "0.5%"], "20ms", "4mbit", 64, 50, 200, 0),
    "video": (["8ms", "loss", "random", "1%"], "30ms", "4mbit", 64, 380, 960, 0),
})
MODES = ("tls", "stream", "datagram")
QUINN_COUNTERS = ("sent_packets", "lost_packets", "lost_bytes", "congestion_events",
                  "tx_datagram_frames", "rx_datagram_frames", "tx_stream_frames", "rx_stream_frames",
                  "udp_tx_bytes", "udp_rx_bytes", "cwnd_bytes", "estimated_rtt_us")


def parse_report(text, echo=False, max_build_lag_ms=0):
    report = {}
    counters = {}
    for line in text.splitlines():
        kind, *args = line.split()
        if kind == "QUINN":
            counters[args[0]] = dict(zip(QUINN_COUNTERS, map(int, args[1:]), strict=True))
        elif kind == "STAGE":
            report.setdefault("stages", {})[args[0]] = int(args[1])
        elif kind == "TOTAL":
            names = ("offered", "sent", "verified", "verified_bytes_in_window", "reordered", "longest_reply_gap_us")
            report.update(zip(names, map(int, args), strict=True))
        elif kind == "PRODUCER":
            if echo or "max_build_lag_ms" in report:
                raise ValueError("unexpected producer report")
            report["max_build_lag_ms"], report["expired_before_build"] = map(int, args)
        elif kind == "DISTR":
            report[args[0]] = dict(zip(("samples", "p50", "p95", "p99", "max"), map(int, args[1:]), strict=True))
        else:
            raise ValueError(f"unrecognized measurement {kind}")
    if not echo and ("verified" not in report or not 0 < report["verified"] <= report["sent"] <= report["offered"]):
        raise ValueError("invalid delivery totals")
    if report.get("max_build_lag_ms", 0) != max_build_lag_ms or (
            "small_from_due_us" in report and "max_build_lag_ms" not in report):
        raise ValueError("missing or mismatched producer budget")
    if "expired_before_build" in report:
        expired = report["expired_before_build"]
        unsent = report["offered"] - report["sent"]
        if not 0 <= expired <= unsent or (expired and not max_build_lag_ms):
            raise ValueError("invalid expired count")
        # A send blocked at cutoff and offers still in the future are not expirations.
        report["unsent_at_cutoff"] = unsent - expired
        if (report.get("schedule_lag_us", {}).get("samples") != report["sent"]
                or "small_from_due_us" not in report
                or report["small_from_due_us"]["samples"] != report.get("small_rtt_us", {}).get("samples")):
            raise ValueError("incomplete producer observations")
        if max_build_lag_ms and report["schedule_lag_us"]["max"] > 1000 * max_build_lag_ms:
            raise ValueError("construction after producer budget")
    if counters:
        before, after = counters["start"], counters["end"]
        report["quinn"] = {name: after[name] - before[name] for name in QUINN_COUNTERS[:-2]}
        report["quinn"].update({name: after[name] for name in QUINN_COUNTERS[-2:]})
    return report


def tcp_retransmissions():
    rows = [line.split()[1:] for line in Path("/proc/net/snmp").read_text().splitlines() if line.startswith("Tcp:")]
    return int(dict(zip(*rows, strict=True))["RetransSegs"])


def netem_counts(device):
    row, = json.loads(subprocess.check_output(["tc", "-s", "-j", "qdisc", "show", "dev", device]))
    return {key: int(row[key]) for key in ("drops", "packets", "qlen", "backlog")}


def configure(device, address, profile, seed):
    loss, delay, rate, limit, *_ = PROFILES[profile]
    run("ip", "addr", "add", address, "dev", device)
    run("ip", "link", "set", device, "up", "gso_max_size", "1500", "gso_max_segs", "1")
    options = ["netem", "limit", str(limit), "delay", delay, *loss, "rate", rate]
    if loss:
        options += ["seed", str(seed)]
    run("tc", "qdisc", "add", "dev", device, "root", *options)


def bounded_memory():
    cap = 192 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


@contextlib.contextmanager
def network_pair(profile, seed):
    with contextlib.ExitStack() as stack:
        peer = make_namespace()
        stack.callback(os.close, peer)
        run("ip", "link", "add", "lhs0", "type", "veth", "peer", "name", "rhs0")
        stack.callback(run, "ip", "link", "del", "lhs0")
        run("ip", "link", "set", "rhs0", "netns", f"/proc/{os.getpid()}/fd/{peer}")
        configure("lhs0", "198.18.25.1/30", profile, seed)
        with inside(peer):
            configure("rhs0", "198.18.25.2/30", profile, seed + 1)
        yield peer


def sample_queues(peak, device, side, stages):
    counters = netem_counts(device)
    peak[side] = max(peak[side], counters["qlen"])
    if stages is None:
        return
    q = stages.setdefault(side, {"qdisc_bytes": 0, "tcp_tx_bytes": 0, "tcp_rx_bytes": 0})
    q["qdisc_bytes"] = max(q["qdisc_bytes"], counters["backlog"])
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[3] == "01":
            tx, rx = (int(v, 16) for v in fields[4].split(":"))
            q["tcp_tx_bytes"] = max(q["tcp_tx_bytes"], tx)
            q["tcp_rx_bytes"] = max(q["tcp_rx_bytes"], rx)


def measure(binary, mode, profile, seed, seconds, trace, observe=False, max_build_lag_ms=0):
    with network_pair(profile, seed) as peer, contextlib.ExitStack() as stack, tempfile.TemporaryFile(mode="w+") as client_errors:
        _, _, _, _, rate, bulk, slow = PROFILES[profile]
        env = os.environ.copy()
        env.pop("KNP_LAB_STAGES", None)
        if observe:
            env["KNP_LAB_STAGES"] = "1"
        with inside(peer):
            tx0 = tcp_retransmissions()
            server = subprocess.Popen([binary, "serve", mode, "198.18.25.2:0", str(slow)],
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      env=env, preexec_fn=bounded_memory)
        def finish_server():
            if server.poll() is None:
                server.kill()
            server.wait()
        stack.callback(finish_server)
        with selectors.DefaultSelector() as selector:
            selector.register(server.stdout, selectors.EVENT_READ)
            if not selector.select(10):
                raise TimeoutError("server did not become ready")
            info = server.stdout.readline().split()
        if len(info) != 3 or info[0] != "READY":
            raise RuntimeError("server initialization failed")
        start_retrans = tcp_retransmissions()
        if trace:
            env["LD_PRELOAD"] = "/usr/lib/libmemusage.so"
        with tempfile.TemporaryFile(mode="w+") as output:
            command = [binary, "probe", mode, info[1], info[2], str(seconds), str(rate), str(bulk)]
            if max_build_lag_ms:
                command.append(str(max_build_lag_ms))
            child = subprocess.Popen(command, stdout=output, stderr=client_errors, env=env, preexec_fn=bounded_memory)
            peak = {"sender": 0, "echo": 0}
            stages = {} if observe else None
            deadline = time.monotonic() + seconds + 18
            try:
                while True:
                    pid, status, usage = os.wait4(child.pid, os.WNOHANG)
                    if pid:
                        child.returncode = os.waitstatus_to_exitcode(status)
                        break
                    if time.monotonic() > deadline:
                        raise TimeoutError("client exceeded its trial deadline")
                    sample_queues(peak, "lhs0", "sender", stages)
                    with inside(peer):
                        sample_queues(peak, "rhs0", "echo", stages)
                    time.sleep(0.1)
            finally:
                if child.returncode is None:
                    child.kill()
                    child.wait()
            client_errors.seek(0)
            errors = re.sub(r"\x1b\[[0-9;]*m", "", client_errors.read())
            if child.returncode:
                raise RuntimeError(f"client exit {child.returncode}: {errors[-220:].strip()}")
            output.seek(0)
            result = parse_report(output.read(), max_build_lag_ms=max_build_lag_ms)
        if mode != "datagram" and result["reordered"]:
            raise RuntimeError("out-of-order reliable delivery")
        if observe:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
            if server.wait(timeout=3) != 0:
                raise RuntimeError("echo stage observer exited unsuccessfully")
            echo = parse_report(server.stdout.read(), echo=True)
            for side in (result, echo):
                stats = side.get("stages", {})
                if "echo_service_max_us" not in stats or (
                    mode == "stream" and "stream_hol_max_us" not in stats
                ):
                    raise RuntimeError("incomplete stage instrumentation")
            result["echo"] = echo
            result["sampled_peak_bytes"] = stages
        with inside(peer):
            rx_counts = netem_counts("rhs0")
            echo_retrans = tcp_retransmissions() - tx0
        result.update(
            goodput_mbit_s=round(8 * result["verified_bytes_in_window"] / seconds / 1e6, 4),
            client_cpu_s=round(usage.ru_utime + usage.ru_stime, 6), client_peak_rss_kib=usage.ru_maxrss,
            qdisc_sender=netem_counts("lhs0"), qdisc_echo=rx_counts, sampled_peak_queue_packets=peak,
            tcp_retransmitted_segments={"sender": tcp_retransmissions() - start_retrans, "echo": echo_retrans},
        )
        if trace:
            stats = re.search(r"heap total:\s*(\d+), heap peak:\s*(\d+)", errors)
            calls = re.findall(r"^\s*(malloc|calloc|realloc)\s*\|\s*(\d+)", errors, flags=re.MULTILINE)
            if not stats or len(calls) != 3:
                raise ValueError("missing glibc allocation summary")
            result["heap"] = {"requested_bytes": int(stats[1]), "peak_bytes": int(stats[2]),
                              "allocation_calls": sum(int(n) for _, n in calls)}
        return result


def reference(binary, mode, profile, seed, seconds):
    """Stock iperf3 paces two independent bulk flows, one in each direction."""
    _, _, _, _, rate, size, _ = PROFILES[profile]
    with network_pair(profile, seed) as peer:
        port = 15186
        server_addr = "198.18.25.2"
        with inside(peer):
            server = subprocess.Popen([binary, "-s", "-1", "-B", server_addr, "-p", str(port)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with inside(peer):
                start = time.monotonic()
                while True:
                    entries = (line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:])
                    if any(row[1].endswith(f":{port:04X}") and row[3] == "0A" for row in entries):
                        break
                    if server.poll() is not None or time.monotonic() - start > 5:
                        raise RuntimeError("iperf3 server did not start")
                    time.sleep(0.05)
            rate_bits = (19 * size + 64) * rate * 8 // 20
            command = [binary, "-c", server_addr, "-p", str(port), "--bidir", "-t", str(seconds),
                       "-b", str(rate_bits), "-l", str(size), "-J"]
            if mode == "datagram":
                command.append("--udp")
            proc = subprocess.run(command, capture_output=True, timeout=seconds + 20)
            data = json.loads(proc.stdout)
            if proc.returncode or "error" in data:
                raise RuntimeError(data.get("error", "iperf3 client failed"))
            end = data["end"]
            fields = ("bytes", "seconds", "bits_per_second", "lost_packets", "packets", "jitter_ms", "retransmits")
            return {"iperf_version": data["start"]["version"], "rate_bits_per_direction": rate_bits,
                    "reference_summary": {key: {k: v for k, v in summary.items() if k in fields}
                                          for key, summary in end.items() if key.startswith("sum")}}
        finally:
            if server.poll() is None:
                server.kill()
            server.wait()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--seconds", type=int, default=6)
    p.add_argument("--profiles", nargs="+", choices=PROFILES, default=DEFAULT_PROFILES)
    p.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    p.add_argument("--seeds", nargs="+", type=int, default=[27, 71, 137])
    p.add_argument("--stages", action="store_true", help="observe FIFO ages, stream gaps and kernel queues")
    p.add_argument("--max-build-lag-ms", type=int, default=0,
                   help="skip stale synthetic offers before constructing a frame (0 disables expiry)")
    p.add_argument("--heap", action="store_true", help="separate glibc memusage trial for the client")
    p.add_argument("--iperf3", action="store_true", help="use a stock iperf3 binary as the shaped link reference")
    p.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    if not 1 <= args.seconds <= 600 or not all(0 <= seed < 2**32-1 for seed in args.seeds):
        p.error("duration or seed outside bounds")
    if args.stages and (args.iperf3 or args.heap):
        p.error("stage measurements require a dedicated Keystone trial")
    if args.iperf3 and args.heap:
        p.error("allocation tracing applies to the Keystone client")
    if not 0 <= args.max_build_lag_ms <= 60000 or (args.max_build_lag_ms and args.iperf3):
        p.error("producer lag budget must be 0..60000 ms and applies only to Keystone")
    if not args.isolated:
        os.execvp("unshare", ["unshare", "-Urnpf", "--kill-child", "--mount-proc",
                              sys.executable, __file__, "--isolated", *sys.argv[1:]])
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    binary = args.binary.resolve(strict=True)
    with binary.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    failed = False
    with args.output.open("x", buffering=1) as out:
        for profile in args.profiles:
            seeds = args.seeds if PROFILES[profile][0] else [args.seeds[0]]
            for index, seed in enumerate(seeds):
                modes = [m for m in args.modes if not args.iperf3 or m != "stream"]
                if not modes or args.iperf3 and profile == "slow":
                    continue
                modes = modes[index % len(modes):] + modes[:index % len(modes)]
                for mode in modes:
                    row = {"binary_sha256": digest, "profile": profile, "mode": mode, "seed": seed,
                           "seconds": args.seconds, "heap_traced": args.heap, "iperf3": args.iperf3}
                    try:
                        if args.iperf3:
                            row["mode"] = "udp" if mode == "datagram" else "tcp"
                            row.update(reference(binary, mode, profile, seed, args.seconds))
                        else:
                            row.update(measure(binary, mode, profile, seed, args.seconds, args.heap, args.stages,
                                               args.max_build_lag_ms))
                    except (RuntimeError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
                        row["error"] = str(error)
                        failed = True
                    out.write(json.dumps(row) + "\n")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
