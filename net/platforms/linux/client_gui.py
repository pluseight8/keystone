#!/usr/bin/env python3
"""Launch one ordinary application in a saved Keystone scope and read its worker status."""
import argparse
import http.client
import json
import locale
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
import app_profile

try:
    gi.require_version("NM", "1.0")
    from gi.repository import NM
except (ValueError, ImportError):
    NM = None

HERE = Path(__file__).resolve().parent
RU = (locale.getlocale()[0] or "").startswith("ru")


def tr(en, ru):
    return ru if RU else en


def control_details(raw):
    obj = json.loads(raw)
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/", obj["control_url"])
    if not match or int(match[1]) > 65535 or not re.fullmatch("[0-9a-f]{64}", obj["bearer_token"]):
        raise ValueError("invalid loopback credential")
    return int(match[1]), obj["bearer_token"]


def read_status(details):
    port, token = details
    # Direct connection, fixed origin/path, no proxy or redirect replays.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", "/api/status", headers={"Authorization": "Bearer " + token})
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError("worker unavailable")
        raw = reply.read(131073)
        if len(raw) > 131072:
            raise ValueError("snapshot too large")
        status = json.loads(raw)
        if status["protection_scope"]["kind"] != "linux_application":
            raise ValueError("wrong protection scope")
        return status
    finally:
        conn.close()


def unmetered_link(manager):
    """Only explicit cost information on an active primary link permits faster probes."""
    if (not manager or not manager.get_nm_running()
            or manager.get_connectivity() != NM.ConnectivityState.FULL
            or manager.get_metered() != NM.Metered.NO):
        return None
    active = manager.get_primary_connection()
    if not active or active.get_state() != NM.ActiveConnectionState.ACTIVATED:
        return None
    return {"802-11-wireless": "Wifi", "802-3-ethernet": "Ethernet"}.get(active.get_connection_type())


def apply_mode(details, status, preference):
    # This launcher only owns an application participant. Never edit roles,
    # advertise an interface name, or grant forwarding via a network cost signal.
    if status["roles"] != {"participant": True, "relay": False, "exit": False}:
        raise ValueError("unexpected worker roles")
    mode, link = preference
    faster = mode in (1, 2) and link in ("Wifi", "Ethernet")
    profile = {"preferred_profile": "Normal" if faster else "Economy",
               "low_latency_mode": faster and mode == 2}
    underlay = {"metered": not faster, "link_type": link if faster else "Unknown",
                "interface_id": "", "roaming": False, "captive_portal": False,
                "os_data_saver": False, "battery_percent": 0, "charging": False,
                "thermal": "Nominal", "own_app_active_load": False}
    changes = []
    if status["underlay"] != underlay:
        changes.append(("/api/underlay", underlay))
    if any(status[key] != value for key, value in profile.items()):
        changes.append(("/api/profile", profile))
    port, token = details
    for path, body in changes:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            conn.request("POST", path, json.dumps(body), {
                "Authorization": "Bearer " + token, "Content-Type": "application/json"})
            if conn.getresponse().status != 204:
                raise ValueError("worker rejected mode")
        finally:
            conn.close()
    return read_status(details) if changes else status


def observe(proc, read_fd, deliver, preference):
    details = None
    buffer = b""
    with os.fdopen(read_fd, "rb", buffering=0) as stream, selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while proc.poll() is None:
            if selector.select(1):
                data = os.read(read_fd, 8192)
                if not data:
                    break
                buffer += data
                if len(buffer) > 16384:
                    break
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    try:
                        details = control_details(line)
                    except (ValueError, KeyError, TypeError):
                        details = None
            try:
                status = apply_mode(details, read_status(details), preference()) if details else None
            except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
                status = None
            GLib.idle_add(deliver, proc, status)
    # The supervisor keeps this pipe open for worker restarts. On closure the
    # UI can still stop the owned process until it really exits.
    if proc.poll() is None:
        GLib.idle_add(deliver, proc, None)
    proc.wait()
    GLib.idle_add(deliver, proc, None)


class Client(Adw.Application):
    def __init__(self, binary, profile=None, command=""):
        super().__init__(application_id="org.keystone.Network.Scope", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.binary = str(binary)
        self.initial_profile = str(profile or "")
        self.initial_command = command
        self.proc = None
        self.closing = False
        self.stopping = False
        self.current_state = None
        self.manager = None
        self.preference = (0, None)

    def monitor_cost(self):
        def ready(_source, result):
            try:
                self.manager = NM.Client.new_finish(result)
                self.manager.connect("notify", self.select_mode)
                self.select_mode()
            except GLib.Error:
                self.manager = None
                self.select_mode()
        if NM:
            NM.Client.new_async(None, ready)

    def select_mode(self, *_):
        # GTK and NetworkManager stay on the main loop. Only the immutable
        # choice crosses into the observer, including after a worker restart.
        self.preference = (self.mode.get_selected(), unmetered_link(self.manager))
        self.hint.set_visible(bool(self.preference[0] and not self.preference[1]))

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.window = Adw.ApplicationWindow(application=self)
        self.window.set_title("Keystone")
        self.window.set_default_size(510, 540)
        self.window.connect("close-request", self.close_request)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_start(24)
        body.set_margin_end(24)
        body.set_margin_top(12)
        body.set_margin_bottom(20)
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        layout.append(Adw.HeaderBar())
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(body)
        layout.append(scroll)
        self.window.set_content(layout)
        title = Gtk.Label(label=tr("Protected application", "Защищённое приложение"), xalign=0)
        title.add_css_class("title-1")
        body.append(title)
        self.profile = Gtk.Entry(text=self.initial_profile, hexpand=True)
        self.command = Gtk.Entry(text=self.initial_command)
        self.command.set_placeholder_text("firefox --no-remote -P keystone")
        chooser = Gtk.Button(label=tr("Choose…", "Выбрать…"))
        chooser.connect("clicked", self.choose)
        self.choose_button = chooser
        row = Gtk.Box(spacing=8)
        row.append(self.profile)
        row.append(chooser)
        for label, item, group in [(tr("_Connection profile", "_Профиль подключения"), self.profile, row),
                                   (tr("_Application command", "_Команда приложения"), self.command, self.command)]:
            field = Gtk.Label(label=label, use_underline=True, xalign=0)
            field.set_mnemonic_widget(item)
            body.append(field)
            body.append(group)
        self.modes = [tr("Economy", "Экономия"), tr("Normal", "Обычный"),
                      tr("Low Latency", "Низкая задержка")]
        self.mode = Gtk.DropDown.new_from_strings(self.modes)
        mode_label = Gtk.Label(label=tr("Preferred _mode", "_Режим работы"),
                               use_underline=True, xalign=0, hexpand=True)
        mode_label.set_mnemonic_widget(self.mode)
        mode_row = Gtk.Box(spacing=8)
        mode_row.append(mode_label)
        mode_row.append(self.mode)
        body.append(mode_row)
        self.hint = Gtk.Label(xalign=0, wrap=True, label=tr(
            "Economy stays active until NetworkManager confirms unmetered Wi-Fi or Ethernet.",
            "Пока NetworkManager не подтвердит безлимитное подключение Wi-Fi или Ethernet, действует экономия."))
        self.hint.add_css_class("dim-label")
        body.append(self.hint)
        self.mode.connect("notify::selected", self.select_mode)
        self.select_mode()
        self.monitor_cost()
        pacing = Gtk.Expander(label=tr("Optional upload limit", "Ограничение скорости отправки"))
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        note = Gtk.Label(xalign=0, wrap=True, use_underline=True, label=tr(
            "Inner IP rate in _kbit/s (128–50000, 0 disables). Set below your uplink speed. "
            "Busy flows may lose packets. Download control requires exit support.",
            "Скорость IP в _кбит/с (128–50000, 0 отключает). Выберите ниже скорости отправки. "
            "При нагрузке возможны потери пакетов. Для входящего трафика нужна настройка выхода."))
        self.rate = Gtk.SpinButton.new_with_range(0, 50000, 200)
        self.rate.set_numeric(True)
        if not shutil.which("tc"):
            note.set_label(tr(
                "Upload limits need tc (iproute-tc on Fedora). You can launch without a limit.",
                "Для ограничения скорости нужен tc (пакет iproute-tc в Fedora). Можно запустить без лимита."))
            self.rate.set_visible(False)
        note.set_mnemonic_widget(self.rate)
        panel.append(note)
        panel.append(self.rate)
        pacing.set_child(panel)
        body.append(pacing)
        self.action = Gtk.Button(label=tr("Launch protected application", "Запустить с защитой"))
        self.action.add_css_class("suggested-action")
        self.action.connect("clicked", self.toggle)
        body.append(self.action)
        self.label = Gtk.Label(xalign=0, wrap=True, selectable=True, accessible_role=Gtk.AccessibleRole.STATUS)
        self.label.set_label(tr("Application stopped", "Приложение остановлено"))
        body.append(self.label)
        self.window.present()

    def choose(self, _button):
        dialog = Gtk.FileChooserNative.new(tr("Connection profile", "Профиль подключения"), self.window,
                                           Gtk.FileChooserAction.OPEN, tr("Open", "Открыть"), tr("Cancel", "Отмена"))
        def selected(d, result):
            if result == Gtk.ResponseType.ACCEPT and d.get_file() and d.get_file().get_path():
                self.profile.set_text(d.get_file().get_path())
            d.destroy()
        dialog.connect("response", selected)
        dialog.show()

    def toggle(self, _button):
        if self.proc is not None:
            self.stop()
            return
        if not Path(self.binary).is_file() or not os.access(self.binary, os.X_OK):
            self.label.set_label(tr("Select an executable worker using --binary.",
                                    "Укажите исполняемый сетевой процесс через --binary."))
            return
        try:
            path = Path(self.profile.get_text()).expanduser()
            settings = app_profile.load(path)
        except (ValueError, OSError, RuntimeError):
            self.label.set_label(tr("Choose a valid private connection profile.",
                                    "Выберите корректный приватный профиль подключения."))
            return
        if not app_profile.has_device_key(Path(settings["state_dir"])):
            self.label.set_label(tr(
                "Restore the original device key and its private permissions before launching.",
                "Восстановите исходный ключ устройства и доступ к нему только для владельца."))
            return
        try:
            cmd = shlex.split(self.command.get_text())
            if not cmd or not shutil.which(cmd[0]):
                raise ValueError()
        except ValueError:
            self.label.set_label(tr("Check the application command.", "Проверьте команду приложения."))
            return
        self.rate.update()
        rate = self.rate.get_value_as_int()
        if 0 < rate < 128:
            self.label.set_label(tr("Choose 0 or at least 128 kbit/s.",
                                    "Выберите 0 или не менее 128 кбит/с."))
            return
        rd, wr = os.pipe()
        try:
            self.proc = subprocess.Popen([sys.executable, "-EsB", HERE / "ip_client.py", "--profile", path,
                                          "--binary", self.binary, "--control-port", "0", "--worker-status-fd",
                                          str(wr), "--inner-kbit", str(rate), "--", *cmd], pass_fds=(wr,), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            os.close(rd)
            self.label.set_label(tr("Launcher could not start", "Ошибка запуска"))
            return
        finally:
            os.close(wr)
        for widget in (self.profile, self.command, self.choose_button, self.rate):
            widget.set_sensitive(False)
        self.action.set_label(tr("Stop connection", "Остановить подключение"))
        self.label.set_label(tr("Starting application scope…", "Запуск защиты приложения…"))
        threading.Thread(target=observe, args=(self.proc, rd, self.update, lambda: self.preference),
                         daemon=True).start()

    def update(self, proc, status):
        if self.proc is not proc:
            return False
        if proc.poll() is not None:
            self.current_state = None
            self.label.set_label(tr("Application stopped", "Приложение остановлено") if self.stopping or not proc.returncode
                                 else tr("Launcher exited with code ", "Код завершения процесса ") + str(proc.returncode))
            self.proc = None
            self.stopping = False
            self.action.set_label(tr("Launch protected application", "Запустить с защитой"))
            self.action.set_sensitive(True)
            for widget in (self.profile, self.command, self.choose_button, self.rate):
                widget.set_sensitive(True)
            if self.closing:
                self.window.destroy()
        elif not self.stopping and not status:
            self.current_state = None
            self.label.set_label(tr("Waiting for worker status…", "Ожидание данных сетевого процесса…"))
        elif not self.stopping:
            conn = status["connection_state"]
            self.current_state = conn["state"]
            labels = {"Connected": tr("Peer path connected", "Путь к узлу установлен"),
                      "Reconnecting": tr("Reconnecting", "Переподключение"),
                      "ProtectedTrafficStopped": tr("Protected traffic stopped", "Защищённый трафик остановлен"),
                      "PartialNetwork": tr("Limited connectivity", "Связность ограничена")}
            fields = [labels.get(self.current_state, tr("Unknown state", "Состояние неизвестно"))]
            active = 0 if status["active_profile"] == "Economy" else 1 + int(status["low_latency_mode"])
            fields.append(tr("Active mode · ", "Активный режим · ") + self.modes[active])
            clock = {
                "local_time_rollback": tr("Device clock stopped or moved back. Check automatic time.",
                                          "Часы остановились или переведены назад. Проверьте синхронизацию."),
                "peer_time_mismatch": tr("Check time on both devices.", "Проверьте часы на обоих устройствах."),
                "announcement_expired": tr("Route authorization expired. Check time and connectivity.",
                                           "Разрешение маршрута истекло. Проверьте время и связь.")
            }.get(status.get("clock_status"))
            if self.rate.get_value_as_int():
                fields.append(tr("Upload IP limit", "Лимит отправки IP") +
                              f" · {self.rate.get_value_as_int()} kbit/s")
            if clock:
                fields.append(clock)
            exit_state = status["exit_connectivity"]
            fields.append(tr("Scope · launched application", "Область защиты · запущенное приложение"))
            fields.append(tr("Network · neighbor reachable", "Сеть · сосед доступен") if exit_state["network_reachable"]
                          else tr("Network · no reachable neighbor", "Сеть · доступных соседей нет"))
            fields.append(tr("Selected exit verified", "Выбранный выход подтверждён") if exit_state["identity_verified"]
                          else tr("Exit awaiting verification", "Ожидание подтверждения выхода"))
            if exit_state["external"]["state"] == "observed":
                fields.append(tr("External reply observed", "Получен ответ внешнего узла"))
            else:
                fields.append(tr("External reply unconfirmed", "Внешний ответ не подтверждён"))
            fields.append(tr("Transit allowed", "Транзит разрешён") if status["assist_allowed"]
                          else tr("Transit disabled", "Транзит отключён"))
            rtt = status.get("active_exit_rtt")
            if rtt and rtt.get("count"):
                fields.append(tr("Median path RTT", "Медиана RTT пути") + f" {rtt['p50_ms']:.1f} ms")
                fields.append(f"p95 {rtt['p95_ms']:.1f} · p99 {rtt['p99_ms']:.1f} ms · n={rtt['count']}")
                fields.append(tr("Jitter", "Джиттер") + f" {rtt['jitter_ms']:.1f} ms")
            for name, title in (("daily_own_app", tr("Own traffic today", "Свой трафик за день")),
                                ("daily_transit", tr("Transit today", "Транзит за день")),
                                ("daily_overhead", tr("KNP overhead today", "Служебный трафик KNP за день"))):
                counts = status["accounting"][name]
                fields.append(title + f" · {(counts['rx_bytes'] + counts['tx_bytes']) / 1024:.1f} KiB")
            self.label.set_label("\n".join(fields))
        return False

    def stop(self):
        self.stopping = True
        self.action.set_sensitive(False)
        self.label.set_label(tr("Stopping connection…", "Остановка подключения…"))
        if self.proc.poll() is None:
            self.proc.terminate()

    def close_request(self, _window):
        if self.proc is None:
            return False
        self.closing = True
        self.stop()
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--binary", type=Path,
                        default=Path(shutil.which("keystone-node") or HERE.parents[1] / "target/release/keystone-node"))
    args = parser.parse_args()
    client = Client(args.binary, args.profile)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(client.window.close) if client.get_active_window() else None)
    return client.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
