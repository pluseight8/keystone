"""Compare the mixed workload on a direct Linux kernel tunnel in disposable namespaces."""
import argparse
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from full_ip_lab import (ASSIGNED, OUTER, SERVICE4, SERVICE6, UNDERLAY, certificate, inside,
                         links, make_namespace, run, udp_roundtrip, wait_for)
from interactive_lab import CASES, budget, shape, tun_drops, workload
from ip_gateway import firewall


def keypair():
    seed = subprocess.check_output(["wg", "genkey"])
    return seed, subprocess.check_output(["wg", "pubkey"], input=seed).decode().strip()


def endpoint(secret, peer, host, destinations):
    run("ip", "link", "add", "ks0", "type", "wireguard")
    run("wg", "set", "ks0", "listen-port", "51821", "private-key", "/dev/stdin",
        "peer", peer, "allowed-ips", ",".join(destinations), "endpoint", host + ":51821",
        input=secret)
    run("ip", "link", "set", "ks0", "mtu", "1280", "up")
    for ip in destinations:
        run("ip", "-6" if ":" in ip else "-4", "route", "add", ip, "dev", "ks0")


def trial(case, paced):
    # This boundary also applies when --private was supplied manually.
    os.unshare(os.CLONE_NEWNET)
    run("ip", "link", "set", "lo", "up")
    with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
        work = Path(directory)
        certificate(work)
        gateway, service = make_namespace(), make_namespace()
        stack.callback(os.close, gateway)
        stack.callback(os.close, service)
        links(gateway, service)
        client, client_id = keypair()
        server, server_id = keypair()
        endpoint(client, server_id, UNDERLAY, (SERVICE4, SERVICE6))
        run("ip", "addr", "add", ASSIGNED[0] + "/32", "dev", "ks0")
        run("ip", "-6", "addr", "add", ASSIGNED[1] + "/128", "dev", "ks0", "nodad")
        with inside(gateway):
            endpoint(server, client_id, OUTER, ASSIGNED)
            rules = firewall(list(map(ipaddress.ip_address, ASSIGNED)), "egress", 128)
            run("nft", "-f", "-", input=rules, text=True)
            Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
            Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("1")
        log = work / "ready"
        with log.open("w") as output, inside(service):
            proc = subprocess.Popen([sys.executable, Path(__file__).with_name("internet_fixture.py"), work],
                                    stdout=output)
            stack.callback(proc.wait)
            stack.callback(proc.terminate)
        wait_for(lambda: log.stat().st_size)
        for host in (SERVICE4, SERVICE6):
            udp_roundtrip(host)
        shape("under0", case, 311)
        if paced:
            budget(case)
        with inside(gateway):
            shape("under1", case, 312)
            if paced:
                budget(case)
        result = workload(work, case)
        if paced:
            result["client_fq_drops"] = tun_drops()
            with inside(gateway):
                result["gateway_fq_drops"] = tun_drops()
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--paced", action="store_true")
    parser.add_argument("--private", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.private:
        os.execvp("unshare", ["unshare", "-Urn", sys.executable, __file__, "--private", *sys.argv[1:]])
    trial(args.case, args.paced)
