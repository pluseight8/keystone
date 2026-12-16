#!/usr/bin/env python3
"""Exercise ordinary applications through a pinned KNP exit in private networks."""

import argparse
import contextlib
import ipaddress
import json
import os
import selectors
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from cli_lab import control, process, read_node
from internet_fixture import (
    BULK_SHA256,
    ECHO_PORT,
    HTML,
    NAME4,
    NAME6,
    NAT4,
    NAT6,
    SERVICE4,
    SERVICE6,
    certificate,
)
from ip_gateway import configure_gateway, worker_command
from netns_lab import child_pids, inside, make_namespace, read_exact, run

SCRIPT = Path(__file__).resolve()
ASSIGNED = ("10.77.0.2", "fd42:77::2")
UNDERLAY = "198.18.11.2"
OUTER = "198.18.11.1"
NEXT4, NEXT6 = "198.18.12.2", "2001:db8:12::2"
WAIT = 35


def publish(path, message):
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(message))
    staging.replace(path)


def wait_for(predicate, seconds=WAIT):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        result = predicate()
        if result:
            return result
        time.sleep(0.075)
    raise TimeoutError("fixture state did not become ready")


def wait_signal(directory, name, seconds=WAIT):
    wait_for(lambda: (directory / name).exists(), seconds)


def payload_exchange(sock, sequence, size=8192):
    body = (sequence.to_bytes(4, "big") * ((size + 3) // 4))[:size]
    sock.sendall(struct.pack("!I", size) + body)
    assert read_exact(sock, size) == body


def udp_roundtrip(host, size=600, deadline=2):
    with socket.socket(
        socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM
    ) as sock:
        sock.settimeout(deadline)
        sock.connect((host, ECHO_PORT))
        payload = os.urandom(size)
        sock.send(payload)
        assert sock.recv(2048) == payload


def retry_udp(host, failure_log, elapsed_from, sequence):
    family = "ipv6" if ":" in host else "ipv4"
    started = time.monotonic()
    until = started + 30
    failures = 0
    while True:
        attempted = time.monotonic()
        if attempted >= until:
            raise TimeoutError(f"{family} UDP retry deadline expired")
        try:
            udp_roundtrip(host, deadline=min(0.75, until - attempted))
            verified = time.monotonic_ns()
            return verified, round((time.monotonic() - started) * 1000, 3), failures
        except OSError as error:
            now = time.monotonic()
            failures += 1
            failure_log.write(json.dumps({
                "elapsed": round(now - elapsed_from, 3), "attempt": failures,
                "sequence": sequence, "family": family, "payload_bytes": 600,
                "error": type(error).__name__, "errno": error.errno,
            }) + "\n")
            if now >= until:
                raise
            # A local routing error can return immediately, whereas a lost
            # reply already spent the deadline waiting in recv().
            if (pause := min(attempted + 0.75, until) - now) > 0:
                time.sleep(pause)
            if time.monotonic() >= until:
                raise


def protected_status():
    # A nested desktop sandbox must be able to bind these files again. An
    # unlinked mount remains readable here but has no live directory entry.
    for path in ("/etc/resolv.conf", "/etc/nsswitch.conf"):
        assert Path(path).stat().st_nlink > 0, "resolver source was unlinked"
    interfaces = json.loads(subprocess.check_output(["ip", "-j", "link", "show", "up"]))
    assert {interface.get("ifname") for interface in interfaces if interface} == {
        "lo",
        "ks0",
    }, interfaces
    for version in (4, 6):
        routing = json.loads(
            subprocess.check_output(
                ["ip", f"-{version}", "-j", "route", "show", "default"]
            )
        )
        assert len(routing) == 1 and routing[0]["dev"] == "ks0"
    assert all(
        int(line.split()[1], 16) == 0
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith(("CapEff:", "CapBnd:"))
    )


def configure_browser_trust(work, ca):
    profile = work / "browser-data" / "pki" / "nssdb"
    profile.mkdir(parents=True)
    run("certutil", "-N", "--empty-password", "-d", "sql:" + str(profile))
    run(
        "certutil",
        "-A",
        "-d",
        "sql:" + str(profile),
        "-n",
        "KNP temporary fixture CA",
        "-t",
        "C,,",
        "-i",
        str(ca),
    )
    # Legacy Chromium databases take precedence over XDG_DATA_HOME. This
    # replacement lives only in the already private, recursively isolated mount namespace.
    legacy = Path("~/.pki/nssdb").expanduser()
    if legacy.is_dir():
        run("mount", "--bind", str(profile), str(legacy))


def browser_profile(work):
    env = {**os.environ, "XDG_DATA_HOME": str(work / "browser-data")}
    browser = [
        "chromium",
        "--headless",
        "--no-sandbox",
        "--disable-background-networking",
        "--no-proxy-server",
        f"--user-data-dir={work / 'chromium'}",
        "--dump-dom",
        f"https://{NAME4}/",
    ]
    result = subprocess.run(
        browser, timeout=22, capture_output=True, env=env, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")[-1400:]
    assert b"Verified HTTPS through KNP exit" in result.stdout, result.stdout[:300]
    return "Chromium accepted the fixture CA in its private NSS store"


def path_mtu_test():
    import errno

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(4)
        sock.setsockopt(socket.SOL_IP, 10, 2)  # IP_MTU_DISCOVER=IP_PMTUDISC_DO
        sock.connect((SERVICE4, ECHO_PORT))
        sock.send(b"x" * 1150)
        try:
            sock.recv(2048)
        except OSError as err:
            if err.errno not in (errno.EMSGSIZE, None):
                raise
        else:
            raise AssertionError("IPv4 datagram exceeded the reduced egress MTU")
        observed_mtu = sock.getsockopt(socket.SOL_IP, 14)  # IP_MTU
        assert observed_mtu == 1100, observed_mtu
        sock.send(b"y" * 900)
        assert sock.recv(2048) == b"y" * 900
    return observed_mtu


def fixture_https(curl, name, endpoint):
    """Report the transfer that stopped the run without exposing the curl arguments."""
    family = {NAME4: "ipv4", NAME6: "ipv6"}[name]
    kind = {"/bulk": "bulk", "/": "page"}[endpoint]
    begin = time.monotonic()
    try:
        return run(*curl, f"https://{name}{endpoint}", capture_output=True)
    except subprocess.CalledProcessError as error:
        elapsed = time.monotonic() - begin
        received = len(error.stdout or b"")
        raise RuntimeError(
            f"HTTPS {family} {kind} failed with curl exit {error.returncode} "
            f"after {elapsed:.3f} s and {received} response bytes"
        ) from None


def app_soak(directory, curl, soak):
    import hashlib

    start = time.monotonic()
    schedule = start
    count = 0
    idle_intervals = 0
    with (
        (directory / "soak-transactions.jsonl").open("w", buffering=1) as journal,
        (directory / "soak-udp-errors.jsonl").open("w", buffering=1) as failure_log,
        socket.create_connection((SERVICE4, ECHO_PORT), timeout=12) as stream,
    ):
        while time.monotonic() - start < soak:
            count += 1
            trial = time.monotonic()
            udp_verified_ns, udp_ms, failures = retry_udp(SERVICE6, failure_log, start, count)
            udp4_verified_ns, udp4_ms, failures4 = retry_udp(SERVICE4, failure_log, start, count)
            payload_exchange(stream, count, 2048)
            name = NAME4 if count % 2 else NAME6
            # Keep the day-scale volume below the relay's default 2 GiB/day
            # reservation limit, which includes both directions on both legs.
            burst = count % (30 if soak > 3600 else 6) == 1
            endpoint = "/bulk" if burst else "/"
            begin = time.monotonic()
            result = fixture_https(curl, name, endpoint)
            payload = result.stdout
            assert (
                hashlib.sha256(payload).hexdigest() == BULK_SHA256
                if burst
                else payload == HTML
            )
            journal.write(
                json.dumps(
                    {
                        "elapsed": round(trial - start, 3),
                        "dns_https_seconds": round(time.monotonic() - begin, 4),
                        "udp_ms_including_retries": round(udp_ms, 3),
                        "udp_verified_monotonic_ns": udp_verified_ns,
                        "udp_timeouts": failures,
                        "udp_ipv4_ms_including_retries": udp4_ms,
                        "udp_ipv4_verified_monotonic_ns": udp4_verified_ns,
                        "udp_ipv4_timeouts": failures4,
                        "set_verified_monotonic_ns": time.monotonic_ns(),
                        "bytes": len(payload),
                    }
                )
                + "\n"
            )
            # Larger downloads every minute on short runs, every five on long ones.
            schedule += 10
            now = time.monotonic()
            quiet = min(schedule, start + soak) - now
            if quiet > 0:
                time.sleep(quiet)
                if time.monotonic() < start + soak:
                    idle_intervals += 1
    publish(
        directory / "soak",
        {"seconds": round(time.monotonic() - start, 3), "sets": count,
         "idle_intervals": idle_intervals},
    )


def check_app(directory, http3, browser, soak, soak_only, udp_diagnose, dns_diagnose=False,
              performance=None, ledger_cost=False):
    # Only the isolated application uses this resolver. Operator overrides
    # for service startup can truncate DNS during a planned link outage.
    os.environ.pop("RES_OPTIONS", None)
    os.environ.pop("LOCALDOMAIN", None)
    import hashlib

    protected_status()
    publish(directory / "app-pid", os.getpid())
    ca = directory / "ca.pem"
    curl = [
        "curl",
        "--silent",
        "--show-error",
        "--fail",
        "--noproxy",
        "*",
        "--max-time",
        "22",
        "--cacert",
        str(ca),
    ]
    wait_for(lambda: can_exchange(SERVICE4))
    if ledger_cost:
        publish(directory / "warm", True)
        wait_signal(directory, "observing")
    measurements = {}
    for host, name in [(SERVICE4, NAME4), (SERVICE6, NAME6)]:
        results = socket.getaddrinfo(name, 443, 0, socket.SOCK_STREAM)
        assert {info[-1][0] for info in results} == {host}
        start = time.monotonic()
        result = fixture_https(curl, name, "/bulk")
        assert hashlib.sha256(result.stdout).hexdigest() == BULK_SHA256
        elapsed = time.monotonic() - start
        udp_roundtrip(host)
        measurements[name] = {
            "https_bytes": len(result.stdout),
            "seconds": round(elapsed, 6),
        }
    if ledger_cost:
        publish(directory / "ready", measurements)
        wait_signal(directory, "observed")
        return
    denied = subprocess.run(
        ["curl", "--silent", "--noproxy", "*", "--max-time", "8", f"https://{NAME4}/"],
        capture_output=True,
        check=False,
    )
    assert denied.returncode == 60, denied.returncode
    result = run(
        *curl,
        "--doh-url",
        f"https://{NAME4}/dns-query",
        "--resolve",
        f"{NAME4}:443:{SERVICE4}",
        f"https://{NAME6}/",
        capture_output=True,
    )
    assert result.stdout == HTML
    if http3:
        for host, name in [(SERVICE4, NAME4), (SERVICE6, NAME6)]:
            literal = f"[{host}]" if ":" in host else host
            result = run(
                *curl,
                "--http3-only",
                "--write-out",
                "%{http_version}",
                "--resolve",
                f"{name}:443:{literal}",
                f"https://{name}/",
                capture_output=True,
            )
            assert result.stdout == HTML + b"3", result.stdout
    if browser:
        measurements["browser"] = browser_profile(directory)

    with socket.create_connection((SERVICE4, ECHO_PORT), timeout=12) as long:
        start = time.monotonic()
        for sequence in range(10):
            payload_exchange(long, sequence)
            time.sleep(0.4)
        publish(directory / "ready", measurements)
        if performance:
            from interactive_lab import application
            application(directory, performance)
            return
        if dns_diagnose:
            from udp_diagnostic_lab import dns_application
            dns_application(directory, curl)
            return
        if udp_diagnose:
            from udp_diagnostic_lab import application
            application(directory)
            return
        if soak_only:
            app_soak(directory, curl, soak)
            return
        wait_signal(directory, "relay-stopped")
        wait_for(lambda: can_exchange(SERVICE4))
        payload_exchange(long, 10)
        publish(directory / "same-tcp", round(time.monotonic() - start, 3))
        wait_signal(directory, "destination-lost")
        assert not can_exchange(SERVICE4) and can_exchange(SERVICE6)
        publish(directory / "destination-failed", True)
        wait_signal(directory, "destination-restored")
        wait_for(lambda: can_exchange(SERVICE4))
        publish(directory / "destination-recovered", True)
        wait_signal(directory, "egress-lost")
        assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
        probe_no_dns()
        publish(directory / "egress-failed", True)
        wait_signal(directory, "egress-restored")
        wait_for(lambda: can_exchange(SERVICE4))
        payload_exchange(long, 11)
        publish(directory / "egress-recovered", True)
        wait_signal(directory, "partition")
        assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
        probe_no_dns()
        publish(directory / "partition-failed", True)
        wait_signal(directory, "relay-returned")
        wait_for(lambda: can_exchange(SERVICE4))
        payload_exchange(long, 12)
        publish(directory / "partition-recovered", True)
    wait_signal(directory, "worker-killed")
    wait_for(lambda: can_exchange(SERVICE4))
    udp_roundtrip(SERVICE6)
    publish(directory / "worker-recovered", True)
    if soak:
        app_soak(directory, curl, soak)
    wait_signal(directory, "exit-stopped")
    assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
    probe_no_dns()
    publish(directory / "exit-failed", True)
    wait_signal(directory, "exit-returned")
    wait_for(lambda: can_exchange(SERVICE4), 130)
    udp_roundtrip(SERVICE6)
    publish(directory / "exit-recovered", True)
    wait_signal(directory, "mtu-reduced")
    publish(directory / "pmtu", path_mtu_test())
    wait_signal(directory, "tun-removed")
    assert not can_exchange(SERVICE4) and not can_exchange(SERVICE6)
    probe_no_dns()
    publish(directory / "tun-failed", True)


def can_exchange(host):
    try:
        with socket.create_connection((host, ECHO_PORT), timeout=0.65) as conn:
            payload_exchange(conn, 0, 64)
            return True
    except (OSError, EOFError):
        return False


def probe_no_dns():
    for family, host in [(socket.AF_INET, SERVICE4), (socket.AF_INET6, SERVICE6)]:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.75)
            try:
                # A normal query to the fixture DNS listener, initiated after failure.
                query = bytes.fromhex(
                    "004201000001000000000000027634036b6e7004746573740000010001"
                )
                sock.sendto(query, (host, 53))
                sock.recv(512)
            except OSError:
                continue
            raise AssertionError("an application received a direct DNS reply")


def direct_data_count(capture):
    direct = 0
    while True:
        try:
            frame = capture.recv(4096)
        except BlockingIOError:
            return direct
        ip4 = frame[12:14] == b"\x08\x00" and len(frame) >= 34
        ip6 = frame[12:14] == b"\x86\xdd" and len(frame) >= 54
        if ip4 and socket.inet_pton(socket.AF_INET, SERVICE4) in (
            frame[26:30],
            frame[30:34],
        ):
            direct += 1
        if ip6 and socket.inet_pton(socket.AF_INET6, SERVICE6) in (
            frame[22:38],
            frame[38:54],
        ):
            direct += 1


def links(gateway, service):
    run("ip", "link", "add", "under0", "type", "veth", "peer", "name", "under1")
    run("ip", "link", "set", "under1", "netns", f"/proc/{os.getpid()}/fd/{gateway}")
    run("ip", "addr", "add", OUTER + "/30", "dev", "under0")
    run("ip", "link", "set", "under0", "up")
    with inside(gateway):
        run("ip", "addr", "add", UNDERLAY + "/30", "dev", "under1")
        run("ip", "link", "set", "under1", "up")
        run("ip", "link", "add", "egress", "type", "veth", "peer", "name", "svc0")
        run("ip", "link", "set", "svc0", "netns", f"/proc/{os.getpid()}/fd/{service}")
        run("ip", "link", "set", "egress", "up")
        run("ip", "addr", "add", NAT4 + "/30", "dev", "egress")
        run("ip", "-6", "addr", "add", NAT6 + "/64", "dev", "egress", "nodad")
        routes("replace")
    with inside(service):
        run("ip", "link", "set", "svc0", "up")
        run("ip", "addr", "add", NEXT4 + "/30", "dev", "svc0")
        run("ip", "-6", "addr", "add", NEXT6 + "/64", "dev", "svc0", "nodad")
        run("ip", "addr", "add", SERVICE4 + "/32", "dev", "lo")
        run("ip", "-6", "addr", "add", SERVICE6 + "/128", "dev", "lo", "nodad")


def routes(operation):
    run("ip", "route", operation, SERVICE4, "via", NEXT4, "dev", "egress")
    run("ip", "-6", "route", operation, SERVICE6, "via", NEXT6, "dev", "egress")


def process_pid(launcher):
    for pid in child_pids(launcher):
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            continue
        if b"ip-client" in cmd:
            return pid
    return None


def ready(proc, line):
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(10) or proc.stdout.readline().strip() != line:
            raise RuntimeError(f"service did not emit {line}")


def read_connection(proc):
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(10):
            raise TimeoutError("worker failed to emit its startup details")
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError(f"worker stopped during startup ({proc.poll()})")
        return json.loads(line)


def kill(proc):
    proc.kill()
    proc.wait(5)


def process_sample(pid):
    process_files = Path(f"/proc/{pid}")
    status = process_files.joinpath("status").read_text().splitlines()
    rss = int(next(line for line in status if line.startswith("VmRSS:")).split()[1])
    fields = process_files.joinpath("stat").read_text().split(") ", 1)[1].split()
    cpu_ms = 1000 * (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    assert rss < 128 * 1024, rss
    descriptors = list(process_files.joinpath("fd").iterdir())
    sockets = 0
    for descriptor in descriptors:
        try:
            sockets += os.readlink(descriptor).startswith("socket:[")
        except FileNotFoundError:
            # The worker may close a descriptor while it is being sampled.
            continue
    return {"rss_kib": rss, "cpu_ms": cpu_ms, "start_ticks": int(fields[19]),
            "threads": int(fields[17]), "fds": len(descriptors), "sockets": sockets}


def first_reply_after(journal, since_ns, offset):
    if journal.exists():
        with journal.open("rb") as records:
            records.seek(offset)
            while line := records.readline():
                # The application may still be appending the next transaction.
                if not line.endswith(b"\n"):
                    break
                offset = records.tell()
                verified_ns = json.loads(line)["udp_verified_monotonic_ns"]
                if verified_ns >= since_ns:
                    return verified_ns, offset
    return None, offset


def sample_soak(
    work, client, seconds, result_path, client_details, change_transit=None,
    change_relay=None, restart_client=None, observe_gateway=None,
):
    start = time.monotonic()
    initial_suspend = time.clock_gettime(time.CLOCK_BOOTTIME) - start
    started = datetime.now(UTC).isoformat()
    next_policy = start + 120
    next_loss = start + (79.5 if seconds > 3600 else 75)
    loss_count = 0
    loss_cleared_ns = None
    journal_offset = 0
    journal = work / "soak-transactions.jsonl"
    recovery = {
        "recovered_loss_periods": 0,
        "last_underlay_recovery_ms": None,
        "max_underlay_recovery_ms": None,
    }
    rss_peak = 0
    previous_process = None
    worker_cpu_ms = 0.0
    samples = 0
    worker_peaks = {"threads": 0, "fds": 0, "sockets": 0}
    faults = {}
    pending = {}
    scenario_counts = {"relay_failovers": 0, "worker_restarts": 0}
    previous = None
    peak_neighbors = peak_queue = 0
    bucket_names = ("daily_overhead", "daily_path_maintenance")
    totals = dict.fromkeys(bucket_names, 0)
    changes = 0
    epoch_changes = 0
    previous_epoch = None
    status_path = result_path.with_suffix(".status.json") if result_path else None
    relay_aliases = {}

    def suspended_seconds():
        delta = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic() - initial_suspend
        return round(max(0, delta), 3)

    def event(kind):
        if result_path:
            with result_path.with_suffix(".events.jsonl").open("a") as out:
                out.write(json.dumps({"elapsed": round(time.monotonic() - start, 3),
                                      "monotonic_ns": time.monotonic_ns(), "event": kind}) + "\n")

    while True:
        # The completion marker is written after the journal is closed.
        finished = (work / "soak").exists()
        if loss_cleared_ns is not None:
            verified_ns, journal_offset = first_reply_after(
                journal, loss_cleared_ns, journal_offset
            )
            if verified_ns is not None:
                duration = round((verified_ns - loss_cleared_ns) / 1_000_000, 3)
                recovery["last_underlay_recovery_ms"] = duration
                recovery["max_underlay_recovery_ms"] = max(
                    duration, recovery["max_underlay_recovery_ms"] or 0
                )
                recovery["recovered_loss_periods"] += 1
                loss_cleared_ns = None
        for name, (began, after, position) in list(pending.items()):
            verified_ns, position = first_reply_after(journal, after, position)
            if verified_ns is None:
                pending[name] = (began, after, position)
            else:
                # The application writes the record after the held TCP, both
                # UDP families and the HTTPS verification all succeed.
                faults[name] = round((verified_ns - began) / 1_000_000, 3)
                scenario_counts[name] += 1
                event(name + "_verified")
                del pending[name]
        if finished:
            break
        if client.poll() is not None:
            # The workload may exit between checking the marker and reaping the launcher.
            if (work / "soak").exists():
                break
            raise RuntimeError(f"workload exited before soak completion (status {client.returncode})")
        now = time.monotonic()
        if now > start + seconds + 45:
            raise TimeoutError("mixed soak did not complete")
        for name, action, delay in (
            ("relay_failovers", change_relay, 35),
            ("worker_restarts", restart_client, 165),
        ):
            if action and now >= start + delay and name not in faults and name not in pending:
                began = time.monotonic_ns()
                position = journal.stat().st_size if journal.exists() else 0
                event(name + "_started")
                updated = action(client_details)
                if updated is not None:
                    client_details = updated
                    previous = previous_epoch = None
                pending[name] = (began, time.monotonic_ns(), position)
        if (
            change_transit is not None
            and now >= next_policy
            and now < start + seconds - 30
        ):
            change_transit(False)
            event("relay_metered")
            try:
                time.sleep(3)
            finally:
                change_transit(True)
                event("relay_unmetered")
            changes += 1
            next_policy += 900
        if now >= next_loss and now < start + seconds - 10:
            run(
                "tc",
                "qdisc",
                "replace",
                "dev",
                "under0",
                "root",
                "netem",
                "loss",
                "100%",
            )
            try:
                event("outer_loss_started")
                time.sleep(2)
            finally:
                run("tc", "qdisc", "del", "dev", "under0", "root")
                loss_cleared_ns = time.monotonic_ns()
                event("outer_loss_cleared")
            loss_count += 1
            next_loss += 180
        pid = process_pid(client.pid)
        if pid:
            data = process_sample(pid)
            rss_peak = max(rss_peak, data["rss_kib"])
            for kind in worker_peaks:
                worker_peaks[kind] = max(worker_peaks[kind], data[kind])
            process_identity = (pid, data["start_ticks"])
            if previous_process is not None and previous_process[0] == process_identity:
                worker_cpu_ms += max(0, data["cpu_ms"] - previous_process[1])
            previous_process = (process_identity, data["cpu_ms"])
            samples += 1
            if samples % 5 == 1:
                try:
                    snapshot = control(client_details, "status")
                except OSError:
                    if not (work / "soak").exists():
                        raise
                else:
                    account = snapshot["accounting"]
                    for name in bucket_names:
                        amount = account[name]["rx_bytes"] + account[name]["tx_bytes"]
                        if previous is not None:
                            before = 0
                            if account["day_index"] == previous["day_index"]:
                                before = (
                                    previous[name]["rx_bytes"]
                                    + previous[name]["tx_bytes"]
                                )
                            totals[name] += max(0, amount - before)
                    previous = account
                    neighbors = len(snapshot["neighbors"])
                    peak_neighbors = max(peak_neighbors, neighbors)
                    scheduler = snapshot["scheduler"]
                    queues = {
                        kind: scheduler[f"current_{kind}_bytes"]
                        for kind in ("own", "control", "transit")
                    }
                    peak_queue = max(peak_queue, sum(queues.values()))
                    connectivity = snapshot.get("exit_connectivity", {})
                    epoch = connectivity.get("key_epoch")
                    if epoch is not None:
                        if previous_epoch is not None and epoch > previous_epoch:
                            epoch_changes += epoch - previous_epoch
                        previous_epoch = epoch
                    if status_path:
                        first_hop = snapshot.get("active_exit_first_hop")
                        alias = relay_aliases.setdefault(first_hop, len(relay_aliases) + 1) if first_hop else None
                        sample = {
                            "status": "running",
                            "started_at_utc": started,
                            "last_sample_at_utc": datetime.now(UTC).isoformat(),
                            "elapsed_seconds": round(time.monotonic() - start),
                            "monotonic_ns": time.monotonic_ns(),
                            "host_suspended_seconds": suspended_seconds(),
                            "planned_seconds": seconds,
                            "peak_rss_kib": rss_peak,
                            "worker_cpu_ms": round(worker_cpu_ms),
                            "worker_samples": samples,
                            "worker": {k: data[k] for k in ("rss_kib", "threads", "fds", "sockets")},
                            **{f"peak_worker_{k}": v for k, v in worker_peaks.items()},
                            **scenario_counts,
                            "current_neighbors": neighbors,
                            "peak_neighbors": peak_neighbors,
                            "scheduler_queue_bytes": queues,
                            "peak_scheduler_bytes": peak_queue,
                            "sampled_knp_overhead_bytes": totals["daily_overhead"],
                            "sampled_knp_path_maintenance_bytes": totals[
                                "daily_path_maintenance"
                            ],
                            "observed_epoch_steps": epoch_changes,
                            "exit_key_epoch": epoch,
                            "exit_identity_verified": connectivity.get("identity_verified"),
                            "path_change": connectivity.get("last_change"),
                            "relay_index": alias,
                            "connection_state": snapshot["connection_state"]["state"],
                            "outer_loss_periods": loss_count,
                            "underlay_recovery_pending": loss_cleared_ns is not None,
                            "transit_policy_cycles": changes,
                            **recovery,
                        }
                        if observe_gateway:
                            sample.update(observe_gateway())
                        publish(status_path, sample)
                        with result_path.with_suffix(".samples.jsonl").open("a") as out:
                            out.write(json.dumps(sample) + "\n")
        time.sleep(1)
    result = json.loads((work / "soak").read_text())
    probes = [json.loads(line) for line in journal.read_text().splitlines()]
    result.update(
        tcp_echoes=len(probes),
        udp_ipv4_echoes=sum("udp_ipv4_ms_including_retries" in p for p in probes),
        udp_ipv6_echoes=sum("udp_verified_monotonic_ns" in p for p in probes),
        started_at_utc=started,
        finished_at_utc=datetime.now(UTC).isoformat(),
        observed_epoch_steps=epoch_changes,
        transit_policy_cycles=changes,
        peak_neighbors=peak_neighbors,
        peak_scheduler_bytes=peak_queue,
        sampled_knp_overhead_bytes=totals["daily_overhead"],
        sampled_knp_path_maintenance_bytes=totals["daily_path_maintenance"],
        udp_median_ms=round(
            statistics.median(p["udp_ms_including_retries"] for p in probes), 3
        ),
        udp_timeouts=sum(p["udp_timeouts"] + p["udp_ipv4_timeouts"] for p in probes),
        udp_ipv6_timeouts=sum(p["udp_timeouts"] for p in probes),
        udp_ipv4_timeouts=sum(p["udp_ipv4_timeouts"] for p in probes),
        https_bytes=sum(p["bytes"] for p in probes),
        induced_loss_periods=loss_count,
        underlay_recovery_pending=loss_cleared_ns is not None,
        peak_worker_rss_kib=rss_peak,
        worker_cpu_ms=round(worker_cpu_ms) if previous_process is not None else None,
        worker_samples=samples,
        host_suspended_seconds=suspended_seconds(),
        **{f"peak_worker_{k}": v for k, v in worker_peaks.items()},
        **scenario_counts,
        first_verified_udp_after_fault_ms=faults,
        **recovery,
    )
    return result


def verify(args, work, gateway, service, stack):
    binary = args.binary.resolve()
    if args.soak and args.result:
        # Preserve evidence if the application or supervisor terminates mid-trial.
        for name, suffix in (("soak-transactions.jsonl", ".transactions.jsonl"),
                             ("soak-udp-errors.jsonl", ".udp-errors.jsonl")):
            target = args.result.with_suffix(suffix).resolve()
            (work / name).symlink_to(target)
        for suffix in (".samples.jsonl", ".events.jsonl", ".service-udp.jsonl"):
            args.result.with_suffix(suffix).write_text("")
    ca = certificate(work, args.soak)
    if args.browser:
        configure_browser_trust(work, ca)
    links(gateway, service)
    # A bypass from the underlay would have a usable route into the observed
    # link and be counted before the gateway's forwarding boundary drops it.
    run("ip", "route", "replace", SERVICE4, "via", UNDERLAY, "dev", "under0")
    run("ip", "-6", "addr", "add", "2001:db8:11::1/64", "dev", "under0", "nodad")
    with inside(gateway):
        run("ip", "-6", "addr", "add", "2001:db8:11::2/64", "dev", "under1", "nodad")
    run(
        "ip",
        "-6",
        "route",
        "replace",
        SERVICE6,
        "via",
        "2001:db8:11::2",
        "dev",
        "under0",
    )
    capture = stack.enter_context(
        socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
    )
    capture.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    capture.bind(("under0", 0))
    capture.setblocking(False)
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
        "max_bandwidth_bps": 100_000_000,
        "region_hint": "isolated",
    }
    policy_file = work / "policy.json"
    policy_file.write_text(json.dumps(policy))
    fixture_cmd = [sys.executable, SCRIPT.with_name("internet_fixture.py"), work]
    if args.http3:
        fixture_cmd.append("--http3")
    with inside(service):
        fixture = stack.enter_context(process(fixture_cmd))
    ready(fixture, "SERVICE READY")
    if args.http3:
        ready(fixture, "H3 READY")
    service_log = work / "service.jsonl"

    # Keep draining fixture observations, with no application payloads or credentials.
    import threading

    def capture_service():
        with service_log.open("w", buffering=1) as stream:
            for line in fixture.stdout:
                stream.write(line)
                if args.result and args.soak:
                    observation = json.loads(line)
                    if observation["service"] == "udp":
                        family = "ipv6" if observation["source"] == NAT6 else "ipv4"
                        with args.result.with_suffix(".service-udp.jsonl").open("a") as out:
                            out.write(json.dumps({"monotonic_ns": time.monotonic_ns(), "family": family}) + "\n")

    collector = threading.Thread(target=capture_service, daemon=True)
    collector.start()
    direct_packets = [0]
    capture_stop = threading.Event()

    def capture_underlay():
        with selectors.DefaultSelector() as selector:
            selector.register(capture, selectors.EVENT_READ)
            while not capture_stop.is_set():
                if selector.select(0.2):
                    direct_packets[0] += direct_data_count(capture)

    sniffer = threading.Thread(target=capture_underlay, daemon=True)
    sniffer.start()
    stack.callback(capture_stop.set)
    client_pin = json.loads(
        subprocess.check_output([binary, "keygen", "--state-dir", work / "client"])
    )["node_id"]

    def create_gateway(port):
        with inside(gateway):
            fd = configure_gateway(
                [ipaddress.ip_address(a) for a in ASSIGNED], "egress", 128
            )
            try:
                proc = subprocess.Popen(
                    worker_command(
                        binary,
                        "ip-gateway",
                        "--state-dir",
                        work / "gateway",
                        "--client-id",
                        client_pin,
                        "--assigned",
                        ASSIGNED[0],
                        "--assigned",
                        ASSIGNED[1],
                        "--bind-tls-tcp",
                        f"{UNDERLAY}:{port}",
                        "--bind-quic",
                        f"{UNDERLAY}:0",
                        "--confirm-unmetered",
                        "--underlay-interface",
                        "egress",
                        "--exit-policy",
                        policy_file,
                    ),
                    stdin=fd,
                    stdout=subprocess.PIPE,
                    text=True,
                )
                stack.callback(lambda: proc.poll() is None and kill(proc))
            finally:
                os.close(fd)
        return proc, read_connection(proc)

    exit_proc, exit_details = create_gateway(0)
    exit_pin, exit_tls = exit_details["node_id"], exit_details["tls_tcp_addr"]

    def relay(index, port=0):
        proc = stack.enter_context(
            process(
                [
                    binary,
                    "start",
                    "--state-dir",
                    work / f"relay{index}",
                    "--relay",
                    "--bind-tls-tcp",
                    f"127.0.0.1:{port}",
                    "--contact",
                    f"{exit_pin}@-,{exit_tls}",
                ]
            )
        )
        config = read_node(proc)
        underlay = control(config, "status")["underlay"]
        underlay.update(
            link_type="Ethernet",
            interface_id="under0",
            metered=False,
            battery_percent=100,
            charging=True,
        )
        control(config, "underlay", underlay)
        wait_for(lambda: exit_pin in control(config, "status")["neighbors"])
        return proc, config

    relay_a, detail_a = relay(0)
    relay_b, detail_b = relay(1)
    scope = [sys.executable, SCRIPT.with_name("ip_client.py"), "--binary", binary]
    settings = [
        "--state-dir",
        work / "client",
        "--exit-id",
        exit_pin,
        "--assigned",
        ASSIGNED[0],
        "--assigned",
        ASSIGNED[1],
        "--dns",
        SERVICE4,
        "--dns",
        SERVICE6,
        "--contact",
        f"{detail_a['node_id']}@-,{detail_a['tls_tcp_addr']}",
        "--contact",
        f"{detail_b['node_id']}@-,{detail_b['tls_tcp_addr']}",
    ]
    if args.saved_profile:
        profile = work / "application.json"
        subprocess.run([*scope, *settings, "--save-profile", profile], check=True)
        settings = ["--profile", profile]
    launch = [
        *scope,
        *settings,
        "--control-port",
        "0",
        "--",
        sys.executable,
        SCRIPT,
        "--app",
        work,
        "--soak",
        str(args.soak),
    ]
    if args.http3:
        launch.append("--http3")
    if args.browser:
        launch.append("--browser")
    if args.soak_only:
        launch.append("--soak-only")
    if args.udp_diagnose:
        launch.append("--udp-diagnose")
    if args.dns_diagnose:
        launch.append("--dns-diagnose")
    if args.performance:
        launch.extend(["--performance", args.performance])
    if args.ledger_cost:
        launch.append("--ledger-cost")
    client = stack.enter_context(process(launch))
    client_details = read_connection(client)
    # Diagnostic startup details contain a bearer token. Do not copy the JSON to results.
    summary = {"traffic": {}, "recovery_seconds": {}, "status": {}, "saved_profile": args.saved_profile}

    def applications_ready():
        if client.poll() is not None:
            raise RuntimeError(
                f"application scope exited with status {client.returncode}"
            )
        return (work / "ready").exists()

    if args.ledger_cost:
        from ledger_lab import observe
        wait_signal(work, "warm")
        with observe(work) as counts:
            publish(work / "observing", True)
            wait_for(applications_ready, 105)
        summary["ledger_replacements"] = counts
    else:
        wait_for(applications_ready, 105)
    summary["traffic"] = json.loads((work / "ready").read_text())
    initial_status = control(client_details, "status")
    summary["status"]["initial"] = initial_status["connection_state"]["state"]
    reachability = initial_status.get("exit_connectivity")
    if reachability is not None:
        assert reachability["identity_verified"]
        assert reachability["external"]["state"] == "observed"
        assert initial_status["protection_scope"]["kind"] == "linux_application"
        summary["status"]["initial_external"] = reachability["external"]["state"]

    if args.ledger_cost:
        import hashlib
        with binary.open("rb") as stream:
            summary["worker_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        summary["filesystem"] = subprocess.check_output(["stat", "-f", "-c", "%T", work], text=True).strip()
        assert summary["status"] == {"initial": "Connected", "initial_external": "observed"}
        publish(work / "observed", True)
        assert client.wait(10) == 0
        report = finish_observation(summary, service_log, capture_stop, sniffer, capture,
                                    direct_packets, False)
        assert report["service_observations"]["https-bulk"] == 2
        return report
    if args.performance:
        from interactive_lab import supervise
        summary["mixed"] = supervise(work, gateway, service, client,
                                     [client_details, detail_a, detail_b], args.performance,
                                     args.native_reference, args.underlay_budget)
        return finish_observation(summary, service_log, capture_stop, sniffer, capture,
                                  direct_packets, args.http3)
    if args.udp_diagnose or args.dns_diagnose:
        from udp_diagnostic_lab import supervise, supervise_dns
        if args.dns_diagnose:
            summary["dns_diagnosis"] = supervise_dns(work)
        else:
            summary["udp_diagnosis"] = supervise(work, gateway)
        assert client.wait(8) == 0
        return finish_observation(summary, service_log, capture_stop, sniffer, capture,
                                  direct_packets, args.http3)

    if args.soak_only:

        def observe_gateway():
            with inside(gateway):
                conntrack = Path("/proc/sys/net/netfilter/nf_conntrack_count")
                return {"gateway_conntrack_entries": int(conntrack.read_text()) if conntrack.exists() else None}

        def change_relay(details):
            nonlocal relay_a, detail_a, relay_b, detail_b
            selected = control(details, "status")["active_exit_first_hop"]
            if selected == detail_a["node_id"]:
                index, primary, current, other = 0, relay_a, detail_a, detail_b
            else:
                assert selected == detail_b["node_id"]
                index, primary, current, other = 1, relay_b, detail_b, detail_a
            kill(primary)
            wait_for(lambda: control(details, "status")["active_exit_first_hop"] == other["node_id"])
            changed = time.monotonic_ns()
            wait_for(lambda: first_reply_after(work / "soak-transactions.jsonl", changed, 0)[0])
            # A complete application transaction used the alternate while the original was stopped.
            proc, replacement = relay(index, int(current["tls_tcp_addr"].split(":")[-1]))
            assert replacement["node_id"] == selected
            if index == 0:
                relay_a, detail_a = proc, replacement
            else:
                relay_b, detail_b = proc, replacement

        def restart_worker(details):
            original = wait_for(lambda: process_pid(client.pid))
            os.kill(original, signal.SIGKILL)
            replacement = read_connection(client)
            assert replacement["node_id"] == details["node_id"]
            assert wait_for(lambda: process_pid(client.pid)) != original
            return replacement

        def change_transit(allow):
            current = control(detail_a, "status")["underlay"]
            current.update(
                link_type="Ethernet" if allow else "Cellular", metered=not allow
            )
            control(detail_a, "underlay", current)

        summary["soak"] = sample_soak(
            work,
            client,
            args.soak,
            args.result,
            client_details,
            change_transit if args.soak >= 300 else None,
            change_relay if args.soak >= 300 else None,
            restart_worker if args.soak >= 300 else None,
            observe_gateway,
        )
        assert client.wait(8) == 0
        return finish_observation(
            summary,
            service_log,
            capture_stop,
            sniffer,
            capture,
            direct_packets,
            args.http3,
        )

    def action(name, result, change, limit=WAIT):
        start = time.monotonic()
        print(f"fixture: {name}", file=sys.stderr, flush=True)
        change()
        (work / name).touch()
        wait_signal(work, result, limit)
        summary["recovery_seconds"][result] = round(time.monotonic() - start, 3)

    selected = control(client_details, "status")["active_exit_first_hop"]
    assert selected in {detail_a["node_id"], detail_b["node_id"]}
    primary, spare = (
        (relay_a, relay_b)
        if selected in {detail_a["node_id"], detail_a["node_id"][:12]}
        else (relay_b, relay_a)
    )
    action("relay-stopped", "same-tcp", lambda: kill(primary))
    summary["held_tcp_seconds"] = json.loads((work / "same-tcp").read_text())
    summary["alternate_relay_verified"] = (
        control(client_details, "status").get("active_exit_first_hop") != selected
    )
    assert summary["alternate_relay_verified"]

    def change_routes(op):
        with inside(gateway):
            routes(op)

    def change_v4_route(op):
        with inside(gateway):
            run("ip", "route", op, SERVICE4, "via", NEXT4, "dev", "egress")

    action("destination-lost", "destination-failed", lambda: change_v4_route("del"))
    action(
        "destination-restored",
        "destination-recovered",
        lambda: change_v4_route("replace"),
    )
    action("egress-lost", "egress-failed", lambda: change_routes("del"))
    egress_status = control(client_details, "status")
    summary["status"]["egress_lost"] = egress_status["connection_state"]["state"]
    if egress_status.get("exit_connectivity"):
        assert egress_status["exit_connectivity"]["identity_verified"]
        summary["status"]["egress_lost_external"] = egress_status["exit_connectivity"][
            "external"
        ]["state"]
    action("egress-restored", "egress-recovered", lambda: change_routes("replace"))
    action("partition", "partition-failed", lambda: kill(spare))
    # Allow bounded path monitoring to report loss. The probe did not wait for this status.
    try:
        summary["status"]["partition"] = wait_for(
            lambda: (
                state
                if (
                    state := control(client_details, "status")["connection_state"][
                        "state"
                    ]
                )
                != "Connected"
                else None
            ),
            12,
        )
    except TimeoutError:
        summary["status"]["partition"] = "Connected after 12 s"
    action(
        "relay-returned",
        "partition-recovered",
        lambda: relay(0, int(detail_a["tls_tcp_addr"].split(":")[-1])),
    )
    before = wait_for(lambda: process_pid(client.pid))
    action("worker-killed", "worker-recovered", lambda: os.kill(before, signal.SIGKILL))
    after = wait_for(lambda: process_pid(client.pid))
    assert before != after
    old_client_id = client_details["node_id"]
    client_details = read_connection(client)
    assert client_details["node_id"] == old_client_id
    if args.soak:
        summary["soak"] = sample_soak(
            work, client, args.soak, args.result, client_details
        )
    action("exit-stopped", "exit-failed", lambda: kill(exit_proc))

    def restart_exit():
        proc, details = create_gateway(int(exit_tls.split(":")[-1]))
        assert details["node_id"] == exit_pin and proc.poll() is None

    action("exit-returned", "exit-recovered", restart_exit, 155)

    def reduce_mtu():
        with inside(gateway):
            run(
                "ip",
                "route",
                "replace",
                SERVICE4,
                "via",
                NEXT4,
                "dev",
                "egress",
                "mtu",
                "1100",
            )

    action("mtu-reduced", "pmtu", reduce_mtu)
    summary["observed_ipv4_pmtu"] = json.loads((work / "pmtu").read_text())

    def remove_tun():
        pid = json.loads((work / "app-pid").read_text())
        with open(f"/proc/{pid}/ns/net", "rb") as ns, inside(ns.fileno()):
            run("ip", "link", "delete", "ks0")

    action("tun-removed", "tun-failed", remove_tun)
    assert client.wait(8) == 0
    return finish_observation(
        summary, service_log, capture_stop, sniffer, capture, direct_packets, args.http3
    )


def finish_observation(
    summary, service_log, capture_stop, sniffer, capture, direct_packets, http3
):
    observations = [json.loads(line) for line in service_log.read_text().splitlines()]
    assert {o["source"] for o in observations} >= {NAT4, NAT6}
    summary["service_observations"] = {
        kind: sum(o["service"] == kind for o in observations)
        for kind in sorted({o["service"] for o in observations})
    }
    capture_stop.set()
    sniffer.join(2)
    summary["plain_outer_service_packets"] = direct_packets[0] + direct_data_count(
        capture
    )
    # PACKET_STATISTICS clears counters on read. A capture that drops observations
    # cannot prove the absence of a matching underlay packet.
    seen, missed = struct.unpack("II", capture.getsockopt(263, 6, 8))
    assert seen > 0 and missed == 0 and summary["plain_outer_service_packets"] == 0, (
        seen,
        missed,
        direct_packets,
    )
    summary["underlay_capture_packets"] = seen
    summary["capture_dropped_packets"] = missed
    if http3:
        assert summary["service_observations"].get("http3", 0) >= 2
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary", type=Path, default=SCRIPT.parents[2] / "target/debug/keystone-node"
    )
    parser.add_argument("--result", type=Path)
    parser.add_argument("--http3", action="store_true")
    parser.add_argument("--ledger-cost", action="store_true",
                        help="count usage ledger replacements around two private HTTPS downloads")
    parser.add_argument("--performance", choices=("light", "near", "heavy", "mobile"))
    parser.add_argument("--underlay-budget", nargs="?", const="both", choices=("both", "client"),
                        help="test static pacing with fq_codel on both private TUNs or only the client")
    parser.add_argument("--native-reference", action="store_true",
                        help="also measure the same workload over private native Linux IP")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--saved-profile", action="store_true", help="create and reopen a private application profile")
    parser.add_argument("--soak", type=int, default=0)
    parser.add_argument("--dns-diagnose", action="store_true",
                        help="compare two resolver budgets during the same private underlay outage")
    parser.add_argument("--udp-diagnose", action="store_true",
                        help="exercise IPv6 route, short underlay loss and idle UDP tuple controls")
    parser.add_argument(
        "--soak-only",
        action="store_true",
        help="run application workload and periodic faults without the separate restart matrix",
    )
    parser.add_argument("--app", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.ledger_cost and any((args.soak, args.dns_diagnose, args.udp_diagnose,
                                 args.performance, args.browser, args.http3)):
        parser.error("--ledger-cost runs separately from other workloads")
    if not 0 <= args.soak <= 259200:
        parser.error("soak duration must be in [0,259200]")
    if args.soak_only and not args.soak:
        parser.error("--soak-only requires --soak")
    if args.dns_diagnose and (args.soak or args.udp_diagnose):
        parser.error("--dns-diagnose runs separately from other workloads")
    if args.soak and args.udp_diagnose:
        parser.error("--udp-diagnose runs separately from --soak")
    if args.underlay_budget and not args.performance:
        parser.error("--underlay-budget requires --performance")
    if args.native_reference and not args.performance:
        parser.error("--native-reference requires --performance")
    if args.performance and (args.soak or args.udp_diagnose or args.dns_diagnose):
        parser.error("--performance runs separately from other workloads")
    if args.app:
        check_app(args.app, args.http3, args.browser, args.soak, args.soak_only, args.udp_diagnose,
                  args.dns_diagnose, args.performance, args.ledger_cost)
        return
    if not args.isolated:
        os.execvp(
            "unshare",
            ["unshare", "-Urn", sys.executable, __file__, "--isolated", *sys.argv[1:]],
        )
    # Also isolate manual invocation of the internal entry point.
    os.unshare(os.CLONE_NEWNET | os.CLONE_NEWNS)
    run("mount", "--make-rprivate", "/")
    run("ip", "link", "set", "lo", "up")
    if args.browser and not all(
        shutil.which(exe) for exe in ("chromium", "certutil", "mount")
    ):
        parser.error("--browser requires chromium, certutil and mount")
    with (
        tempfile.TemporaryDirectory(prefix="knp-full-") as directory,
        contextlib.ExitStack() as stack,
    ):
        gateway, service = make_namespace(), make_namespace()
        for descriptor in [gateway, service]:
            stack.callback(os.close, descriptor)
        summary = verify(args, Path(directory), gateway, service, stack)
        print(json.dumps(summary, indent=2))
        if args.result:
            publish(args.result, summary)


if __name__ == "__main__":
    main()
