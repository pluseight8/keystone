#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Use the same C API as the Apple host in two isolated Linux namespaces."""

import argparse
from ctypes import CDLL, c_char_p, c_int32, c_size_t, c_uint64
import os
from pathlib import Path
import time

from participant_graph_lab import graph_matches, host_addresses, require_isolation
from participant_lab import inside, network


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise(lib, hosts):
    addresses = host_addresses(hosts)
    lib.ks_v2_nearby_start.argtypes = [c_char_p, c_size_t, c_char_p, c_size_t]
    lib.ks_v2_nearby_start.restype = c_uint64
    for name in ("ks_v2_nearby_neighbors", "ks_v2_node_stop", "ks_v2_ip_interrupt"):
        call = getattr(lib, name)
        call.argtypes = [c_uint64]
        call.restype = c_int32

    seeds = [os.urandom(32) for _ in hosts]
    handles = {}

    def start(index):
        # The runtime and its worker threads must inherit the private network.
        address = f"10.77.31.{index + 1}/24".encode("ascii")
        with inside(hosts[index]):
            handle = lib.ks_v2_nearby_start(seeds[index], 32, address, len(address))
        check(handle and index not in handles, "failed to start an independent host")
        handles[index] = handle
        check(lib.ks_v2_ip_interrupt(handle) == -1, "unexpected IP capability")

    def stop(index):
        handle = handles.pop(index)
        check(lib.ks_v2_node_stop(handle) == 0, "could not stop host")
        check(lib.ks_v2_nearby_neighbors(handle) == -3, "stopped host still reports neighbors")
        return handle

    def wait(count):
        deadline = time.monotonic() + 55
        links = {(0, 1), (1, 0)} if count else set()
        consecutive = 0
        while time.monotonic() < deadline:
            reports = [lib.ks_v2_nearby_neighbors(h) for h in handles.values()]
            check(all(n in (0, 1) for n in reports), "invalid report or discovery failure")
            if all(n == count for n in reports) and graph_matches(hosts, addresses, links):
                consecutive += 1
                if consecutive == 3:
                    return
            else:
                consecutive = 0
            time.sleep(.5)
        raise TimeoutError("C host reports and real TCP graph did not converge")

    try:
        start(0)
        wait(0)
        start(1)
        wait(1)
        previous = stop(0)
        wait(0)
        start(0)
        check(handles[0] != previous and lib.ks_v2_node_stop(previous) == -3,
              "an old handle reached a replacement host")
        wait(1)
        stop(1)
        wait(0)
    finally:
        for index in list(handles):
            stop(index)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    args = parser.parse_args()
    require_isolation()
    with network(2) as hosts:
        exercise(CDLL(str(args.library.resolve(strict=True))), hosts)
    print("C ABI hosts verified solo, join, departure, restart, rejoin and solo again")
