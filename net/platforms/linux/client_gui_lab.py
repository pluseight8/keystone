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
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def wait_for(ready, timeout=15):
    from gi.repository import GLib
    deadline = time.monotonic() + timeout
    while not ready():
        if time.monotonic() >= deadline:
            raise TimeoutError("GTK action timed out")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)


def button_for(widget, label):
    from gi.repository import Gtk
    if isinstance(widget, Gtk.Button) and widget.get_label() == label:
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = button_for(child, label)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def answer_dialog(form, dialog, response):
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


def enroll(binary, work):
    """Create a disposable client through the real first-run form before provisioning the lab exit."""
    import app_profile
    from client_gui import Adw, DirectProfile, GLib, Gtk, tr

    def answer(response):
        form.create_key.emit("clicked")
        dialog = form.get_visible_dialog()
        assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
        assert tr("reinstall", "переустановки") in dialog.get_body()
        answer_dialog(form, dialog, response)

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
def network(binary, work, pin, *, konsole=False):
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
        stack.callback(responder.stdout.close)
        stack.callback(responder.wait)
        stack.callback(responder.terminate)
        ready(responder, "SERVICE READY")
        policy = work / "policy.json"
        policy.write_text(json.dumps({
            "allow_tcp": True, "allow_udp": True, "allow_dns": True,
            "allow_ipv4": True, "allow_ipv6": True, "allow_nat64": False,
            "allowed_ports": [53, 443, ECHO_PORT] if konsole else [ECHO_PORT],
            "denied_ports": [], "max_concurrent_flows": 16,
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
        stack.callback(worker.stdout.close)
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
        values = [expected["exit_id"]]
        if expected is original:
            values.append(expected["contact"][0].split("@-,")[1])
        values.extend(["\n".join(expected["assigned"]), "\n".join(expected["dns"])])
        for value in values:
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


def check_resolver_failure(binary, work, profile):
    """Prevent the private resolver bind and require that the application never runs."""
    tools = work / "fail-resolver"
    tools.mkdir(mode=0o700)
    mount = tools / "mount"
    attempted = work / "mount-attempted"
    launched = work / "unexpected-launch"
    mount.write_text('#!/bin/sh\ncase "$2" in */bindings/resolv.conf) touch "$KNP_CHECK" ;; esac\nexit 1\n')
    mount.chmod(0o700)
    env = dict(os.environ, KNP_CHECK=str(attempted), PATH=str(tools) + ":" + os.environ["PATH"])
    result = subprocess.run([sys.executable, HERE / "ip_client.py", "--binary", binary, "--profile", profile,
                             "--", "touch", launched], timeout=20, stderr=subprocess.DEVNULL, env=env)
    assert result.returncode and attempted.exists() and not launched.exists()


def wait_for_local_network(client, count):
    from client_gui import tr

    headline = (tr("Networks joined", "Сети объединены") if count
                else tr("Your network is active", "Ваша сеть активна"))
    summary = tr("Direct neighbors · ", "Прямых соседей · ") + str(count)
    wait_for(lambda: client.headline.get_text() == headline and client.summary.get_text() == summary, timeout=30)
    assert client.action.get_label() == tr("Disconnect", "Отключиться")


def nearby_session(client, binary, work, device):
    """Keep both participants on an isolated private Ethernet segment without an uplink."""
    from concurrent.futures import ThreadPoolExecutor
    import participant
    import participant_lab
    from client_gui import nearby_state, tr

    state = nearby_state()
    assert client.nearby() and not state.exists() and client.nearby_stop is None
    assert client.action.get_label() == tr("Connect", "Подключиться")
    assert tr("session ID", "ID сеанса") in client.scope.get_text()
    assert tr("join automatically", "объединяются автоматически") in client.scope.get_text()
    assert tr("No transit", "Транзит выключен") in client.scope.get_text()
    client.action.emit("clicked")
    answer_dialog(client.window, client.window.get_visible_dialog(), "cancel")
    assert client.nearby_stop is None and not state.exists()

    def peer(stop):
        with participant_lab.inside(hosts[1]):
            participant.run(binary, work / "other", None, stop, lambda *_: None)

    moved = work / "prior-device"
    with participant_lab.network(2) as hosts, ThreadPoolExecutor(max_workers=1) as pool:
        device.rename(moved)
        stop = threading.Event()
        try:
            with participant_lab.inside(hosts[0]):
                client.connect_on_open = True
                client.connect_once()
                client.connect_once()
                assert not client.connect_on_open
            assert client.headline.get_text() == tr("Starting your node…", "Запуск узла…")
            host = client.nearby_stop
            wait_for_local_network(client, 0)
            assert state.with_name(state.name + ".enrollment").is_file()
            assert participant.registered_device(state) == state
            assert client.proc is None and not client.connection_mode.get_sensitive()
            for attempt in range(2):
                stop = threading.Event()
                task = pool.submit(peer, stop)
                wait_for_local_network(client, 1)
                assert client.nearby_stop is host and not host.is_set()
                if attempt == 0:
                    stop.set()
                    task.result(timeout=12)
                    wait_for_local_network(client, 0)
                    assert client.nearby_stop is host and not host.is_set()
            stop.set()
            task.result(timeout=12)
            client.action.emit("clicked")
            wait_for(lambda: client.nearby_stop is None)
            assert client.headline.get_text() == tr("Disconnected", "Не подключено")
            assert not client.choice_path.exists() and not client.notice.get_visible()
        finally:
            stop.set()
            if client.nearby_stop:
                client.nearby_stop.set()
                wait_for(lambda: client.nearby_stop is None)
            moved.rename(device)
    print("GTK verified nearby enrollment, authenticated peer, loss, recovery and stop", flush=True)


def linked_session(client, binary, work):
    """Exchange one temporary cross-LAN contact, then remove it while the remote still opts in."""
    from concurrent.futures import ThreadPoolExecutor
    import participant
    from client_gui import nearby_state, tr
    from netns_lab import inside
    from participant_graph_lab import host_addresses
    from participant_sites_lab import ONE_SIDED_HOLD, address, sites, tcp_endpoints

    state, other = nearby_state(), work / "linked-participant"
    original = participant._registered(state)
    participant._enroll(binary, other, None, None, None)
    local_code = f"{original['node']}@{address(0)}:45718"
    remote_code = f"{participant._registered(other)['node']}@{address(3)}:45718"
    stop, reports = threading.Event(), []

    def peer():
        with inside(hosts[3]):
            participant.run(binary, other, None, stop,
                            lambda status, count: reports.append((status, count)), link_peer=local_code)

    def edit(response, text=None):
        assert client.nearby_stop is None and client.proc is None
        client.settings.set_expanded(True)
        wait_for(lambda: client.link_button.get_mapped() and client.link_button.is_sensitive())
        with inside(hosts[0]):
            client.link_button.emit("clicked")
        wait_for(lambda: client.window.get_visible_dialog() is not None)
        dialog = client.window.get_visible_dialog()
        assert dialog.ours == local_code
        assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
        copied = []
        dialog.copy_button.emit("clicked")
        dialog.get_clipboard().read_text_async(
            None, lambda cb, result: copied.append(cb.read_text_finish(result) == local_code))
        wait_for(lambda: copied)
        assert copied == [True]
        if client.link_peer:
            assert not dialog.has_response("approve") and dialog.has_response("remove")
            assert dialog.preview.get_text().replace("\n", "", 1).replace("\n", "@") == client.link_peer
        else:
            assert dialog.has_response("approve") and not dialog.has_response("remove")
            assert not dialog.remote.get_text()
        if text is not None:
            dialog.remote.set_text(local_code)
            assert not dialog.get_response_enabled("approve")
            dialog.remote.set_text(text)
            assert dialog.get_response_enabled("approve") == bool(text)
        answer_dialog(client.window, dialog, response)
        assert client.nearby_stop is None and client.proc is None

    def connect():
        with inside(hosts[0]):
            client.action.emit("clicked")
        assert client.nearby_stop and not client.link_button.is_sensitive()

    def disconnect():
        client.action.emit("clicked")
        wait_for(lambda: client.nearby_stop is None)
        assert client.headline.get_text() == tr("Disconnected", "Не подключено")
        assert client.link_button.is_sensitive() and not client.notice.get_visible()

    with sites() as (_, hosts), ThreadPoolExecutor(max_workers=1) as pool:
        addresses = host_addresses(hosts)
        assert client.nearby() and not client.link_peer
        edit("cancel", remote_code)
        assert not client.link_peer
        edit("approve", remote_code)
        assert client.link_peer == remote_code and client.link_local == local_code
        edit("cancel")
        assert client.link_peer == remote_code and not type(client)(binary).link_peer
        task = pool.submit(peer)
        try:
            wait_for(lambda: reports or task.done())
            assert reports and not task.done()
            connect()
            wait_for_local_network(client, 1)
            wait_for(lambda: reports[-1] == ("connected", 1), timeout=30)
            left, right = tcp_endpoints(hosts, addresses)
            assert (left[0], left[2]) == (0, 3) and left == right[2:] + right[:2]
            disconnect()
            assert client.link_peer == remote_code and not client.choice_path.exists()
            assert participant._registered(state) == original
            edit("remove")
            assert not client.link_peer and not client.link_local
            wait_for(lambda: reports[-1] == ("reconnecting", 0))
            mark = len(reports)
            connect()
            wait_for_local_network(client, 0)
            # Keep the one-sided control up for a full steady announcement interval.
            for _ in range(ONE_SIDED_HOLD):
                deadline = time.monotonic() + 1
                wait_for(lambda: time.monotonic() >= deadline)
                assert client.nearby_stop and not task.done() and not tcp_endpoints(hosts, addresses)
                assert client.headline.get_text() == tr("Your network is active", "Ваша сеть активна")
                assert client.summary.get_text() == tr("Direct neighbors · 0", "Прямых соседей · 0")
            assert not any(count for _, count in reports[mark:])
            disconnect()
        finally:
            stop.set()
            if client.nearby_stop:
                client.nearby_stop.set()
                wait_for(lambda: client.nearby_stop is None)
            task.result(timeout=12)
    assert participant._registered(state) == original and not client.choice_path.exists()
    assert participant._device(binary, "device-id", state) == original["node"]
    print("GTK verified temporary LAN link, both endpoints, cancellation, removal and unchanged ID", flush=True)


def drive(binary, work, device, node_id, endpoint, worker, paced, konsole):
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
    check_resolver_failure(binary, work, profile)
    application = work / "Test application"
    application.write_text("#!/bin/sh\nexec " + shlex.join(list(map(str, program))) + "\n")
    application.chmod(0o700)
    class TestClient(Client):
        # Host D-Bus may be visible inside user namespaces. Never use its cost
        # signal for the private fixture. Drive the real worker via its GUI.
        def monitor_cost(self):
            pass

    client = TestClient(binary)
    started = time.monotonic()
    phases = []
    seen = []
    checked_modes = []
    failures = []

    def approval(response):
        client.action.emit("clicked")
        dialog = client.window.get_visible_dialog()
        assert client.proc is None and not client.choice_path.exists()
        assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
        row = dialog.get_extra_child().get_first_child().get_first_child()
        for expected in [pin, endpoint["tls_tcp_addr"], SERVICE4]:
            assert row.get_last_child().get_text() == expected
            row = row.get_next_sibling()
        answer_dialog(client.window, dialog, response)

    def step():
        if not client.get_active_window():
            return True
        if konsole:
            from client_gui import KONSOLE, KONSOLE_PATH
            client.settings.set_expanded(True)
            client.connection_mode.set_selected(1)
            client.profile.set_text(str(profile))
            if paced:
                client.rate.set_value(2600)
            assert client.konsole_button.get_visible()
            client.konsole_button.emit("clicked")
            assert client.selected_app == KONSOLE_PATH and client.command.get_text() == KONSOLE
            assert client.proc is None and "Konsole" in client.summary.get_text()
            # Run the probe as a command in the preset's Bash session.
            shell = "exec " + shlex.join([*map(str, program), "--konsole"])
            client.command.set_text(KONSOLE + " -c " + shlex.quote(shell))
            os.environ["KNP_TEST_PARENT_BUS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
            approval("connect")
            assert not client.konsole_button.is_sensitive()
            wait_for(lambda: marker.exists() or client.proc is None, timeout=30)
            assert marker.exists() and client.proc is not None, client.notice.get_text()
            assert json.loads(client.choice_path.read_bytes())["application"] == ""
            wait_for(lambda: client.current_state == "Connected")
            client.action.emit("clicked")
            wait_for(lambda: client.proc is None)
            wait_for(lambda: not Path("/proc", marker.read_text()).exists())
            phases.append("konsole")
            client.window.close()
            return False
        state = (client.current_state, marker.exists(), "RTT" in client.label.get_label(),
                 tr("External reply observed", "Получен ответ внешнего узла") in client.label.get_label(),
                 client.proc.returncode if client.proc else None)
        if not seen or seen[-1] != state:
            seen.append(state)
        if not phases:
            assert not client.proc and not client.profile.get_text() and not client.settings.get_expanded()
            assert client.headline.get_text() == tr("Disconnected", "Не подключено")
            assert client.action.get_label() == tr("Connect", "Подключиться")
            nearby_session(client, binary, work, device)
            linked_session(client, binary, work)
            client.settings.set_expanded(True)
            client.connection_mode.set_selected(1)
            assert not client.nearby() and client.exit_options.get_visible()
            if shutil.which("/usr/bin/epiphany") and shutil.which("dbus-run-session"):
                assert client.web_button.get_visible()
                client.web_button.emit("clicked")
                assert client.command.get_text() == "dbus-run-session -- /usr/bin/epiphany --private-instance"
                assert client.proc is None
                client.command.set_text(client.initial_command)
            else:
                assert not client.web_button.get_visible()
            client.code_button.emit("clicked")
            form = next(w for w in Gtk.Window.get_toplevels() if isinstance(w, DirectProfile))
            assert form.use_code and not form.fields["code"].get_text()
            form.fields["device"].set_text(str(device))
            host, port = endpoint["tls_tcp_addr"].rsplit(":", 1)
            code = "|".join(["KNP1", node_id, pin, host, port, *ASSIGNED, SERVICE4])
            form.fields["code"].set_text(code.replace(node_id, "ab" * 32))
            form.save.emit("clicked")
            wait_for(form.get_sensitive)
            assert form.error.get_visible() and not client.profile.get_text() and client.proc is None
            form.fields["code"].set_text(code)
            form.save.emit("clicked")
            wait_for(lambda: bool(client.profile.get_text()))
            imported = Path(client.profile.get_text())
            assert app_profile.load(imported) == app_profile.load(profile) and client.proc is None
            client.settings.set_expanded(True)
            client.new_profile.emit("clicked")
            form = next(w for w in Gtk.Window.get_toplevels() if isinstance(w, DirectProfile))
            assert form.fields["device"].get_text() == str(device) and not form.create_key.get_visible()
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
                        or tr("Restore", "Восстановите") not in client.notice.get_label()):
                    client.window.close()
                    return False
            finally:
                backup.rename(device)
            if paced:
                client.rate.set_value(2600)
            client.profile.set_text(str(imported))
            client.select_application(str(application))
            approval("cancel")
            assert client.proc is None and not client.choice_path.exists()
            approval("connect")
            assert client.proc and client.action.get_label() == tr("Disconnect", "Отключиться")
            assert client.choice_path.stat().st_mode & 0o777 == 0o600
            assert "--probe" not in client.choice_path.read_text()
            reopened = TestClient(binary)
            assert reopened.initial_profile == str(imported) and reopened.proc is None
            assert shlex.split(reopened.initial_command) == [str(application)]
            assert not client.review.get_sensitive() and client.review.get_child() is None
            phases.append("approved")
        elif phases == ["approved"] and marker.exists() and client.headline.get_text() == tr("Connected", "Подключено"):
            client.action.emit("clicked")
            phases.append("disconnect")
        elif phases == ["approved", "disconnect"] and client.proc is None:
            import participant_lab
            marker.unlink()
            saved = client.profile.get_text()
            client.connection_mode.set_selected(0)
            assert not client.exit_options.get_visible()
            with participant_lab.network(1) as hosts:
                with participant_lab.inside(hosts[0]):
                    client.action.emit("clicked")
                wait_for(lambda: client.prefer_nearby)
                reopened = TestClient(binary)
                assert reopened.prefer_nearby and reopened.initial_profile == saved
                assert client.proc is None and not marker.exists()
                client.action.emit("clicked")
                wait_for(lambda: client.nearby_stop is None)
            client.connection_mode.set_selected(1)
            assert client.profile.get_text() == saved
            # Replacing a profile in place cannot reuse consent for the old DNS.
            previous = Path(saved).read_bytes()
            stored = client.choice_path.read_bytes()
            try:
                Path(saved).write_text(json.dumps(dict(app_profile.load(profile), dns=["192.0.2.53"])))
                client.action.emit("clicked")
                assert client.proc is None
                answer_dialog(client.window, client.window.get_visible_dialog(), "cancel")
                assert client.choice_path.read_bytes() == stored and not marker.exists()
            finally:
                Path(saved).write_bytes(previous)
            client.action.emit("clicked")
            assert client.proc is not None and client.window.get_visible_dialog() is None
            assert not TestClient(binary).prefer_nearby
            phases[:] = ["launched"]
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
            assert client.headline.get_text() == tr("Protected traffic stopped", "Защищённый трафик остановлен")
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
            # Even a successful manual launch must not store arbitrary arguments.
            client.command.set_text("/usr/bin/true private-fixture-argument")
            client.action.emit("clicked")
            answer_dialog(client.window, client.window.get_visible_dialog(), "connect")
            wait_for(lambda: client.proc is None)
            assert not client.notice.get_visible()
            assert json.loads(client.choice_path.read_bytes())["application"] == ""
            assert "private-fixture-argument" not in client.choice_path.read_text()
            assert not TestClient(binary).initial_command
            phases.append("stopped")
            client.window.close()
            return False
        if time.monotonic() - started > 100:
            client.window.close()
            return False
        return True

    def checked_step():
        try:
            return step()
        except Exception as error:
            failures.append(error)
            client.window.close()
            return False

    GLib.timeout_add(100, checked_step)
    client.run([sys.argv[0]])
    if failures:
        raise failures[0]
    if konsole:
        assert phases == ["konsole"]
        print("GTK verified Konsole PTY, separate session bus, dual-stack DNS, HTTPS, UDP and disconnect")
        return
    assert phases == ["launched", "verified_dual_stack_payload_and_path", "authenticated_blocked_status", "stopped"], (phases, seen)
    assert checked_modes == [0, 1, 2, 0]
    print("GTK verified enrollment, public ID, code binding, consent, profile review, reconnect, "
          "DNS bind failure, dual-stack UDP, modes, RTT, exit loss and disconnect")


def drive_vpn(binary, work, device, node_id):
    from client_gui import Client, GLib, VpnContact, nearby_state, read_provider, read_vpn, tr
    from full_ip_lab import ASSIGNED, UNDERLAY
    from internet_fixture import SERVICE4
    from unittest.mock import patch
    import participant
    import vpn_underlay_lab

    class TestClient(Client):
        def monitor_cost(self):
            pass

        def update(self, proc, status):
            if self.proc is proc and status and status["connection_state"]["state"] == "Connected":
                self.last_connected_snapshot = status
            return super().update(proc, status)

    def exercise(client, vpn):
        assert client.vpn_required and client.require_vpn.get_active()
        assert client.nearby() and not client.link_button.get_visible()
        if shutil.which("pasta") and os.environ.get("KEYSTONE_TEST_PASTA") == "1":
            # The disposable namespace has no system resolver service.
            subprocess.run(["ip", "route", "add", "default", "dev", vpn_underlay_lab.DEVICE], check=True)
            resolver = work / "resolvectl"
            resolver.write_text(f'#!/bin/sh\ntest "$*" = "dns {vpn_underlay_lab.DEVICE}" && echo "Link: {UNDERLAY}"\n')
            resolver.chmod(0o700)
            app = work / "provider-test"
            app.write_text("#!/bin/sh\nexec sleep 60\n")
            app.chmod(0o700)
            client.connection_mode.set_selected(2)
            assert client.provider_only() and not any(w.get_visible() for w in client.knp_only)
            assert not client.require_vpn.get_visible()
            client.select_application(str(app))
            with patch.dict(os.environ, PATH=f"{work}:{os.environ['PATH']}"):
                client.action.emit("clicked")
            wait_for(lambda: client.headline.get_text() == tr("App via VPN", "Приложение через VPN"))
            assert read_provider(client.provider_path) == {"application": str(app)}
            assert not client.choice_path.exists() and not client.vpn_path.exists()
            assert type(client)(binary).provider_choice == {"application": str(app)}
            vpn.drop()
            wait_for(lambda: client.headline.get_text() == tr("VPN disconnected", "VPN отключён"))
            assert client.proc and client.proc.poll() is None
            client.action.emit("clicked")
            wait_for(lambda: client.proc is None)
            client.action.emit("clicked")
            assert client.proc is None and client.notice.get_visible()
            vpn.reconnect()
            client.connection_mode.set_selected(0)
            print("GTK verified app-only launch via provider, saved selection and isolation on loss")
        client.local_folder.set_text(str(device))
        remote = vpn.details["node_id"] + "@" + vpn.details["tls_tcp_addr"]
        contacts = "ac" * 32 + "@[2001:db8::8]:443\n" + remote
        client.action.emit("clicked")
        wait_for(lambda: client.notice.get_visible() and not client.nearby_stop)
        assert not client.window.get_visible_dialog()
        # A fresh VPN-only attempt must not turn into a LAN broadcast on relaunch.
        assert read_vpn(client.vpn_path) == {"required": True, "contact": None}
        vpn.drop()
        assert type(client)(binary).vpn_required
        vpn.reconnect()
        assert client.check_vpn() and client.vpn_key == vpn.key
        assert tr("Local discovery stays off", "Поиск в локальной сети выключен") in client.scope.get_text()
        for response in ("cancel", "approve"):
            client.vpn_button.emit("clicked")
            dialog = client.window.get_visible_dialog()
            assert isinstance(dialog, VpnContact)
            assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
            dialog.remote.set_text(remote + "\n" + "x" * 1032)
            assert not dialog.get_response_enabled("approve")
            dialog.remote.set_text(remote)
            assert dialog.get_response_enabled("approve")
            assert dialog.preview.get_text().replace("\n", "").startswith(vpn.details["node_id"])
            dialog.remote.set_text(remote + "\n" + remote)
            assert not dialog.get_response_enabled("approve")
            dialog.remote.set_text(contacts)
            assert dialog.get_response_enabled("approve")
            assert all(pin in dialog.preview.get_text().replace("\n", "")
                       for pin, _, _ in participant.parse_contacts(contacts))
            answer_dialog(client.window, dialog, response)
            if response == "cancel":
                assert not client.nearby_stop and read_vpn(client.vpn_path) == {"required": True, "contact": None}
        client.action.emit("clicked")
        connected = tr("Verified participant via VPN", "Участник подтверждён через VPN")
        wait_for(lambda: client.summary.get_text() == connected)
        assert client.headline.get_text() == tr("Connected", "Подключено")
        assert not client.require_vpn.is_sensitive()
        assert participant.registered_device(nearby_state()) == device
        assert read_vpn(client.vpn_path) == {"required": True, "contact": contacts}
        assert not read_provider(client.provider_path)
        client.action.emit("clicked")
        wait_for(lambda: not client.nearby_stop)
        assert type(client)(binary).vpn_contact == contacts
        client.action.emit("clicked")
        wait_for(lambda: client.summary.get_text() == connected)
        assert not client.window.get_visible_dialog()
        old = client.vpn_key
        vpn.drop()
        wait_for(lambda: not client.nearby_stop)
        assert client.notice.get_visible()
        client.action.emit("clicked")
        assert client.notice.get_visible() and not client.nearby_stop
        assert type(client)(binary).vpn_required
        vpn.verify()
        vpn.reconnect()
        assert old != vpn.key
        profile, marker = work / "vpn-scope.json", work / "verified"
        pin = vpn.details["node_id"]
        subprocess.run([sys.executable, HERE / "ip_client.py", "--save-profile", profile,
                        "--state-dir", device, "--exit-id", pin, "--contact", pin + "@-," + vpn.details["tls_tcp_addr"],
                        "--assigned", ASSIGNED[0], "--assigned", ASSIGNED[1], "--dns", SERVICE4], check=True)
        client.connection_mode.set_selected(1)
        client.profile.set_text(str(profile))
        client.command.set_text(shlex.join([sys.executable, __file__, "--binary", str(binary), "--probe", str(marker)]))
        client.action.emit("clicked")
        answer_dialog(client.window, client.window.get_visible_dialog(), "connect")
        wait_for(lambda: marker.exists() and client.current_state == "Connected", timeout=25)
        assert client.vpn_key == vpn.key
        cached = client.last_connected_snapshot
        vpn.drop()
        client.update(client.proc, cached)
        assert client.current_state is None
        assert client.headline.get_text() == tr("VPN disconnected", "VPN отключён")
        wait_for(lambda: client.headline.get_text() == tr("VPN disconnected", "VPN отключён"))
        assert client.proc and client.proc.poll() is None
        client.action.emit("clicked")
        wait_for(lambda: client.proc is None)
        vpn.verify()
        client.connection_mode.set_selected(0)
        client.require_vpn.set_active(False)
        assert not client.vpn_required and not client.vpn_contact
        assert client.link_button.get_visible()
        assert not type(client)(binary).vpn_required

    with vpn_underlay_lab.network(binary, work, node_id) as vpn:
        client = TestClient(binary)
        failures = []

        def start():
            if not client.get_active_window():
                return True
            try:
                exercise(client, vpn)
            except Exception as error:
                failures.append(error)
            client.window.close()
            return False

        GLib.timeout_add(100, start)
        client.run([sys.argv[0]])
        if failures:
            raise failures[0]
    print("GTK verified VPN approval, pinned reconnect, loss, app dual-stack UDP, isolation and manual reset")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paced", action="store_true")
    parser.add_argument("--existing-vpn", action="store_true", help="test a separate simulated VPN provider")
    parser.add_argument("--konsole", action="store_true", help="run curl from a new KDE terminal via the test exit")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--installed", type=Path, help="test modules from an installed scope directory")
    parser.add_argument("--xvfb", type=Path, default=shutil.which("Xvfb"))
    parser.add_argument("--wayland", action="store_true", help="use Cage with the headless wlroots backend")
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--drive", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--probe", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.konsole and args.existing_vpn:
        parser.error("--konsole requires the test exit")
    if args.probe:
        from full_ip_lab import protected_status, udp_roundtrip
        from internet_fixture import SERVICE4, SERVICE6
        protected_status()
        assert Path("/etc/resolv.conf").read_text() == f"nameserver {SERVICE4}\n"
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
                if args.konsole:
                    from internet_fixture import HTML, NAME4, NAME6
                    assert os.isatty(0) and os.isatty(1)
                    assert os.environ["DBUS_SESSION_BUS_ADDRESS"] != os.environ["KNP_TEST_PARENT_BUS"]
                    for family, name in (("-4", NAME4), ("-6", NAME6)):
                        page = subprocess.check_output([
                            "curl", "-q", "--fail", "--noproxy", "*", "--max-time", "8",
                            "--cacert", args.probe.parent / "ca.pem", family, f"https://{name}/"])
                        assert page == HTML
                args.probe.write_text(str(os.getpid()))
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
        if args.existing_vpn:
            drive_vpn(args.binary, args.drive, device, node_id)
            return
        with network(args.binary, args.drive, node_id, konsole=args.konsole) as (endpoint, worker):
            drive(args.binary, args.drive, device, node_id, endpoint, worker, args.paced, args.konsole)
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
                   *(["--existing-vpn"] if args.existing_vpn else []),
                   *(["--konsole"] if args.konsole else []),
                   *(["--installed", args.installed.resolve()] if args.installed else [])]
        if args.wayland:
            env.update(GDK_BACKEND="wayland", WLR_BACKENDS="headless", WLR_RENDERER="pixman",
                       WLR_HEADLESS_OUTPUTS="1")
            subprocess.run([*bus, "cage", "--", *command],
                           check=True, env=env, timeout=110)
            return
        with subprocess.Popen([args.xvfb, "-displayfd", "1", "-nolisten", "tcp", "-screen", "0", "800x600x24"],
                              stdout=subprocess.PIPE, text=True, env=env) as display:
            try:
                number = display.stdout.readline().strip()
                assert number.isdecimal(), "Xvfb could not start"
                env["DISPLAY"] = f":{number}"
                subprocess.run([*bus, *command],
                               check=True, env=env, timeout=110)
            finally:
                display.send_signal(signal.SIGTERM)


if __name__ == "__main__":
    main()
