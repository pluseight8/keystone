#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Run only in unshare -Urn. Test an app on an existing private OpenVPN."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time

import internet_fixture
import openvpn_lab
import participant
from full_ip_lab import UNDERLAY, wait_for
from ip_client import stop
from netns_lab import inside, run
from participant_graph_lab import digest, require_isolation
from vpn_underlay_lab import DEVICE

HERE = Path(__file__).absolute().parent


def serve(fds):
    with socket.socket(fileno=fds[0]) as tcp, socket.socket(fileno=fds[1]) as udp, \
            socket.socket(fileno=fds[2]) as dns:
        while True:
            for ready in select.select([tcp, udp, dns], [], [])[0]:
                if ready is tcp:
                    conn, _ = tcp.accept()
                    with conn:
                        conn.settimeout(2)
                        conn.sendall(conn.recv(128))
                else:
                    data, addr = ready.recvfrom(1024)
                    ready.sendto(internet_fixture.dns_answer(data) if ready is dns else data, addr)


def exchange(port, kind):
    with socket.socket(type=kind) as sock:
        sock.settimeout(1.5)
        sock.connect((UNDERLAY, port))
        payload = os.urandom(64)
        sock.sendall(payload)
        if sock.recv(128) != payload:
            raise RuntimeError("incorrect echo")


def app(work, port):
    if {name for _, name in socket.if_nameindex()} != {"lo", "kvpn0"}:
        raise RuntimeError("app has unexpected links")
    if Path("/etc/resolv.conf").read_text() != f"nameserver {UNDERLAY}\n":
        raise RuntimeError("unexpected resolver")
    if socket.gethostbyname(internet_fixture.NAME4) != internet_fixture.SERVICE4:
        raise RuntimeError("no response from isolated resolver")
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        exchange(port, kind)
    (work / "online").touch()
    wait_for(lambda: (work / "cut").exists())
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        try:
            exchange(port, kind)
        except OSError:
            continue
        raise RuntimeError("app reached direct control after loss")
    (work / "isolated").touch()


def exercise(binary, work):
    device = work / "identity"
    participant._enroll(binary, device, None, None, None)
    with openvpn_lab.network(binary, work, participant._registered(device)["node"]) as vpn, \
            contextlib.ExitStack() as stack:
        # Only the disposable provider can supply a default route.
        run("ip", "route", "add", "default", "dev", DEVICE)
        with inside(vpn.gateway):
            tcp = stack.enter_context(socket.socket())
            udp = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
            dns = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
            tcp.bind((UNDERLAY, 0))
            tcp.listen(4)
            port = tcp.getsockname()[1]
            udp.bind((UNDERLAY, port))
            dns.bind((UNDERLAY, 53))
            fds = (tcp.fileno(), udp.fileno(), dns.fileno())
            peer = subprocess.Popen([sys.executable, "-B", __file__, "--serve", *map(str, fds)], pass_fds=fds)
        stack.callback(stop, peer)
        command = [sys.executable, "-EsB", HERE / "vpn_application.py", "--dns", UNDERLAY,
                   "--vpn-interface", vpn.key, "--"]
        launcher = subprocess.Popen([*command, sys.executable, "-B", __file__, "--app", work, "--port", str(port)])
        stack.callback(stop, launcher)
        wait_for(lambda: (work / "online").exists() or launcher.poll() is not None, 18)
        if launcher.poll() is not None:
            raise RuntimeError("application did not complete traffic check")
        vpn.drop()
        time.sleep(.5)
        (work / "cut").touch()
        if launcher.wait(timeout=12) != 0 or not (work / "isolated").exists():
            raise RuntimeError("application did not survive VPN loss")
        counts = vpn.verify()
        if not counts["udp"] or not counts["tcp"]:
            raise RuntimeError("tunnel did not carry both TCP and UDP")
        # A normal application really can reach both test services directly.
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            exchange(port, kind)
        denied = subprocess.run([*command, "true"], capture_output=True, timeout=6)
        if denied.returncode != 2:
            raise RuntimeError("missing adapter accepted on relaunch")
        return {"personal_vpn_only": True, "provider": "OpenVPN", "version": vpn.version,
                "dns": True, "tcp": True, "udp": True, "app_survives_loss": True,
                "traffic_stopped": True, "direct_controls": 2, "counters": counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--serve", type=int, nargs=3, help=argparse.SUPPRESS)
    parser.add_argument("--app", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        return serve(args.serve)
    if args.app:
        return app(args.app, args.port)
    require_isolation()
    if not args.binary or not args.output:
        parser.error("--binary and --output are required")
    with tempfile.TemporaryDirectory() as work:
        result = exercise(args.binary.resolve(), Path(work))
    result["sha256"] = {name: digest(HERE / (name + ".py")) for name in
                        ["vpn_application_lab", "vpn_application", "vpn_underlay", "openvpn_lab", "ip_client"]}
    result["pasta"] = subprocess.check_output(["pasta", "--version"], text=True).splitlines()[0]
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print("Existing VPN carried DNS, TCP and UDP. The isolated application stayed open on loss.")


if __name__ == "__main__":
    main()
