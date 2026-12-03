#!/usr/bin/env python3
"""Owner-local rehearsal. All links and firewall changes follow a new netns."""
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platforms/linux"))
from netns_lab import inside, make_namespace, run
from cli_lab import process


def need(condition):
    if not condition:
        raise RuntimeError("incomplete private trial")


def topology(stack):
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    run("sysctl", "-q", "-w", "net.ipv4.ip_forward=1", "net.ipv6.conf.all.forwarding=1")
    net = {}
    for i, host in enumerate("abr", 1):
        outside = f"ks{host}"
        net[host] = make_namespace()
        stack.callback(os.close, net[host])
        run("ip", "link", "add", outside, "type", "veth", "peer", "name", "port")
        run("ip", "link", "set", "port", "netns", f"/proc/{os.getpid()}/fd/{net[host]}")
        run("ip", "link", "set", outside, "up")
        run("ip", "addr", "add", f"10.7.{i}.1/30", "dev", outside)
        run("ip", "addr", "add", f"fd07:{i}::1/64", "dev", outside, "nodad")
        with inside(net[host]):
            run("ip", "link", "set", "port", "up")
            run("ip", "addr", "add", f"10.7.{i}.2/30", "dev", "port")
            run("ip", "addr", "add", f"fd07:{i}::2/64", "dev", "port", "nodad")
            run("ip", "route", "add", "10.7.0.0/16", "via", f"10.7.{i}.1")
            run("ip", "route", "add", "fd07::/16", "via", f"fd07:{i}::1")
    rules = """table ip trial {
        chain snat4 {
            type nat hook postrouting priority srcnat;
            ip saddr 10.7.0.0/16 masquerade
        }
    }
    table inet filter {
        counter rejected {}
        counter offered {}
        chain forward {
            type filter hook forward priority filter; policy drop;
            ct state established,related accept
            tcp dport 42600 counter name rejected reject with tcp reset
            tcp dport 42601 counter name offered accept
        }
    }
    """
    run("nft", "-f", "-", input=rules, text=True)
    return net


def packets(name):
    raw = subprocess.check_output(["nft", "-j", "list", "counter", "inet", "filter", name])
    return next(x["counter"]["packets"] for x in json.loads(raw)["nftables"] if "counter" in x)


def digest(exe):
    with exe.open("rb") as binary:
        return hashlib.file_digest(binary, "sha256").hexdigest()


def finish(proc):
    proc.send_signal(signal.SIGINT)
    output, _ = proc.communicate(timeout=5)
    need(proc.returncode == 0)
    return json.loads(output)


def check_remote(ns, expected):
    with inside(ns):
        connections = subprocess.check_output(
            ["ss", "-Htn", "state", "established", "sport = :42601"], text=True
        )
    peers = [row.split()[-1].rsplit(":", 1)[0] for row in connections.splitlines()]
    need(sorted(peers) == sorted(expected))


def trial(net, peer, state, ids, case, addr, relay=False, wrong=False):
    with contextlib.ExitStack() as procs:
        def start(host, *args):
            with inside(net[host]):
                worker = procs.enter_context(process([peer, state[host], ids[host], *args]))
            need(json.loads(worker.stdout.readline()) == {"ready": True})
            return worker

        def forwarder():
            return start("r", "isolated-wired-relay", ids["a"], ids["b"], addr,
                         "--confirm-isolated-unmetered")

        refused = packets("rejected")
        offered = packets("offered")
        via = ["--via", ids["r"]] if relay else []
        ipv6 = addr.startswith("[")
        if relay:
            relay_sources = ["[fd07:1::2]", "[fd07:2::2]"] if ipv6 else ["10.7.3.1"] * 2
            router = forwarder()
        target = start("b", "echo", ids["a"], addr, *via)
        attempts = 4 if wrong else 30
        client = start("a", "send", ids["r" if wrong else "b"], addr, *via,
                       "--attempts", str(attempts), "--try-first", addr[:-1] + "0")
        records = []
        counters = None
        first = stopped = restarted = restored = None
        for line in client.stdout:
            item = json.loads(line)
            if "index" not in item:
                counters = item
                continue
            need(item["index"] == len(records) and item["phase"] != "path")
            records.append(item)
            if item["verified"] and first is None:
                first = item["index"]
                if relay:
                    check_remote(net["r"], relay_sources)
                    stopped = time.monotonic()
                    router.terminate()
                    router.wait(3)
                else:
                    source = "[fd07:1::2]" if ipv6 else "10.7.2.1"
                    check_remote(net["b"], [source])
            elif stopped is not None and restarted is None:
                need(not item["verified"])
                restarted = time.monotonic()
                router = forwarder()
            elif restarted is not None and restored is None and item["verified"]:
                restored = time.monotonic()
                check_remote(net["r"], relay_sources)

        rc = client.wait(5)
        denied = packets("rejected") - refused
        need(packets("offered") > offered and denied > 0)
        need(counters is not None and counters["failed_dials"] > 0)
        need(len(records) == attempts)
        success = [s for s in records if s["verified"]]
        responder = finish(target)
        for endpoint in (counters, responder):
            need(sum(endpoint["transit"].values()) == 0)
        result = {
            "case": case,
            "attempts": attempts,
            "verified": len(success),
            "failed": [[s["index"], s["phase"]] for s in records if not s["verified"]],
            "refused_first_contact_packets": denied,
            "sender": counters,
            "responder": responder,
        }
        if wrong:
            need(rc != 0 and not success)
            for endpoint in (counters, responder):
                need(sum(endpoint["own_app"].values()) == 0)
        else:
            need(rc == 0 and all(s["verified"] for s in records[-2:]))
            rtt = sorted(s["echo_us"] for s in success)
            result.update(
                first_echo_ms=success[0]["completed_ms"],
                echo_us_p50=rtt[math.ceil(len(rtt) * 0.50) - 1],
                echo_us_p95=rtt[math.ceil(len(rtt) * 0.95) - 1],
            )
            if relay:
                result["relay"] = finish(router)
                need(all(n > 0 for n in result["relay"]["transit"].values()))
                need(sum(result["relay"]["own_app"].values()) == 0)
                need(restored is not None)
                result.update(
                    stop_to_verified_ms=round((restored - stopped) * 1000),
                    relaunch_to_verified_ms=round((restored - restarted) * 1000),
                )
        print(json.dumps(result, sort_keys=True), flush=True)


def main(build, relay_ipv6_only):
    keygen = build / "keystone-node"
    peer = build / "examples/wan_peer"
    print(json.dumps({exe.name: digest(exe) for exe in (keygen, peer)}))
    with tempfile.TemporaryDirectory() as private, contextlib.ExitStack() as stack:
        net = topology(stack)
        state = {host: Path(private) / host for host in "abr"}
        ids = {}
        for host, path in state.items():
            raw = subprocess.check_output([keygen, "keygen", "--state-dir", path])
            ids[host] = json.loads(raw)["node_id"]
        setup = (net, peer, state, ids)
        if not relay_ipv6_only:
            trial(*setup, "translated_v4", "10.7.2.2:42601")
            trial(*setup, "routed_v6", "[fd07:2::2]:42601")
            trial(*setup, "wrong_pin", "10.7.2.2:42601", wrong=True)
        # Block direct A-B traffic, including previously established flows.
        for src, dst in (("ksa", "ksb"), ("ksb", "ksa")):
            run("nft", "insert", "rule", "inet", "filter", "forward",
                "iifname", src, "oifname", dst, "drop")
        if relay_ipv6_only:
            trial(*setup, "routed_ipv6_relay_restart", "[fd07:3::2]:42601", relay=True)
        else:
            trial(*setup, "translated_relay_restart", "10.7.3.2:42601", relay=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--relay-ipv6-only", action="store_true",
                        help="run only the routed IPv6 relay/restart case with a fresh ledger")
    args = parser.parse_args()
    main(args.build.resolve(), args.relay_ipv6_only)
