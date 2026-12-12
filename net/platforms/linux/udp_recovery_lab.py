#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare private UDP recovery over TLS-only and QUIC-only contacts."""

import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import full_ip_lab as lab
import internet_fixture as fixture
from udp_pair_lab import probe, run_diagnostic


CONTROLS = (("ipv6", 0), ("ipv4", 0))
FAULTS = (("ipv6", 100), ("ipv4", 550), ("ipv4", 100), ("ipv6", 550))
CASES = (*CONTROLS, *FAULTS, *reversed(FAULTS), *reversed(CONTROLS))


def serve(work):
    if {name for _, name in socket.if_nameindex()} != {"lo", "svc0"}:
        raise RuntimeError("expected the private service namespace")
    observed = fixture.observed
    with (work / "echo-times").open("x", buffering=1) as journal:
        def timed(kind, peer):
            # udp_server calls this immediately after recvfrom, before echoing.
            if kind == "udp":
                now = time.monotonic_ns()
                family = "ipv6" if peer[0] == fixture.NAT6 else "ipv4"
                journal.write(f"{now} {family}\n")
            observed(kind, peer)

        fixture.observed = timed
        fixture.serve(work, False)


def application(work):
    (work / "recovery-ready").touch()
    for i, (family, _) in enumerate(CASES):
        name = f"start-{i}"
        lab.wait_signal(work, name)
        planned = json.loads((work / name).read_text())
        time.sleep(max(0, planned - time.monotonic_ns()) / 1e9)
        lab.publish(work / f"result-{i}", probe(family, i))


def counters(transport):
    # ss reads TCP_INFO from the private namespace. Keep socket tuples only
    # in memory to reject replacements or resets during a measurement.
    output = subprocess.check_output([
        "ss", "-tin4OH", "state", "established",
        "src", lab.OUTER, "dst", lab.UNDERLAY,
    ], text=True, timeout=2)
    if transport == "quic":
        if output.strip():
            raise RuntimeError("unexpected TCP connection on QUIC-only underlay")
        return {}
    totals = {}
    for line in output.splitlines():
        _, _, source, target, info = line.split(maxsplit=4)
        if "rto:" not in info:
            raise RuntimeError("missing TCP_INFO")
        # iproute2 omits retrans when the cumulative counter is zero.
        match = re.search(r"\bretrans:\d+/(\d+)\b", info)
        if not match and re.search(r"\bretrans:", info):
            raise RuntimeError("unexpected retransmission counter format")
        totals[source, target] = int(match[1]) if match else 0
    if len(totals) != 2 or len({target for _, target in totals}) != 1:
        raise RuntimeError("expected two private relay sockets to one exit")
    return totals


def measure(work, i, family, offset, transport):
    previous_ns = time.monotonic_ns()
    previous = counters(transport)
    steps = {key: [] for key in previous}

    def milliseconds(timestamp):
        return round((timestamp - start) / 1e6, 3)

    def sample():
        nonlocal previous, previous_ns
        before = time.monotonic_ns()
        current = counters(transport)
        after = time.monotonic_ns()
        if current.keys() != previous.keys():
            raise RuntimeError("relay sockets changed")
        for key, total in current.items():
            change = total - previous[key]
            if change < 0:
                raise RuntimeError("TCP_INFO counter decreased")
            if change:
                # The actual reads occur somewhere inside each ss invocation.
                steps[key].append([milliseconds(previous_ns), milliseconds(after), change])
        previous, previous_ns = current, before

    if offset:
        lab.run("tc", "qdisc", "replace", "dev", "under0", "root", "netem", "loss", "100%")
    try:
        start = time.monotonic_ns()
        lab.publish(work / f"start-{i}", start + offset * 1_000_000)
        if offset:
            target = start + 2_000_000_000
            while time.monotonic_ns() < target:
                sample()
                time.sleep(min(0.01, max(0, target - time.monotonic_ns()) / 1e9))
    finally:
        if offset:
            lab.run("tc", "qdisc", "del", "dev", "under0", "root")
    restored = time.monotonic_ns()
    path = work / f"result-{i}"
    while not path.exists():
        if time.monotonic_ns() > start + 35_000_000_000:
            raise TimeoutError("probe did not complete")
        sample()
        time.sleep(0.01)
    sample()
    result = json.loads(path.read_text())
    began, verified, failures = result["start"], result["verified"], result["timeouts"]
    if not start <= began <= verified or verified - began > 30_000_000_000:
        raise RuntimeError("probe missed its deadline")
    if offset:
        if not offset <= milliseconds(began) <= offset + 50:
            raise RuntimeError("missed the scheduled probe phase")
        if not (began + 750_000_000 <= target and verified >= restored and failures):
            raise RuntimeError("probe did not time out during the blackout and recover")
    elif failures:
        raise RuntimeError("timeout without induced loss")
    # Only one family and set run at a time. Include unexpected counts so a
    # missing delayed request remains visible even if a later attempt worked.
    receipts = []
    for line in (work / "echo-times").read_text().splitlines():
        stamp, seen = line.split()
        if seen == family and began <= int(stamp) <= verified:
            receipts.append(milliseconds(int(stamp)))
    if not receipts:
        raise RuntimeError("verified reply without a service observation")
    return {
        "family": family, "offset_ms": offset, "start_ms": milliseconds(began),
        "restored_ms": milliseconds(restored) if offset else 0,
        "timeouts": failures, "service_ms": receipts, "verified_ms": milliseconds(verified),
        "tcp_retransmissions": sorted(steps.values()),
    }


def quic_endpoints():
    # Keep the existing identity pins. Only endpoints announced at startup by
    # this fixture can replace its TLS-only contacts.
    endpoints = {}

    def remember(reader):
        def read(proc):
            info = reader(proc)
            if info.get("quic_addr"):
                node = info["node_id"]
                endpoints[f"{node}@-,{info['tls_tcp_addr']}"] = f"{node}@{info['quic_addr']},-"
            return info
        return read

    lab.read_connection = remember(lab.read_connection)
    lab.read_node = remember(lab.read_node)
    return endpoints


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--service":
        return serve(Path(sys.argv[2]))
    process = lab.process
    contacts = []
    endpoints = None

    def configure(transport):
        nonlocal endpoints
        if transport == "quic":
            endpoints = quic_endpoints()

    def launch(command):
        if command[1] == Path(__file__).resolve().with_name("internet_fixture.py"):
            command = [sys.executable, __file__, "--service", command[2]]
        elif "--contact" in command:
            contacts.append(command.count("--contact"))
            if endpoints is not None:
                for index, option in enumerate(command):
                    if option == "--contact":
                        original = command[index + 1]
                        if original not in endpoints:
                            raise RuntimeError("missing pinned QUIC endpoint")
                        command[index + 1] = endpoints[original]
        return process(command)

    def supervise(work, _gateway):
        if {name for _, name in socket.if_nameindex()} != {"lo", "under0"}:
            raise RuntimeError("expected the private underlay namespace")
        if contacts != [1, 1, 2]:
            raise RuntimeError("expected two relay contacts and two client contacts")
        lab.wait_signal(work, "recovery-ready")
        transport = "quic" if endpoints is not None else "tls"
        return [measure(work, i, *case, transport) for i, case in enumerate(CASES)]

    lab.process = launch
    run_diagnostic(__file__, application, supervise, __doc__, configure)


if __name__ == "__main__":
    main()
