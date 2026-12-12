#!/usr/bin/env python3
"""Launch one ordinary application in a saved Keystone scope and read its worker status."""
import argparse
import http.client
import ipaddress
import json
import locale
import os
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango
import app_profile

try:
    gi.require_version("NM", "1.0")
    from gi.repository import NM
except (ValueError, ImportError):
    NM = None

HERE = Path(__file__).resolve().parent
RU = (locale.getlocale()[0] or "").startswith("ru")
GNOME_WEB = "dbus-run-session -- /usr/bin/epiphany --private-instance"


def tr(en, ru):
    return ru if RU else en


def create_device_key(binary, folder):
    """Provision a new private folder, returning only the worker's public NodeId."""
    if not folder.is_absolute() or not Path(binary).is_file() or not os.access(binary, os.X_OK):
        raise ValueError("invalid device folder or worker")
    # keygen can reopen existing keys. Reserve a fresh directory exclusively,
    # even if a different process created an empty one during confirmation.
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    return _worker_id(binary, "keygen", folder)


def read_device_id(binary, folder):
    """Ask the read-only worker command. Never retry with keygen on old workers."""
    if not folder.is_absolute():
        raise ValueError("choose an absolute device folder")
    return _worker_id(binary, "device-id", folder)


def _worker_id(binary, command, folder):
    result = subprocess.run([binary, command, "--state-dir", folder], check=True,
                            timeout=10, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    payload = json.loads(result.stdout)
    node_id = payload.get("node_id") if isinstance(payload, dict) else None
    if not (isinstance(node_id, str) and app_profile.PIN.fullmatch(node_id)
            and app_profile.has_device_key(folder)):
        raise ValueError("could not verify device")
    return node_id


def save_direct_profile(folder, values):
    """Create one private profile for an already provisioned device and a pinned TLS exit."""
    name = values["name"]
    if not re.fullmatch(r"[\w-][\w -]{0,62}", name):
        raise ValueError(tr("Use letters, numbers, spaces, hyphens or underscores.",
                            "Для имени используйте буквы, цифры, пробелы, дефис или _."))
    try:
        device = Path(values["device"]).expanduser()
    except RuntimeError:
        device = Path()
    if not device.is_absolute() or not app_profile.has_device_key(device):
        raise ValueError(tr("Choose the private folder with your original device key.",
                            "Выберите закрытый каталог с исходным ключом устройства."))
    pin = values["pin"]
    if not app_profile.PIN.fullmatch(pin):
        raise ValueError(tr("Check all 64 hexadecimal digits of the exit ID.",
                            "Проверьте все 64 шестнадцатеричные цифры ID выхода."))
    port = values["port"]
    if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError(tr("The TLS port must be between 1 and 65535.",
                            "Порт TLS должен быть от 1 до 65535."))
    try:
        host = ipaddress.ip_address(values["host"])
        if host.is_multicast or host.is_unspecified or "%" in values["host"]:
            raise ValueError()
        endpoint = f"[{host}]" if host.version == 6 else str(host)
        settings = app_profile.validate({
            "schema": 1, "state_dir": str(device), "exit_id": pin,
            "assigned": [str(ipaddress.IPv4Address(values["v4"])), str(ipaddress.IPv6Address(values["v6"]))],
            "dns": [values["dns"]], "contact": [f"{pin}@-,{endpoint}:{int(port)}"],
            "invite": [], "discovery_pin": [], "introduction": []})
        if any("%" in values[key] for key in ("dns", "v6")):
            raise ValueError()
    except ValueError:
        raise ValueError(tr("Check the exit IP, both assigned addresses and DNS.",
                            "Проверьте IP выхода, оба назначенных адреса и DNS.")) from None
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = folder.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError(tr("The profiles folder must be private.",
                            "Доступ к каталогу профилей должен быть только у владельца."))
    path = folder / (name + ".json")
    app_profile.save(path, settings)
    return path


class DirectProfile(Adw.Window):
    def __init__(self, parent, target, binary):
        super().__init__(transient_for=parent, modal=True, destroy_with_parent=True,
                         title=tr("New profile", "Новый профиль"), default_width=490, default_height=650)
        self.target = target
        self.binary = binary
        self.device_folder = Path(GLib.get_user_state_dir()) / "keystone" / "device"
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label=tr("Cancel", "Отмена"))
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.save = Gtk.Button(label=tr("Save", "Сохранить"))
        self.save.add_css_class("suggested-action")
        self.save.connect("clicked", self.submit)
        header.pack_end(self.save)
        layout.append(header)
        page = Adw.PreferencesPage(vexpand=True)
        layout.append(page)
        self.fields = {}

        def section(title, description, fields):
            group = Adw.PreferencesGroup(title=title, description=description)
            for key, label in fields:
                row = Adw.EntryRow(title=label)
                self.fields[key] = row
                group.add(row)
            page.add(group)
            return group

        device = section(tr("This device", "Это устройство"),
                         tr("Already have a key? Choose its private folder. Saving does not connect.",
                            "Если ключ уже есть, выберите его закрытый каталог. Сохранение не подключает к сети."),
                         [("name", tr("Profile name", "Имя профиля")),
                          ("device", tr("Key folder", "Каталог ключа"))])
        browse = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text=tr("Choose a folder", "Выбрать каталог"))
        browse.add_css_class("flat")
        browse.connect("clicked", self.browse)
        self.fields["device"].add_suffix(browse)
        self.create_key = Gtk.Button(label=tr("Create a new device key…", "Создать новый ключ устройства…"))
        self.create_key.connect("clicked", self.confirm_key)
        device.add(self.create_key)
        self.show_id = Gtk.Button(label=tr("Show public device ID", "Показать публичный ID устройства"),
                                  visible=False)
        self.show_id.connect("clicked", self.lookup_key)
        device.add(self.show_id)
        self.public = Adw.PreferencesGroup(visible=False, description=tr(
            "Give the exit operator only this public ID. Keep a private backup of the key folder.",
            "Передайте оператору выхода только публичный ID. Сохраните закрытую резервную копию каталога ключа."))
        self.node_id = Adw.EntryRow(title=tr("Public device ID", "Публичный ID устройства"), editable=False)
        self.copy_id = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                                  tooltip_text=tr("Copy public ID", "Скопировать публичный ID"))
        self.copy_id.add_css_class("flat")
        self.copy_id.connect("clicked", self.copy_public_id)
        self.node_id.add_suffix(self.copy_id)
        self.public.add(self.node_id)
        page.add(self.public)
        self.fields["device"].connect("changed", self.device_changed)
        if app_profile.has_device_key(self.device_folder):
            self.fields["device"].set_text(str(self.device_folder))
        section(tr("Direct exit", "Прямой выход"),
                tr("Confirm the full exit ID with the operator through a separate trusted channel.",
                   "Сверьте полный ID выхода с оператором по отдельному доверенному каналу."),
                [("pin", tr("Exit ID", "ID выхода")), ("host", tr("Exit IP address", "IP-адрес выхода")),
                 ("port", tr("TLS port", "Порт TLS"))])
        section(tr("Address assignment", "Назначенные адреса"),
                tr("Enter the addresses assigned to this device by the exit operator.",
                   "Укажите адреса, выделенные оператором выхода для этого устройства."),
                [("v4", "IPv4"), ("v6", "IPv6"), ("dns", tr("DNS server IP", "IP DNS-сервера"))])
        self.error = Gtk.Label(wrap=True, visible=False, margin_start=20, margin_end=20, margin_bottom=12,
                               accessible_role=Gtk.AccessibleRole.ALERT)
        self.error.add_css_class("error")
        layout.append(self.error)
        self.toasts = Adw.ToastOverlay(child=layout)
        self.set_content(self.toasts)

    def copy_public_id(self, button):
        button.get_clipboard().set(self.node_id.get_text())
        self.toasts.add_toast(Adw.Toast(title=tr("Public ID copied", "Публичный ID скопирован")))

    def device_changed(self, row):
        self.create_key.set_visible(not row.get_text().strip())
        self.show_id.set_visible(bool(row.get_text().strip()))
        self.node_id.set_text("")
        self.public.set_visible(False)

    def lookup_key(self, _button):
        try:
            folder = Path(self.fields["device"].get_text().strip()).expanduser()
        except RuntimeError:
            folder = Path()
        self.run_key_action(folder, create=False)

    def confirm_key(self, _button):
        if self.fields["device"].get_text().strip():
            return
        dialog = Adw.AlertDialog(heading=tr("Create a new device identity?", "Создать новый ID устройства?"),
                                 body=tr(
            "If you reinstalled your OS, cancel and restore your original key folder. "
            "A new identity needs separate approval from the exit operator.\n\nNew private folder",
            "После переустановки ОС нажмите «Отмена» и восстановите исходный каталог ключа. "
            "Новый ID нужно отдельно согласовать с оператором выхода.\n\nНовый закрытый каталог")
            + "\n" + str(self.device_folder))
        dialog.add_response("cancel", tr("Cancel", "Отмена"))
        dialog.add_response("create", tr("Create key", "Создать ключ"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.key_response)
        dialog.present(self)

    def key_response(self, _dialog, response):
        if response != "create" or self.fields["device"].get_text().strip():
            return
        self.run_key_action(self.device_folder, create=True)

    def run_key_action(self, folder, *, create):
        self.error.set_visible(False)
        self.public.set_visible(False)
        self.node_id.set_text("")
        self.set_sensitive(False)
        self.set_deletable(False)

        def run():
            try:
                action = create_device_key if create else read_device_id
                node_id = action(self.binary, folder)
            except FileExistsError:
                message = tr("That path already exists. Choose your original private key folder.",
                             "Путь уже существует. Выберите исходный закрытый каталог ключа.")
            except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
                if create:
                    message = tr("Could not confirm key creation. Check the folder before trying again.",
                                 "Не удалось подтвердить создание ключа. Перед повтором проверьте каталог.")
                else:
                    message = tr("Could not read the public ID. Check the original folder and its permissions.",
                                 "Не удалось прочитать публичный ID. Проверьте исходный каталог и права доступа.")
            else:
                GLib.idle_add(self.key_ready, folder, node_id, None)
                return
            GLib.idle_add(self.key_ready, folder, None, message)

        threading.Thread(target=run, daemon=True).start()

    def key_ready(self, folder, node_id, message):
        self.set_sensitive(True)
        self.set_deletable(True)
        if node_id:
            self.fields["device"].set_text(str(folder))
            self.node_id.set_text(node_id)
            self.public.set_visible(True)
            self.show_id.set_visible(False)
            self.copy_id.grab_focus()
        else:
            self.error.set_label(message)
            self.error.set_visible(True)
        return False

    def browse(self, _button):
        chooser = Gtk.FileChooserNative.new(tr("Key folder", "Каталог ключа"), self,
                                             Gtk.FileChooserAction.SELECT_FOLDER,
                                             tr("Select", "Выбрать"), tr("Cancel", "Отмена"))
        def selected(dialog, response):
            file = dialog.get_file()
            if response == Gtk.ResponseType.ACCEPT and file and file.get_path():
                self.fields["device"].set_text(file.get_path())
            dialog.destroy()
        chooser.connect("response", selected)
        chooser.show()

    def submit(self, _button):
        folder = Path(GLib.get_user_config_dir()) / "keystone" / "profiles"
        try:
            path = save_direct_profile(folder, {k: row.get_text().strip() for k, row in self.fields.items()})
        except FileExistsError:
            message = tr("This profile already exists. Choose another name.",
                         "Такой профиль уже есть. Укажите другое имя.")
        except ValueError as error:
            message = str(error)
        except OSError:
            message = tr("Could not save a private profile.", "Не удалось сохранить приватный профиль.")
        else:
            self.target.set_text(str(path))
            self.close()
            return
        self.error.set_label(message)
        self.error.set_visible(True)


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

    def profile_changed(self, *_):
        self.review.set_expanded(False)
        self.review.set_sensitive(bool(self.profile.get_text()) and self.proc is None)

    def review_profile(self, expander, _property):
        # This is a local snapshot. Launch always reads the selected file again.
        if not expander.get_expanded():
            expander.set_child(None)
            return
        try:
            profile = app_profile.load(Path(self.profile.get_text()).expanduser())
        except (ValueError, OSError, RuntimeError):
            error = Gtk.Label(xalign=0, wrap=True, margin_top=8, accessible_role=Gtk.AccessibleRole.ALERT,
                              label=tr("Choose a valid private connection profile.",
                                       "Выберите корректный приватный профиль подключения."))
            error.add_css_class("error")
            expander.set_child(error)
            return
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=8)
        details.append(Gtk.Label(xalign=0, wrap=True, label=tr(
            "Review is offline. Only the new application will use this exit. System routes stay unchanged.",
            "Просмотр без подключения. Выход будет использовать только новое приложение. "
            "Системные маршруты не изменятся.")))
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12,
                       margin_start=14, margin_end=14)
        # A visual hyphen at a soft line break would look like part of an ID or address.
        attributes = Pango.AttrList()
        attributes.insert(Pango.attr_insert_hyphens_new(False))
        for title, value in (
            (tr("Exit ID", "ID выхода"), profile["exit_id"]),
            (tr("Assigned addresses", "Назначенные адреса"), "\n".join(profile["assigned"])),
            (tr("DNS servers", "DNS-серверы"), "\n".join(profile["dns"])),
        ):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            name = Gtk.Label(label=title, xalign=0)
            name.add_css_class("caption")
            name.add_css_class("dim-label")
            text = Gtk.Label(label=value, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.CHAR,
                             attributes=attributes, selectable=True)
            text.add_css_class("monospace")
            name.set_mnemonic_widget(text)
            row.append(name)
            row.append(text)
            rows.append(row)
        counts = tr("Pinned contacts · {}    Invitation files · {}", "Контакты · {}    Файлы приглашений · {}")
        rows.append(Gtk.Label(label=counts.format(len(profile["contact"]), len(profile["invite"])),
                              xalign=0, wrap=True, selectable=True))
        card.append(rows)
        details.append(card)
        expander.set_child(details)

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
        header = Adw.HeaderBar()
        self.new_profile = Gtk.Button(label=tr("New profile", "Новый профиль"))
        self.new_profile.connect("clicked", lambda *_: DirectProfile(self.window, self.profile, self.binary).present())
        header.pack_start(self.new_profile)
        layout.append(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(body)
        layout.append(scroll)
        self.window.set_content(layout)
        title = Gtk.Label(label=tr("Protected application", "Защищённое приложение"), xalign=0)
        title.add_css_class("title-1")
        body.append(title)
        self.profile = Gtk.Entry(text=self.initial_profile, hexpand=True)
        self.command = Gtk.Entry(text=self.initial_command, hexpand=True)
        self.command.set_placeholder_text("firefox --no-remote -P keystone")
        command_row = Gtk.Box(spacing=8)
        command_row.append(self.command)
        self.web_button = Gtk.Button(label="GNOME Web", tooltip_text=tr(
            "Fill in the command for a separate GNOME Web session",
            "Подставить команду для отдельного сеанса GNOME Web"))
        self.web_button.set_visible(bool(shutil.which("/usr/bin/epiphany") and shutil.which("dbus-run-session")))
        self.web_button.connect("clicked", lambda *_: self.command.set_text(GNOME_WEB))
        command_row.append(self.web_button)
        chooser = Gtk.Button(label=tr("Choose…", "Выбрать…"))
        chooser.connect("clicked", self.choose)
        self.choose_button = chooser
        row = Gtk.Box(spacing=8)
        row.append(self.profile)
        row.append(chooser)
        self.review = Gtk.Expander(label=tr("Re_view profile", "Прос_мотреть профиль"), use_underline=True)
        self.review.connect("notify::expanded", self.review_profile)
        self.profile.connect("changed", self.profile_changed)
        self.profile_changed()
        for label, item, group in [(tr("_Connection profile", "_Профиль подключения"), self.profile, row),
                                   (tr("_Application command", "_Команда приложения"), self.command, command_row)]:
            field = Gtk.Label(label=label, use_underline=True, xalign=0)
            field.set_mnemonic_widget(item)
            body.append(field)
            body.append(group)
            if item is self.profile:
                body.append(self.review)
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
        profiles = Path(GLib.get_user_config_dir()) / "keystone" / "profiles"
        if profiles.is_dir():
            dialog.set_current_folder(Gio.File.new_for_path(str(profiles)))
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
        for widget in (self.profile, self.command, self.web_button, self.choose_button, self.new_profile, self.rate):
            widget.set_sensitive(False)
        self.profile_changed()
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
            for widget in (self.profile, self.command, self.web_button, self.choose_button, self.new_profile, self.rate):
                widget.set_sensitive(True)
            self.profile_changed()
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
            fields.append(tr("Today · current worker only", "Сегодня · с запуска сетевого процесса"))
            for name, title in (("daily_own_app", tr("Own traffic", "Свой трафик")),
                                ("daily_transit", tr("Transit", "Транзит")),
                                ("daily_overhead", tr("KNP overhead", "Служебный трафик KNP"))):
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
