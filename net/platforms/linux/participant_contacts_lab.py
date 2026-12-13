#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Verify ordered, explicitly approved personal contacts on a private VPN fixture.

unshare -Urn python3 -B participant_contacts_lab.py --binary PATH --output NEW.json
"""

import argparse
import contextlib
import json
import os
import select
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import participant
import vpn_underlay
from cli_lab import process, read_node
from full_ip_lab import OUTER, UNDERLAY, wait_for
from ip_client import stop
from ip_gateway import worker_command
from netns_lab import inside
from participant_graph_lab import digest, require_isolation
from vpn_underlay_lab import DEVICE, network


def address():
    [row] = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "dev", DEVICE]))
    return row["addr_info"][0]["local"]


def reserve(stack, host):
    sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    sock.bind((host, 0))
    return sock


def contact(pin, sock):
    host, port = sock.getsockname()
    return f"KNPPEER1|{pin}|{host}|{port}"


def select_contact(binary, state, vpn, codes, expected, shutdown=None):
    text = "\n".join(codes)
    approved = tuple(participant.parse_contacts(text))
    original = participant._registered(state)
    cancel, connected, lost = threading.Event(), threading.Event(), threading.Event()

    def deliver(status, count):
        current = participant._registered(state)
        if current["node"] != original["node"] or current["device"] != original["device"]:
            raise RuntimeError("local identity changed")
        if status == "connecting":
            if connected.is_set() or current != original:
                raise RuntimeError("unconfirmed contact replaced a previous selection")
        elif current["peer"] != expected:
            raise RuntimeError("unexpected peer selection")
        elif status == "connected" and count == 1 and not lost.is_set():
            connected.set()
        elif status == "reconnecting" and connected.is_set():
            lost.set()
        else:
            raise RuntimeError("unexpected contact after disconnection")

    timeout = participant._CONTACT_TIMEOUT
    started = time.monotonic()
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(participant.run, binary, state, text, cancel, deliver,
                           vpn=vpn.key, approved_contacts=approved)
        try:
            wait_for(lambda: connected.is_set() or task.done(), 2 * timeout + 8)
            if task.done():
                task.result()
                raise RuntimeError("selection stopped early")
            elapsed = round(1000 * (time.monotonic() - started))
            if shutdown:
                shutdown()
                wait_for(lambda: lost.is_set() or task.done(), 10)
                # The last approved contact is online, but it must not be used
                # by this invocation once a different pin has succeeded.
                if task.done() or not lost.is_set():
                    raise RuntimeError("missing reconnecting status")
                time.sleep(timeout + 1)
                if task.done() or participant.registered_peer(state) != expected:
                    raise RuntimeError("selection did not stay on the same contact")
        finally:
            cancel.set()
            task.result(timeout=10)
    return elapsed


def exercise(binary, work):
    state = work / "participant"
    participant._enroll(binary, state, None, None, None)
    local = participant._registered(state)["node"]
    with network(binary, work, local) as vpn, contextlib.ExitStack() as stack:
        # Keep all endpoints owned by this test. One is outside the VPN route,
        # one accepts TCP without a KNP handshake, two run actual KNP nodes.
        direct = reserve(stack, OUTER)
        direct.listen()
        client = reserve(stack, address())
        with inside(vpn.gateway):
            silent = reserve(stack, address())
            silent.listen()
            worker = stack.enter_context(process(worker_command(
                binary, "start", "--state-dir", work / "peer", "--bind-tls-tcp", UNDERLAY + ":0",
                "--contact", f"{local}@-,{client.getsockname()[0]}:{client.getsockname()[1]}")))
        peer = read_node(worker)
        first = peer["node_id"]
        available = f"KNPPEER1|{first}|{UNDERLAY}|{peer['tls_tcp_addr'].rsplit(':', 1)[1]}"
        same = select_contact(binary, state, vpn, [contact(first, direct), contact(first, silent),
                               available, vpn.contact], first, shutdown=lambda: stop(worker))
        if select.select([direct, silent], [], [], 0)[0] != [silent]:
            raise RuntimeError("the wrong route was used or the silent contact was skipped")
        # A new user-initiated run may now select the other approved ID.
        other = select_contact(binary, state, vpn, [available, vpn.contact], vpn.details["node_id"])
        if participant._device(binary, "device-id", state) != local or not vpn_underlay.alive(vpn.key):
            raise RuntimeError("identity or tunnel changed during selection")
        vpn.drop()
        counts = vpn.verify()
    return {"same_pin_ms": same, "different_pin_ms": other, "single_identity": True,
            "off_route_skipped": True, "silent_contact_tried": True, "traffic": counts,
            "held_after_loss_s": participant._CONTACT_TIMEOUT + 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    binary = args.binary.absolute()
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    files = {"worker": binary, "participant_contacts_lab.py": Path(__file__)}
    for name in ("participant.py", "vpn_underlay.py", "vpn_underlay_lab.py", "client_gui_lab.py"):
        files[name] = Path(__file__).with_name(name)
    hashes = {k: digest(v) for k, v in files.items()}
    result = {"version": 1, "sha256": hashes, "passed": False, "contact_timeout_s": participant._CONTACT_TIMEOUT}
    with args.output.open("x") as output:
        try:
            with tempfile.TemporaryDirectory() as work:
                result.update(exercise(binary, Path(work)))
            result["passed"] = all(digest(v) == hashes[k] for k, v in files.items())
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("test files changed during the run")
    print("Verified contact choice, stable pin after loss and explicit reconnection.")


if __name__ == "__main__":
    main()
