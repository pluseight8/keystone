# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Independent DNS on the emulator underlay inside the disposable network namespace."""

from collections import Counter
from contextlib import ExitStack
import os
import re
import socket
import socketserver
import struct
import threading

from emulator_nearby import require


STAGES = ("before", "active", "gateway-down", "recovered", "after")
SUFFIX = b"\x03knp\x04test\0"
NAMES = re.compile(rb"\x0fks-([0-9a-f]{12})\x02v([46])\x03knp\x04test\0")
ANSWERS = {b"4": (1, socket.inet_pton(socket.AF_INET, "192.0.2.76")),
           b"6": (28, socket.inet_pton(socket.AF_INET6, "2001:db8::76"))}


def answer(query):
    """Ignore unrelated Android connectivity checks. Count even a malformed lab query."""
    name = query[12:].lower()
    if SUFFIX not in name:
        return None, None
    match = NAMES.match(name)
    if not match or query[2] & 0xf8 or query[4:6] != b"\0\1":
        return "unexpected", None
    record, family = match.groups()
    kind, address = ANSWERS[family]
    question = query[12:16 + match.end()]
    if question[match.end():] != struct.pack("!HH", kind, 1):
        return "unexpected", None
    response = (query[:2] + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0) + question + b"\xc0\x0c" +
                struct.pack("!HHIH", kind, 1, 0, len(address)) + address)
    return (record.decode(), family.decode()), response


class DnsControls:
    def __init__(self):
        self.received = Counter()
        self.expected = Counter()
        self.used = set()
        self.lock = threading.Lock()
        self.stage = 0
        self.stack = ExitStack()
        self.threads = []

    def __enter__(self):
        require(os.geteuid() == 0 and os.environ.get("KNP_OUTER_NETNS")
                and os.readlink("/proc/self/ns/net") != os.environ["KNP_OUTER_NETNS"],
                "Expected isolated DNS controls")
        with ExitStack() as stack:
            for cls in (socketserver.UDPServer, socketserver.TCPServer):
                server = stack.enter_context(cls(("127.0.0.1", 53), self.handler()))
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                self.threads.append(thread)
                stack.callback(server.shutdown)
            self.stack = stack.pop_all()
        return self

    def handler(self):
        controls = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    if isinstance(self.request, tuple):
                        query, sock = self.request
                        response = controls.receive(query)
                        if response:
                            sock.sendto(response, self.client_address)
                    else:
                        self.request.settimeout(2)
                        with self.request.makefile("rb") as stream:
                            size = int.from_bytes(stream.read(2), "big")
                            if not 12 <= size <= 4096:
                                raise ValueError()
                            query = stream.read(size)
                            if len(query) != size:
                                raise ValueError()
                            response = controls.receive(query)
                            if response:
                                self.request.sendall(struct.pack("!H", len(response)) + response)
                except (OSError, ValueError):
                    with controls.lock:
                        controls.received["incomplete"] += 1
        return Handler

    def receive(self, query):
        marker, response = answer(query)
        if marker is not None:
            with self.lock:
                self.received[marker] += 1
        return response

    def verify(self):
        with self.lock:
            require(self.received == self.expected, "Unexpected direct Android DNS traffic")

    def check(self, guest, stage):
        require(self.stage < len(STAGES) and stage == STAGES[self.stage], "Unexpected Android DNS phase")
        direct = stage in ("before", "after")

        def boundary():
            require(guest.tunnel_routes() == (not direct, not direct), "VPN routes changed during DNS control")
            require(len(self.threads) == 2 and all(t.is_alive() for t in self.threads),
                    "Missing independent Android DNS listener")
            self.verify()

        boundary()
        record = guest.probe_start("dns-path")
        require(re.fullmatch(r"[0-9a-f]{12}", record) and record not in self.used, "Repeated DNS control")
        self.used.add(record)
        rows = guest.probe_result(record, "PASS DNS paths", timeout=60)
        network = "wifi" if direct else "vpn"
        outcome = "direct" if direct else "(?:timeout|unreachable)" if stage == "gateway-down" else "exit"
        require(len(rows) == 3 and rows[-1] == "PASS DNS paths" and all(
            re.fullmatch(f"DNS PATH {network} {kind} {outcome}", row)
            for row, kind in zip(rows, ("A", "AAAA"))), "Unexpected Android default DNS result")
        if direct:
            self.expected.update((record, family) for family in ("4", "6"))
        boundary()
        self.stage += 1
        print("KNP:dns:" + stage, flush=True)

    def __exit__(self, exc_type, exc, traceback):
        self.stack.close()
        if exc_type is None:
            self.verify()
            require(self.stage == len(STAGES), "Incomplete Android DNS controls")
