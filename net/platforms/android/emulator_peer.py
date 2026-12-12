#!/usr/bin/env python3
"""A pinned Linux peer for Android emulator tests. Never changes the host routing table."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import selectors
import socket
import struct
import subprocess
import sys
import tempfile


def serve(sock_fd, host_ns):
    # This subprocess starts under unshare --user --map-root-user --net.
    if os.readlink("/proc/self/ns/net") == host_ns:
        raise RuntimeError("expected isolated namespace")
    with socket.socket(fileno=sock_fd) as handoff:
        tun = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
        fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH22x", b"ks0", 0x1001))
        for args in [("link", "set", "ks0", "mtu", "1280", "up"),
                     ("addr", "add", "192.0.2.2/32", "dev", "ks0"),
                     ("route", "add", "192.0.2.1/32", "dev", "ks0"),
                     ("-6", "addr", "add", "2001:db8:1::2/128", "dev", "ks0", "nodad"),
                     ("-6", "route", "add", "2001:db8:1::1/128", "dev", "ks0")]:
            subprocess.run(["ip", *args], check=True)
        with contextlib.ExitStack() as stack:
            sel = stack.enter_context(selectors.DefaultSelector())
            for family, address in [(socket.AF_INET, "192.0.2.2"), (socket.AF_INET6, "2001:db8:1::2")]:
                for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                    fixture = stack.enter_context(socket.socket(family, kind))
                    fixture.bind((address, 9000))
                    if kind == socket.SOCK_STREAM:
                        fixture.listen(2)
                    sel.register(fixture, selectors.EVENT_READ, kind)
            sel.register(handoff, selectors.EVENT_READ)
            socket.send_fds(handoff, [b"T"], [tun])
            os.close(tun)
            while True:
                for key, _ in sel.select():
                    if key.fileobj == handoff:
                        return
                    if key.data == socket.SOCK_STREAM:
                        conn, address = key.fileobj.accept()
                        with conn:
                            conn.settimeout(4)
                            data = conn.recv(512)
                            if address[0] in ("192.0.2.1", "2001:db8:1::1"):
                                conn.sendall(b"TCP peer: " + data)
                    else:
                        data, address = key.fileobj.recvfrom(512)
                        if address[0] in ("192.0.2.1", "2001:db8:1::1"):
                            key.fileobj.sendto(b"UDP peer: " + data, address)


def run_peer(binary, node_id, signed_invitation=False):
    first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with first, second, tempfile.TemporaryDirectory() as state:
        child = subprocess.Popen(["unshare", "--user", "--map-root-user", "--net", sys.executable,
            __file__, "--serve", str(second.fileno()), "--host-ns", os.readlink("/proc/self/ns/net")], pass_fds=(second.fileno(),))
        second.close()
        try:
            get = socket.recv_fds(first, 8, 1)
            if get[0] != b"T" or len(get[1]) != 1:
                raise RuntimeError("TUN handoff failed")
            fd = get[1][0]
            try:
                peer = subprocess.Popen([binary, "peer", "--peer-id", node_id, "--state-dir", state,
                    "--pair", "192.0.2.2,192.0.2.1", "--pair", "2001:db8:1::2,2001:db8:1::1"],
                    stdin=fd, stdout=subprocess.PIPE if signed_invitation else None, text=True)
            finally:
                os.close(fd)
            try:
                if signed_invitation:
                    cfg = json.loads(peer.stdout.readline())
                    invite = Path(state, "peer.json")
                    contact = "10.0.2.2:" + cfg["tls"].rsplit(":", 1)[1]
                    pin = subprocess.check_output([binary, "invite", "--state-dir", state,
                        "--tls-endpoint", contact, "--output", invite], text=True).strip()
                    if pin != cfg["node_id"]:
                        raise RuntimeError("fixture invitation and live peer identities differ")
                    cfg["invitation"] = invite.read_text()
                    print(json.dumps(cfg), flush=True)
                peer.wait()
            finally:
                if peer.poll() is None:
                    peer.terminate()
                    peer.wait()
        finally:
            first.close()
            child.wait(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--host-ns", help=argparse.SUPPRESS)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--device-id")
    parser.add_argument("--signed-invitation", action="store_true",
                        help="include the test peer's signed invitation for the emulator host alias")
    args = parser.parse_args()
    if args.serve is not None:
        try:
            serve(args.serve, args.host_ns)
        except KeyboardInterrupt:
            pass
    else:
        if not (args.binary and args.device_id):
            parser.error("--binary and --device-id required")
        try:
            run_peer(args.binary, args.device_id, args.signed_invitation)
        except KeyboardInterrupt:
            pass
