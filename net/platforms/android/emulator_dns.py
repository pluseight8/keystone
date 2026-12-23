# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Independent DNS on the emulator underlay inside the disposable network namespace."""

from collections import Counter
from contextlib import ExitStack
import os
import re
import socket
import socketserver
import struct
import subprocess
import threading

from emulator_nearby import require
from emulator_protection import agrees_with_android


STAGES = ("before", "active", "gateway-down", "recovered", "after")
UPGRADE_STAGES = ("before", "active", "after", *STAGES)
LOCKDOWN_STAGES = (*STAGES[:-1], "forced-stop", "reboot", "after")
# The backup guest can exercise recovery even when the independent setup
# guest fails at force-stop. Never count it as a stopped-process DNS test.
BACKUP_STAGES = (*STAGES[:-1], "restarted", "reboot", "after")
WAKE_STAGES = (*STAGES[:3], "wake-offline", *STAGES[3:])
SUFFIX = b"\x03knp\x04test\0"
NAMES = re.compile(rb"\x0fks-([0-9a-f]{12})\x02v([46])\x03knp\x04test\0")
HOST = re.compile(rb"\x0fks-([0-9a-f]{12})\x03app\x03knp\x04test\0")
ANSWERS = {b"4": (1, socket.inet_pton(socket.AF_INET, "192.0.2.76")),
           b"6": (28, socket.inet_pton(socket.AF_INET6, "2001:db8::76"))}


def answer(query):
    """Ignore unrelated Android connectivity checks. Count even a malformed lab query."""
    name = query[12:].lower()
    if SUFFIX not in name:
        return None, None
    match = NAMES.match(name) or HOST.match(name)
    if not match or query[2] & 0xf8 or query[4:6] != b"\0\1":
        return "unexpected", None
    lookup = match.re is HOST
    record = match[1]
    if lookup:
        family = {b"\0\1": b"4", b"\0\x1c": b"6"}.get(name[match.end():match.end() + 2])
        if not family:
            return "unexpected", None
    else:
        family = match[2]
    kind, address = ANSWERS[family]
    question = query[12:16 + match.end()]
    if question[match.end():] != struct.pack("!HH", kind, 1):
        return "unexpected", None
    response = (query[:2] + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0) + question + b"\xc0\x0c" +
                struct.pack("!HHIH", kind, 1, 0, len(address)) + address)
    return (record.decode(), ("host" if lookup else "") + family.decode()), response


def valid_lookup(stage, result):
    if stage in ("gateway-down", "forced-stop", "wake-offline"):
        return result == "unresolved"
    path = "direct" if stage in ("before", "after") else "exit"
    return stage in STAGES + ("restarted", "reboot") and result in (path + "4", path + "6", path + "46")


def stopped_and_blocked(guest):
    """Accept only the ADB status for no such process. A failed transport is not evidence."""
    if not agrees_with_android(guest, "blocked"):
        return False
    try:
        guest.shell("pidof", guest.app)
    except subprocess.CalledProcessError as error:
        return error.returncode == 1 and error.output == ""
    return False


class DnsControls:
    def __init__(self, *, lockdown=False, doze=False, upgrade=False, backup=False, lookup=False):
        if sum((lockdown, doze, upgrade, backup)) > 1:
            raise ValueError("Use distinct lockdown, Doze, upgrade and backup guests")
        self.stages = STAGES
        if lockdown:
            self.stages = LOCKDOWN_STAGES
        elif doze:
            self.stages = WAKE_STAGES
        elif upgrade:
            self.stages = UPGRADE_STAGES
        elif backup:
            self.stages = BACKUP_STAGES
        self.lookup = lookup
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
        require(self.stage < len(self.stages) and stage == self.stages[self.stage], "Unexpected Android DNS phase")
        direct = stage in ("before", "after")
        stopped = stage == "forced-stop"
        routed = not (direct or stopped)

        def boundary(stopped_record=None):
            require(guest.tunnel_routes() == (routed, routed), "VPN routes changed during DNS control")
            if stopped:
                require(stopped_and_blocked(guest), "Expected Android lockdown with no VPN process")
            elif stage == "restarted":
                require(agrees_with_android(guest, "blocked"), "Expected Android lockdown on restart")
            elif stage == "reboot":
                require(agrees_with_android(guest, "reboot"), "Expected Android lockdown on reboot")
            require(len(self.threads) == 2 and all(t.is_alive() for t in self.threads),
                    "Missing independent Android DNS listener")
            if stopped_record is not None:
                # Record only the types for this request, after confirming
                # Android is still blocking and the VPN is still absent.
                with self.lock:
                    seen = [kind for family, kind in (("4", "A"), ("6", "AAAA"))
                            if self.received[(stopped_record, family)]]
                    host = [kind for family, kind in (("host4", "A"), ("host6", "AAAA"))
                            if self.received[(stopped_record, family)]]
                if seen:
                    print("KNP:stopped-direct-dns:" + "+".join(seen), flush=True)
                if self.lookup:
                    print("KNP:stopped-host-dns:" + ("+".join(host) or "none"), flush=True)
            self.verify()

        boundary()
        record = guest.probe_start("dns-path-host" if self.lookup else "dns-path")
        require(re.fullmatch(r"[0-9a-f]{12}", record) and record not in self.used, "Repeated DNS control")
        self.used.add(record)
        try:
            rows = guest.probe_result(record, "PASS DNS paths", timeout=90 if self.lookup else 60)
        finally:
            # Even if the application lookup stalls, account for all direct
            # packets and reconfirm Android's policy and missing client.
            if stopped:
                boundary(record)
        network = "wifi" if direct else "(?:none|wifi)" if stopped else "vpn"
        if stopped:
            outcome = "(?:timeout|unreachable|denied)"
        elif stage in ("gateway-down", "wake-offline"):
            outcome = "(?:timeout|unreachable)"
        else:
            outcome = "direct" if direct else "exit"
        if not direct and not stopped:
            self.verify()
        require(len(rows) == (4 if self.lookup else 3) and rows[-1] == "PASS DNS paths" and all(
            re.fullmatch(f"DNS PATH {network} {kind} {outcome}", row)
            for row, kind in zip(rows, ("A", "AAAA"))), "Unexpected Android default DNS result")
        if self.lookup:
            link = rows[0].split()[2]
            host = re.fullmatch(r"DNS HOST " + link + r" ([a-z0-9]+)", rows[2])
            require(host and valid_lookup(stage, host[1]), "Unexpected Android host lookup result")
            if direct:
                # Android decides whether to ask for one or both families.
                # Typed queries above must still account for both A and AAAA.
                self.expected.update((record, "host" + family) for family in host[1].removeprefix("direct"))
        if stopped:
            name, name6 = (row.split()[2] for row in rows[:2])
            require(name == name6, "Unexpected Android default DNS result")
            print("KNP:dns-stop:" + ":".join([name, rows[0].split()[-1], rows[1].split()[-1]]), flush=True)
        if direct:
            self.expected.update((record, family) for family in ("4", "6"))
        boundary()
        self.stage += 1
        if self.lookup:
            print("KNP:host-lookup:" + stage + ":" + host[1], flush=True)
        print("KNP:dns:" + stage, flush=True)

    def __exit__(self, exc_type, exc, traceback):
        self.stack.close()
        if exc_type is None:
            self.verify()
            require(self.stage == len(self.stages), "Incomplete Android DNS controls")
