#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Check manual reconnect timing against one consenting Economy peer on loopback."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from cli_lab import control, process, read_node
from participant_graph_lab import require_isolation


def counters(peer):
    state = control(peer, "status")
    if state["active_profile"] != "Economy":
        raise RuntimeError("expected Economy")
    ledger = state["accounting"]["daily_service"]
    return (ledger["inbound_handshakes_started"], ledger["inbound_refused_before_handshake"],
            ledger["budget_denials"], bool(state["neighbors"]))


def attempt(binary, device, peer, start):
    before = counters(peer)
    contact = peer["node_id"] + "@-," + peer["tls_tcp_addr"]
    began = time.monotonic()
    with process([binary, "join", "--state-dir", device, "--contact", contact]) as join:
        while time.monotonic() - began < 4:
            actual = counters(peer)
            if actual[3] or actual[1] > before[1]:
                break
            if join.poll() is not None:
                raise RuntimeError("client stopped")
            time.sleep(.05)
        else:
            raise TimeoutError("no response from local test peer")
    until = time.monotonic() + 3
    while counters(peer)[3]:
        if time.monotonic() > until:
            raise TimeoutError("client did not disconnect")
        time.sleep(.05)
    return dict(start_ms=round((began - start)*1000), connected=actual[3],
                admitted=actual[0]-before[0], refused=actual[1]-before[1],
                budget_denials=actual[2]-before[2])


def exercise(binary, work):
    device = work / "identity"
    local = json.loads(subprocess.check_output([binary, "keygen", "--state-dir", device]))["node_id"]
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        endpoint = "127.0.0.1:" + str(reserve.getsockname()[1])
        with process([binary, "start", "--state-dir", work / "test-peer",
                      "--bind-tls-tcp", "127.0.0.1:0", "--control-port", "0",
                      "--contact", local + "@-," + endpoint]) as proc:
            peer = read_node(proc)
            start = time.monotonic()
            rows = []
            for offset in (0, 2, 4, 12):
                time.sleep(max(0, start + offset - time.monotonic()))
                rows.append(attempt(binary, device, peer, start))
                print(rows[-1], flush=True)
    if [r["connected"] for r in rows] != [True, True, False, True] or not (
            rows[2]["refused"] == rows[2]["budget_denials"] == 1 and rows[2]["admitted"] == 0):
        raise RuntimeError("unexpected Economy test result")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require_isolation()
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with tempfile.TemporaryDirectory() as work:
        result = exercise(args.binary.resolve(), Path(work))
    with args.output.open("x") as stream:
        json.dump({"profile": "Economy", "controlled_loopback": True,
                   "worker_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                   "test_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   "manual_attempts": result}, stream, indent=2)
        stream.write("\n")
