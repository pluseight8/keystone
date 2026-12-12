#!/usr/bin/env python3
"""Exercise the stand-alone CLI and local HTTP control API in private network namespaces."""

import argparse
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from netns_lab import inside, make_namespace, run


def control(node, path, body=None):
    url = node["control_url"] + "api/" + path
    headers = {
        "Authorization": "Bearer " + node["bearer_token"],
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(
        url, data=None if body is None else json.dumps(body).encode(), headers=headers
    )
    # The control token must only travel to local loopback even if shell proxy variables are set.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=3) as reply:
        return None if reply.status == 204 else json.load(reply)


@contextlib.contextmanager
def process(args):
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def read_node(proc):
    lines = []
    for line in proc.stdout:
        lines.append(line)
        if line.strip() == "}":
            return json.loads("".join(lines))
    raise RuntimeError(f"node startup failed ({proc.wait()})")


def check_public_id(binary, root):
    folder = root / "restored"
    seed = folder / "identity.seed"
    command = [binary, "device-id", "--state-dir", folder]

    def refused():
        result = subprocess.run(command, capture_output=True, timeout=5)
        assert result.returncode != 0 and not result.stdout

    refused()
    assert not folder.exists()
    created = json.loads(subprocess.check_output([binary, "keygen", "--state-dir", folder], timeout=5))
    original = seed.stat()
    for _ in range(2):
        output = subprocess.check_output(command, timeout=5)
        assert json.loads(output) == {"node_id": created["node_id"]}
    assert (seed.stat().st_ino, seed.stat().st_mtime_ns) == (original.st_ino, original.st_mtime_ns)
    seed.rename(root / "backup")
    refused()
    assert not list(folder.iterdir())
    seed.symlink_to(root / "backup")
    refused()
    seed.unlink()
    (root / "backup").rename(seed)
    assert json.loads(subprocess.check_output(command, timeout=5)) == {"node_id": created["node_id"]}


def cli_lab(binary):
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    service_ns = make_namespace()
    # Globally scoped numeric IP exercises the ordinary exit policy. This route
    # only exists in these namespaces. The exit and service have no default route.
    destination = "11.12.13.14"
    run("ip", "link", "add", "labgw", "type", "veth", "peer", "name", "labsvc")
    run("ip", "link", "set", "labsvc", "netns", f"/proc/{os.getpid()}/fd/{service_ns}")
    run("ip", "link", "set", "labgw", "up")
    run("ip", "addr", "add", "192.0.2.1/30", "dev", "labgw")
    run("ip", "route", "add", destination, "via", "192.0.2.2")
    with inside(service_ns):
        run("ip", "link", "set", "labsvc", "up")
        run("ip", "addr", "add", "192.0.2.2/30", "dev", "labsvc")
        run("ip", "addr", "add", destination + "/32", "dev", "lo")
        listener = socket.create_server((destination, 0))
        listener.settimeout(8)
    os.close(service_ns)
    with (
        listener,
        tempfile.TemporaryDirectory() as work,
        contextlib.ExitStack() as stack,
    ):
        check_public_id(binary, Path(work))
        port = listener.getsockname()[1]
        policy = {
            "allow_tcp": True,
            "allow_udp": False,
            "allow_dns": False,
            "allow_ipv4": True,
            "allow_ipv6": False,
            "allow_nat64": False,
            "allowed_ports": [port],
            "denied_ports": [],
            "max_concurrent_flows": 4,
            "max_bandwidth_bps": 1_000_000,
            "region_hint": "netns",
        }
        policy_file = Path(work, "policy.json")
        policy_file.write_text(json.dumps(policy))

        def node(name, args):
            proc = stack.enter_context(
                process([binary, "start", "--state-dir", Path(work, name), *args])
            )
            details = read_node(proc)
            assert control(details, "status")["active_profile"] == "Economy"
            control(
                details,
                "underlay",
                {
                    "link_type": "Ethernet",
                    "metered": False,
                    "roaming": False,
                    "os_data_saver": False,
                    "captive_portal": False,
                    "interface_id": "fixture",
                    "battery_percent": 100,
                    "charging": True,
                    "thermal": "Nominal",
                    "own_app_active_load": False,
                },
            )
            return proc, details

        def peer(n):
            return n["node_id"] + "@" + n["quic_addr"] + "," + n["tls_tcp_addr"]

        _, exit_node = node("exit", ["--exit", "--exit-policy", policy_file])
        invite = Path(work, "relay-invite.json")
        _, relay = node(
            "relay", ["--relay", "--contact", peer(exit_node), "--write-invite", invite]
        )
        bad = Path(work, "modified.json")
        record = json.loads(invite.read_text())
        record["body"]["seq_no"] += 1
        bad.write_text(json.dumps(record))
        for pin, path in [(exit_node["node_id"], invite), (relay["node_id"], bad)]:
            denied = subprocess.run(
                [
                    binary,
                    "forward",
                    "--invite",
                    pin + "@" + str(path),
                    "--exit-id",
                    exit_node["node_id"],
                    "--destination",
                    f"{destination}:{port}",
                ],
                capture_output=True,
                check=False,
                timeout=3,
            )
            assert denied.returncode != 0 and not denied.stdout
        for _ in range(80):
            if exit_node["node_id"] in control(relay, "status")["neighbors"]:
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("no exit neighbor")
        forward = stack.enter_context(
            process(
                [
                    binary,
                    "forward",
                    "--invite",
                    relay["node_id"] + "@" + str(invite),
                    "--exit-id",
                    exit_node["node_id"],
                    "--destination",
                    f"{destination}:{port}",
                ]
            )
        )
        bind = forward.stdout.readline().strip()
        if not bind:
            raise RuntimeError(f"forward failed ({forward.wait()})")
        with socket.create_connection(
            ("127.0.0.1", int(bind.rsplit(":", 1)[1])), timeout=5
        ) as app:
            app.sendall(b"fixture request")
            conn, peer_addr = listener.accept()
            with conn:
                conn.settimeout(4)
                assert conn.recv(128) == b"fixture request"
                assert peer_addr[0] == "192.0.2.1"
                conn.sendall(b"fixture response")
            assert app.recv(128) == b"fixture response"
        assert forward.wait(5) == 0
        assert control(relay, "status")["relay_packets_forwarded"] > 0
        usage = control(exit_node, "status")["accounting"]["daily_transit"]
        assert usage["tx_bytes"] >= 15 and usage["rx_bytes"] >= 16
        print(
            "Three CLI processes: manual contact and signed invitation, exit discovery, TCP request and response, exit usage OK"
        )
        control(relay, "roles", {"relay": False, "exit": False})
        assert not control(relay, "status")["assist_allowed"]
        # The keygen path recovers the same on-disk seed without requiring a second active ledger.
        restarted_id = json.loads(
            subprocess.check_output(
                [binary, "keygen", "--state-dir", Path(work, "relay")]
            )
        )["node_id"]
        assert relay["node_id"] == restarted_id
        print("Role revocation and persistent CLI identity OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "target/debug/keystone-node",
    )
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.isolated:
        cli_lab(args.binary)
    else:
        os.execvp(
            "unshare",
            [
                "unshare",
                "--user",
                "--map-root-user",
                sys.executable,
                __file__,
                "--isolated",
                *sys.argv[1:],
            ],
        )
