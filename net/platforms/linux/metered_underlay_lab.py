#!/usr/bin/env python3
"""Measure classified outer IPv4/TCP traffic while changing simulated underlay cost."""

import argparse
import collections
import json
import os
import select
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path


def drain_frames(capture, ports, counters):
    while True:
        try:
            frame, addr = capture.recvfrom(65536)
        except BlockingIOError:
            return
        # Loopback exposes two copies; count only the transmitted copy.
        if addr[2] != 4 or len(frame) < 42 or frame[12:14] != b"\x08\x00":
            continue
        ip = frame[14:]
        proto = ip[9]
        if ip[0] >> 4 != 4 or proto not in (socket.IPPROTO_TCP, socket.IPPROTO_UDP):
            continue
        ip_header = (ip[0] & 15) * 4
        ip_total = int.from_bytes(ip[2:4], "big")
        min_header = 20 if proto == socket.IPPROTO_TCP else 8
        if not 20 <= ip_header <= ip_total - min_header or len(ip) < ip_total:
            continue
        src, dst = struct.unpack_from("!HH", ip, ip_header)
        traffic = ports.get((proto, dst)) or ports.get((proto, src))
        if traffic is None:
            continue
        header = (ip[ip_header + 12] >> 4) * 4 if proto == socket.IPPROTO_TCP else 8
        if not min_header <= header <= ip_total - ip_header:
            continue
        # The managed relay listens on the access ports. It dials the pinned
        # exits on the other legs, so the direction of their port match is reversed.
        access = traffic in ("foreign_access", "foreign_udp")
        port_is_source = (proto, src) in ports
        direction = "node_tx" if access == port_is_source else "node_rx"
        counts = counters[traffic]
        counts["packets"] += 1
        counts["ipv4_bytes"] += ip_total
        transport = "tcp" if proto == socket.IPPROTO_TCP else "udp"
        payload = ip_total - ip_header - header
        counts[f"{transport}_payload_bytes"] += payload
        counts[f"{direction}_ipv4_bytes"] += ip_total
        counts[f"{direction}_{transport}_payload_bytes"] += payload


def observe(worker):
    if subprocess.check_output(["ip", "route", "show", "default"]).strip():
        raise RuntimeError("observer requires a namespace without a default route")
    links = json.loads(subprocess.check_output(["ip", "-j", "link", "show", "up"]))
    if any(link.get("ifname") not in (None, "lo") for link in links):
        raise RuntimeError("observer namespace contains an unexpected active interface")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)

    ports = {}
    totals = {}
    name = None
    samples = {}
    deadline = time.monotonic() + 40
    with (
        socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)) as capture,
        subprocess.Popen(
            [worker], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as process,
    ):
        capture.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        capture.bind(("lo", 0))
        capture.setblocking(False)
        while time.monotonic() < deadline and len(samples) < 4:
            ready, _, _ = select.select([capture, process.stdout], [], [], 0.1)
            if capture in ready:
                drain_frames(capture, ports if name else {}, totals)
            if process.stdout in ready:
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError("fixture exited before all phases")
                event = json.loads(line)
                tag = event.pop("event")
                if tag == "ports":
                    ports = {
                        (
                            socket.IPPROTO_UDP
                            if category == "foreign_udp"
                            else socket.IPPROTO_TCP,
                            port,
                        ): category
                        for category, port in event.items()
                    }
                elif tag == "start":
                    name = event["phase"]
                    drain_frames(capture, {}, totals)
                    totals = collections.defaultdict(collections.Counter)
                    process.stdin.write(b"observe\n")
                    process.stdin.flush()
                elif tag == "end":
                    drain_frames(capture, ports, totals)
                    samples[name] = {**event, "observed": dict(totals)}
                    name = None
        if len(samples) != 4:
            process.kill()
            raise TimeoutError("underlay observer timed out")
        if process.wait(timeout=5) != 0:
            raise RuntimeError("underlay worker did not finish")
        packets, dropped = struct.unpack("II", capture.getsockopt(263, 6, 8))
        if dropped:
            raise RuntimeError(f"observer dropped {dropped} of {packets} packets")

    for state, result in samples.items():
        seen = result["observed"]
        assert (
            seen.get("own", {}).get("ipv4_bytes", 0)
            > result["own_application_bytes"]
            > 0
        )
        if state in ("cellular", "metered_wifi"):
            assert result["profile"] == "Economy"
            assert result["foreign_application_bytes"] == result["relay_frames"] == 0
            assert result["metered_transit_bytes"] == 0
            assert seen.get("foreign_egress", {}).get("ipv4_bytes", 0) == 0
            assert result["knp"]["passive_handshakes_started"] == 0
            assert result["knp"]["refused_before_handshake"] >= 5
            assert seen["foreign_access"]["node_rx_ipv4_bytes"] > 0
            assert seen["foreign_access"].get("node_tx_tcp_payload_bytes", 0) == 0
            assert seen["foreign_udp"]["node_rx_ipv4_bytes"] > 0
            assert seen["foreign_udp"].get("node_tx_ipv4_bytes", 0) == 0
        else:
            assert result["profile"] == "Normal"
            assert (
                seen.get("foreign_egress", {}).get("ipv4_bytes", 0)
                > result["foreign_application_bytes"]
                > 0
            )
            assert result["relay_frames"] > 0
    print(json.dumps(samples, indent=2, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--worker",
        type=Path,
        default=Path(__file__).resolve().parents[2]
        / "target/debug/examples/metered_underlay",
    )
    parser.add_argument(
        "--private-network", action="store_true", help=argparse.SUPPRESS
    )
    args = parser.parse_args()
    worker = args.worker.resolve(strict=True)
    if args.private_network:
        observe(worker)
        return
    os.execvp(
        "unshare",
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            sys.executable,
            __file__,
            "--private-network",
            "--worker",
            str(worker),
        ],
    )


if __name__ == "__main__":
    main()
