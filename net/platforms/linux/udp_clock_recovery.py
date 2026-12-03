# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Independent data and control probes for the isolated UTC-step experiment."""

import concurrent.futures
import json
import os
import socket
import struct
import time
from pathlib import Path

import full_ip_lab as lab

PATHS = ("udp4", "udp6", "tcp4", "tcp6", "held_tcp4")


def exact_probe(name, sequence):
    host = lab.SERVICE4 if name.endswith("4") else lab.SERVICE6
    try:
        if name.startswith("udp"):
            lab.udp_roundtrip(host, deadline=0.7)
        else:
            with socket.create_connection((host, lab.ECHO_PORT), timeout=0.7) as sock:
                lab.payload_exchange(sock, sequence, 64)
        return "ok"
    except OSError as exc:
        return type(exc).__name__


class HeldEcho:
    """At most one outstanding verification, even when the stream stalls."""

    def __init__(self, stream):
        self.stream = stream
        self.pending = b""
        self.received = bytearray()

    def probe(self, sequence):
        try:
            if not self.pending:
                self.pending = sequence.to_bytes(4, "big") * 16
                self.stream.sendall(struct.pack("!I", len(self.pending)) + self.pending)
            while len(self.received) < len(self.pending):
                chunk = self.stream.recv(len(self.pending) - len(self.received))
                if not chunk:
                    return "closed"
                self.received.extend(chunk)
            assert self.received == self.pending
            self.received.clear()
            self.pending = b""
            return "ok"
        except OSError as exc:
            return type(exc).__name__


def measure_edge(directory, start, step_after):
    """Reuse a single tuple to sample the transition without consuming flow slots."""
    first = start + step_after - 3
    stop = start + step_after + 36
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock, directory.joinpath("edge.jsonl").open("x", buffering=1) as journal:
        sock.connect((lab.SERVICE6, lab.ECHO_PORT))
        time.sleep(max(0, first - time.monotonic()))
        while time.monotonic() < stop:
            began = time.monotonic_ns()
            payload = os.urandom(64)
            limit = began / 1e9 + 0.15
            verified = False
            try:
                sock.send(payload)
                while time.monotonic() < limit:
                    sock.settimeout(max(0.001, limit - time.monotonic()))
                    if sock.recv(256) == payload:
                        verified = True
                        break
            except OSError:
                pass
            journal.write(json.dumps({"began_ns": began, "ended_ns": time.monotonic_ns(), "verified": verified}) + "\n")
            time.sleep(max(0, began / 1e9 + 0.25 - time.monotonic()))


def exercise(directory, _curl, seconds):
    dest = Path(os.environ["KNP_CLOCK_REPORT_DIR"]) / "probes.jsonl"
    start = time.monotonic()
    with (socket.create_connection((lab.SERVICE4, lab.ECHO_PORT), timeout=5) as stream,
          concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool,
          dest.open("x", buffering=1) as journal):
        stream.settimeout(0.7)
        held = HeldEcho(stream)
        edge_after = os.environ.get("KNP_CLOCK_EDGE_AFTER")
        edge = pool.submit(measure_edge, dest.parent, start, int(edge_after)) if edge_after else None
        sequence = 0
        while time.monotonic() - start < seconds:
            began = time.monotonic_ns()
            sequence += 1
            futures = {k: pool.submit(exact_probe, k, sequence) for k in PATHS[:-1]}
            futures["held_tcp4"] = pool.submit(held.probe, sequence)
            outcomes = {k: f.result() for k, f in futures.items()}
            journal.write(json.dumps({"began_ns": began, "ended_ns": time.monotonic_ns(),
                                      "elapsed": round(began / 1e9 - start, 3), **outcomes}) + "\n")
            time.sleep(max(0, min(start + seconds, began / 1e9 + 5.0) - time.monotonic()))
        if edge:
            edge.result()
    lab.publish(directory / "soak", {"sets": sequence})


def enable_profile_control():
    """Limit intervention to the authenticated API of the fixture's own speakers."""
    endpoints = []
    worker_command, read_connection, read_node = lab.worker_command, lab.read_connection, lab.read_node

    def with_gateway_api(binary, *arguments):
        assert arguments[0] == "ip-gateway"
        return worker_command(binary, *arguments, "--control-port", "0")

    def get_gateway(proc):
        details = read_connection(proc)
        if not endpoints:
            endpoints.append(("gateway", proc.pid, details))
        return details

    def get_relay(proc):
        details = read_node(proc)
        endpoints.append(("relay", proc.pid, details))
        return details

    lab.worker_command, lab.read_connection, lab.read_node = with_gateway_api, get_gateway, get_relay
    return endpoints


def speaker_control(endpoints, republish_mode=None):
    assert [r for r, _, _ in endpoints] == ["gateway", "relay", "relay"]
    counts = {}
    days = []
    for role, pid, details in endpoints:
        ns = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
        try:
            with lab.inside(ns):
                old = lab.control(details, "status")
                days.append(old["accounting"]["day_index"])
                if republish_mode and not (role == "gateway" and republish_mode == "relays"):
                    body = {k: old[k] for k in ("preferred_profile", "low_latency_mode")}
                    lab.control(details, "profile", body)
                    new = lab.control(details, "status")
                    assert {k: new[k] for k in body} == body
                    counts[role] = counts.get(role, 0) + 1
        finally:
            os.close(ns)
    return days, counts


def observe(work, client, seconds, result_path, client_details, *_callbacks, endpoints=()):
    start = time.monotonic()
    dest = result_path.with_name("routes.jsonl")
    next_sample = start
    speaker_days = []
    with dest.open("x", buffering=1) as journal:
        while not (work / "soak").exists():
            if client.poll() is not None or time.monotonic() > start + seconds + 15:
                raise RuntimeError("ended without completed clock recovery probes")
            try:
                status = lab.control(client_details, "status")
            except OSError:
                if (work / "soak").exists():
                    break
                raise
            requested = result_path.with_name("request-profile-republish")
            issued = result_path.with_name("profile-republished.json")
            if requested.exists() and not issued.exists():
                began = time.monotonic_ns()
                speaker_days, roles = speaker_control(endpoints, requested.read_text())
                lab.publish(issued, {"roles": roles, "began_ns": began, "ended_ns": time.monotonic_ns()})
            if time.monotonic() >= next_sample:
                speaker_days, _ = speaker_control(endpoints)
                next_sample = time.monotonic() + 10
            account = status["accounting"]
            connectivity = status.get("exit_connectivity", {})
            announcements = account.get("monthly_service", {}).get("announcements")
            events = sorted({item["event_kind"] for item in status.get("route_history", [])})
            row = {"monotonic_ns": time.monotonic_ns(), "day": account["day_index"],
                   "clock_status": status.get("clock_status", "unknown"),
                   "speaker_days": speaker_days,
                   "announcements": announcements, "events": events,
                   "neighbors": len(status["neighbors"]), "epoch": connectivity.get("key_epoch"),
                   "state": status["connection_state"]["state"],
                   "selected": bool(status.get("active_exit_first_hop")),
                   "identity_verified": connectivity.get("identity_verified")}
            journal.write(json.dumps(row) + "\n")
            time.sleep(0.5)
    return json.loads((work / "soak").read_text())


def main():
    # Keep the canonical qualification workload byte-for-byte identical during
    # its multihour run. These alternatives only exist within this observer process.
    lab.SCRIPT = Path(__file__).resolve()
    lab.app_soak = exercise
    from functools import partial
    lab.sample_soak = partial(observe, endpoints=enable_profile_control())
    lab.main()


if __name__ == "__main__":
    main()
