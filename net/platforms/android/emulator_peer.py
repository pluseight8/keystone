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
import time


def serve_echoes(sel, handoff, *, sources=("192.0.2.1", "2001:db8:1::1"), lifetime=4):
    """Keep both IP families and UDP available while an old TCP path drains."""
    clients = {}
    markers = (b"ready", b"ks-verify")

    def drop(conn):
        sel.unregister(conn)
        clients.pop(conn)
        conn.close()

    try:
        while True:
            now = time.monotonic()
            for conn, deadline in list(clients.items()):
                if now >= deadline:
                    drop(conn)
            timeout = max(0, min(clients.values()) - now) if clients else None
            for key, events in sel.select(timeout):
                sock = key.fileobj
                if sock is handoff:
                    return
                if key.data == socket.SOCK_STREAM:
                    try:
                        conn, address = sock.accept()
                    except ConnectionAbortedError:
                        continue
                    if address[0] not in sources or len(clients) >= 16:
                        conn.close()
                        continue
                    conn.setblocking(False)
                    sel.register(conn, selectors.EVENT_READ, b"")
                    clients[conn] = time.monotonic() + lifetime
                elif key.data == socket.SOCK_DGRAM:
                    data, address = sock.recvfrom(512)
                    if address[0] in sources and data == b"ks-verify":
                        sock.sendto(b"UDP peer: " + data, address)
                else:
                    try:
                        if events & selectors.EVENT_WRITE:
                            remaining = key.data[sock.send(key.data):]
                            if remaining:
                                sel.modify(sock, selectors.EVENT_WRITE, remaining)
                            else:
                                drop(sock)
                            continue
                        chunk = sock.recv(512)
                        data = key.data + chunk
                        if not chunk or not any(marker.startswith(data) for marker in markers):
                            drop(sock)
                        elif data in markers:
                            sel.modify(sock, selectors.EVENT_WRITE, b"TCP peer: " + data)
                        else:
                            sel.modify(sock, selectors.EVENT_READ, data)
                    except BlockingIOError:
                        continue
                    except ConnectionError:
                        drop(sock)
    finally:
        for conn in list(clients):
            drop(conn)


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
                        fixture.listen(16)
                    sel.register(fixture, selectors.EVENT_READ, kind)
            sel.register(handoff, selectors.EVENT_READ)
            socket.send_fds(handoff, [b"T"], [tun])
            os.close(tun)
            serve_echoes(sel, handoff)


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
