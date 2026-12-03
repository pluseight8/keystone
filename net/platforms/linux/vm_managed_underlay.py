#!/usr/bin/env python3
"""Real DHCPv4 and IPv6 RA observations in the opt-in disconnected Debian guest."""
import contextlib
import json
import ipaddress
import os
import subprocess
import time
from pathlib import Path

from network_status import snapshot


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return subprocess.check_output(args, text=True)


def manage_device(name):
    # Netlink creation can precede udev and NetworkManager discovery.
    start = time.monotonic()
    while name not in output("nmcli", "-g", "DEVICE", "device", "status").splitlines():
        if time.monotonic() - start > 10:
            raise RuntimeError("NetworkManager did not discover the guest interface")
        time.sleep(0.1)
    run("nmcli", "device", "set", name, "managed", "yes")


def check_link(index, *, network_manager=False):
    client = f"ks-five-{index}"
    server = "ks-five-ap"
    namespace = "ks-five-lan"
    subnet = f"192.0.{index}"
    prefix = f"2001:db8:{index}::"
    gateway = subnet + ".1"
    dns4 = subnet + ".53"
    dns6 = prefix + "53"
    with contextlib.ExitStack() as stack:
        run("ip", "netns", "add", namespace)
        stack.callback(run, "ip", "netns", "del", namespace)
        run("ip", "link", "add", client, "type", "veth", "peer", "name", server, "netns", namespace)
        stack.callback(run, "ip", "link", "del", client)
        remote = ("ip", "netns", "exec", namespace)
        run(*remote, "ip", "link", "set", "lo", "up")
        run(*remote, "ip", "addr", "add", gateway + "/24", "dev", server)
        run(*remote, "ip", "-6", "addr", "add", prefix + "1/64", "dev", server, "nodad")
        run(*remote, "ip", "link", "set", server, "up")
        leases = Path(f"/run/ks-stage-five-{index}.leases")
        leases.unlink(missing_ok=True)
        args = [*remote, "dnsmasq", "--keep-in-foreground", "--conf-file=/dev/null", "--port=0",
                "--interface=" + server, "--bind-interfaces", "--enable-ra", "--dhcp-authoritative",
                "--user=root", "--pid-file=", "--dhcp-leasefile=" + str(leases),
                "--dhcp-range=" + subnet + ".10," + subnet + ".20,255.255.255.0,5m",
                "--dhcp-option=option:router," + gateway, "--dhcp-option=option:dns-server," + dns4,
                "--dhcp-range=" + prefix + ",ra-stateless,64,5m", "--dhcp-option=option6:dns-server,[" + dns6 + "]",
                "--ra-param=" + server + ",5,30"]
        proc = subprocess.Popen(args)
        stack.callback(proc.wait, 5)
        stack.callback(proc.terminate)
        if network_manager:
            manage_device(client)
            run("nmcli", "connection", "add", "type", "ethernet", "ifname", client,
                "con-name", client, "connection.autoconnect", "no",
                "ipv4.method", "auto", "ipv6.method", "auto")
            stack.callback(run, "nmcli", "connection", "delete", client)
            run("nmcli", "--wait", "30", "connection", "up", client)
        else:
            run("networkctl", "reconfigure", client)
        start = time.monotonic()
        while time.monotonic() - start < 35:
            if proc.poll() is not None:
                raise RuntimeError(f"disposable DHCP/RA server stopped ({proc.returncode})")
            addresses = json.loads(output("ip", "-j", "addr", "show", "dev", client))[0]["addr_info"]
            v4 = any(a.get("local", "").startswith(subnet + ".") and a.get("scope") == "global"
                     for a in addresses)
            network = ipaddress.IPv6Network(prefix + "/64")
            v6 = any(a.get("family") == "inet6" and ipaddress.IPv6Address(a["local"]) in network
                     and "tentative" not in a.get("flags", []) and not a.get("tentative")
                     for a in addresses)
            dhcp = json.loads(output("ip", "-4", "-j", "route", "show", "dev", client, "proto", "dhcp"))
            ra = json.loads(output("ip", "-6", "-j", "route", "show", "dev", client, "proto", "ra"))
            if network_manager:
                managed = output("resolvectl", "dns", client)
            else:
                managed = output("networkctl", "--no-pager", "status", client)
            if (v4 and v6 and any(r.get("dst") == "default" and r.get("gateway") == gateway for r in dhcp)
                    and any(r.get("dst") == "default" for r in ra) and dns4 in managed and dns6 in managed
                    and leases.is_file() and leases.stat().st_size):
                public, private = snapshot()
                assert public["ipv4_default_routes"]["dhcp"] and public["ipv6_default_routes"]["ra"]
                return private
            time.sleep(0.25)
        raise RuntimeError(f"managed link timed out: v4={v4} v6={v6} DHCP={len(dhcp)} RA={len(ra)} "
                           f"dhcp_dns={dns4 in managed} ra_dns={dns6 in managed}")


def main():
    marker = Path("/mnt/knp-seed/knp-managed-underlay")
    vm = output("systemd-detect-virt", "--vm").strip()
    if os.geteuid() or vm not in {"qemu", "kvm"} or not marker.is_file():
        raise SystemExit("run only in the opt-in disconnected Keystone QEMU guest")
    conf = Path("/run/systemd/network/02-keystone-acceptance.network")
    with conf.open("x") as f:
        f.write("[Match]\nName=ks-five-*\n[Network]\nDHCP=ipv4\nIPv6AcceptRA=yes\n"
                "LinkLocalAddressing=ipv6\n[DHCPv4]\nUseDNS=yes\nUseNTP=no\nUseHostname=no\n"
                "[IPv6AcceptRA]\nUseDNS=yes\n")
    try:
        run("networkctl", "reload")
        first = check_link(2)
        second = check_link(3)
        for category in ("global_addresses", "links", "ipv4_default_routes", "ipv6_default_routes"):
            assert first[category] != second[category], category
        print("KNP_MANAGED_UNDERLAY " + json.dumps({
            "disjoint_virtual_links": 2, "dhcpv4_leases_verified": 2, "ra_prefixes_verified": 2,
            "dhcpv4_defaults_verified": 2, "ra_defaults_verified": 2,
            "dhcpv4_dns_updates_verified": 2, "ra_dns_updates_verified": 2,
            "changed_kernel_observations": ["global_addresses", "links", "ipv4_default_routes", "ipv6_default_routes"],
        }))
    finally:
        conf.unlink()
        run("networkctl", "reload")


if __name__ == "__main__":
    main()
