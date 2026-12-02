"""Ordinary UDP application controls for the historical long-workload failure."""

import os
import socket
import time

from internet_fixture import ECHO_PORT, SERVICE4, SERVICE6


def exchange(sock, size):
    sent = os.urandom(size)
    sock.send(sent)
    assert sock.recv(2048) == sent


def application(work):
    from full_ip_lab import payload_exchange, publish, udp_roundtrip, wait_signal

    evidence = {}
    with (
        socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as held6,
        socket.create_connection((SERVICE4, ECHO_PORT), timeout=12) as stream,
    ):
        held6.connect((SERVICE6, ECHO_PORT))
        held6.settimeout(0.75)
        for size in (600, 1232):
            exchange(held6, size)
        udp_roundtrip(SERVICE4)
        payload_exchange(stream, 1)
        (work / "udp-ready").touch()
        wait_signal(work, "ipv6-route-removed")
        # Preserve the frozen trial's socket lifetime, payload and 30 s retry window.
        started = time.monotonic()
        failed = 0
        while time.monotonic() - started < 30:
            try:
                udp_roundtrip(SERVICE6, deadline=0.75)
            except TimeoutError:
                failed += 1
            else:
                raise AssertionError("an IPv6 reply crossed the withdrawn service route")
            udp_roundtrip(SERVICE4)
        payload_exchange(stream, 2)
        evidence["ipv6_route_absent"] = {
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "fresh_ipv6_timeouts": failed, "successful_ipv4_controls": failed,
        }
        (work / "v6-rejected").touch()
        wait_signal(work, "ipv6-route-restored")
        exchange(held6, 600)
        udp_roundtrip(SERVICE6, 1232)
        evidence["ipv6_route_restored"] = {"same_socket_bytes": 600, "fresh_socket_bytes": 1232}
        (work / "v6-returned").touch()
        wait_signal(work, "underlay-loss-started")
        started = time.monotonic()
        failed = 0
        while True:
            try:
                udp_roundtrip(SERVICE6, deadline=0.4)
            except TimeoutError:
                failed += 1
                if time.monotonic() - started > 20:
                    raise
            else:
                break
        assert failed, "blackout did not overlap an ordinary datagram"
        payload_exchange(stream, 3)
        evidence["outer_loss"] = {"ipv6_timeouts": failed, "first_verified_seconds":
                                  round(time.monotonic() - started, 3)}
        exchange(held6, 600)
        started = time.monotonic()
        # The UDP admission grant expires after 120 seconds without a request.
        time.sleep(123)
        exchange(held6, 1232)
        payload_exchange(stream, 4)
        evidence["idle_ipv6_tuple"] = {"idle_seconds": round(time.monotonic() - started, 3),
                                       "verified_bytes": 1232}
    publish(work / "udp-diagnosis", evidence)


def supervise(work, gateway):
    import json
    from full_ip_lab import NEXT6, inside, run, wait_signal

    wait_signal(work, "udp-ready")
    with inside(gateway):
        run("ip", "-6", "route", "del", SERVICE6, "via", NEXT6, "dev", "egress")
    (work / "ipv6-route-removed").touch()
    try:
        wait_signal(work, "v6-rejected", 40)
    finally:
        with inside(gateway):
            run("ip", "-6", "route", "replace", SERVICE6, "via", NEXT6, "dev", "egress")
        (work / "ipv6-route-restored").touch()
    wait_signal(work, "v6-returned")
    run("tc", "qdisc", "replace", "dev", "under0", "root", "netem", "loss", "100%")
    try:
        (work / "underlay-loss-started").touch()
        time.sleep(2)
    finally:
        run("tc", "qdisc", "del", "dev", "under0", "root")
    wait_signal(work, "udp-diagnosis", 155)
    return json.loads((work / "udp-diagnosis").read_text())
