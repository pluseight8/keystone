#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Linux control for the Android native session policy. Requires private network namespaces and TUN."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
from netns_lab import inside, make_namespace, read_exact, run, tun


APP = ("10.77.0.2", "fd42:77::2")
SITE = ("198.51.100.10", "2001:db8:20::2")
PORT = 15000


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def endpoint(stack, local, remote):
    ns = make_namespace()
    stack.callback(os.close, ns)
    with inside(ns):
        fd = tun()
        stack.callback(os.close, fd)
        run("ip", "addr", "add", local[0] + "/32", "dev", "ks0")
        run("ip", "-6", "addr", "add", local[1] + "/128", "dev", "ks0", "nodad")
        for family, address in zip(("-4", "-6"), remote):
            run("ip", family, "route", "add", address, "dev", "ks0")
            require(not subprocess.check_output(["ip", family, "route", "show", "default"]), "Unexpected default")
    return ns, fd


def send(channel, line):
    require(channel.write(line + b"\n") == len(line) + 1, "Short session command")


def start_nodes(stack, binary, app_fd, exit_fd, outer, *, load_exit=None):
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    directory = stack.enter_context(tempfile.TemporaryDirectory())
    address = str(Path(directory) / "mode")
    server = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
    server.bind(address)
    server.listen(2)
    server.settimeout(12)
    channels, public_ids, processes = {}, {}, []
    for role, fd in (("exit", exit_fd), ("client", app_fd)):
        env = dict(os.environ, KNP_TEST_ROLE=role, KNP_TEST_CONTROL=address, KNP_TEST_FAMILY=str(outer),
                   KNP_TEST_BULK="1" if load_exit is not None else "0")
        worker = load_exit if role == "exit" and load_exit is not None else binary
        proc = subprocess.Popen([worker, "--exact", "bridge::mode_lab::kernel_transfer", "--ignored"],
                                stdin=fd, stdout=subprocess.DEVNULL, env=env)
        stack.callback(stop, proc)
        processes.append(proc)
        conn = stack.enter_context(server.accept()[0])
        conn.settimeout(15)
        channel = stack.enter_context(conn.makefile("rwb", buffering=0))
        name, key = channel.readline(128).split()
        require(name.decode() == role and re.fullmatch(b"[a-f0-9]{64}", key), "Unexpected test identity")
        channels[role], public_ids[role] = channel, key
    require(public_ids["client"] != public_ids["exit"], "Duplicate identity")
    for role, other in (("client", "exit"), ("exit", "client")):
        send(channels[role], public_ids[other])
    address = channels["exit"].readline(64)
    host = rb"127\.0\.0\.1" if outer == 4 else rb"\[::1\]"
    require(re.fullmatch(host + rb":[0-9]{1,5}\n", address), "Expected a loopback TLS contact")
    send(channels["client"], address.rstrip(b"\n"))
    require(channels["client"].readline(64) == b"ready\n", "No authenticated exit")
    return channels, processes


def tcp_pair(stack, app, listener, i):
    with inside(app):
        client = stack.enter_context(socket.socket(listener.family))
        client.settimeout(6)
        client.connect((SITE[i], PORT))
    service, source = listener.accept()
    stack.enter_context(service)
    service.settimeout(6)
    require(source[:2] == client.getsockname()[:2] and source[0] == APP[i], "Unexpected application endpoint")
    return client, service


def verify(binary, outer, *, schedule=None):
    # Create new namespaces even when called from another disposable fixture.
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    require(socket.if_nameindex() == [(1, "lo")], "Loopback-only underlay required")
    with ExitStack() as stack:
        app, app_fd = endpoint(stack, APP, SITE)
        site, exit_fd = endpoint(stack, SITE, APP)
        listeners = []
        with inside(site):
            for family, local in zip((socket.AF_INET, socket.AF_INET6), SITE):
                listener = stack.enter_context(socket.socket(family))
                listener.settimeout(6)
                listener.bind((local, PORT))
                listener.listen()
                listeners.append(listener)
        channels, workers = start_nodes(stack, binary, app_fd, exit_fd, outer)
        held = [tcp_pair(stack, app, listener, i) for i, listener in enumerate(listeners)]
        settings = dict(link_type="Wifi", metered=False, roaming=False, os_data_saver=False,
                        os_power_saver=False, captive_portal=False, interface_id="wlan0",
                        battery_percent=100, charging=True, thermal="Nominal", own_app_active_load=False)
        transitions = [
            ("Normal", {}, "Normal 20"),
            ("Low Latency", {}, "Low Latency 10"),
            ("Economy", {}, "Economy 120"),
            ("Normal", {}, "Normal 20"),
            ("Low Latency", {"os_power_saver": True}, "Economy 120"),
            ("Low Latency", {}, "Low Latency 10"),
            ("Low Latency", {"thermal": "Serious"}, "Economy 120"),
            ("Low Latency", {}, "Low Latency 10"),
            ("Normal", {"metered": True}, "Economy 120"),
            ("Normal", {}, "Normal 20"),
            ("Low Latency", {"os_data_saver": True}, "Economy 120"),
            ("Low Latency", {}, "Low Latency 10"),
            ("Normal", {"roaming": True}, "Economy 120"),
            ("Normal", {}, "Normal 20"),
        ]
        if schedule is not None:
            transitions = schedule(transitions, dict(zip(channels, workers, strict=True)))
        for mode, limits, expected in transitions:
            # Split an 8 KiB application request across the update. No second
            # connect or data replay can replace either original TCP socket.
            payloads = [os.urandom(8192) for _ in held]
            for (client, service), data in zip(held, payloads):
                client.sendall(data[:4096])
                require(read_exact(service, 4096) == data[:4096], "Pre-change request")
            send(channels["client"], json.dumps(dict(settings, session_mode=mode, **limits)).encode())
            require(channels["client"].readline(64) == expected.encode() + b"\n", "Unexpected active profile")
            for i, ((client, service), data) in enumerate(zip(held, payloads)):
                client.sendall(data[4096:])
                require(read_exact(service, 4096) == data[4096:], "Post-change request")
                service.sendall(data)
                require(read_exact(client, len(data)) == data, "Held TCP response")
                with ExitStack() as fresh:
                    request, reply = tcp_pair(fresh, app, listeners[i], i)
                    request.sendall(data)
                    reply.sendall(read_exact(reply, len(data)))
                    require(read_exact(request, len(data)) == data, "Fresh TCP response")
            send(channels["exit"], b"connected")
            require(channels["exit"].readline(64) == b"connected\n", "Exit lost the original client")
            if schedule is None:
                print(f"TLS v{outer} · IPv4 and IPv6 TCP held and fresh · {mode} · {next(iter(limits), 'none')} · {expected}",
                      flush=True)
        for channel in channels.values():
            send(channel, b"stop")
            require(channel.readline(64) == b"stopped\n", "Worker did not confirm shutdown")
        require(all(p.wait(timeout=10) == 0 for p in workers), "Native control failed")
        require(socket.if_nameindex() == [(1, "lo")], "Unexpected underlay interface")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-binary", type=Path, required=True)
    binary = parser.parse_args().test_binary.resolve(strict=True)
    for outer in (4, 6):
        verify(binary, outer)
