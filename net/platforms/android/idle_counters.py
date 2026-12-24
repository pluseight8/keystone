#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Sample one private Android peer port or check a saved three-mode aggregate."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time


MODES = ("Economy", "Normal", "Low Latency")
DIRECTIONS = ("client_to_peer", "peer_to_client")
PATH_EVENTS = ("authenticated", "authenticated-path-lost", "retired-for-network-change",
               "dial", "retry-backoff")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked_totals(row):
    ip = row["isolated_loopback_ip"]
    tcp = row["encrypted_socket_payload_bytes"]
    require(row["same_tcp_socket_at_5s_checks"] is True, "peer connection changed")
    window = row["screen_off_window_s"]
    require(type(window) in (int, float) and abs(window - 135) < 0.2, "wrong sample duration")
    for direction in DIRECTIONS:
        values = (ip[direction + "_packets"], ip[direction + "_bytes"], tcp[direction])
        require(all(type(v) is int and v > 0 for v in values), "missing peer traffic")
        require(values[1] >= values[2] + 40 * values[0], "IP bytes cannot carry this TCP payload")
    total = sum(ip[d + "_bytes"] for d in DIRECTIONS)
    packets = sum(ip[d + "_packets"] for d in DIRECTIONS)
    payload = sum(tcp[d] for d in DIRECTIONS)
    require(type(row["total_ip_bytes"]) is int and total == row["total_ip_bytes"], "IP byte total differs")
    require(type(row["total_tcp_payload_bytes"]) is int and payload == row["total_tcp_payload_bytes"],
            "TCP byte total differs")
    return total, packets, payload


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def check(path, *, apk=None, worker=None):
    data = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    for key, expected in (("apk_sha256", apk), ("worker_sha256", worker)):
        require(re.fullmatch("[a-f0-9]{64}", data[key]), "invalid artifact digest")
        require(expected is None or data[key] == expected, "artifact digest differs")
    check_rows(data["modes"])
    return data["modes"]


def check_rows(rows):
    require(len(rows) == len(MODES), "expected three runs")
    for i, (mode, row) in enumerate(zip(MODES, rows), 1):
        try:
            check_mode(i, mode, row)
        except ValueError as error:
            # Use the expected mode from MODES, never a label from the input.
            raise ValueError(f"{mode}: {error}") from None


def check_mode(i, mode, row):
    require(type(row["position"]) is int and (row["position"], row["mode"]) == (i, mode),
            "unexpected run order")
    require(row["screen_start"] == row["screen_end"] == "Asleep", "screen state")
    require(row["android_underlay"] == "Wi-Fi unmetered", "unexpected underlay")
    events = row["path_event_deltas"]
    require(set(events) == set(PATH_EVENTS), "unexpected path events")
    for event in PATH_EVENTS:
        require(type(events[event]) is int and events[event] == 0, "path event during sample")
    ui = row["ui_deltas"]
    for name in ("own", "transit", "overhead", "path_maintenance", "rtt_samples"):
        require(type(ui[name]) is int and ui[name] >= 0, "invalid UI counter")
    require(ui["own"] == ui["transit"] == 0, "non-idle accounting")
    require(ui["rtt_samples"] > 0, "missing RTT samples")
    interval = row["ui_observation_window_s"]
    require(type(interval) in (int, float) and math.isfinite(interval) and interval >= row["screen_off_window_s"],
            "invalid UI interval")
    for name in ("TCP_v4", "UDP_v4", "TCP_v6", "UDP_v6"):
        require(row["fresh_transactions_after_wake"][name] is True, "wake echo failed")
    require(row["tun_gone"] is True, "missing disconnect check")
    total, packets, payload = checked_totals(row)
    print(f"{mode} | {total} IP bytes | {packets} packets | {payload} TCP payload bytes | "
          f"RTT count {ui['rtt_samples']} over {row['ui_observation_window_s']} UI seconds")


def totals(table, port):
    entries = json.loads(subprocess.check_output(
        ["nft", "-j", "list", "chain", "inet", table, "idle"]
    ))["nftables"]
    counts = [e["rule"]["expr"][-1]["counter"] for e in entries if "rule" in e]
    stamp = time.monotonic()
    require(len(counts) == 2, "expected two counter rules")
    ip = {f"{d}_{k}": c[k] for d, c in zip(DIRECTIONS, counts) for k in ("bytes", "packets")}
    info = subprocess.check_output(
        ["ss", "-Htnei", "state", "established", "sport", "=", f":{port}"], text=True
    )
    fields = re.findall(r"\b(ino|bytes_sent|bytes_received):(\d+)", info)
    require(len(fields) == 3 and len(dict(fields)) == 3, "expected one active peer socket")
    stats = dict(fields)
    tcp = dict(client_to_peer=int(stats["bytes_received"]), peer_to_client=int(stats["bytes_sent"]))
    return stamp, ip, tcp, stats["ino"]


def require_isolation():
    outer = os.environ.get("KNP_OUTER_NETNS")
    require(outer and outer != os.readlink("/proc/self/ns/net"), "use a fresh network namespace")
    links = json.loads(subprocess.check_output(["ip", "-j", "link"]))
    require({v["ifname"] for v in links} <= {"lo", "modem-fixture"}, "unexpected interface")
    for family in ("-4", "-6"):
        require(not subprocess.check_output(["ip", family, "route", "show", "default"]),
                "expected no default routes")


def measure(port):
    require(0 < port < 65536, "invalid peer port")
    require_isolation()
    table = f"knp_idle_{os.getpid()}"
    rules = f"""create table inet {table}
add chain inet {table} idle {{ type filter hook output priority 0; policy accept; }}
add rule inet {table} idle oifname lo ip daddr 127.0.0.1 tcp dport {port} counter
add rule inet {table} idle oifname lo ip saddr 127.0.0.1 tcp sport {port} counter
"""
    subprocess.run(["nft", "-f", "-"], input=rules, text=True, check=True)
    try:
        anchor = time.monotonic()
        start, ip0, tcp0, first = totals(table, port)
        for offset in range(5, 136, 5):
            time.sleep(max(0, anchor + offset - time.monotonic()))
            end, ip1, tcp1, current = totals(table, port)
            require(first == current, "peer socket changed")
            require(abs(end - anchor - offset) < 0.2, "missed sampling deadline")
    finally:
        subprocess.run(["nft", "delete", "table", "inet", table], check=True)
    ip = {k: ip1[k] - v for k, v in ip0.items()}
    tcp = {k: tcp1[k] - v for k, v in tcp0.items()}
    row = dict(screen_off_window_s=round(end - start, 4), same_tcp_socket_at_5s_checks=True,
               isolated_loopback_ip=ip, encrypted_socket_payload_bytes=tcp,
               total_ip_bytes=sum(ip[d + "_bytes"] for d in DIRECTIONS),
               total_tcp_payload_bytes=sum(tcp.values()))
    checked_totals(row)
    return row


def sample(port):
    print(json.dumps(measure(port), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", type=Path, help="check the published aggregate offline")
    action.add_argument("--sample", type=int, help="measure the peer's TLS port for 135 seconds")
    args = parser.parse_args()
    if args.check is not None:
        check(args.check)
    else:
        sample(args.sample)
