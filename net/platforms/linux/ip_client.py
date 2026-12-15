#!/usr/bin/env python3
"""Run Linux applications with dual-stack default routes to one pinned KNP exit."""

import argparse
import contextlib
import ipaddress
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import app_profile
import vpn_underlay
from ip_gateway import inner_rate, pace_tun, worker_command
from netns_lab import run, tun

FILTER = """table inet keystone_scope {
    chain output {
        type filter hook output priority filter; policy drop;
        oifname { "lo", "ks0" } accept
    }
}
"""


def configure_client(assigned, inner_kbit=0):
    fd = tun()
    try:
        pace_tun(inner_kbit)
        # Attach the policy before making either address family routable.
        run("nft", "-f", "-", input=FILTER, text=True)
        for address in assigned:
            family = f"-{address.version}"
            extra = ["nodad"] if address.version == 6 else []
            run(
                "ip",
                family,
                "addr",
                "add",
                f"{address}/{address.max_prefixlen}",
                "dev",
                "ks0",
                *extra,
            )
            run(
                "ip",
                family,
                "route",
                "replace",
                "default",
                "dev",
                "ks0",
                "src",
                str(address),
            )
        return fd
    except BaseException:
        os.close(fd)
        raise


def bind_resolver(work, dns):
    files = {
        "resolv.conf": "".join(f"nameserver {address}\n" for address in dns),
        "nsswitch.conf": re.sub(
            r"(?m)^hosts:[^\n]*",
            "hosts: files dns",
            Path("/etc/nsswitch.conf").read_text(),
        ),
    }
    if not re.search(r"(?m)^hosts:\s*files dns\s*$", files["nsswitch.conf"]):
        files["nsswitch.conf"] += "\nhosts: files dns\n"
    for name, contents in files.items():
        source = Path(work, name)
        source.write_text(contents)
        # The resolv.conf symlink can lead to systemd-resolved. Mount its
        # resolved file privately and disable nss-resolve in this scope.
        run(
            "mount",
            "--bind",
            str(source),
            str(Path("/etc", name).resolve(strict=True)),
        )
    empty = Path(work, "empty-nscd")
    empty.mkdir()
    for cache in {Path("/run/nscd").resolve(), Path("/var/run/nscd").resolve()}:
        if cache.is_dir():
            run("mount", "--bind", str(empty), str(cache))


def client_child(transport, resolver_root, assigned, dns, app, inner_kbit=0):
    with socket.socket(fileno=transport) as pair:
        work = Path(resolver_root, "bindings")
        work.mkdir(mode=0o700)
        run("ip", "link", "set", "lo", "up")
        fd = configure_client(assigned, inner_kbit)
        try:
            bind_resolver(work, dns)
            socket.send_fds(pair, [b"ready"], [fd])
            if pair.recv(1) != b"1":
                raise RuntimeError("Keystone worker failed to start")
        finally:
            os.close(fd)
        pair.close()
    command = [
        "setpriv",
        "--bounding-set=-all",
        "--inh-caps=-all",
        "--ambient-caps=-all",
        "--no-new-privs",
        "--",
        *app,
    ]
    os.execvp(command[0], command)


def stop(child):
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


@contextlib.contextmanager
def application_scope(assigned, dns, inner_kbit, app):
    """Prepare a private network and resolver. The child waits for the caller's signal."""
    argv = [
        "unshare",
        "--user",
        "--map-current-user",
        "--keep-caps",
        "--net",
        "--mount",
        "--propagation",
        "private",
        sys.executable,
        "-EsB",
        __file__,
        "--inner-kbit", str(inner_kbit),
        *(v for address in assigned for v in ("--assigned", address)),
        *(v for address in dns for v in ("--dns", address)),
    ]
    fd = None
    scope = None
    pair, child = socket.socketpair()
    # Keep the source files linked until the scoped application exits. WebKit
    # uses bubblewrap to bind them again in its own sandbox after exec.
    with pair, child, tempfile.TemporaryDirectory(prefix="knp-resolver-") as work:
        try:
            scope = subprocess.Popen(
                [*argv, "--child", str(child.fileno()), "--resolver-root", work, "--", *app],
                pass_fds=(child.fileno(),),
            )
            child.close()
            pair.settimeout(12)
            message, fds, flags, _ = socket.recv_fds(pair, 64, 1)
            if message != b"ready" or len(fds) != 1 or flags & socket.MSG_CTRUNC:
                for unexpected in fds:
                    os.close(unexpected)
                raise RuntimeError(
                    "application namespace did not return a TUN descriptor. "
                    "Check user namespaces, TUN access, nftables and private resolver mounts"
                )
            (fd,) = fds
            yield scope, pair, fd
        finally:
            if scope is not None:
                stop(scope)
            if fd is not None:
                os.close(fd)


def supervise(args, app):
    vpn = vpn_underlay.detect(args.vpn_interface, required=args.require_vpn)
    if vpn:
        vpn_underlay.require_contacts(vpn, args.contact)
    assigned = [str(address) for address in args.assigned]
    dns = [str(address) for address in args.dns]
    command = worker_command(
        args.binary.resolve(),
        "ip-client",
        "--scope-application",
        Path(app[0]).name[:64],
        "--state-dir",
        args.state_dir,
        "--exit-id",
        args.exit_id,
        *(("--vpn-interface", vpn) if vpn else ()),
        *(v for address in assigned for v in ("--assigned", address)),
        *(v for contact in args.contact for v in ("--contact", contact)),
        *(v for entry in args.invite for v in ("--invite", entry)),
        *(v for pin in args.discovery_pin for v in ("--discovery-pin", pin)),
        *(v for rule in args.introduction for v in ("--introduction", rule)),
        *(
            ("--control-port", args.control_port)
            if args.control_port is not None
            else ()
        ),
    )
    with application_scope(assigned, dns, args.inner_kbit, app) as (scope, pair, fd):
        worker = subprocess.Popen(command, stdin=fd, stdout=args.worker_status_fd)
        try:
            pair.sendall(b"1")
            pair.close()
            restarts = 0
            while scope.poll() is None:
                # Keep the application and its private TUN alive for the user to
                # save their work. Losing the VPN retires this launch permanently.
                if vpn and not vpn_underlay.alive(vpn):
                    stop(worker)
                    restarts = args.restarts
                elif worker.poll() is not None and restarts < args.restarts:
                    time.sleep(min(2**restarts, 10))
                    if vpn and not vpn_underlay.alive(vpn):
                        restarts = args.restarts
                        continue
                    worker = subprocess.Popen(command, stdin=fd, stdout=args.worker_status_fd)
                    restarts += 1
                try:
                    scope.wait(0.25)
                except subprocess.TimeoutExpired:
                    continue
            return scope.returncode
        finally:
            stop(worker)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "target/debug/keystone-node",
    )
    parser.add_argument("--inner-kbit", type=inner_rate, default=0,
                        help="pace application upload on the private TUN for this launch (0 is off)")
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument("--profile", type=Path, help="load a private local application profile")
    profiles.add_argument("--save-profile", type=Path, help="save a new private profile and exit")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--exit-id")
    parser.add_argument("--contact", action="append", default=[])
    parser.add_argument("--invite", action="append", default=[])
    parser.add_argument("--discovery-pin", action="append", default=[])
    parser.add_argument("--introduction", action="append", default=[])
    parser.add_argument(
        "--assigned", type=ipaddress.ip_address, action="append", default=[]
    )
    parser.add_argument(
        "--dns", type=ipaddress.ip_address, action="append", default=[]
    )
    parser.add_argument("--control-port", type=int)
    parser.add_argument("--restarts", type=int, default=2)
    parser.add_argument("--require-vpn", action="store_true", help="refuse to start without an active TUN or WireGuard link")
    parser.add_argument("--vpn-interface", help="require this existing VPN interface for this launch")
    parser.add_argument("--worker-status-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--child", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--resolver-root", type=Path, help=argparse.SUPPRESS)
    args, app = parser.parse_known_args()
    if (args.child is None) != (args.resolver_root is None):
        parser.error("incomplete internal application scope")
    if args.worker_status_fd is not None:
        try:
            if (args.child is not None or args.worker_status_fd < 3 or
                    not stat.S_ISFIFO(os.fstat(args.worker_status_fd).st_mode)):
                parser.error("worker status requires a dedicated inherited pipe")
        except OSError:
            parser.error("invalid worker status pipe")
    if args.profile:
        if args.child is not None or any(getattr(args, k) for k in app_profile.FIELDS - {"schema"}):
            parser.error("--profile supplies all network and identity settings")
        try:
            profile = app_profile.load(args.profile)
            for key, value in profile.items():
                if key != "schema":
                    setattr(args, key, value)
            args.state_dir = Path(args.state_dir)
            args.assigned = list(map(ipaddress.ip_address, args.assigned))
            args.dns = list(map(ipaddress.ip_address, args.dns))
        except (OSError, ValueError) as error:
            parser.error(f"cannot load profile: {error}")
    if not args.save_profile and (not app or app[0] != "--" or len(app) == 1):
        parser.error("put the application command after --")
    if not 1 <= len(args.dns) <= 3 or any(
        ip.is_unspecified or ip.is_loopback or ip.is_multicast for ip in args.dns
    ):
        parser.error("supply up to three explicit non-local resolvers")
    if {a.version for a in args.assigned} != {4, 6} or len(args.assigned) != 2:
        parser.error("assign exactly one IPv4 and one IPv6 address")
    if args.child is not None:
        if args.save_profile:
            parser.error("invalid child profile operation")
        try:
            return client_child(args.child, args.resolver_root, args.assigned, args.dns, app[1:], args.inner_kbit)
        except (OSError, subprocess.SubprocessError):
            parser.exit(1, "Could not start the isolated application. No direct launch was attempted.\n")
    if args.state_dir is None or not args.exit_id or not (args.contact or args.invite):
        parser.error(
            "--state-dir, --exit-id and at least one pinned contact are required"
        )
    if not 0 <= args.restarts <= 10:
        parser.error("--restarts must be between 0 and 10")

    if args.save_profile:
        if args.require_vpn or args.vpn_interface is not None:
            parser.error("VPN options apply only at launch")
        if args.inner_kbit:
            parser.error("--inner-kbit applies only when launching an application")
        if app:
            parser.error("saving a profile takes no application command")
        try:
            app_profile.save(args.save_profile, app_profile.collect(args))
        except (OSError, ValueError) as error:
            parser.error(f"cannot save profile: {error}")
        return 0

    if not app_profile.has_device_key(args.state_dir):
        parser.error("restore the provisioned device key and its private permissions before launch")

    def terminate(_signal, _frame):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    try:
        return supervise(args, app[1:])
    except vpn_underlay.Unavailable:
        parser.error("choose one active TUN or WireGuard link with a route to every contact")


if __name__ == "__main__":
    sys.exit(main())
