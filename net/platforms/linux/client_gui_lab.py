#!/usr/bin/env python3
"""Exercise the GTK launcher and a real isolated worker on an unreachable test path."""
import argparse
import contextlib
import ipaddress
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


@contextlib.contextmanager
def network(binary, work):
    from full_ip_lab import ASSIGNED, UNDERLAY, certificate, links, ready, read_connection
    from internet_fixture import ECHO_PORT
    from ip_gateway import configure_gateway, worker_command
    from netns_lab import inside, make_namespace

    with contextlib.ExitStack() as stack:
        gateway, service = make_namespace(), make_namespace()
        for fd in (gateway, service):
            stack.callback(os.close, fd)
        links(gateway, service)
        certificate(work)
        with inside(service):
            responder = subprocess.Popen([sys.executable, HERE / "internet_fixture.py", work],
                                         stdout=subprocess.PIPE, text=True)
        stack.callback(responder.wait)
        stack.callback(responder.terminate)
        ready(responder, "SERVICE READY")
        pin = json.loads(subprocess.check_output([binary, "keygen", "--state-dir", work / "device"]))["node_id"]
        policy = work / "policy.json"
        policy.write_text(json.dumps({
            "allow_tcp": True, "allow_udp": True, "allow_dns": True,
            "allow_ipv4": True, "allow_ipv6": True, "allow_nat64": False,
            "allowed_ports": [ECHO_PORT], "denied_ports": [], "max_concurrent_flows": 16,
            "max_bandwidth_bps": 50_000_000, "region_hint": "isolated"
        }))
        with inside(gateway):
            fd = configure_gateway([ipaddress.ip_address(a) for a in ASSIGNED], "egress", 16)
            try:
                worker = subprocess.Popen(worker_command(binary, "ip-gateway", "--state-dir", work / "gateway",
                    "--client-id", pin, "--assigned", ASSIGNED[0], "--assigned", ASSIGNED[1],
                    "--bind-tls-tcp", UNDERLAY + ":0", "--bind-quic", UNDERLAY + ":0", "--underlay-interface",
                    "egress", "--confirm-unmetered", "--exit-policy", policy), stdin=fd,
                    stdout=subprocess.PIPE, text=True)
            finally:
                os.close(fd)
        stack.callback(worker.wait)
        stack.callback(worker.terminate)
        details = read_connection(worker)
        yield details, worker


def drive(binary, work, endpoint, worker, paced):
    from gi.repository import GLib
    import app_profile
    from client_gui import Client, DirectProfile, Gtk, tr
    from full_ip_lab import ASSIGNED
    from internet_fixture import SERVICE4
    pin = endpoint["node_id"]
    profile = work / "scope.json"
    subprocess.run([sys.executable, HERE / "ip_client.py", "--save-profile", profile,
                    "--state-dir", work / "device", "--exit-id", pin, "--contact", pin + "@-," + endpoint["tls_tcp_addr"],
                    "--assigned", ASSIGNED[0], "--assigned", ASSIGNED[1], "--dns", SERVICE4],
                   check=True)
    marker = work / "verified"
    program = [sys.executable, __file__, "--binary", binary, "--probe", marker]
    if paced:
        program.append("--paced")
    class TestClient(Client):
        # Host D-Bus may be visible inside user namespaces. Never use its cost
        # signal for the private fixture. Drive the real worker via its GUI.
        def monitor_cost(self):
            pass

    client = TestClient(binary, None, shlex.join(list(map(str, program))))
    started = time.monotonic()
    phases = []
    seen = []
    checked_modes = []

    def step():
        if not client.get_active_window():
            return True
        state = (client.current_state, marker.exists(), "RTT" in client.label.get_label(),
                 tr("External reply observed", "Получен ответ внешнего узла") in client.label.get_label(),
                 client.proc.returncode if client.proc else None)
        if not seen or seen[-1] != state:
            seen.append(state)
        if not phases:
            client.new_profile.emit("clicked")
            form = next(w for w in Gtk.Window.get_toplevels() if isinstance(w, DirectProfile))
            host, port = endpoint["tls_tcp_addr"].rsplit(":", 1)
            for key, value in dict(name="Fixture", device=str(work / "device"), pin=pin, host=host,
                                   port=port, v4=ASSIGNED[0], v6=ASSIGNED[1], dns=SERVICE4).items():
                form.fields[key].set_text(value)
            form.save.emit("clicked")
            saved = Path(client.profile.get_text())
            if (saved != work / "keystone/profiles/Fixture.json" or
                    app_profile.load(saved) != app_profile.load(profile) or client.proc is not None):
                client.window.close()
                return False
            # A restored profile can outlive its device directory. It must not
            # start the application or provision a replacement behind the UI.
            device, backup = work / "device", work / "backup"
            device.rename(backup)
            try:
                client.action.emit("clicked")
                if (client.proc is not None or device.exists()
                        or tr("Restore", "Восстановите") not in client.label.get_label()):
                    client.window.close()
                    return False
            finally:
                backup.rename(device)
            if paced:
                client.rate.set_value(2600)
            client.action.emit("clicked")
            phases.append("launched")
        elif (phases == ["launched"] and marker.exists() and client.current_state == "Connected"
              and tr("External reply observed", "Получен ответ внешнего узла") in client.label.get_label()
              and tr("Median path RTT", "Медиана RTT пути") in client.label.get_label()):
            label = client.label.get_label()
            active = next((i for i, name in enumerate(client.modes)
                           if tr("Active mode · ", "Активный режим · ") + name in label), None)
            if tr("Transit disabled", "Транзит отключён") not in label:
                client.window.close()
                return False
            expected = (0, 1, 2, 0)
            if active != expected[len(checked_modes)]:
                return True
            checked_modes.append(active)
            if len(checked_modes) < len(expected):
                requested = min(len(checked_modes), 2)
                client.mode.set_selected(requested)
                client.preference = (requested, "Wifi" if len(checked_modes) < 3 else None)
            else:
                phases.append("verified_dual_stack_payload_and_path")
                worker.terminate()
        elif len(phases) == 2 and client.current_state == "ProtectedTrafficStopped":
            blocked = client.label.get_label()
            if not all(text in blocked for text in (
                tr("Today · current worker only", "Сегодня · с запуска сетевого процесса"),
                tr("Own traffic", "Свой трафик"),
                tr("External reply unconfirmed", "Внешний ответ не подтверждён"),
                tr("Exit awaiting verification", "Ожидание подтверждения выхода"),
                tr("Scope · launched application", "Область защиты · запущенное приложение"),
            )):
                client.window.close()
                return False
            client.action.emit("clicked")
            phases.append("authenticated_blocked_status")
        elif len(phases) == 3 and client.proc is None:
            phases.append("stopped")
            client.window.close()
            return False
        if time.monotonic() - started > 70:
            client.window.close()
            return False
        return True

    GLib.timeout_add(100, step)
    client.run([sys.argv[0]])
    assert phases == ["launched", "verified_dual_stack_payload_and_path", "authenticated_blocked_status", "stopped"], (phases, seen)
    assert checked_modes == [0, 1, 2, 0]
    print("GTK: private profile, dual-stack UDP, Economy/Normal/Low Latency/cost fallback, RTT, exit loss and Stop verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paced", action="store_true")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--installed", type=Path, help="test modules from an installed scope directory")
    parser.add_argument("--xvfb", type=Path, default=shutil.which("Xvfb"))
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--drive", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--probe", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        from full_ip_lab import protected_status, udp_roundtrip
        from internet_fixture import SERVICE4, SERVICE6
        protected_status()
        if args.paced:
            queues = json.loads(subprocess.check_output(["tc", "-j", "qdisc", "show", "dev", "ks0"]))
            assert {"tbf", "fq_codel"} <= {row["kind"] for row in queues}
        print("application stdout", flush=True)
        for _ in range(20):
            try:
                for host in (SERVICE4, SERVICE6):
                    udp_roundtrip(host, deadline=0.5)
            except OSError:
                time.sleep(0.2)
            else:
                args.probe.touch()
                break
        time.sleep(75)
        return
    if args.drive:
        if args.installed:
            sys.dont_write_bytecode = True
            sys.path.insert(0, str(args.installed.resolve(strict=True)))
            import client_gui
            assert Path(client_gui.__file__).parent == args.installed.resolve()
        # Keep even direct invocation of this internal entry point away from
        # the caller's network. Xvfb remains reachable on its private file socket.
        os.unshare(os.CLONE_NEWNET | os.CLONE_NEWNS)
        subprocess.run(["mount", "--make-rprivate", "/"], check=True)
        subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
        with network(args.binary, args.drive) as (endpoint, worker):
            drive(args.binary, args.drive, endpoint, worker, args.paced)
        return
    if not args.xvfb:
        parser.error("supply Xvfb or put it on PATH")
    if not args.isolated:
        os.execvp("unshare", ["unshare", "-Urn", sys.executable, __file__, "--isolated", *sys.argv[1:]])
    os.unshare(os.CLONE_NEWNET | os.CLONE_NEWNS)
    subprocess.run(["mount", "--make-rprivate", "/"], check=True)
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        sockets = work / "x-sockets"
        sockets.mkdir()
        if Path("/tmp/.X11-unix").is_dir():
            subprocess.run(["mount", "--bind", sockets, "/tmp/.X11-unix"], check=True)
        env = {**os.environ, "GDK_BACKEND": "x11", "GSK_RENDERER": "cairo", "GTK_A11Y": "none",
               "XDG_RUNTIME_DIR": directory, "XDG_CACHE_HOME": directory, "XDG_CONFIG_HOME": directory}
        env.pop("WAYLAND_DISPLAY", None)
        with subprocess.Popen([args.xvfb, "-displayfd", "1", "-nolisten", "tcp", "-screen", "0", "800x600x24"],
                              stdout=subprocess.PIPE, text=True, env=env) as display:
            try:
                number = display.stdout.readline().strip()
                assert number.isdecimal(), "Xvfb could not start"
                env["DISPLAY"] = f":{number}"
                subprocess.run(["dbus-run-session", "--", sys.executable, __file__, "--binary",
                                args.binary.resolve(), "--drive", work, *(["--paced"] if args.paced else []),
                                *(["--installed", args.installed.resolve()] if args.installed else [])],
                               check=True, env=env, timeout=90)
            finally:
                display.send_signal(signal.SIGTERM)


if __name__ == "__main__":
    main()
