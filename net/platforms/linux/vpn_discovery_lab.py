"""Two isolated multicast VPN participants. Run with unshare -Urn and a worker path."""
import contextlib
import os
from pathlib import Path
import select
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import participant
import vpn_underlay
from netns_lab import inside, make_namespace, run, tun


def check(binary, root):
    status = [None, None]
    stop = threading.Event()
    with contextlib.ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=2))
        hosts, adapters = [], []
        for i in range(2):
            ns = make_namespace()
            hosts.append(ns)
            stack.callback(os.close, ns)
            with inside(ns):
                fd = tun()
                adapters.append(fd)
                run("ip", "link", "set", "ks0", "mtu", "1500")
                stack.callback(os.close, fd)
                run("ip", "addr", "add", f"10.77.42.{i + 1}/24", "dev", "ks0")
                run("ip", "route", "add", "239.255.75.78/32", "dev", "ks0")

        def host(i):
            with inside(hosts[i]):
                key = vpn_underlay.detect(required=True)
                try:
                    participant.run(binary, root / str(i), None, stop,
                                    lambda _, n: status.__setitem__(i, n), ephemeral=True, vpn=key)
                except (vpn_underlay.Unavailable, participant.WorkerError):
                    if i != 0 or not dropped or vpn_underlay.alive(key):
                        raise

        dropped = False
        stack.callback(stop.set)
        tasks = [pool.submit(host, i) for i in range(2)]
        deadline = time.monotonic() + 35
        while status != [1, 1]:
            for task in tasks:
                if task.done():
                    task.result()
                    raise RuntimeError("participant exited early")
            if time.monotonic() > deadline:
                raise TimeoutError(status)
            for fd in select.select(adapters, [], [], 0.1)[0]:
                packet = os.read(fd, 65535)
                if len(packet) > 1280:
                    raise RuntimeError("oversized packet on encapsulated peer path")
                other = adapters[1 - adapters.index(fd)]
                assert os.write(other, packet) == len(packet)
        assert not list(root.iterdir())
        dropped = True
        with inside(hosts[0]):
            run("ip", "link", "set", "ks0", "down")
        tasks[0].result(timeout=8)
        stop.set()
        tasks[1].result(timeout=8)
        print("PASS two VPN hosts, mutual discovery, no enrollment, stop on tunnel loss")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        check(Path(sys.argv[1]).resolve(), Path(work))
