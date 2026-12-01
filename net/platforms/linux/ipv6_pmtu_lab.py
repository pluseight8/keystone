#!/usr/bin/env python3
"""Exercise kernel ICMPv6 PTB and the 1280-byte inner floor over TLS and QUIC."""

import argparse
import contextlib
import errno
import ipaddress
import json
import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from cli_lab import control, process
from full_ip_lab import (
    ASSIGNED,
    ECHO_PORT,
    SERVICE6,
    protected_status,
    publish,
    read_connection,
    wait_for,
    wait_signal,
)
from ip_gateway import configure_gateway, worker_command
from netns_lab import inside, make_namespace, read_exact, run

SCRIPT = Path(__file__).resolve()
EXIT_UNDERLAY = "2001:db8:31::2"
NAT = "2001:db8:32::1"
ROUTER = "2001:db8:32::2"
ROUTER_DOWNSTREAM = "2001:db8:33::1"
SERVICE_LINK = "2001:db8:33::2"
MTU = 1280
UDP_AT_FLOOR = b"keystone-pmtu:" + bytes(1232 - len("keystone-pmtu:"))
UPLOAD = bytes(range(256)) * 4096
DOWNLOAD = bytes(range(255, -1, -1)) * 4096
IPV6_MTU = 24
IPV6_MTU_DISCOVER = 23
IPV6_RECVERR = 25
IPV6_PMTUDISC_DO = 2
ETH_P_IPV6 = 0x86DD


def veth(destination, near, far, near_cidr, far_cidr, mtu):
    run("ip", "link", "add", near, "type", "veth", "peer", "name", far)
    run("ip", "link", "set", far, "netns", f"/proc/{os.getpid()}/fd/{destination}")
    for interface, cidr, namespace in [
        (near, near_cidr, contextlib.nullcontext()),
        (far, far_cidr, inside(destination)),
    ]:
        with namespace:
            run("ip", "link", "set", interface, "mtu", str(mtu), "up")
            run("ip", "-6", "addr", "add", cidr, "dev", interface, "nodad")


def setup(gateway, router, service):
    veth(gateway, "under0", "under1", "2001:db8:31::1/64", EXIT_UNDERLAY + "/64", MTU)
    with inside(gateway):
        veth(router, "egress", "uplink", NAT + "/64", ROUTER + "/64", 1500)
        run("ip", "-6", "route", "add", SERVICE6, "via", ROUTER, "dev", "egress")
    with inside(router):
        veth(
            service,
            "bottleneck",
            "svc0",
            ROUTER_DOWNSTREAM + "/64",
            SERVICE_LINK + "/64",
            MTU,
        )
        run(
            "ip",
            "-6",
            "route",
            "add",
            SERVICE6,
            "via",
            SERVICE_LINK,
            "dev",
            "bottleneck",
        )
        Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("1")
    with inside(service):
        run("ip", "-6", "addr", "add", SERVICE6 + "/128", "dev", "lo", "nodad")
        run("ip", "-6", "route", "add", NAT, "via", ROUTER_DOWNSTREAM, "dev", "svc0")


def application(work):
    protected_status()
    wait_signal(work, "start", seconds=15)
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as udp:
        udp.settimeout(10)
        udp.setsockopt(socket.IPPROTO_IPV6, IPV6_MTU_DISCOVER, IPV6_PMTUDISC_DO)
        udp.setsockopt(socket.IPPROTO_IPV6, IPV6_RECVERR, 1)
        udp.connect((SERVICE6, ECHO_PORT))
        assert udp.getsockopt(socket.IPPROTO_IPV6, IPV6_MTU) == MTU
        udp.sendall(UDP_AT_FLOOR)
        assert udp.recv(MTU) == UDP_AT_FLOOR
        publish(work / "primed", True)
        poll = select.poll()
        poll.register(udp, select.POLLERR)
        assert poll.poll(10_000), "no ICMPv6 PTB reached the application socket"
        _, control, flags, _ = udp.recvmsg(8, 256, socket.MSG_ERRQUEUE)
        assert flags & socket.MSG_ERRQUEUE
        errors = [
            struct.unpack_from("=IBBBBII", data)
            for level, kind, data in control
            if (level, kind) == (socket.IPPROTO_IPV6, IPV6_RECVERR) and len(data) >= 16
        ]
        assert any(
            error == errno.EMSGSIZE and (origin, kind, code, mtu) == (3, 2, 0, MTU)
            for error, origin, kind, code, _, mtu, _ in errors
        ), errors
        # The standard minimum stayed available after the path notification.
        assert udp.getsockopt(socket.IPPROTO_IPV6, IPV6_MTU) == MTU
        try:
            udp.sendall(UDP_AT_FLOOR + b"x")
        except OSError as error:
            assert error.errno == errno.EMSGSIZE, error
        else:
            raise AssertionError("an application unexpectedly exceeded the inner MTU")
        udp.sendall(UDP_AT_FLOOR)
        assert udp.recv(MTU) == UDP_AT_FLOOR
    with socket.create_connection((SERVICE6, ECHO_PORT), timeout=12) as tcp:
        tcp.sendall(UPLOAD)
        assert read_exact(tcp, len(DOWNLOAD)) == DOWNLOAD
    publish(
        work / "application.json",
        {
            "inner_mtu": MTU,
            "icmpv6_error_mtu": MTU,
            "udp_payload_bytes": len(UDP_AT_FLOOR),
            "tcp_uploaded_bytes": len(UPLOAD),
            "tcp_downloaded_bytes": len(DOWNLOAD),
        },
    )


def kernel_pmtu_trigger(exit_network, source_port):
    with inside(exit_network):
        # The already admitted app flow owns the NAT return mapping. The
        # one-shot local probe must not replace it with a competing flow.
        run(
            "nft",
            "-f",
            "-",
            input=f"""table inet pmtu_trigger {{
              chain out {{ type filter hook output priority raw; policy accept;
                ip6 saddr {NAT} ip6 daddr {SERVICE6} udp sport {source_port} udp dport {ECHO_PORT} notrack
              }}
            }}
            """,
            text=True,
        )
        with (
            socket.socket(
                socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(ETH_P_IPV6)
            ) as capture,
            socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as trigger,
        ):
            capture.bind(("egress", 0))
            capture.settimeout(10)
            trigger.bind((NAT, source_port))
            trigger.setsockopt(socket.IPPROTO_IPV6, IPV6_MTU_DISCOVER, IPV6_PMTUDISC_DO)
            trigger.connect((SERVICE6, ECHO_PORT))
            assert trigger.getsockopt(socket.IPPROTO_IPV6, IPV6_MTU) == 1500
            trigger.sendall(b"x" * 1400)
            for _ in range(24):
                packet = capture.recv(2048)
                if (
                    len(packet) >= 96
                    and packet[6] == 58
                    and packet[40:42] == b"\x02\x00"
                ):
                    assert str(ipaddress.IPv6Address(packet[8:24])) == ROUTER
                    assert struct.unpack_from("!I", packet, 44)[0] == MTU
                    # The ICMPv6 quote wraps the original local UDP probe.
                    assert struct.unpack_from("!HH", packet, 88) == (
                        source_port,
                        ECHO_PORT,
                    )
                    return
            raise AssertionError("the router kernel did not send the expected PTB")


def run_lab(binary, work, outer):
    bind_flag = "--bind-quic" if outer == "quic" else "--bind-tls-tcp"
    with contextlib.ExitStack() as stack:
        gateway, router, service = make_namespace(), make_namespace(), make_namespace()
        for descriptor in (gateway, router, service):
            stack.callback(os.close, descriptor)
        setup(gateway, router, service)
        with inside(service):
            udp = stack.enter_context(socket.socket(socket.AF_INET6, socket.SOCK_DGRAM))
            udp.bind((SERVICE6, ECHO_PORT))
            udp.settimeout(20)
            listener = stack.enter_context(
                socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            )
            listener.bind((SERVICE6, ECHO_PORT))
            listener.listen(1)
            listener.settimeout(15)

        policy = work / "egress-policy.json"
        publish(
            policy,
            {
                "allow_tcp": True,
                "allow_udp": True,
                "allow_dns": False,
                "allow_ipv4": True,
                "allow_ipv6": True,
                "allow_nat64": False,
                "allowed_ports": [ECHO_PORT],
                "denied_ports": [],
                "max_concurrent_flows": 16,
                "max_bandwidth_bps": 100_000_000,
                "region_hint": "isolated",
            },
        )
        client = work / "client"
        client_pin = json.loads(
            subprocess.check_output([binary, "keygen", "--state-dir", client])
        )["node_id"]
        with inside(gateway):
            fd = configure_gateway(
                [ipaddress.ip_address(a) for a in ASSIGNED], "egress", 16
            )
            try:
                exit_process = stack.enter_context(
                    subprocess.Popen(
                        worker_command(
                            binary,
                            "ip-gateway",
                            "--state-dir",
                            work / "gateway",
                            "--client-id",
                            client_pin,
                            "--assigned",
                            ASSIGNED[0],
                            "--assigned",
                            ASSIGNED[1],
                            bind_flag,
                            f"[{EXIT_UNDERLAY}]:0",
                            "--confirm-unmetered",
                            "--underlay-interface",
                            "egress",
                            "--exit-policy",
                            policy,
                        ),
                        stdin=fd,
                        stdout=subprocess.PIPE,
                        text=True,
                    )
                )
                stack.callback(exit_process.terminate)
            finally:
                os.close(fd)
        endpoint = read_connection(exit_process)
        if outer == "quic":
            contact = f"{endpoint['quic_addr']},-"
        else:
            contact = f"-,{endpoint['tls_tcp_addr']}"
        app_process = stack.enter_context(
            process(
                [
                    sys.executable,
                    SCRIPT.with_name("ip_client.py"),
                    "--binary",
                    binary,
                    "--state-dir",
                    client,
                    "--exit-id",
                    endpoint["node_id"],
                    "--assigned",
                    ASSIGNED[0],
                    "--assigned",
                    ASSIGNED[1],
                    "--dns",
                    SERVICE6,
                    "--contact",
                    f"{endpoint['node_id']}@{contact}",
                    "--restarts",
                    "0",
                    "--control-port",
                    "0",
                    "--",
                    sys.executable,
                    SCRIPT,
                    "--app",
                    work,
                ]
            )
        )
        client_connection = read_connection(app_process)
        wait_for(
            lambda: (
                control(client_connection, "status").get("active_exit_first_hop")
                == endpoint["node_id"]
            ),
            seconds=15,
        )
        publish(work / "start", True)
        first, source = udp.recvfrom(2048)
        assert first == UDP_AT_FLOOR and source[0] == NAT
        udp.sendto(first, source)
        wait_signal(work, "primed", seconds=10)
        kernel_pmtu_trigger(gateway, source[1])
        following, peer = udp.recvfrom(2048)
        assert following == UDP_AT_FLOOR and peer == source
        udp.sendto(following, peer)
        connection, peer = listener.accept()
        with connection:
            connection.settimeout(12)
            assert peer[0] == NAT and read_exact(connection, len(UPLOAD)) == UPLOAD
            connection.sendall(DOWNLOAD)
        assert app_process.wait(15) == 0
        result = json.loads((work / "application.json").read_text())
        result["kernel_router_ptb_verified"] = True
        result["outer_transport"] = (
            "QUIC/UDP/IPv6" if outer == "quic" else "TLS/TCP/IPv6"
        )
        result["outer_veth_mtu"] = MTU
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary", type=Path, default=SCRIPT.parents[2] / "target/debug/keystone-node"
    )
    parser.add_argument("--result", type=Path)
    parser.add_argument("--outer", choices=("tls", "quic"), default="tls")
    parser.add_argument("--app", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.app:
        return application(args.app)
    if not args.isolated:
        os.execvp(
            "unshare",
            ["unshare", "-Urn", sys.executable, __file__, "--isolated", *sys.argv[1:]],
        )
    # An explicit internal invocation still needs a private network namespace.
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    with tempfile.TemporaryDirectory(prefix="knp-ipv6-pmtu-") as directory:
        result = run_lab(args.binary.resolve(), Path(directory), args.outer)
    if args.result:
        publish(args.result, result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
