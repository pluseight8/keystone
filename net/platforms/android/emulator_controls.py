# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Observe every connection and datagram at the AOSP emulator's two host aliases."""

from collections import Counter
from contextlib import ExitStack
import errno
import re
import socket
import socketserver
import threading


PATHS = ("TCP v4", "UDP v4", "TCP v6", "UDP v6")
STAGES = ("before", "active", "gateway-down", "recovered", "forced-stop", "reboot", "after")
BACKUP_STAGES = (*STAGES[:-2], "restarted", *STAGES[-2:])
DOZE_STAGES = ("before", "active", "gateway-down", "wake-offline", "recovered", "after")


class IncompleteControls(RuntimeError):
    """Report the first missing row only after a valid, ordered prefix."""

    def __init__(self, rows):
        reason = "invalid receipt"
        if (0 < len(rows) <= len(PATHS) and rows[-1].startswith("FAIL ")
                and all(re.fullmatch("CONTROL " + path + " (echo|timeout|unreachable|denied|refused)", row)
                        for path, row in zip(PATHS, rows[:-1]))):
            # Java exception text may include the target, port or device details.
            kind = {
                "FAIL java.net.SocketTimeoutException": "timeout",
                "FAIL java.net.SocketException": "socket",
                "FAIL java.net.ConnectException": "connect",
                "FAIL java.io.EOFException": "eof",
                "FAIL java.io.IOException": "io",
                "FAIL java.lang.IllegalStateException": "state",
                "FAIL java.lang.SecurityException": "security",
            }.get(rows[-1].partition(":")[0], "other")
            reason = f"missing {PATHS[len(rows) - 1]}, {kind}"
        super().__init__("Incomplete Android direct path controls")
        self.reason = reason


def check_rows(rows, direct):
    if len(rows) != 5 or rows[-1] != "PASS controls":
        raise IncompleteControls(rows)
    for path, row in zip(PATHS, rows):
        expected = "echo" if direct else "(?:timeout|unreachable|denied|refused)"
        if not re.fullmatch("CONTROL " + path + " " + expected, row):
            raise RuntimeError("Unexpected Android direct path result for " + path)


class TCP6(socketserver.ThreadingTCPServer):
    address_family = socket.AF_INET6


class UDP6(socketserver.UDPServer):
    address_family = socket.AF_INET6


class DirectControls:
    """No traffic on any of these four endpoints is expected while protected."""

    def __init__(self):
        self.stack = ExitStack()
        self.lock = threading.Lock()
        self.received = Counter()
        self.expected = 0

    def __enter__(self):
        # Bind only loopback. Reserve the same unused port for both families
        # and transports before starting the first application transaction.
        targets = ((socketserver.ThreadingTCPServer, "127.0.0.1"),
                   (socketserver.UDPServer, "127.0.0.1"), (TCP6, "::1"), (UDP6, "::1"))
        with ExitStack() as stack:
            for attempt in range(8):
                try:
                    port = 0
                    servers = []
                    for path, (server_type, host) in zip(PATHS, targets):
                        server = stack.enter_context(server_type((host, port), self.handler(path)))
                        server.verify_request = self.observer(path)
                        server.daemon_threads = True
                        port = server.server_address[1]
                        if port < 1024 or port == 15000:
                            raise OSError(errno.EADDRINUSE, "Port overlaps a fixture service")
                        servers.append(server)
                    break
                except OSError as error:
                    stack.close()
                    if error.errno != errno.EADDRINUSE or attempt == 7:
                        raise
            self.port = port
            for server in servers:
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                stack.callback(server.shutdown)
            self.stack = stack.pop_all()
        return self

    def observer(self, path):
        # Count at accept/recvfrom before starting a handler, even for EOF
        # or a packet that arrives while a listener is shutting down.
        def record(request, client_address):
            with self.lock:
                self.received[path] += 1
            return True

        return record

    @staticmethod
    def handler(path):
        class Echo(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    if path.startswith("UDP"):
                        data, sock = self.request
                        sock.sendto(data, self.client_address)
                    else:
                        self.request.settimeout(5)
                        with self.request.makefile("rb") as stream:
                            self.request.sendall(stream.read(12))
                except OSError:
                    # A TCP accept still counts if the client hangs up.
                    pass

        return Echo

    def verify(self):
        with self.lock:
            for path in PATHS:
                if self.received[path] != self.expected:
                    raise RuntimeError("Unexpected Android direct path traffic for " + path)

    def check(self, guest, stage):
        if stage not in BACKUP_STAGES and stage not in DOZE_STAGES:
            raise ValueError("Unknown direct path control")
        direct = stage in ("before", "after")
        def boundary():
            routed = not direct and stage != "forced-stop"
            if guest.tunnel_routes() != (routed, routed):
                raise RuntimeError("Unexpected Android routes around direct path controls")
            if stage == "forced-stop":
                from emulator_dns import stopped_and_blocked
                if not stopped_and_blocked(guest):
                    raise RuntimeError("Expected Android lockdown without a VPN process during socket controls")
            elif stage == "restarted":
                from emulator_protection import agrees_with_android
                if not agrees_with_android(guest, "blocked"):
                    raise RuntimeError("Expected Android lockdown during restarted socket controls")
            self.verify()

        boundary()
        try:
            rows = guest.probe("controls", "PASS controls", self.port)
            check_rows(rows, direct)
        except (RuntimeError, TimeoutError) as error:
            # A missing receipt must not hide a packet the host actually received.
            if not direct:
                self.verify()
            if isinstance(error, IncompleteControls):
                raise RuntimeError(f"{error} at {stage} ({error.reason})") from None
            raise
        if direct:
            self.expected += 1
        boundary()
        print("KNP:paths:" + stage, flush=True)

    def __exit__(self, exc_type, exc, traceback):
        self.stack.close()
        if exc_type is None:
            self.verify()
