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


def enroll(binary, work):
    """Create a disposable client through the real first-run form before provisioning the lab exit."""
    import app_profile
    from client_gui import Adw, DirectProfile, GLib, Gtk, tr

    def wait_for(ready):
        deadline = time.monotonic() + 15
        while not ready():
            if time.monotonic() >= deadline:
                raise TimeoutError("device setup form timed out")
            GLib.MainContext.default().iteration(False)
            time.sleep(0.01)

    def button_for(widget, label):
        if isinstance(widget, Gtk.Button) and widget.get_label() == label:
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = button_for(child, label)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    def answer(response):
        form.create_key.emit("clicked")
        dialog = form.get_visible_dialog()
        assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
        assert tr("reinstall", "переустановки") in dialog.get_body()
        # libadwaita 1.5 can leave an unmapped, forcibly closed dialog on the stack.
        # Exercise the actual button once allocated and check the emitted response.
        replies = []
        dialog.connect("response", lambda _dialog, reply: replies.append(reply))
        button = button_for(dialog, dialog.get_response_label(response))
        assert button is not None
        wait_for(lambda: button.get_mapped() and button.get_width() > 0)
        button.emit("clicked")
        wait_for(lambda: form.get_visible_dialog() is None and form.get_sensitive())
        assert replies == [response]

    Adw.init()
    if Path(GLib.get_user_state_dir()) != work / "state":
        raise RuntimeError("expected an isolated XDG state folder")
    parent, target = Adw.Window(), Gtk.Entry()
    expected_display = {"x11": "GdkX11Display", "wayland": "GdkWaylandDisplay"}[os.environ["GDK_BACKEND"]]
    assert parent.get_display().__gtype__.name == expected_display
    form = DirectProfile(parent, target, binary)
    device = work / "state/keystone/device"
    try:
        form.present()
        wait_for(lambda: form.get_mapped() and form.get_width() > 0)
        assert not os.path.lexists(device) and not form.fields["device"].get_text()
        answer("cancel")
        assert not os.path.lexists(device)
        answer("create")
        assert app_profile.has_device_key(device) and form.fields["device"].get_text() == str(device)
        node_id = form.node_id.get_text()
        assert app_profile.PIN.fullmatch(node_id) and form.public.get_visible()
        assert not form.create_key.get_visible() and not target.get_text()
        copied = []
        form.copy_id.emit("clicked")
        form.get_clipboard().read_text_async(None, lambda cb, result: copied.append(cb.read_text_finish(result) == node_id))
        wait_for(lambda: copied)
        assert copied == [True]
        form.close()
        form = DirectProfile(parent, target, binary)
        form.present()
        wait_for(lambda: form.get_mapped() and form.get_width() > 0)
        assert form.show_id.get_visible() and not form.public.get_visible()
        form.show_id.emit("clicked")
        wait_for(form.get_sensitive)
        assert form.public.get_visible() and form.node_id.get_text() == node_id
        missing = work / "missing"
        form.fields["device"].set_text(str(missing))
        assert not form.public.get_visible() and not form.node_id.get_text()
        form.show_id.emit("clicked")
        wait_for(form.get_sensitive)
        assert form.error.get_visible() and not os.path.lexists(missing)
        assert not form.public.get_visible() and not form.node_id.get_text()
        restored = work / "restored"
        device.rename(restored)
        form.fields["device"].set_text(str(restored))
        form.show_id.emit("clicked")
        wait_for(form.get_sensitive)
        assert form.public.get_visible() and form.node_id.get_text() == node_id
        assert form.fields["device"].get_text() == str(restored) and not form.error.get_visible()
        restored.rename(device)
        return device, node_id
    finally:
        form.close()
        parent.destroy()


@contextlib.contextmanager
def network(binary, work, pin):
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


def review_saved_profile(client, work, saved):
    """Review private settings without opening a device, an invitation or a connection."""
    import app_profile
    from client_gui import Gtk, tr

    review = client.review
    original = app_profile.load(saved)
    alternate = work / "alternate.json"
    missing = work / "no-device"
    invitation = work / "no-invitation"
    settings = dict(original, exit_id="ab" * 32, state_dir=str(missing),
                    dns=["2001:db8::53", "192.0.2.53", "192.0.2.54"],
                    invite=["cd" * 32 + "@" + str(invitation)])
    app_profile.save(alternate, settings)
    before = [path.read_bytes() for path in (saved, alternate)]

    def expand(expected):
        assert review.get_sensitive() and not review.get_expanded() and review.get_child() is None
        review.emit("activate")
        panel = review.get_child()
        assert review.get_expanded() and client.proc is None
        assert tr("new application", "новое приложение") in panel.get_first_child().get_text()
        card = panel.get_last_child()
        assert card.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= 320
        row = card.get_first_child().get_first_child()
        assert row.get_first_child().get_text() == tr("Exit ID", "ID выхода")
        for value in (expected["exit_id"], "\n".join(expected["assigned"]), "\n".join(expected["dns"])):
            text = row.get_last_child()
            assert row.get_first_child().get_mnemonic_widget() is text
            assert text.get_selectable() and text.get_wrap() and text.get_text() == value
            row = row.get_next_sibling()
        assert tr("Pinned contacts · 1", "Контакты · 1") in row.get_text()
        assert row.get_text().endswith("· " + str(len(expected["invite"])))

    expand(original)
    client.profile.set_text(str(alternate))
    expand(settings)
    review.emit("activate")
    assert not review.get_expanded() and review.get_child() is None
    assert not missing.exists() and not invitation.exists() and client.proc is None
    assert before == [path.read_bytes() for path in (saved, alternate)]
    invalid = work / "invalid.json"
    invalid.write_text("{}")
    invalid.chmod(0o600)
    for path in (invalid, work / "absent.json"):
        client.profile.set_text(str(path))
        review.emit("activate")
        assert review.get_child().get_accessible_role() == Gtk.AccessibleRole.ALERT
        assert client.proc is None
    client.profile.set_text("")
    assert not review.get_sensitive() and review.get_child() is None
    client.profile.set_text(str(saved))
    expand(original)


def drive(binary, work, device, endpoint, worker, paced):
    from gi.repository import GLib
    import app_profile
    from client_gui import Client, DirectProfile, Gtk, tr
    from full_ip_lab import ASSIGNED
    from internet_fixture import SERVICE4
    pin = endpoint["node_id"]
    profile = work / "scope.json"
    subprocess.run([sys.executable, HERE / "ip_client.py", "--save-profile", profile,
                    "--state-dir", device, "--exit-id", pin, "--contact", pin + "@-," + endpoint["tls_tcp_addr"],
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
            if shutil.which("/usr/bin/epiphany") and shutil.which("dbus-run-session"):
                assert client.web_button.get_visible()
                client.web_button.emit("clicked")
                assert client.command.get_text() == "dbus-run-session -- /usr/bin/epiphany --private-instance"
                assert client.proc is None
                client.command.set_text(client.initial_command)
            else:
                assert not client.web_button.get_visible()
            client.new_profile.emit("clicked")
            form = next(w for w in Gtk.Window.get_toplevels() if isinstance(w, DirectProfile))
            assert form.fields["device"].get_text() == str(device) and not form.create_key.get_visible()
            host, port = endpoint["tls_tcp_addr"].rsplit(":", 1)
            for key, value in dict(name="Fixture", pin=pin, host=host,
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
            backup = work / "backup"
            device.rename(backup)
            try:
                review_saved_profile(client, work, saved)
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
            assert not client.review.get_sensitive() and client.review.get_child() is None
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
            assert client.review.get_sensitive() and not client.review.get_expanded()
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
    print("GTK verified enrollment, public ID copy, profile review, dual-stack UDP, modes, RTT, exit loss and Stop")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paced", action="store_true")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--installed", type=Path, help="test modules from an installed scope directory")
    parser.add_argument("--xvfb", type=Path, default=shutil.which("Xvfb"))
    parser.add_argument("--wayland", action="store_true", help="use Cage with the headless wlroots backend")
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
        # the caller's network. The display has its own private file socket.
        os.unshare(os.CLONE_NEWNET | os.CLONE_NEWNS)
        subprocess.run(["mount", "--make-rprivate", "/"], check=True)
        subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
        device, node_id = enroll(args.binary, args.drive)
        with network(args.binary, args.drive, node_id) as (endpoint, worker):
            drive(args.binary, args.drive, device, endpoint, worker, args.paced)
        return
    if args.wayland and not shutil.which("cage"):
        parser.error("put cage on PATH for --wayland")
    if not args.wayland and not args.xvfb:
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
               "HOME": directory, "XDG_STATE_HOME": str(work / "state"), "XDG_DATA_HOME": str(work / "data"),
               "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={work}/no-system-bus",
               "XDG_RUNTIME_DIR": directory, "XDG_CACHE_HOME": directory, "XDG_CONFIG_HOME": directory}
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(key, None)
        # A portal can leave a disconnected GVfs mount while the session bus
        # shuts down. Keep session mounts out of the parent doing cleanup.
        bus = ["unshare", "--mount", "--propagation", "private", "dbus-run-session", "--"]
        command = [sys.executable, __file__, "--binary", args.binary.resolve(), "--drive", work,
                   *(["--paced"] if args.paced else []),
                   *(["--installed", args.installed.resolve()] if args.installed else [])]
        if args.wayland:
            env.update(GDK_BACKEND="wayland", WLR_BACKENDS="headless", WLR_RENDERER="pixman",
                       WLR_HEADLESS_OUTPUTS="1")
            subprocess.run([*bus, "cage", "--", *command],
                           check=True, env=env, timeout=90)
            return
        with subprocess.Popen([args.xvfb, "-displayfd", "1", "-nolisten", "tcp", "-screen", "0", "800x600x24"],
                              stdout=subprocess.PIPE, text=True, env=env) as display:
            try:
                number = display.stdout.readline().strip()
                assert number.isdecimal(), "Xvfb could not start"
                env["DISPLAY"] = f":{number}"
                subprocess.run([*bus, *command],
                               check=True, env=env, timeout=90)
            finally:
                display.send_signal(signal.SIGTERM)


if __name__ == "__main__":
    main()
