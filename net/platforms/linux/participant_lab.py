#!/usr/bin/env python3
"""Private three-host GTK participant check. Run with unshare -Urn and --binary PATH."""

import argparse
import contextlib
import os
import subprocess
import selectors
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import participant
from netns_lab import inside, make_namespace, run, tun


@contextlib.contextmanager
def network(size):
    """Return isolated hosts on one private Ethernet segment with no uplink."""
    with contextlib.ExitStack() as stack:
        switch = make_namespace()
        stack.callback(os.close, switch)
        hosts = []
        with inside(switch):
            run("ip", "link", "add", "lan", "type", "bridge", "mcast_snooping", "0")
            run("ip", "link", "set", "lan", "up")
            for idx in range(size):
                ns = make_namespace()
                stack.callback(os.close, ns)
                hosts.append(ns)
                port = f"port{idx}"
                run("ip", "link", "add", port, "type", "veth", "peer", "name", "eth0")
                run("ip", "link", "set", "eth0", "netns", f"/proc/{os.getpid()}/fd/{ns}")
                run("ip", "link", "set", port, "master", "lan", "up")
                with inside(ns):
                    run("ip", "addr", "add", f"10.77.31.{idx + 1}/24", "dev", "eth0")
                    run("ip", "link", "set", "eth0", "up")
                    run("ip", "route", "add", "224.0.0.0/4", "dev", "eth0", "scope", "link")
        yield hosts


def check(binary, root, hosts):
    active = {}
    latest = [None] * 3

    def start(index):
        stop = threading.Event()

        def deliver(state, count):
            latest[index] = (state, count)

        def task():
            with inside(hosts[index]):
                participant.run(binary, root / f"host{index}", None, stop, deliver)

        active[index] = stop, pool.submit(task)

    def stop(index):
        event, task = active.pop(index)
        event.set()
        task.result(timeout=12)
        latest[index] = None

    def wait(expected, *, hold=0):
        deadline = time.monotonic() + 45
        since = None
        while time.monotonic() < deadline:
            for _, task in active.values():
                if task.done():
                    task.result()
                    raise RuntimeError("participant stopped unexpectedly")
            if latest == expected:
                since = since or time.monotonic()
                if time.monotonic() - since >= hold:
                    return
            elif hold and latest[0] is not None:
                raise RuntimeError("a lone participant reported a neighbor")
            time.sleep(0.1)
        raise TimeoutError(f"expected {expected}, observed {latest}")

    full = [("connected", 2)] * 3
    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            start(0)
            wait([("connecting", 0), None, None], hold=4)
            start(1)
            start(2)
            wait(full)
            stop(2)
            wait([("connected", 1), ("connected", 1), None])
            stop(1)
            wait([("reconnecting", 0), None, None])
            start(1)
            start(2)
            wait(full)
        finally:
            for event, _ in active.values():
                event.set()
            for _, task in active.values():
                task.result(timeout=12)


def check_vpn_transition(binary, host):
    """The multicast route stays on Ethernet even after a split VPN starts."""
    with inside(host), tempfile.TemporaryDirectory() as state, contextlib.ExitStack() as stack:
        args = [binary, "join", "--state-dir", state, "--ephemeral"]
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                assert selector.select(10) and proc.stdout.readline()
            fd = tun()
            stack.callback(os.close, fd)
            try:
                assert proc.wait(timeout=6) != 0
            except subprocess.TimeoutExpired:
                raise AssertionError("LAN discovery continued after VPN activation") from None
            assert b"VPN" in proc.stderr.read()
            retry = subprocess.run(args, capture_output=True, timeout=6)
            assert retry.returncode != 0 and not retry.stdout and b"VPN" in retry.stderr
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    args = parser.parse_args()
    with network(3) as hosts, tempfile.TemporaryDirectory() as work:
        check(args.binary.absolute(), Path(work), hosts)
        check_vpn_transition(args.binary.absolute(), hosts[0])
    print("Three participants verified isolation, two neighbors each, loss and reconnection.")
