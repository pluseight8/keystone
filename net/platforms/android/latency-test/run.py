#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Run the Android TCP/HTTPS workload on a Linux JVM inside fresh private namespaces."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ANDROID = HERE.parent
LINUX = ANDROID.parent / "linux"
sys.path.insert(0, str(ANDROID))

from emulator_internet import ExitFixture, LOCAL4, LOCAL6, NAT4, NAT6, SERVICE4, SERVICE6
from emulator_regression import load_summary
from idle_counters import require, require_isolation
from netns_lab import inside


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def isolated():
    require_isolation()
    require(os.getpid() == 1 and os.geteuid() == 0, "requires fresh user and PID namespaces")
    mapping = Path("/proc/self/uid_map").read_text().split()
    require(len(mapping) == 3 and mapping[0] == "0" and int(mapping[1]) > 0 and mapping[2] == "1",
            "use unshare -Ur as an unprivileged account")
    links = json.loads(subprocess.check_output(["ip", "-j", "link", "show"]))
    require([item["ifname"] for item in links] == ["lo"], "expected only loopback")


def counters(fixture, queue=None):
    with inside(fixture.gw):
        rows = json.loads(subprocess.check_output(["ip", "-s", "-j", "link", "show", "dev", "ks0"]))
    require(len(rows) == 1 and rows[0]["ifname"] == "ks0", "expected the exit's TUN device")
    if queue is not None:
        require(rows[0]["txqlen"] == queue, "exit link queue changed")
    stats = rows[0]["stats64"]
    values = {d + "_" + k: stats[d][k] for d in ("rx", "tx") for k in ("bytes", "packets", "dropped", "errors")}
    require(all(type(v) is int and v >= 0 for v in values.values()), "invalid link counters")
    return rows[0]["txqlen"], values


def interrupted_transfer(command, work, fixture, family):
    """Hold the same application and client worker open. Stop only the controlled exit."""
    # Do not include the worker's stdout in an application receipt.
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    try:
        def wait_for(name):
            def ready():
                require(proc.poll() is None, "application ended during transfer")
                return (work / name).is_file()
            fixture.wait(ready, 100)

        wait_for("prefix")
        require(not (work / "interrupted").exists(), "transfer ended before exit interruption")
        fixture.stop(fixture.node)
        fixture.release_download()
        wait_for("interrupted")
        partial = work / "partial"
        require(digest(partial) == "32282307041a5d59732b23c2741fcaf9cd5aa04e57168696e7d8029be05e37f5",
                "missing HTTPS prefix")
        fixture.start_gateway()
        (work / "restarted").touch(exist_ok=False)
        require(proc.wait(timeout=150) == 0, "application failed during recovery")
        match = re.fullmatch(b"PASS resumed " + family.encode() + rb" (timeout|socket|eof)", (work / "result").read_bytes())
        require(match and not partial.exists(), "did not verify the restored file")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    records = [json.loads(row) for row in fixture.evidence.read_bytes().splitlines() if b"https-" in row]
    expected = [dict(service="https-" + kind, source=NAT4 if family == "v4" else NAT6)
                for kind in ("initial", "release", "resume")]
    require(records == expected, "unexpected exit transfer sequence")
    return dict(family=family, interruption=match[1].decode(), saved_bytes=524288, resumed_bytes=1572864,
                verified_bytes=2097152)


def trial(args, work):
    isolated()
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    probe = ANDROID / "probe/LoadProbe.java"
    driver = HERE / "PrivateLoad.java"
    inputs = dict(client=args.client, gateway=args.gateway, driver=driver, probe=probe,
                  server=LINUX / "internet_fixture.py")
    recovery = []
    if args.resume:
        inputs.update(recovery=HERE / "PrivateRecovery.java", reader=ANDROID / "probe/RangeProbe.java")
        recovery = [inputs["recovery"], inputs["reader"]]
    hashes = {name: digest(path) for name, path in inputs.items()}
    java = args.jdk / "bin"
    classes = work / "classes"
    classes.mkdir()
    subprocess.run([java / "javac", "-encoding", "UTF-8", "-proc:none", "-d", classes, driver, probe, *recovery],
                   timeout=120, check=True)
    client = work / "client"
    identity = json.loads(subprocess.check_output([args.client, "keygen", "--state-dir", client], timeout=30))
    with ExitFixture(args.client, identity["node_id"], work, work / "fixture.jsonl",
                     gateway_binary=args.gateway, bridge_nodelay=args.bridge_nodelay) as fixture:
        # Only the JVM for this one test trusts the private server certificate.
        trust = work / "test.p12"
        subprocess.run([java / "keytool", "-importcert", "-noprompt", "-storepass", "changeit", "-alias", "lab",
                        "-keystore", trust, "-file", fixture.ca], timeout=60, check=True)
        initial, _ = counters(fixture)
        if args.queue is not None:
            with inside(fixture.gw):
                subprocess.run(["ip", "link", "set", "dev", "ks0", "txqueuelen", str(args.queue)], check=True)
        length, before = counters(fixture, args.queue or initial)
        command = [
            sys.executable, "-B", LINUX / "ip_client.py", "--binary", args.client, "--state-dir", client,
            "--exit-id", fixture.pin, "--contact", f"{fixture.pin}@-,127.0.0.1:{fixture.protected_port}",
            "--dns", SERVICE4, "--dns", SERVICE6, "--assigned", LOCAL4, "--assigned", LOCAL6,
            "--restarts", "0", "--", java / "java", f"-Djavax.net.ssl.trustStore={trust}",
            "-Djavax.net.ssl.trustStorePassword=changeit", "-cp", classes,
        ]
        if args.resume:
            command.extend(["org.keystone.net.probe.PrivateRecovery", args.resume, work])
            measurements = [interrupted_transfer(command, work, fixture, args.resume)]
            verified = measurements[0]["verified_bytes"]
        else:
            command.append("org.keystone.net.probe.PrivateLoad")
            if args.upload:
                command.append("--upload")
            result = subprocess.run(command, capture_output=True, check=True, timeout=380)
            measurements = load_summary(result.stdout, upload=args.upload)
            verified = sum(row["verified_mib"] * 1048576 for row in measurements)
        _, after = counters(fixture, length)
        delta = {key: final - before[key] for key, final in after.items()}
        require(all(n >= 0 for n in delta.values()), "exit counters moved backwards")
        require(not fixture.direct_connections and not fixture.direct_bytes and fixture.node.poll() is None,
                "unexpected direct traffic or gateway failure")
        require(delta["rx_bytes" if args.upload else "tx_bytes"] >= verified,
                "verified payload missing from the exit interface")
    isolated()
    require(hashes == {name: digest(path) for name, path in inputs.items()}, "inputs changed during measurement")
    return dict(platform="Linux JVM", kernel=platform.release(), sha256=hashes, bridge_nodelay=args.bridge_nodelay,
                direction="resume" if args.resume else "upload" if args.upload else "download",
                original_queue=initial, queue_packets=length, ks0=delta, measurements=measurements)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk", type=Path, required=True, help="JDK 17 or newer with java, javac and keytool")
    parser.add_argument("--client", type=Path, required=True, help="Linux keystone-node binary")
    parser.add_argument("--gateway", type=Path, help="second Linux build, defaults to the client")
    parser.add_argument("--queue", type=int, choices=(16, 32, 64, 128, 256, 500),
                        help="only change the private gateway's TUN queue for this run")
    parser.add_argument("--bridge-nodelay", action="store_true", help="set TCP_NODELAY on the lab bridge")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--upload", action="store_true", help="measure TCP replies during checksummed HTTPS POSTs")
    action.add_argument("--resume", choices=("v4", "v6"), help="verify byte range recovery across a real exit restart")
    args = parser.parse_args()
    args.client = args.client.resolve(strict=True)
    args.gateway = (args.gateway or args.client).resolve(strict=True)
    args.jdk = args.jdk.resolve(strict=True)
    isolated()
    with tempfile.TemporaryDirectory(prefix="keystone-jvm-") as work:
        result = trial(args, Path(work))
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
