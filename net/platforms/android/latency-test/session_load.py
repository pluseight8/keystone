#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Measure real application echoes with the Android native policy on an isolated Linux TUN."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ANDROID = HERE.parent
LINUX = ANDROID.parent / "linux"
sys.path.insert(0, str(ANDROID))

from session_lab import APP, endpoint, inside, require, send, start_nodes
from emulator_regression import load_summary
from internet_fixture import SERVICE4, SERVICE6, certificate
from idle_counters import require_isolation

SITE = (SERVICE4, SERVICE6)
INTERVALS = {"Economy": 120, "Normal": 20, "Low Latency": 10}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def private_underlay():
    require_isolation()
    require(os.getpid() == 1 and os.geteuid() == 0, "fresh user and PID namespaces required")
    mapping = Path("/proc/self/uid_map").read_text().split()
    require(len(mapping) == 3 and mapping[0] == "0" and int(mapping[1]) > 0 and mapping[2] == "1",
            "use an unprivileged account")
    require(socket.if_nameindex() == [(1, "lo")], "loopback-only underlay required")


def run(*command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, **kwargs).stdout


def rate_limit(mbit):
    # This queue exists on the new loopback device only. Its two TLS
    # directions are separate Linux flows. No rule on a host device changes.
    run("ip", "link", "set", "lo", "mtu", "1500", "up")
    run("tc", "qdisc", "add", "dev", "lo", "root", "fq", "maxrate", f"{mbit}mbit",
        "flow_limit", "1000", "limit", "4096", "quantum", "3000", "initial_quantum", "15000")
    return counters(mbit)


def counters(mbit):
    rows = json.loads(run("tc", "-s", "-j", "qdisc", "show", "dev", "lo"))
    require(len(rows) == 1 and rows[0]["kind"] == "fq" and rows[0]["root"] is True and
            rows[0]["options"]["maxrate"] == mbit * 125000, "wrong TLS rate")
    result = {k: rows[0][k] for k in ("bytes", "packets", "drops", "requeues")}
    require(all(type(n) is int and n >= 0 for n in result.values()), "invalid qdisc statistics")
    return result


def tun_counters(namespace):
    with inside(namespace):
        rows = json.loads(run("ip", "-s", "-j", "link", "show", "dev", "ks0"))
    require(len(rows) == 1 and rows[0]["ifname"] == "ks0", "missing private TUN")
    stats = rows[0]["stats64"]
    result = {f"{direction}_{key}": stats[direction][key]
              for direction in ("rx", "tx") for key in ("bytes", "packets", "dropped", "errors")}
    require(all(type(n) is int and n >= 0 for n in result.values()), "invalid TUN statistics")
    return result


def checked_delta(before, after, total, key):
    delta = {field: n - before[field] for field, n in after.items()}
    require(all(n >= 0 for n in delta.values()) and delta[key] >= total, "missing transfer bytes")
    return delta


def service(stack, site, work):
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)

    log = work / "service.jsonl"
    output = stack.enter_context(log.open("xb"))
    # The service is the other endpoint of the TUN, with no forwarding
    # or NAT. Expect the assigned client address on every accepted socket.
    command = ("import sys,pathlib; sys.path.insert(0,sys.argv[1]); import internet_fixture as lab; "
               "lab.NAT4,lab.NAT6=sys.argv[3:5]; lab.serve(pathlib.Path(sys.argv[2]),False)")
    with inside(site):
        child = subprocess.Popen([sys.executable, "-IBu", "-c", command, LINUX, work, *APP],
                                 stdin=subprocess.DEVNULL, stdout=output)
    stack.callback(stop, child)
    deadline = time.monotonic() + 15
    while not log.stat().st_size:
        require(child.poll() is None and time.monotonic() < deadline, "private service unavailable")
        time.sleep(.01)
    require(log.read_bytes() == b"SERVICE READY\n", "unexpected startup traffic")
    return log


def prepare_java(jdk, work):
    ca = certificate(work)
    trust = work / "lab.p12"
    java = jdk / "bin"
    run(java / "keytool", "-importcert", "-noprompt", "-alias", "lab", "-storepass", "changeit",
        "-keystore", trust, "-file", ca, timeout=60)
    classes = work / "classes"
    classes.mkdir()
    run(java / "javac", "-encoding", "UTF-8", "-proc:none", "-d", classes, HERE / "PrivateLoad.java",
        ANDROID / "probe/LoadProbe.java", timeout=90)
    hosts = work / "hosts"
    hosts.write_text(f"{SERVICE4} v4.knp.test\n{SERVICE6} v6.knp.test\n")
    return [java / "java", f"-Djdk.net.hosts.file={hosts}", f"-Djavax.net.ssl.trustStore={trust}",
            "-Djavax.net.ssl.trustStorePassword=changeit", "-cp", classes, "org.keystone.net.probe.PrivateLoad"]


def confirm_mode(channel, mode):
    state = dict(link_type="Wifi", metered=False, roaming=False, os_data_saver=False, os_power_saver=False,
                 captive_portal=False, interface_id="wlan0", battery_percent=100, charging=True,
                 thermal="Nominal", own_app_active_load=False, session_mode=mode)
    send(channel, json.dumps(state).encode())
    require(channel.readline(64) == f"{mode} {INTERVALS[mode]}\n".encode(), "unexpected native mode")


def trial(args, work):
    private_underlay()
    initial = rate_limit(args.mbit)
    inputs = dict(client=args.client, gateway=args.gateway, driver=HERE / "PrivateLoad.java",
                  probe=ANDROID / "probe/LoadProbe.java", server=LINUX / "internet_fixture.py")
    hashes = {name: digest(path) for name, path in inputs.items()}
    command = prepare_java(args.jdk, work)
    if args.upload:
        command.append("--upload")
    with ExitStack() as stack:
        app, app_fd = endpoint(stack, APP, SITE)
        site, exit_fd = endpoint(stack, SITE, APP)
        log = service(stack, site, work)
        channels, workers = start_nodes(stack, args.client, app_fd, exit_fd, args.transport, load_exit=args.gateway)
        confirm_mode(channels["client"], args.mode)
        app_before, site_before = tun_counters(app), tun_counters(site)
        with inside(app):
            # No proxy settings and no access to the host DNS cache.
            env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "JAVA_TOOL_OPTIONS", "LANG")}
            probe = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=env, timeout=220)
            require(probe.returncode == 0, "application workload failed")
        confirm_mode(channels["client"], args.mode)
        measures = load_summary(probe.stdout, upload=args.upload)
        name = "https-upload" if args.upload else "https-bulk"
        services = [json.loads(line) for line in log.read_bytes().splitlines()[1:]]
        expected = [dict(service=name, source=source) for row, source in zip(measures, APP)
                    for _ in row["transfers"]]
        require([row for row in services if row["service"] == name] == expected, "unexpected exit transfer")
        require(all(row["service"] in {name, "tcp"} and row["source"] in APP for row in services),
                "unexpected service or source")
        total = sum(row["verified_mib"] * 1048576 for row in measures)
        app_tun = checked_delta(app_before, tun_counters(app), total, "tx_bytes" if args.upload else "rx_bytes")
        site_tun = checked_delta(site_before, tun_counters(site), total, "rx_bytes" if args.upload else "tx_bytes")
        for channel in channels.values():
            send(channel, b"stop")
            require(channel.readline(64) == b"stopped\n", "worker shutdown failed")
        require(all(worker.wait(timeout=10) == 0 for worker in workers), "native control failed")
        final = counters(args.mbit)
    private_underlay()
    require(hashes == {name: digest(path) for name, path in inputs.items()}, "test inputs changed")
    delta = checked_delta(initial, final, total, "bytes")
    return dict(platform="Linux Android native policy", kernel=platform.release(), sha256=hashes,
                mode=args.mode, transport=args.transport, mbit=args.mbit, qdisc=delta,
                app_tun=app_tun, service_tun=site_tun,
                direction="upload" if args.upload else "download", measurements=measures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True, help="Android native Linux test executable")
    parser.add_argument("--gateway", type=Path, help="optional second build for the remote endpoint")
    parser.add_argument("--jdk", type=Path, required=True)
    parser.add_argument("--transport", choices=(4, 6), type=int, default=4)
    parser.add_argument("--mode", choices=tuple(INTERVALS), default="Normal")
    parser.add_argument("--mbit", type=int, choices=(4, 8, 12, 20, 50), default=12)
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    args.client = args.client.resolve(strict=True)
    args.gateway = (args.gateway or args.client).resolve(strict=True)
    args.jdk = args.jdk.resolve(strict=True)
    private_underlay()
    with tempfile.TemporaryDirectory(prefix="knp-native-jvm-") as work:
        data = trial(args, Path(work))
    print(json.dumps(data, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
