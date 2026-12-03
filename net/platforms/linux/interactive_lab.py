"""Bounded mixed-application measurements inside full_ip_lab's private networks."""

import concurrent.futures
import hashlib
import json
import math
import select
import socket
import subprocess
import time

from full_ip_lab import (BULK_SHA256, ECHO_PORT, NAME4, SERVICE4, SERVICE6,
                         control, inside, payload_exchange, process_pid,
                         process_sample, publish, run, wait_signal)

DURATION = 24
# Video datagrams/second, per-direction delay/jitter/loss/rate.
CASES = {
    "light": (55, "15ms", "1ms", "0%", "4mbit"),
    "near": (310, "15ms", "1ms", "0%", "4mbit"),
    "heavy": (660, "15ms", "1ms", "0%", "4mbit"),
    "mobile": (130, "45ms", "5ms", "0.3%", "2mbit"),
}


def distribution(values):
    values = sorted(values)
    return {str(q): round(values[math.ceil(q * len(values) / 100) - 1], 3)
            if values else None for q in (50, 95, 99, 100)}


def udp(start, host, size, rate):
    # Keep sending during stalls. Record actual send time separately from scheduler lag.
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, ECHO_PORT))
        sock.setblocking(False)
        sent, got = {}, {}
        send_errors = duplicates = sequence = 0
        cutoff = start + DURATION + 3
        payload = bytes(size - 4)
        lag = []
        while time.monotonic() < cutoff:
            sending = sequence < DURATION * rate and time.monotonic() < start + DURATION
            due = start + sequence / rate if sending else cutoff
            now = time.monotonic()
            if sending and now >= due:
                try:
                    sock.send(sequence.to_bytes(4, "big") + payload)
                    sent[sequence] = now
                    lag.append((now - due) * 1000)
                except BlockingIOError:
                    send_errors += 1
                sequence += 1
            elif not sending and len(got) == len(sent):
                break
            if select.select([sock], [], [], max(0, due - time.monotonic()))[0]:
                data = sock.recv(2048)
                seq = int.from_bytes(data[:4], "big")
                if seq not in sent or len(data) != size or data[4:] != payload:
                    raise RuntimeError("invalid echo")
                if seq in got:
                    duplicates += 1
                else:
                    got[seq] = time.monotonic()
        rtt = {seq: (at - sent[seq]) * 1000 for seq, at in got.items()}
        variation = [abs(v - rtt[k-1]) for k, v in rtt.items() if k-1 in rtt]
        return dict(offered=rate * DURATION, sent=len(sent), send_errors=send_errors,
                    missing_at_cutoff=len(sent) - len(got), duplicates=duplicates,
                    bytes_in_window=size * sum(at < start + DURATION for at in got.values()),
                    replies_by_150ms=sum(v <= 150 for v in rtt.values()),
                    rtt_ms=distribution(rtt.values()), adjacent_delta_ms=distribution(variation),
                    send_lag_ms=distribution(lag))


def tcp(start):
    rtt = []
    try:
        with socket.create_connection((SERVICE4, ECHO_PORT), timeout=8) as sock:
            while time.monotonic() < start + DURATION:
                t = time.monotonic()
                payload_exchange(sock, len(rtt), 4096)
                rtt.append((time.monotonic() - t) * 1000)
                time.sleep(max(0, t + 0.1 - time.monotonic()))
    except (OSError, EOFError) as exc:
        error = type(exc).__name__
    else:
        error = None
    return dict(verified=len(rtt), rtt_ms=distribution(rtt), error=error)


def workload(work, case):
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {name: pool.submit(udp, start, host, size, rate)
                 for name, host, size, rate in (("game", SERVICE4, 64, 60),
                                                ("voice", SERVICE6, 160, 50),
                                                ("video", SERVICE4, 860, CASES[case][0]))}
        stream = pool.submit(tcp, start)
        file = subprocess.run(["curl", "--noproxy", "*", "--silent", "--fail", "--max-time", "35",
                               "--cacert", work / "ca.pem", "--resolve", f"{NAME4}:443:{SERVICE4}",
                               "--limit-rate", "115K", f"https://{NAME4}/bulk"], capture_output=True)
        elapsed = time.monotonic() - start
        if file.returncode == 0 and hashlib.sha256(file.stdout).hexdigest() != BULK_SHA256:
            raise RuntimeError("HTTPS payload mismatch")
        flows = {name: task.result() for name, task in tasks.items()}
        ratios = [f["replies_by_150ms"] / f["offered"] for f in flows.values()]
        jain = sum(ratios)**2 / (len(ratios) * sum(x*x for x in ratios)) if any(ratios) else None
        return dict(udp=flows, tcp=stream.result(), on_time_jain=jain, case=case, window_s=DURATION,
                    https=dict(exit_code=file.returncode, verified_bytes=len(file.stdout)
                               if not file.returncode else 0, elapsed_s=round(elapsed, 3)))


def application(work, case):
    wait_signal(work, "shaped")
    publish(work / "mixed", workload(work, case))
    wait_signal(work, "sampled")


def shape(dev, case, seed):
    _, delay, jitter, loss, rate = CASES[case]
    run("ip", "link", "set", dev, "gso_max_size", "1500", "gso_max_segs", "1")
    run("tc", "qdisc", "add", "dev", dev, "root", "netem", "limit", "80",
        "delay", delay, jitter, "loss", loss, "rate", rate, "seed", str(seed))


def counters(details):
    ledger = control(details, "status")["accounting"]
    return {key: sum(ledger["daily_" + key][field] for field in ("tx_bytes", "rx_bytes"))
            for key in ("own_app", "transit", "overhead", "path_maintenance")}


def budget(case):
    # Reserve room for encapsulation. Apply only to inner IP before sealing.
    from ip_gateway import pace_tun
    pace_tun(1300 if case == "mobile" else 2600)


def tun_drops():
    stats = json.loads(subprocess.check_output(["tc", "-s", "-j", "qdisc", "show", "dev", "ks0"]))
    return next(q["drops"] for q in stats if q["kind"] == "fq_codel")


def supervise(work, gateway, service, client, nodes, case, native, pace):
    app = json.loads((work / "app-pid").read_text())
    if pace:
        if pace != "client":
            with inside(gateway):
                budget(case)
        with open(f"/proc/{app}/ns/net", "rb") as ns, inside(ns.fileno()):
            budget(case)
    shape("under0", case, 311)
    with inside(gateway):
        shape("under1", case, 312)
    pid = process_pid(client.pid)
    begin = process_sample(pid)
    base = [counters(n) for n in nodes]
    publish(work / "shaped", True)
    wait_signal(work, "mixed", 55)
    end = process_sample(pid)
    result = json.loads((work / "mixed").read_text())
    result["client_cpu_ms"] = end["cpu_ms"] - begin["cpu_ms"]
    result["client_end_rss_kib"] = end["rss_kib"]
    result["client_then_relays_bytes"] = [
        {key: value - old[key] for key, value in counters(node).items()}
        for node, old in zip(nodes, base, strict=True)]
    assert all(x >= 0 for item in result["client_then_relays_bytes"] for x in item.values())
    if pace:
        if pace != "client":
            with inside(gateway):
                result["gateway_fq_drops"] = tun_drops()
        with open(f"/proc/{app}/ns/net", "rb") as ns, inside(ns.fileno()):
            result["client_fq_drops"] = tun_drops()
    publish(work / "sampled", True)
    assert client.wait(10) == 0
    if native:
        # A reference using regular Linux TCP and UDP with the same endpoint and shaper.
        # New workload threads inherit the private gateway namespace of this thread.
        with inside(service):
            shape("svc0", case, 312)
        with inside(gateway):
            shape("egress", case, 311)
            result["native_ip"] = workload(work, case)
    return result
