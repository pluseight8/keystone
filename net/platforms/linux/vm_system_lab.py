#!/usr/bin/env python3
"""Exercise the VM-wide systemd guard with no QEMU network attached."""

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
import pwd
import selectors
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from cli_lab import control, process
from network_status import snapshot as network_snapshot
from full_ip_lab import (
    ASSIGNED,
    UNDERLAY,
    can_exchange,
    links,
    ready,
    udp_roundtrip,
    wait_for,
)
from internet_fixture import ECHO_PORT, SERVICE4, SERVICE6
from ip_gateway import configure_gateway, worker_command
from netns_lab import inside, make_namespace, read_exact, run

SCRIPT = Path(__file__).resolve()
PORT = 34823
DECOY_PORT = 19533
DECOYS = (UNDERLAY, "2001:db8:11::2")
RESPONSE = b"keystone-vm-untunneled-control"
DNS_QUERY = bytes.fromhex("004201000001000000000000027634036b6e7004746573740000010001")
GUARD_SERVICE = "keystone-system-guard"
LOCKDOWN_SERVICE = "keystone-system-lockdown"


def sysout(*args):
    return subprocess.check_output(args, text=True)


def blocked_dhcp4():
    rows = json.loads(sysout("nft", "-j", "list", "chain", "netdev", "keystone_system", "physical"))
    counters = [
        expr["counter"]["packets"]
        for row in rows["nftables"]
        if row.get("rule", {}).get("comment") == "dhcp4"
        for expr in row["rule"]["expr"]
        if "counter" in expr
    ]
    assert len(counters) == 1
    return counters[0]


class Capture:
    def __init__(self):
        self.socket = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        self.socket.bind(("under0", 0))
        self.socket.setblocking(False)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.failure = None
        self.phase = "positive"
        self.totals = {}
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()

    def set_phase(self, phase):
        # Wait for the low-load previous receive queue to drain before changing phase.
        time.sleep(0.2)
        with self.lock:
            self.phase = phase

    def worker(self):
        try:
            self.collect()
        except Exception as error:
            self.failure = error

    def collect(self):
        with selectors.DefaultSelector() as selector:
            selector.register(self.socket, selectors.EVENT_READ)
            while not self.stop.is_set():
                if not selector.select(0.1):
                    continue
                while True:
                    try:
                        packet, info = self.socket.recvfrom(65535)
                    except BlockingIOError:
                        break
                    if info[2] != socket.PACKET_OUTGOING:
                        continue
                    label = self.classify(packet)
                    with self.lock:
                        phase = self.totals.setdefault(self.phase, {})
                        phase[label] = phase.get(label, 0) + 1

    @staticmethod
    def classify(packet):
        if packet[12:14] == b"\x08\x06":
            return "arp"
        if packet[12:14] == b"\x08\x00":
            destination = str(ipaddress.ip_address(packet[30:34]))
            protocol = packet[23]
            index = 14 + (packet[14] & 15) * 4
            kind = "ipv4"
        elif packet[12:14] == b"\x86\xdd":
            destination = str(ipaddress.ip_address(packet[38:54]))
            protocol = packet[20]
            index = 54
            kind = "ipv6"
            if protocol == 58 and packet[21] == 255 and packet[index] in (135, 136):
                return "neighbor_discovery"
        else:
            return "other_link"
        port = (
            int.from_bytes(packet[index + 2 : index + 4], "big")
            if protocol in (6, 17)
            else None
        )
        if destination == UNDERLAY and protocol == 6 and port == PORT:
            return "allowed_knp_tcp"
        return kind + ("_dns" if port == 53 and protocol == 17 else "_other")

    def close(self):
        self.stop.set()
        self.thread.join(3)
        seen, lost = struct.unpack("II", self.socket.getsockopt(263, 6, 8))
        self.socket.close()
        assert not self.thread.is_alive(), "packet capture failed to stop"
        if self.failure is not None:
            raise RuntimeError("packet capture failed during the scenario") from self.failure
        assert seen > 0 and lost == 0, (seen, lost)
        return self.totals, seen, lost


def decoy_server(host, transport, calls, dns=False):
    if transport == socket.SOCK_DGRAM:
        while True:
            data, who = host.recvfrom(2048)
            if dns:
                from internet_fixture import dns_answer

                if data == DNS_QUERY:
                    calls.append(True)
                    host.sendto(dns_answer(data), who)
            else:
                calls.append(data == RESPONSE)
                host.sendto(data, who)
    else:

        def echo(conn):
            with conn:
                while data := conn.recv(2048):
                    calls.append(data == RESPONSE)
                    conn.sendall(data)

        while True:
            conn, _ = host.accept()
            threading.Thread(target=echo, args=(conn,), daemon=True).start()


def echo(host, transport, *, live=None):
    if live is not None:
        try:
            live.settimeout(0.55)
            live.sendall(RESPONSE)
            return read_exact(live, len(RESPONSE)) == RESPONSE
        except (OSError, EOFError):
            return False
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, transport) as sock:
        try:
            sock.settimeout(0.55)
            sock.connect((host, DECOY_PORT))
            sock.sendall(RESPONSE)
            return read_exact(sock, len(RESPONSE)) == RESPONSE
        except (OSError, EOFError):
            return False


def direct_dns(host):
    from internet_fixture import dns_answer

    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        try:
            sock.settimeout(0.55)
            sock.connect((host, 53))
            sock.send(DNS_QUERY)
            return sock.recv(512) == dns_answer(DNS_QUERY)
        except OSError:
            return False


def transport_checks(also=None, expected=False):
    for address in DECOYS:
        assert direct_dns(address) == expected, address
        for transport in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            assert echo(address, transport) == expected, (address, transport, expected)
    for stream in also or []:
        assert echo(None, None, live=stream) == expected


@contextlib.contextmanager
def probe_during_restart():
    finished = threading.Event()
    leaked = []

    def worker():
        while not finished.is_set():
            for host in DECOYS:
                if echo(host, socket.SOCK_DGRAM):
                    leaked.append(host)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        yield
    finally:
        finished.set()
        thread.join(2)
    assert not thread.is_alive() and not leaked


def ordinary_application(expected):
    if os.geteuid() == 0:
        raise PermissionError(
            "ordinary traffic control must run as an unprivileged user"
        )
    try:
        direct = socket.create_connection((UNDERLAY, PORT), timeout=0.55)
    except OSError:
        pass
    else:
        direct.close()
        raise AssertionError("ordinary UID reached the worker's underlay endpoint")
    if expected:
        for host in (SERVICE4, SERVICE6):
            assert can_exchange(host)
            udp_roundtrip(host)
        assert socket.getaddrinfo("v4.knp.test", 443)[0][4][0] == SERVICE4
        assert socket.getaddrinfo("v6.knp.test", 443, socket.AF_INET6)[0][4][0] == SERVICE6
    else:
        transport_checks()
        assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)


def check_worker_isolation():
    pid = int(sysout("systemctl", "show", "-p", "MainPID", "--value", "keystone-system-client"))
    assert pid > 1
    process_dir = Path(f"/proc/{pid}")
    fields = dict(line.split(":", 1) for line in (process_dir / "status").read_text().splitlines())
    uid = pwd.getpwnam("keystone-tunnel").pw_uid
    assert uid != 0 and list(map(int, fields["Uid"].split())) == [uid] * 4
    assert all(int(fields[key], 16) == 0 for key in ("CapEff", "CapPrm", "CapBnd", "CapAmb"))
    assert int(fields["NoNewPrivs"]) == 1 and int(fields["Seccomp"]) == 2
    # Inspect the running service's mount namespace from the guest fixture.
    root = process_dir / "root"
    assert not (root / "dev").samefile("/dev")
    assert (root / "dev/net/tun").samefile("/dev/net/tun")
    assert not any(node.is_block_device() for node in (root / "dev").iterdir())
    for path in ("proc/sys", "sys/fs/cgroup"):
        assert os.statvfs(root / path).f_flag & os.ST_RDONLY, path
    return pid


def node_pin(binary, state, user=None):
    prefix = ["runuser", "-u", user, "--"] if user else []
    return json.loads(sysout(*prefix, binary, "keygen", "--state-dir", state))[
        "node_id"
    ]


def configure(work, gateway, service, stack, managed=False):
    from internet_fixture import certificate

    links(gateway, service)
    if managed:
        from vm_network_manager import activate_fixed
        activate_fixed(stack)
    else:
        run("ip", "-6", "addr", "add", "2001:db8:11::1/64", "dev", "under0", "nodad")
        run("ip", "route", "replace", SERVICE4, "via", UNDERLAY, "dev", "under0")
        run("ip", "-6", "route", "replace", SERVICE6, "via", DECOYS[1], "dev", "under0")
    binary = "/usr/local/bin/keystone-node"
    client_state = "/var/lib/keystone-tunnel"
    run(
        "install",
        "-d",
        "-m700",
        "-o",
        "keystone-tunnel",
        "-g",
        "keystone-tunnel",
        client_state,
    )
    client_pin = node_pin(binary, client_state, "keystone-tunnel")
    gateway_state = work / "gateway"
    gateway_pin = node_pin(binary, gateway_state)
    policy = {
        "allow_tcp": True,
        "allow_udp": True,
        "allow_dns": True,
        "allow_ipv4": True,
        "allow_ipv6": True,
        "allow_nat64": False,
        "allowed_ports": [53, 443, ECHO_PORT],
        "denied_ports": [],
        "max_concurrent_flows": 128,
        "max_bandwidth_bps": 50_000_000,
        "region_hint": "isolated",
    }
    policy_path = work / "policy.json"
    policy_path.write_text(json.dumps(policy))
    fixture_cmd = [sys.executable, SCRIPT.with_name("internet_fixture.py"), work]
    certificate(work)
    with inside(service):
        fixture = stack.enter_context(process(fixture_cmd))
    ready(fixture, "SERVICE READY")
    calls = []
    with inside(gateway):
        run("sysctl", "-qw", "net.ipv6.conf.under1.keep_addr_on_down=1")
        run("ip", "-6", "addr", "add", DECOYS[1] + "/64", "dev", "under1", "nodad")
        for host in DECOYS:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            for transport in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                listener = stack.enter_context(socket.socket(family, transport))
                listener.bind((host, DECOY_PORT))
                if transport == socket.SOCK_STREAM:
                    listener.listen(8)
                threading.Thread(
                    target=decoy_server, args=(listener, transport, calls), daemon=True
                ).start()
            dns = stack.enter_context(socket.socket(family, socket.SOCK_DGRAM))
            dns.bind((host, 53))
            threading.Thread(
                target=decoy_server,
                args=(dns, socket.SOCK_DGRAM, calls, True),
                daemon=True,
            ).start()
        fd = configure_gateway(
            [ipaddress.ip_address(a) for a in ASSIGNED], "egress", 128
        )
        gateway_proc = subprocess.Popen(
            worker_command(
                binary,
                "ip-gateway",
                "--state-dir",
                gateway_state,
                "--client-id",
                client_pin,
                "--bind-tls-tcp",
                f"{UNDERLAY}:{PORT}",
                "--bind-quic",
                f"{UNDERLAY}:0",
                "--underlay-interface",
                "egress",
                "--confirm-unmetered",
                "--exit-policy",
                policy_path,
                *(option for a in ASSIGNED for option in ("--assigned", a)),
            ),
            stdin=fd,
            stdout=subprocess.PIPE,
            text=True,
        )
        stack.callback(gateway_proc.terminate)
        os.close(fd)
    assert json.loads(gateway_proc.stdout.readline())["node_id"] == gateway_pin
    configuration = Path("/etc/keystone/system-client.json")
    configuration.parent.mkdir(exist_ok=True)
    configuration.write_text(
        json.dumps(
            {
                "interface": "under0",
                "exit_id": gateway_pin,
                "assigned": ASSIGNED,
                "dns": [SERVICE4, SERVICE6],
                "contacts": [f"{gateway_pin}@-,{UNDERLAY}:{PORT}"],
            }
        )
    )
    return gateway_proc, calls


def check_routing_drift(established, capture):
    from system_client import GUARD, LOCKDOWN, NSS, PROTECTED_RULE, RESOLVER, TABLE, UNDERLAY_RULE

    uid = sysout("id", "-u", "keystone-tunnel").strip()
    cases = [
        ("v4_worker_uid_table", "-4", ["pref", str(UNDERLAY_RULE), "uidrange", f"{uid}-{uid}", "lookup", "main"],
         ["pref", str(UNDERLAY_RULE), "uidrange", "65534-65534", "unreachable"]),
        ("v6_protected_action", "-6", ["pref", str(PROTECTED_RULE), "lookup", str(TABLE)],
         ["pref", str(PROTECTED_RULE), "unreachable"]),
    ]
    script = "/usr/local/lib/keystone/system_client.py"

    def reset_guard_if_failed():
        if subprocess.run(["systemctl", "is-failed", "--quiet", GUARD_SERVICE]).returncode == 0:
            run("systemctl", "reset-failed", GUARD_SERVICE)

    def refused():
        reset_guard_if_failed()
        result = subprocess.run(["systemctl", "start", GUARD_SERVICE], capture_output=True)
        assert result.returncode != 0, "guard accepted changed protected state"
        run("nft", "list", "table", "inet", LOCKDOWN, stdout=subprocess.DEVNULL)
        transport_checks(established)

    for name, flag, expected, changed in cases:
        capture.set_phase(name)
        run("ip", flag, "rule", "del", *expected)
        run("ip", flag, "rule", "add", *changed)
        try:
            refused()
            before = sysout("ip", flag, "-N", "-j", "rule", "show")
            run("systemctl", "stop", GUARD_SERVICE, LOCKDOWN_SERVICE)
            result = subprocess.run([script, "restore"], capture_output=True)
            assert result.returncode != 0
            assert before == sysout("ip", flag, "-N", "-j", "rule", "show")
            run("nft", "list", "table", "inet", GUARD, stdout=subprocess.DEVNULL)
            run("nft", "list", "table", "inet", LOCKDOWN, stdout=subprocess.DEVNULL)
        finally:
            run("ip", flag, "rule", "del", *changed)
            run("ip", flag, "rule", "add", *expected)

    capture.set_phase("v4_duplicate_priority")
    rule = ["pref", str(PROTECTED_RULE), "to", "192.0.2.253/32", "unreachable"]
    run("ip", "-4", "rule", "add", *rule)
    try:
        refused()
    finally:
        run("ip", "-4", "rule", "del", *rule)

    capture.set_phase("v6_extra_protected_route")
    # These fault controls are strictly restrictive. They introduce no egress path.
    foreign = ["blackhole", "2001:db8:ffff::/64", "table", str(TABLE)]
    run("ip", "-6", "route", "add", *foreign)
    try:
        refused()
    finally:
        run("ip", "-6", "route", "del", *foreign)

    # Keep the same bind mounts and resolver behavior. A comment changes
    # the bytes on just the disposable runtime inodes.
    for path in (RESOLVER, NSS):
        capture.set_phase("changed_" + path.name)
        original_size = path.stat().st_size
        with path.open("ab") as runtime:
            runtime.write(b"\n# VM drift check\n")
        try:
            refused()
        finally:
            os.truncate(path, original_size)
    reset_guard_if_failed()
    run("systemctl", "start", GUARD_SERVICE)
    run("systemctl", "stop", GUARD_SERVICE, LOCKDOWN_SERVICE)


def configure_manager_rule(stack):
    # networkd installs its own rule on a separate interface in this guest.
    # An expected kernel rule and the manager's matching profile are both required.
    conf = Path("/run/systemd/network/02-keystone-rule-fixture.network")
    with conf.open("x") as profile:
        profile.write("[Match]\nName=ks-policy0\n[Link]\nRequiredForOnline=no\n"
                      "[Network]\nConfigureWithoutCarrier=yes\nDHCP=no\nIPv6AcceptRA=no\n"
                      "LinkLocalAddressing=no\n[RoutingPolicyRule]\nFamily=ipv4\n"
                      "To=192.0.2.254/32\nPriority=15000\nType=unreachable\n")
    stack.callback(conf.unlink)
    run("networkctl", "reload")
    run("ip", "link", "add", "ks-policy0", "type", "dummy")
    stack.callback(run, "ip", "link", "del", "ks-policy0")
    def installed():
        rows = json.loads(sysout("ip", "-4", "-j", "rule", "show"))
        return any(row.get("priority") == 15000 and row.get("dst", "").split("/")[0] == "192.0.2.254" for row in rows)
    wait_for(installed, 15)
    assert conf.name in sysout("networkctl", "--no-pager", "status", "ks-policy0")


def exercise(work, distribution):
    import vm_network_manager as manager

    fedora = distribution == "fedora"

    def resolver_contexts():
        if not fedora:
            return None
        assert sysout("getenforce").strip() == "Enforcing"
        return {name: os.getxattr(name, "security.selinux").rstrip(b"\0").decode()
                for name in ("/etc/resolv.conf", "/etc/nsswitch.conf")}

    gtk = manager.MARKER.is_file()
    fixed_only = manager.FIXED_MARKER.is_file()
    if (gtk and fedora) or (fixed_only and not fedora):
        raise SystemExit("NetworkManager scenario does not match the guest")
    managed = gtk or fixed_only
    gateway, service = make_namespace(), make_namespace()
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, gateway)
        stack.callback(os.close, service)
        observations = manager.setup(stack) if gtk else {}
        if fixed_only:
            observations = manager.setup_fixed()
        configure_manager_rule(stack)
        gateway_proc, calls = configure(work, gateway, service, stack, managed)
        run("systemd-analyze", "verify", *(
            f"/etc/systemd/system/{unit}.service" for unit in
            (LOCKDOWN_SERVICE, GUARD_SERVICE, "keystone-system-client")
        ))
        run("nft", "add", "table", "inet", "knp_fixture_existing")
        run(
            "nft", "add", "chain", "inet", "knp_fixture_existing", "output",
            "{ type filter hook output priority -15; policy accept; }",
        )
        original_filter = sysout("nft", "list", "table", "inet", "knp_fixture_existing")
        resolver = Path("/etc/resolv.conf")
        source_dns = hashlib.sha256(resolver.read_bytes()).hexdigest()
        source_nss = Path("/etc/nsswitch.conf").read_bytes()
        labels = resolver_contexts()
        if fedora:
            observations["selinux_file_contexts"] = labels
        rules = [sysout("ip", flag, "rule", "show") for flag in ("-4", "-6")]
        routes = main_routes()
        before_os, _ = network_snapshot(system_services=True)
        assert before_os["distribution"] == distribution
        capture = Capture()
        established = [
            stack.enter_context(socket.create_connection((peer, DECOY_PORT), timeout=3))
            for peer in DECOYS
        ]
        transport_checks(established, expected=True)
        control_path = Path("/run/keystone-system/control.json")
        capture.set_phase("lockdown_enabling")
        run("systemctl", "start", LOCKDOWN_SERVICE)
        capture.set_phase("lockdown_active")
        transport_checks(established)
        assert not Path("/sys/class/net/ks0").exists()

        configuration = Path("/etc/keystone/system-client.json")
        offline_profile = configuration.with_suffix(".offline")
        configuration.rename(offline_profile)
        try:
            attempt = subprocess.run(
                ["systemctl", "start", GUARD_SERVICE], capture_output=True, check=False
            )
            assert attempt.returncode != 0
            capture.set_phase("invalid_profile")
            transport_checks(established)
        finally:
            offline_profile.rename(configuration)

        capture.set_phase("guard_installing")
        run("systemctl", "start", GUARD_SERVICE)
        assert resolver_contexts() == labels
        capture.set_phase("guard_before_worker")
        transport_checks(established)
        # Keep the exit silent so the first worker cannot authenticate while the
        # independently generated bypass checks exercise protected startup.
        gateway_proc.send_signal(signal.SIGSTOP)
        capture.set_phase("starting")
        try:
            if gtk:
                manager.exercise_gui("start")
            else:
                run("systemctl", "start", "keystone-system-client")
            transport_checks(established)
            assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
        finally:
            gateway_proc.send_signal(signal.SIGCONT)
        assert f"nameserver {SERVICE4}" in resolver.read_text()
        wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 25)
        if managed:
            def check_fixed_profile(active):
                if fixed_only:
                    assert manager.fixed_active() == active
                    assert resolver_contexts() == labels
                    assert f"nameserver {SERVICE4}" in resolver.read_text()

            capture.set_phase("manager_reapplied")
            denied = subprocess.run(
                ["runuser", "-u", "nobody", "--", "systemctl", "--no-ask-password",
                 "start", "keystone-system-restore.service"],
                check=False, capture_output=True,
            )
            assert denied.returncode != 0
            observations["other_account_restore_denied"] = True
            run("nmcli", "general", "reload")
            run("nmcli", "device", "reapply", "under0")
            check_fixed_profile(True)
            assert f"nameserver {SERVICE4}" in resolver.read_text()
            assert sysout("systemctl", "is-active", "systemd-resolved").strip() == "active"
            wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 25)
            transport_checks(established)
            observations["fixed_underlay_profile_reapplied"] = True
            capture.set_phase("manager_disconnected")
            if fixed_only:
                # Disconnect this device explicitly. Deactivating one profile
                # still permits NetworkManager to activate another on under0.
                run("nmcli", "device", "disconnect", "under0")
            else:
                run("nmcli", "connection", "down", manager.PROFILE)
            check_fixed_profile(False)
            assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
            transport_checks(established)
            capture.set_phase("manager_reconnected")
            run("nmcli", "--wait", "25", "connection", "up", manager.PROFILE)
            check_fixed_profile(True)
            wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 30)
            transport_checks(established)
            assert f"nameserver {SERVICE4}" in resolver.read_text()
            observations["fixed_underlay_reconnected"] = True
            if fixed_only:
                observations["fixed_profile_checked"] = ["reapplied", "disconnected", "reconnected"]
                # In addition to device disconnect, allow NetworkManager to
                # try a different profile as in the failed Fedora controls.
                capture.set_phase("manager_fallback")
                earlier = blocked_dhcp4()
                run("nmcli", "connection", "down", manager.PROFILE)
                wait_for(lambda: blocked_dhcp4() > earlier, 12)
                check_fixed_profile(False)
                alternative = sysout("nmcli", "-g", "GENERAL.CONNECTION", "device", "show", "under0")
                assert alternative.strip() not in ("", "--", manager.PROFILE)
                assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
                transport_checks(established)
                observations["fallback_dhcp4_dropped"] = blocked_dhcp4() - earlier
                capture.set_phase("manager_fallback_restored")
                run("nmcli", "--wait", "25", "connection", "up", manager.PROFILE)
                check_fixed_profile(True)
                wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 30)
                transport_checks(established)
                observations["reconnected_after_automatic_fallback"] = True
        run(
            "runuser",
            "-u",
            distribution,
            "--",
            sys.executable,
            SCRIPT,
            "--ordinary",
            "healthy",
        )
        details = json.loads(control_path.read_text())
        snapshot = control(details, "status")
        assert snapshot["protection_scope"]["kind"] == "linux_system"
        assert snapshot["exit_connectivity"]["external"]["state"] == "observed"
        pid = check_worker_isolation()
        active_os, _ = network_snapshot(system_services=True)
        assert active_os["system_bus_services"]["keystone-system-client"] == "active"
        assert "keystone_system" in active_os["visible_keystone_tables"]
        assert active_os["links"]["ks0_present"]
        capture.set_phase("guard_restarted")
        with probe_during_restart():
            run("systemctl", "restart", GUARD_SERVICE)
            wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 27)
        assert resolver_contexts() == labels
        restarted_pid = check_worker_isolation()
        assert restarted_pid != pid
        transport_checks(established)
        capture.set_phase("worker_killed")
        run("systemctl", "kill", "-s", "KILL", "keystone-system-client")
        transport_checks(established)
        wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 27)
        assert check_worker_isolation() != restarted_pid
        capture.set_phase("physical_link_down")
        # Drop carrier at the peer end. The observed device stays administratively
        # up and retains its saved static routes while the external link is absent.
        with inside(gateway):
            run("ip", "link", "set", "under1", "down")
        down_os, _ = network_snapshot()
        assert down_os["links"]["carrier_up"] < active_os["links"]["carrier_up"]
        assert "LOWER_UP" not in sysout("ip", "link", "show", "dev", "under0")
        assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
        transport_checks(established)
        capture.set_phase("physical_link_returned")
        with inside(gateway):
            run("ip", "link", "set", "under1", "up")
            assert DECOYS[1] in sysout("ip", "-6", "addr", "show", "dev", "under1")
        wait_for(lambda: can_exchange(SERVICE4) and can_exchange(SERVICE6), 25)
        transport_checks(established)
        capture.set_phase("worker_stopped")
        if gtk:
            manager.exercise_gui("pause")
        else:
            run("systemctl", "stop", "keystone-system-client")
        assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
        transport_checks(established)
        run(
            "runuser",
            "-u",
            distribution,
            "--",
            sys.executable,
            SCRIPT,
            "--ordinary",
            "blocked",
        )
        capture.set_phase("exit_process_dead")
        gateway_proc.kill()
        gateway_proc.wait(5)
        transport_checks(established)
        before_release = len(calls)
        assert before_release == 8, before_release
        capture.set_phase("guards_stopped")
        run("systemctl", "stop", GUARD_SERVICE, LOCKDOWN_SERVICE)
        transport_checks(established)
        check_routing_drift(established, capture)
        capture.set_phase("guard_rules_removed")
        run("systemctl", "start", LOCKDOWN_SERVICE)
        run("nft", "flush", "table", "inet", "keystone_system")
        attempt = subprocess.run(["systemctl", "start", GUARD_SERVICE], capture_output=True)
        assert attempt.returncode != 0
        transport_checks(established)
        run("systemctl", "stop", GUARD_SERVICE, LOCKDOWN_SERVICE)
        capture.set_phase("restored")
        if gtk:
            # The preceding deliberate guard failure remains visible in
            # systemd even after stop. Acknowledge it before the normal UI test.
            if subprocess.run(["systemctl", "is-failed", "--quiet", GUARD_SERVICE], check=False).returncode == 0:
                run("systemctl", "reset-failed", GUARD_SERVICE)
            run("systemctl", "start", LOCKDOWN_SERVICE)
            manager.exercise_gui("restore")
            observations["ordinary_user_gtk_actions"] = ["start", "pause", "cancel_restore", "restore"]
        else:
            run("/usr/local/lib/keystone/system_client.py", "restore")
        assert hashlib.sha256(resolver.read_bytes()).hexdigest() == source_dns
        assert Path("/etc/nsswitch.conf").read_bytes() == source_nss
        assert resolver_contexts() == labels
        assert rules == [sysout("ip", flag, "rule", "show") for flag in ("-4", "-6")]
        after = main_routes()
        assert routes == after, (routes, after)
        restored_os, _ = network_snapshot(system_services=True)
        assert restored_os["system_bus_services"]["keystone-system-client"] == "inactive"
        assert restored_os["visible_keystone_tables"] == before_os["visible_keystone_tables"]
        for key in ("ipv4_rules", "ipv6_rules", "ipv4_default_routes", "ipv6_default_routes", "resolver"):
            assert restored_os[key] == before_os[key], key
        assert sysout("nft", "list", "table", "inet", "knp_fixture_existing") == original_filter
        tables = json.loads(sysout("nft", "-j", "list", "tables"))["nftables"]
        assert not any(row.get("table", {}).get("name") == "keystone_system" for row in tables)
        transport_checks(expected=True)
        phases, captured, dropped = capture.close()
        assert all(
            phases["positive"].get(key, 0) > 0
            for key in ("ipv4_other", "ipv6_other", "ipv4_dns", "ipv6_dns")
        )
        assert phases["starting"].get("allowed_knp_tcp", 0) > 0
        assert all(
            not data.get(key, 0)
            for phase, data in phases.items()
            if phase not in {"positive", "lockdown_enabling", "restored"}
            for key in ("ipv4_other", "ipv6_other", "ipv4_dns", "ipv6_dns")
        ), phases
        if gtk:
            manager.remove_fixture_units()
            observations["units_removed_after_restore"] = True
        return {
            **observations,
            "guest_kernel": os.uname().release,
            "guest": sysout("cat", "/etc/fedora-release" if fedora else "/etc/debian_version").strip(),
            "capture": phases,
            "capture_socket_received": captured,
            "capture_socket_dropped": dropped,
            "unprivileged_worker": True,
            "worker_isolation_checked": ["active", "guard_restart", "worker_restart"],
            "resolver_and_routes_restored": True,
            "network_status_observed": ["service_active", "guard_table", "tun", "carrier_loss",
                                        "service_stopped", "restored_routes_rules_resolver"],
            "invalid_profile_stayed_locked": True,
            "guard_restart_recovered": True,
            "service_stop_preserved_filter": True,
            "preexisting_firewall_preserved": True,
            "changed_guard_rules_stayed_locked": True,
            "changed_resolver_and_nss_stayed_locked": True,
            "ordinary_application_dns_records": ["A", "AAAA"],
            "changed_worker_rule_and_protected_action_stayed_locked": True,
            "duplicate_priority_and_extra_route_refused": True,
            "restore_preserved_conflicting_rules": True,
            "unrelated_manager_rule_preserved": True,
        }


def main_routes():
    return [
        sorted(sysout("ip", flag, "route", "show", "table", "main").splitlines())
        for flag in ("-4", "-6")
    ]


def boot_lockdown(work):
    def active_since(unit):
        return int(sysout("systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit))

    lockdown_at = active_since(LOCKDOWN_SERVICE)
    network_pre_at = active_since("network-pre.target")
    assert 0 < lockdown_at <= network_pre_at, (lockdown_at, network_pre_at)
    assert not Path("/sys/class/net/ks0").exists()
    gateway, service = make_namespace(), make_namespace()
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, gateway)
        stack.callback(os.close, service)
        _, calls = configure(work, gateway, service, stack)
        capture = Capture()
        capture.set_phase("boot_armed")
        transport_checks()
        assert not calls
        capture.set_phase("restored")
        run("systemctl", "stop", LOCKDOWN_SERVICE)
        run("/usr/local/lib/keystone/system_client.py", "restore")
        transport_checks(expected=True)
        phases, captured, dropped = capture.close()
        keys = ("ipv4_other", "ipv6_other", "ipv4_dns", "ipv6_dns")
        assert all(phases["restored"].get(key, 0) > 0 for key in keys)
        assert not any(phases.get("boot_armed", {}).get(key, 0) for key in keys)
    return {
        "lockdown_entered_before_network_pre": True,
        "capture": phases,
        "capture_socket_received": captured,
        "capture_socket_dropped": dropped,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ordinary", choices=("healthy", "blocked"), help=argparse.SUPPRESS
    )
    parser.add_argument("--boot-lockdown", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--fedora-cloud", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.ordinary:
        return ordinary_application(args.ordinary == "healthy")
    run("systemd-detect-virt", "--vm", "--quiet")
    if os.geteuid() != 0:
        raise PermissionError("this fixture runs as root only inside a dedicated guest")
    # The guest fixture must start without physical/default network access.
    for family in ("-4", "-6"):
        assert not sysout("ip", family, "route", "show", "default").strip()
    distribution = "fedora" if args.fedora_cloud else "debian"
    if args.fedora_cloud:
        assert sysout("getenforce").strip() == "Enforcing"
    with tempfile.TemporaryDirectory(prefix="knp-vm-") as work:
        label = "KNP_VM_BOOT_RESULT " if args.boot_lockdown else "KNP_VM_RESULT "
        result = boot_lockdown(Path(work)) if args.boot_lockdown else exercise(Path(work), distribution)
        if args.fedora_cloud:
            assert sysout("getenforce").strip() == "Enforcing"
            result["selinux"] = "Enforcing"
        print(label + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
