#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Exercise two frozen KNP CLI binaries across the two ends of a private relay path.

Pass independent client, relay and gateway binaries and one eligible transport.
The output contains aggregate counters and digests. A failed transfer exits nonzero.
The optional glibc profile adds an allocator measurement to the forward process.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def exact(conn, count):
    data = bytearray()
    while len(data) < count:
        try:
            part = conn.recv(count - len(data))
        except TimeoutError:
            raise TimeoutError(f"received {len(data)} of {count} bytes") from None
        if not part:
            raise RuntimeError("application stream ended before all expected bytes")
        data.extend(part)
    return bytes(data)


@contextlib.contextmanager
def process(args, err, profile):
    env = dict(os.environ, TOKIO_WORKER_THREADS="2")
    if profile:
        env.update(LD_PRELOAD=str(profile), MEMUSAGE_NO_TIMER="yes")
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=err, text=True, env=env
    ) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def memory_sample(pid):
    fields = {
        r.split(":")[0]: r.split(":")[1].strip()
        for r in Path(f"/proc/{pid}/status").read_text().splitlines()
        if ":" in r
    }
    return {
        "high_water_rss_kib": int(fields["VmHWM"].split()[0]),
        "live_threads": int(fields["Threads"]),
    }


def malloc_receipt(err):
    err.seek(0)
    data = re.sub(r"\x1b\[[0-9;]*m", "", err.read().decode(errors="replace"))
    m = re.search(r"heap total: ([0-9]+), heap peak: ([0-9]+)", data)
    if not m:
        raise RuntimeError("glibc memusage summary unavailable")
    summary = {
        "total_heap_requested_bytes": int(m[1]),
        "peak_tracked_heap_bytes": int(m[2]),
    }
    for op in ("malloc", "realloc", "calloc"):
        row = re.search(
            r"^\s*" + op + r"\|\s*([0-9]+)\s+([0-9]+)\s+([0-9]+)", data, re.MULTILINE
        )
        if not row:
            raise RuntimeError("incomplete glibc allocation summary")
        summary[op] = {
            "calls": int(row[1]),
            "requested_bytes": int(row[2]),
            "failures": int(row[3]),
        }
    bins = re.findall(
        r"^\s*([0-9]+-[0-9]+|large)\s+([0-9]+)\s+(?:<)?[0-9]+%", data, re.MULTILINE
    )
    summary["most_frequent_size_bins"] = [
        {"glibc_bucket": label, "calls": count}
        for count, label in sorted(
            ((int(count), label) for label, count in bins), reverse=True
        )[:3]
    ]
    return summary


def trial(args):
    from cli_lab import control, read_node
    from netns_lab import inside, make_namespace, run

    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    service_ns = make_namespace()
    # The service IP is configured only inside these isolated namespaces; the
    # gateway and service have no default route and the host network is untouched.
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
        assert not subprocess.check_output(["ip", "route", "show", "default"]).strip()
        listener.settimeout(8)
    os.close(service_ns)
    assert not subprocess.check_output(["ip", "route", "show", "default"]).strip()
    binaries = {"client": args.client, "relay": args.relay, "gateway": args.gateway}
    with (
        listener,
        tempfile.TemporaryDirectory() as work,
        contextlib.ExitStack() as stack,
    ):
        work = Path(work)

        def launch(role, argv, mem=None):
            err = stack.enter_context(tempfile.TemporaryFile())
            proc = stack.enter_context(process([binaries[role], *argv], err, mem))
            return proc, err

        def start(role, name, extra):
            proc, _ = launch(role, ["start", "--state-dir", work / name, *extra])
            info = read_node(proc)
            assert control(info, "status")["active_profile"] == "Economy"
            control(
                info,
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
            return proc, info

        def only_endpoint(info):
            q, t = (
                (info["quic_addr"], "-")
                if args.transport == "quic"
                else ("-", info["tls_tcp_addr"])
            )
            if not q or not t:
                raise RuntimeError("required transport unavailable")
            return f"{info['node_id']}@{q},{t}"

        port = listener.getsockname()[1]
        policy = work / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "allow_tcp": True,
                    "allow_udp": False,
                    "allow_dns": False,
                    "allow_ipv4": True,
                    "allow_ipv6": False,
                    "allow_nat64": False,
                    "allowed_ports": [port],
                    "denied_ports": [],
                    "max_concurrent_flows": 4,
                    "max_bandwidth_bps": 100_000_000,
                    "region_hint": "netns",
                }
            )
        )
        exit_proc, gateway = start(
            "gateway", "gateway", ["--exit", "--exit-policy", policy]
        )
        relay_proc, relay = start(
            "relay", "relay", ["--relay", "--contact", only_endpoint(gateway)]
        )
        for _ in range(120):
            if gateway["node_id"] in control(relay, "status")["neighbors"]:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("relay did not establish the pinned neighbor")
        before_frames = control(relay, "status")["relay_packets_forwarded"]
        forward, err = launch(
            "client",
            [
                "forward",
                "--contact",
                only_endpoint(relay),
                "--exit-id",
                gateway["node_id"],
                "--destination",
                f"{destination}:{port}",
            ],
            args.memusage,
        )
        bind = forward.stdout.readline().strip()
        if not bind:
            raise RuntimeError(f"forward failed ({forward.wait()})")
        req = hashlib.shake_256(b"keystone interop request").digest(args.request_bytes)
        res = hashlib.shake_256(b"keystone interop response").digest(args.reply_bytes)
        with socket.create_connection(
            ("127.0.0.1", int(bind.rsplit(":", 1)[1])), timeout=8
        ) as app:
            app.sendall(req)
            conn, remote = listener.accept()
            with conn:
                conn.settimeout(8)
                assert remote[0] == "192.0.2.1"
                assert exact(conn, len(req)) == req
                conn.sendall(res)
                try:
                    assert exact(app, len(res)) == res
                except TimeoutError as e:
                    status = control(relay, "status")
                    raise RuntimeError(
                        json.dumps(
                            {
                                "error": str(e),
                                "relay_frames": status["relay_packets_forwarded"],
                                "relay_policy_blocks": status[
                                    "relay_packets_blocked_policy"
                                ],
                                "queued_transit": status["scheduler"][
                                    "current_transit_bytes"
                                ],
                                "exit_usage": control(gateway, "status")["accounting"][
                                    "daily_transit"
                                ],
                            }
                        )
                    ) from None
                sample = {
                    "client": memory_sample(forward.pid),
                    "relay": memory_sample(relay_proc.pid),
                    "gateway": memory_sample(exit_proc.pid),
                }
        assert forward.wait(8) == 0
        frames = control(relay, "status")["relay_packets_forwarded"] - before_frames
        assert frames > 0
        record = {
            "protocol": "KNP 1.0",
            "role_sha256": {role: sha(binary) for role, binary in binaries.items()},
            "tokio_worker_threads": 2,
            "only_transport_offered_on_both_hops": args.transport,
            "verified_request_bytes": len(req),
            "verified_reply_bytes": len(res),
            "request_sha256": hashlib.sha256(req).hexdigest(),
            "reply_sha256": hashlib.sha256(res).hexdigest(),
            "forwarded_relay_packets": frames,
            "live_process_sample": sample,
            "exit_observed_as_service_source": True,
            "successful_client_exit": True,
        }
        if args.memusage:
            record["instrumented_client_glibc_allocations"] = malloc_receipt(err)
            record["instrument_library_sha256"] = sha(args.memusage)
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("client", "relay", "gateway"):
        parser.add_argument("--" + name, type=Path, required=True, metavar="BINARY")
    parser.add_argument("--transport", choices=["tls", "quic"], required=True)
    parser.add_argument("--request-bytes", type=int, default=32768)
    parser.add_argument("--reply-bytes", type=int, default=49152)
    parser.add_argument(
        "--memusage",
        type=Path,
        help="optional glibc libmemusage.so for the client only",
    )
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__:
        parser.error("run Python with assertions enabled")
    if (
        min(args.request_bytes, args.reply_bytes) < 1
        or max(args.request_bytes, args.reply_bytes) > 2**20
    ):
        parser.error("payload lengths must be between 1 byte and 1 MiB")
    if not args.isolated:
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
    print(json.dumps(trial(args), indent=2))


if __name__ == "__main__":
    main()
