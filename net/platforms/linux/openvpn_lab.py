#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Use two real OpenVPN processes on a private, unlinked Linux test segment.

unshare -Urn python3 -B openvpn_lab.py --binary PATH --output NEW.json
"""

import argparse
import contextlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import client_gui_lab
import participant
import vpn_underlay
from full_ip_lab import UNDERLAY, wait_for
from ip_client import stop
from netns_lab import inside, run
from participant_graph_lab import digest, require_isolation
from vpn_underlay_lab import DEVICE, Fixture, UnexpectedRoute, counters, personal, scoped


HERE = Path(__file__).resolve().parent
OPENVPN = Path("/usr/bin/openvpn")
OPENSSL = Path("/usr/bin/openssl")
# Keep the encrypted OpenVPN peer address distinct from the KNP /32 it routes.
CLIENT = "198.18.92.1"
SERVER = "198.18.92.2"


def issue(work, env):
    """One disposable CA, two different EKUs and no external configuration."""
    def generate(program, *args):
        subprocess.run([program, *args], cwd=work, env=env, check=True, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    key = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-sha256"]
    generate(OPENSSL, "req", "-x509", *key, "-days", "1", "-subj", "/CN=fixture-ca",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
             "-keyout", "ca.key", "-out", "ca.pem")
    for role in ("server", "client"):
        generate(OPENSSL, "req", "-new", *key, "-subj", f"/CN=fixture-{role}",
                 "-keyout", role + ".key", "-out", role + ".csr")
        (work / "leaf.ext").write_text("basicConstraints=critical,CA:FALSE\n"
                                        "keyUsage=critical,digitalSignature\n"
                                        f"extendedKeyUsage={role}Auth\n")
        generate(OPENSSL, "x509", "-req", "-in", role + ".csr", "-days", "1", "-sha256",
                 "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-extfile", "leaf.ext",
                 "-out", role + ".pem")
    generate(OPENVPN, "--genkey", "tls-crypt", "shared.key")


def start(stack, work, env, role):
    server = role == "server"
    local, remote = (SERVER, CLIENT) if server else (CLIENT, SERVER)
    peer = "client" if server else "server"
    a, b = "10.77.91.1", "10.77.91.2"
    own, other = (b, a) if server else (a, b)
    options = ["--tls-server", "--dh", "none"] if server else [
        "--tls-client", "--route", UNDERLAY, "255.255.255.255", other]
    # Keep the data channel in userspace, even on OpenVPN builds with DCO.
    args = [OPENVPN, "--disable-dco", "--proto", "udp4", "--local", local, "--remote", remote,
            "--port", "1194", "--dev", DEVICE, "--dev-type", "tun", "--ifconfig", own, other,
            "--tun-mtu", "1400", "--tls-version-min", "1.3", "--data-ciphers", "AES-256-GCM",
            "--tls-crypt", "shared.key", "--ca", "ca.pem", "--cert", role + ".pem",
            "--key", role + ".key", "--remote-cert-tls", peer,
            "--verify-x509-name", "fixture-" + peer, "name", "--verb", "3", *options]
    log = work / (role + ".log")
    with log.open("wb") as stream:
        process = subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=subprocess.STDOUT)
    stack.callback(stop, process)
    return process, log


def ready(pair):
    for process, log in pair:
        if process.poll() is not None:
            raise RuntimeError("an isolated OpenVPN peer stopped")
        messages = log.read_bytes()
        if b"Initialization Sequence Completed" not in messages or b"Data Channel:" not in messages:
            return False
    return True


def traffic():
    link = json.loads(subprocess.check_output(
        ["ip", "-j", "-s", "link", "show", "dev", DEVICE]))[0]["stats64"]
    return link["tx"]["packets"], link["rx"]["packets"]


class Provider(Fixture):
    """Use the ordinary application tests with real OpenVPN instead of the shuttle."""

    def __init__(self, gateway, details, work, env):
        super().__init__(gateway, details)
        self.work = work
        self.env = env
        self.peers = None
        self.version = None

    def reconnect(self):
        if self.peers is not None:
            raise RuntimeError("VPN already started")
        with contextlib.ExitStack() as stack:
            with inside(self.gateway):
                server = start(stack, self.work, self.env, "server")
            client = start(stack, self.work, self.env, "client")
            pair = (client, server)
            wait_for(lambda: ready(pair), seconds=20)
            for _, log in pair:
                messages = log.read_bytes()
                version = re.search(rb"\bOpenVPN (\d+(?:\.\d+){1,2})\b", messages)
                if not version or not all(item in messages for item in (
                    b"VERIFY X509NAME OK", b"VERIFY EKU OK", b"TLSv1.3",
                    b"Data Channel: cipher 'AES-256-GCM'",
                )):
                    raise RuntimeError("missing OpenVPN peer or cipher confirmation")
                self.version = version.group(1).decode("ascii")
            key = vpn_underlay.detect(required=True)
            vpn_underlay.require_route(key, UNDERLAY)
            if key == self.key or not vpn_underlay.alive(key):
                raise RuntimeError("expected a fresh OpenVPN tunnel")
            self.key = key
            self.direct(force=True)
            self.initial = traffic()
            self.before = counters()
            self.peers = pair
            self.stack = stack.pop_all()

    def drop(self):
        if self.peers is None:
            return
        try:
            if not ready(self.peers):
                raise RuntimeError("OpenVPN not active at disconnect")
            self.before_drop = self.counts()
            self.packets = tuple(now - start for now, start in zip(traffic(), self.initial))
        finally:
            self.stack.close()
            self.peers = None
        if vpn_underlay.alive(self.key):
            raise RuntimeError("OpenVPN left a live tunnel")

    def verify(self):
        counts = super().verify()
        if not counts["encrypted_udp"]:
            raise RuntimeError("no provider traffic on the outer connection")
        return counts


@contextlib.contextmanager
def network(binary, work, pin):
    require_isolation()
    run("ip", "link", "set", "lo", "up")
    private = work / "provider"
    private.mkdir(mode=0o700)
    env = {"HOME": str(private), "TMPDIR": str(private), "PATH": "/usr/bin:/usr/sbin", "LANG": "C"}
    issue(private, env)
    with client_gui_lab.network(binary, work, pin) as (details, worker), contextlib.ExitStack() as stack:
        gateway = os.open(f"/proc/{worker.pid}/ns/net", os.O_RDONLY)
        stack.callback(os.close, gateway)
        run("ip", "address", "add", CLIENT + "/30", "dev", "under0")
        with inside(gateway):
            run("ip", "address", "add", SERVER + "/30", "dev", "under1")
        # No filtering here. Count packets sent straight to the KNP peer
        # separately from encrypted provider traffic on the same virtual wire.
        run("nft", "-f", "-", input=f"""table inet vpn_fixture {{
 chain out {{
  type filter hook output priority filter; policy accept;
  ip daddr {SERVER} oifname "under0" udp dport 1194 counter comment "encrypted_udp"
  ip daddr {UNDERLAY} oifname "under0" counter comment "direct"
  ip daddr {UNDERLAY} oifname "under0" tcp flags & rst == rst counter comment "direct_rst"
  ip daddr {UNDERLAY} oifname "under0" tcp flags & syn == syn counter comment "direct_syn"
  ip daddr {UNDERLAY} oifname "under0" meta l4proto udp counter comment "direct_udp"
  ip daddr {UNDERLAY} oifname "{DEVICE}" meta l4proto tcp counter comment "tcp"
  ip daddr {UNDERLAY} oifname "{DEVICE}" tcp flags & rst == rst counter comment "tun_rst"
  ip daddr {UNDERLAY} oifname "{DEVICE}" tcp flags & syn == syn counter comment "tun_syn"
  ip daddr {UNDERLAY} oifname "{DEVICE}" meta l4proto udp counter comment "udp"
 }}
}}""", text=True)
        vpn = Provider(gateway, details, private, env)
        stack.callback(vpn.drop)
        vpn.reconnect()
        yield vpn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--transport", choices=("quic", "tls", "fallback"), default="quic")
    args = parser.parse_args()
    try:
        require_isolation()
    except (OSError, RuntimeError):
        parser.error("run with unshare -Urn in a fresh private network")
    binary = args.binary.absolute()
    if not all(path.is_file() and os.access(path, os.X_OK) for path in (binary, OPENVPN, OPENSSL)):
        parser.error("expected a Linux worker, OpenVPN and OpenSSL")
    os.umask(0o077)
    os.environ["TOKIO_WORKER_THREADS"] = "2"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    files = {"worker": binary, "openvpn": OPENVPN, "openssl": OPENSSL, "openvpn_lab.py": Path(__file__)}
    for module in ("app_profile", "client_gui_lab", "cli_lab", "full_ip_lab", "internet_fixture",
                   "ip_client", "ip_gateway", "netns_lab", "participant", "participant_graph_lab",
                   "participant_lab", "vpn_underlay", "vpn_underlay_lab"):
        files[module + ".py"] = HERE / (module + ".py")
    hashes = {key: digest(path) for key, path in files.items()}
    result = {"version": 1, "sha256": hashes, "transport": args.transport, "passed": False}
    try:
        output = args.output.open("x", encoding="utf-8")
    except FileExistsError:
        parser.error("choose a new output file")
    with output:
        try:
            with tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                device = work / "device"
                participant._enroll(binary, device, None, None, None)
                pin = participant._registered(device)["node"]
                with network(binary, work, pin) as vpn:
                    result["personal"] = personal(binary, device, vpn)
                    vpn.reconnect()
                    result["application"] = scoped(binary, work, device, vpn, args.transport)
            result.update(provider="OpenVPN", provider_version=vpn.version, tls="1.3", cipher="AES-256-GCM",
                          paired_certificates=True, same_address_new_device=True,
                          dual_stack_tcp_udp=True, blocked_after_loss=True, missing_vpn_rejected=True,
                          passed=all(digest(path) == hashes[k] for k, path in files.items()))
        except UnexpectedRoute as error:
            result["unexpected_route"] = error.args[0]
            raise SystemExit("unexpected transport counters, see the result file") from None
        finally:
            json.dump(result, output, separators=(",", ":"))
            output.write("\n")
    if not result["passed"]:
        raise SystemExit("OpenVPN comparison failed")
    print("Verified local OpenVPN, personal participation, scoped dual-stack echoes and VPN loss.")


if __name__ == "__main__":
    main()
