"""Private dual-stack application services for the full-exit test."""

import argparse
import asyncio
import base64
import contextlib
import functools
import hashlib
import http.server
import json
import re
import socket
import socketserver
import ssl
import struct
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from netns_lab import read_exact, run

SERVICE4, SERVICE6 = "11.77.0.10", "2001:4860:fe::10"
NAT4, NAT6 = "198.18.12.1", "2001:db8:12::1"
NAME4, NAME6 = "v4.knp.test", "v6.knp.test"
ECHO_PORT = 15000
BULK = bytes(range(256)) * 8192
BULK_SHA256 = hashlib.sha256(BULK).hexdigest()
CHECKPOINT = 512 * 1024
HTML = b"<!doctype html><title>KNP HTTPS</title><p>Verified HTTPS through KNP exit</p>"


def certificate(directory, workload_seconds=0):
    # Certificates use UTC while the soak clock excludes sleep. Reserve four
    # calendar days per active day for the long private fixtures.
    days = str(max(2, (4 * workload_seconds + 86399) // 86400))
    ca, signing, key, csr, cert, ext = (
        directory / file
        for file in (
            "ca.pem",
            "ca-key.pem",
            "server-key.pem",
            "server.csr",
            "server.pem",
            "server.ext",
        )
    )

    def openssl(*args):
        return run("openssl", *args, capture_output=True)

    openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        days,
        "-subj",
        "/CN=Keystone isolated test CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        # OpenSSL 4 no longer adds key identifiers implicitly. Strict
        # clients must be able to match the leaf's issuer to this CA.
        "-addext",
        "subjectKeyIdentifier=hash",
        "-keyout",
        signing,
        "-out",
        ca,
    )
    openssl(
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        f"/CN={NAME4}",
        "-keyout",
        key,
        "-out",
        csr,
    )
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
        f"subjectAltName=DNS:{NAME4},DNS:{NAME6},IP:{SERVICE4},IP:{SERVICE6}\nextendedKeyUsage=serverAuth\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        csr,
        "-CA",
        ca,
        "-CAkey",
        signing,
        "-CAcreateserial",
        "-days",
        days,
        "-extfile",
        ext,
        "-out",
        cert,
    )
    return ca


def sanity(peer):
    assert peer[0] in {NAT4, NAT6, "::ffff:" + NAT4}, f"unexpected source: {peer[0]}"


def observed(kind, peer):
    sanity(peer)
    print(json.dumps({"service": kind, "source": peer[0]}), flush=True)


@functools.cache
def mobile_file():
    # Distinct bytes at each offset catch shifted or repeated segments.
    data = hashlib.shake_256(b"keystone android interruption v1").digest(len(BULK))
    return data, '"' + hashlib.sha256(data).hexdigest() + '"'


def dns_answer(query):
    if len(query) < 17 or query[4:6] != b"\x00\x01":
        raise ValueError("fixture requires a single DNS question")
    labels, cursor = [], 12
    while query[cursor]:
        end = cursor + 1 + query[cursor]
        labels.append(query[cursor + 1 : end].decode("ascii").lower())
        cursor = end
    rr_type = int.from_bytes(query[cursor + 1 : cursor + 3], "big")
    question = query[12 : cursor + 5]
    host = ".".join(labels)
    # Each Android DNS path check uses a fresh label on a reserved test name.
    # The ordinary services and their existing fixed test records are unchanged.
    if len(labels) == 4 and re.fullmatch(r"ks-[0-9a-f]{12}", labels[0]):
        host = ".".join(labels[1:])
        # getAllByName chooses the question types for a single application
        # name. Keep the unmarked name and the v4/v6 records unchanged.
        if host == "app.knp.test" and rr_type in (1, 28):
            host = NAME4 if rr_type == 1 else NAME6
    result = {
        (NAME4, 1): socket.inet_pton(socket.AF_INET, SERVICE4),
        (NAME6, 28): socket.inet_pton(socket.AF_INET6, SERVICE6),
    }.get((host, rr_type))
    answer = b""
    if result:
        answer = b"\xc0\x0c" + struct.pack("!HHIH", rr_type, 1, 0, len(result)) + result
    flags = 0x8180 if host in {NAME4, NAME6} else 0x8183
    return (
        query[:2]
        + struct.pack("!HHHHH", flags, 1, bool(answer), 0, 0)
        + question
        + answer
    )


class Https(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_body(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        # A socket timeout applies to an entire sendall(), even if the peer
        # is making progress. Keep the same timeout for a stalled write,
        # without imposing it on the complete 2 MiB Android download.
        block = 64 * 1024
        view = memoryview(body)
        for start in range(0, len(body), block):
            self.wfile.write(view[start:start + block])

    def doh(self, data):
        observed("doh", self.client_address)
        self.send_body(dns_answer(data), "application/dns-message")

    def do_GET(self):
        target = urlsplit(self.path)
        if self.path == "/mobile-file":
            self.mobile_download()
        elif target.path == "/dns-query":
            param = parse_qs(target.query)["dns"][0]
            self.doh(base64.urlsafe_b64decode(param + "=" * (-len(param) % 4)))
        elif target.path == "/bulk":
            observed("https-bulk", self.client_address)
            self.send_body(BULK, "application/octet-stream")
        else:
            observed("https", self.client_address)
            self.send_body(HTML, "text/html")

    def mobile_download(self):
        # The controller, outside the network service, releases the rest of
        # the first response only once the exit process has actually stopped.
        gate = self.server.download_gate
        data, tag = mobile_file()
        offset = self.headers.get_all("Range", [])
        condition = self.headers.get_all("If-Match", [])
        if offset and offset != [f"bytes={CHECKPOINT}-"]:
            self.send_error(416)
            return
        if condition != ([tag] if offset else []):
            self.send_error(412)
            return
        if bool(offset) != gate.exists():
            self.send_error(409)
            return
        self.connection.settimeout(20)
        self.send_response(206 if offset else 200)
        self.send_header("ETag", tag)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        if offset:
            self.send_header("Content-Range", f"bytes {CHECKPOINT}-{len(data)-1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - (CHECKPOINT if offset else 0)))
        self.end_headers()
        if offset:
            observed("https-resume", self.client_address)
            self.wfile.write(data[CHECKPOINT:])
            return
        observed("https-initial", self.client_address)
        self.wfile.write(data[:CHECKPOINT])
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if gate.is_file():
                observed("https-release", self.client_address)
                # The first connection is expected to fail here.
                with contextlib.suppress(OSError):
                    self.wfile.write(data[CHECKPOINT:])
                return
            time.sleep(0.05)
        raise TimeoutError("Interrupted download was never released")

    def do_POST(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                or not 1 <= len(lengths[0]) <= 7 or not lengths[0].isascii() or not lengths[0].isdecimal()):
            self.send_error(400)
            return
        length = int(lengths[0])
        if self.path == "/upload":
            if length != len(BULK) or self.headers.get("Content-Type") != "application/octet-stream":
                self.send_error(400)
                return
            # A fresh prefix on every POST makes a cached digest unusable.
            # Never persist uploaded bytes or echo a caller-controlled body.
            digest = hashlib.sha256()
            self.connection.settimeout(15)
            while length:
                block = self.rfile.read(min(16384, length))
                if not block:
                    self.send_error(400)
                    return
                digest.update(block)
                length -= len(block)
            observed("https-upload", self.client_address)
            self.send_body(digest.digest(), "application/octet-stream")
            return
        if self.path != "/dns-query" or not 1 <= length <= 4096:
            self.send_error(400)
            return
        self.doh(self.rfile.read(length))


class FixtureHttps(http.server.ThreadingHTTPServer):
    def __init__(self, address, tls):
        self._slots = threading.BoundedSemaphore(16)
        super().__init__(address, Https)
        try:
            # SSL on the listening socket normally blocks accept() until the
            # client sends its handshake. An idle peer must not stall a new
            # Android HTTPS transfer or DoH query on this address family.
            self.socket = tls.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)
        except BaseException:
            self.server_close()
            raise

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def finish_request(self, request, client_address):
        request.settimeout(12)
        try:
            request.do_handshake()
        except OSError:
            # A rejected test CA or abandoned TCP connection never reaches HTTP.
            return
        super().finish_request(request, client_address)

    def server_bind(self):
        # HTTPServer normally performs a reverse lookup on this isolated interface.
        # The resolver is part of this same fixture and starts after the listener.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class V6Https(FixtureHttps):
    address_family = socket.AF_INET6


def tcp_connection(conn, address):
    observed("tcp", address)
    with conn:
        conn.settimeout(240)
        while True:
            try:
                size = struct.unpack("!I", read_exact(conn, 4))[0]
                if not 0 < size <= 65536:
                    return
                conn.sendall(read_exact(conn, size))
            except (OSError, EOFError):
                return


def tcp_server(sock):
    while True:
        conn, address = sock.accept()
        threading.Thread(
            target=tcp_connection, args=(conn, address), daemon=True
        ).start()


def udp_server(sock, is_dns):
    while True:
        data, address = sock.recvfrom(2048)
        try:
            observed("dns" if is_dns else "udp", address)
            sock.sendto(dns_answer(data) if is_dns else data, address)
        except (ValueError, IndexError, UnicodeError):
            continue


async def serve_http3(directory):
    from aioquic.asyncio import QuicConnectionProtocol, serve
    from aioquic.h3.connection import H3_ALPN, H3Connection
    from aioquic.h3.events import HeadersReceived
    from aioquic.quic.configuration import QuicConfiguration

    class Http3(QuicConnectionProtocol):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.h3 = H3Connection(self._quic)

        def datagram_received(self, data, addr):
            self.source = addr
            super().datagram_received(data, addr)

        def quic_event_received(self, event):
            for http_event in self.h3.handle_event(event):
                if isinstance(http_event, HeadersReceived):
                    observed("http3", self.source)
                    stream = http_event.stream_id
                    self.h3.send_headers(
                        stream, [(b":status", b"200"), (b"content-type", b"text/html")]
                    )
                    self.h3.send_data(stream, HTML, end_stream=True)

    cfg = QuicConfiguration(
        is_client=False, alpn_protocols=H3_ALPN, max_datagram_size=1200
    )
    cfg.load_cert_chain(directory / "server.pem", directory / "server-key.pem")
    for addr in [SERVICE4, SERVICE6]:
        await serve(addr, 443, configuration=cfg, create_protocol=Http3)
    print("H3 READY", flush=True)
    await asyncio.Future()


def serve(directory, http3):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(directory / "server.pem", directory / "server-key.pem")
    with contextlib.ExitStack() as stack:
        for host, family in [(SERVICE4, socket.AF_INET), (SERVICE6, socket.AF_INET6)]:
            server_cls = (
                FixtureHttps if family == socket.AF_INET else V6Https
            )
            https = stack.enter_context(server_cls((host, 443), ctx))
            https.download_gate = directory / "exit-stopped"
            threading.Thread(target=https.serve_forever, daemon=True).start()
            for port, kind in [
                (53, socket.SOCK_DGRAM),
                (ECHO_PORT, socket.SOCK_DGRAM),
                (ECHO_PORT, socket.SOCK_STREAM),
            ]:
                sock = stack.enter_context(socket.socket(family, kind))
                sock.bind((host, port))
                if kind == socket.SOCK_STREAM:
                    sock.listen(16)
                    threading.Thread(
                        target=tcp_server, args=(sock,), daemon=True
                    ).start()
                else:
                    threading.Thread(
                        target=udp_server, args=(sock, port == 53), daemon=True
                    ).start()
        print("SERVICE READY", flush=True)
        if http3:
            asyncio.run(serve_http3(directory))
        else:
            threading.Event().wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--http3", action="store_true")
    args = parser.parse_args()
    serve(args.directory, args.http3)
