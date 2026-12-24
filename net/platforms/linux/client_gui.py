#!/usr/bin/env python3
"""Join nearby Keystone participants or launch one application through a selected exit."""
import argparse
import hashlib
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
import tempfile
import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango
import app_profile
import connection_code
import participant
import vpn_underlay

try:
    gi.require_version("NM", "1.0")
    from gi.repository import NM
except (ValueError, ImportError):
    NM = None

HERE = Path(__file__).resolve().parent
RU = (locale.getlocale()[0] or "").startswith("ru")
GNOME_WEB = "dbus-run-session -- /usr/bin/epiphany --private-instance"
KONSOLE_PATH = "/usr/bin/konsole"
# Keep Konsole itself as the supervised process. Give its shell a fresh
# session bus so KDE apps do not reuse instances on the desktop bus.
KONSOLE = (KONSOLE_PATH + " --separate --builtin-profile -e /usr/bin/dbus-run-session"
           " -- /usr/bin/bash --noprofile --norc")


def tr(en, ru):
    return ru if RU else en


def parse_connection_code(code, device_id):
    try:
        return connection_code.parse(code, device_id)
    except connection_code.WrongDevice:
        raise ValueError(tr("This code is for another device. Check your public ID with the operator.",
                            "Код выдан для другого устройства. Сверьте свой публичный ID с оператором.")) from None
    except ValueError:
        raise ValueError(tr("Check the complete KNP1 code with the exit operator.",
                            "Проверьте весь код KNP1 у оператора выхода.")) from None


def has_web():
    return bool(shutil.which("/usr/bin/epiphany") and shutil.which("dbus-run-session"))


def has_konsole():
    return all(shutil.which(path) for path in (KONSOLE_PATH, "/usr/bin/dbus-run-session", "/usr/bin/bash"))


def nearby_state():
    return Path(GLib.get_user_state_dir()) / "keystone" / "participant"


def _read_private(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > app_profile.LIMIT):
            raise ValueError("invalid private preferences")
        choice = json.loads(stream.read(app_profile.LIMIT + 1), object_pairs_hook=app_profile.json_object)
        if not isinstance(choice, dict):
            raise ValueError("invalid private preferences")
        return choice


def read_choice(path):
    """Read only our last explicit selection. Never execute a saved command line."""
    choice = _read_private(path)
    if choice is None:
        return {}
    if (not isinstance(choice, dict) or set(choice) - {"nearby"} != {"profile", "digest", "application"}
            or type(choice.get("nearby", False)) is not bool
            or not all(isinstance(s, str) and not any(ord(c) < 32 for c in s)
                       for k, s in choice.items() if k != "nearby")
            or not Path(choice["profile"]).is_absolute() or not app_profile.PIN.fullmatch(choice["digest"])
            or (choice["application"] not in ("", "gnome-web") and not Path(choice["application"]).is_absolute())):
        raise ValueError("invalid connection choice")
    return choice


def read_vpn(path):
    choice = _read_private(path)
    if choice is None:
        return {"required": False, "contact": None}
    if not isinstance(choice, dict) or set(choice) != {"required", "contact"} or type(choice["required"]) is not bool:
        raise ValueError("invalid VPN preference")
    if choice["contact"] is not None:
        participant.parse_contacts(choice["contact"])
        if not choice["required"]:
            raise ValueError("VPN contacts require a VPN")
    return choice


def read_provider(path):
    value = _read_private(path)
    if value is None or value == {}:
        return {}
    if not isinstance(value, dict):
        raise ValueError("invalid application selection")
    app = value.get("application")
    if (set(value) != {"application"} or not isinstance(app, str) or
            any(ord(c) < 32 for c in app) or (app != "gnome-web" and not Path(app).is_absolute())):
        raise ValueError("invalid application selection")
    return value


def remember_choice(path, choice, validator=read_choice):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("preferences folder must be private")
    validator(path)  # Leave unrelated, unreadable or damaged files alone.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / "selection"
        app_profile.save(candidate, choice)
        validator(candidate)
        os.replace(candidate, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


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
    def __init__(self, parent, target, binary, *, use_code=False):
        super().__init__(transient_for=parent, modal=True, destroy_with_parent=True,
                         title=tr("Connection code", "Код подключения") if use_code else tr("New profile", "Новый профиль"),
                         default_width=490, default_height=650)
        self.target = target
        self.binary = binary
        self.use_code = use_code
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

        device = section(tr("This device", "Это устройство"), tr(
            "After a reinstall, choose the original key folder. Give only your public ID to your operator.",
            "После переустановки выберите исходный каталог ключа. Передайте оператору только публичный ID."),
            [("device", tr("Key folder", "Каталог ключа"))])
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
        try:
            local = participant.registered_device(nearby_state()) if use_code else None
        except participant.IdentityError:
            local = None
        if local or app_profile.has_device_key(self.device_folder):
            self.fields["device"].set_text(str(local or self.device_folder))
        if use_code:
            section(tr("Operator code", "Код от оператора"), tr(
                "Paste the code from your trusted operator. Saving stays offline. Verify the exit separately before connecting.",
                "Вставьте код доверенного оператора. Сохранение не подключает к сети. Перед подключением сверьте ID выхода отдельно."),
                [("code", tr("KNP1 code", "Код KNP1")),
                 ("name", tr("Profile name (optional)", "Имя профиля (необязательно)"))])
        else:
            section(tr("Direct exit", "Прямой выход"),
                    tr("Confirm the full exit ID with the operator through a separate trusted channel.",
                       "Сверьте полный ID выхода с оператором по отдельному доверенному каналу."),
                    [("name", tr("Profile name", "Имя профиля")),
                     ("pin", tr("Exit ID", "ID выхода")), ("host", tr("Exit IP address", "IP-адрес выхода")),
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

    def run_key_action(self, folder, *, create, submit=False):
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
                GLib.idle_add(self.key_ready, folder, node_id, None, submit)
                return
            GLib.idle_add(self.key_ready, folder, None, message)

        threading.Thread(target=run, daemon=True).start()

    def key_ready(self, folder, node_id, message, submit=False):
        self.set_sensitive(True)
        self.set_deletable(True)
        if node_id:
            self.fields["device"].set_text(str(folder))
            self.node_id.set_text(node_id)
            self.public.set_visible(True)
            self.show_id.set_visible(False)
            self.copy_id.grab_focus()
            if submit:
                self.save_profile(node_id)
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
        if self.use_code:
            try:
                folder = Path(self.fields["device"].get_text().strip()).expanduser()
            except RuntimeError:
                folder = Path()
            self.run_key_action(folder, create=False, submit=True)
        else:
            self.save_profile(None)

    def save_profile(self, node_id):
        folder = Path(GLib.get_user_config_dir()) / "keystone" / "profiles"
        try:
            values = {k: row.get_text().strip() for k, row in self.fields.items()}
            if self.use_code:
                values.update(parse_connection_code(values.pop("code"), node_id))
                values["name"] = values["name"] or "Keystone-" + values["pin"][:8]
            path = save_direct_profile(folder, values)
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


class PrivateLink(Adw.AlertDialog):
    """Review a reciprocal, window-only link between two private networks."""

    def __init__(self, ours, selected):
        super().__init__(heading=tr("Linked contact", "Выбранный контакт") if selected else
                         tr("Link two networks", "Связать две сети"),
                         body=tr("Connect also sends your ID and address to this contact until you close Keystone.",
                                 "До закрытия Keystone при подключении этот участник также получит ваш ID и адрес.")
                         if selected else tr("Both participants must verify IDs and allow address sharing. "
                                             "Permission lasts until you close Keystone.",
                                             "Оба участника должны сверить ID и разрешить обмен адресами. "
                                             "Выбор действует до закрытия Keystone."))
        self.ours = ours
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if ours:
            self.copy_button = Gtk.Button(label=tr("Copy my ID and address", "Скопировать мой ID и адрес"))
            self.copy_button.connect("clicked", self.copy_contact)
            panel.append(self.copy_button)
        self.preview = Gtk.Label(wrap=True, xalign=0, wrap_mode=Pango.WrapMode.CHAR,
                                 selectable=True, accessible_role=Gtk.AccessibleRole.STATUS)
        self.preview.add_css_class("monospace")
        if selected:
            self.preview.set_text(self.format_link(selected))
        else:
            self.remote = Gtk.Entry(placeholder_text="ID@IPv4:45718")
            label = Gtk.Label(xalign=0, label=tr("Their _contact", "_Контакт участника"), use_underline=True)
            label.set_mnemonic_widget(self.remote)
            panel.append(label)
            panel.append(self.remote)
            self.remote.connect("changed", self.validate)
        panel.append(self.preview)
        self.set_extra_child(panel)
        self.add_response("cancel", tr("Cancel", "Отмена"))
        if selected:
            self.add_response("remove", tr("Remove", "Убрать"))
            self.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        else:
            self.add_response("approve", tr("Allow", "Разрешить"))
            self.set_response_appearance("approve", Adw.ResponseAppearance.SUGGESTED)
            self.validate()
        self.set_default_response("cancel")
        self.set_close_response("cancel")

    def copy_contact(self, button):
        button.get_clipboard().set(self.ours)
        button.set_label(tr("Contact copied", "Контакт скопирован"))

    @staticmethod
    def format_link(link):
        return link[:32] + "\n" + link[32:64] + "\n" + link[65:]

    def validate(self, *_):
        contact = self.remote.get_text()
        try:
            address = participant.link_address(contact)
            valid = address != participant.link_address(self.ours) and contact[:64] != self.ours[:64]
        except ValueError:
            valid = False
        if valid:
            self.preview.set_text(self.format_link(contact))
        else:
            self.preview.set_text(tr("Check the ID and private address.", "Проверьте ID и частный адрес.")
                                  if contact else "")
        self.set_response_enabled("approve", valid)
        return valid


class VpnContact(Adw.AlertDialog):
    """Review a pinned neighbor separately from an internet exit."""

    def __init__(self, contact, *, connect):
        super().__init__(heading=tr("Contacts via VPN", "Контакты через VPN"), body=tr(
            "Check every ID. Keystone tries contacts in order until one connects. Each can see your public ID. "
            "The list is saved after a verified connection.",
            "Сверьте все ID. Keystone пробует контакты по порядку до первого подключения. Каждый может увидеть "
            "ваш публичный ID. Список сохранится после успешной проверки."))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.CHAR, accepts_tab=False, top_margin=6, bottom_margin=6,
                              left_margin=8, right_margin=8)
        self.remote = editor.get_buffer()
        if contact:
            self.remote.set_text("\n".join(
                f"{pin}@{('[' + host + ']') if ':' in host else host}:{port}"
                for pin, host, port in participant.parse_contacts(contact)))
        scroll = Gtk.ScrolledWindow(child=editor, min_content_height=62)
        scroll.add_css_class("card")
        label = Gtk.Label(xalign=0, label=tr("_Servers · NodeId@IP:port",
                                             "_Серверы · NodeId@IP:порт"), use_underline=True)
        label.set_mnemonic_widget(editor)
        self.preview = Gtk.Label(wrap=True, xalign=0, wrap_mode=Pango.WrapMode.CHAR,
                                 selectable=True, accessible_role=Gtk.AccessibleRole.STATUS)
        self.preview.add_css_class("monospace")
        for widget in (label, scroll, self.preview):
            box.append(widget)
        self.set_extra_child(box)
        self.add_response("cancel", tr("Cancel", "Отмена"))
        if contact:
            self.add_response("forget", tr("Forget", "Забыть"))
        self.add_response("approve", tr("Connect", "Подключиться") if connect else tr("Use contacts", "Выбрать"))
        self.set_response_appearance("approve", Adw.ResponseAppearance.SUGGESTED)
        self.set_default_response("cancel")
        self.set_close_response("cancel")
        self.remote.connect("changed", self.validate)
        self.validate()

    def validate(self, *_):
        if self.remote.get_char_count() > 1032:
            self.preview.set_text(tr("Up to eight codes.", "Допускается до восьми кодов."))
            self.set_response_enabled("approve", False)
            return None
        text = self.remote.get_text(*self.remote.get_bounds(), False).strip()
        try:
            if "|" in text:
                raise ValueError()
            entries = []
            for pin, host, port in participant.parse_contacts(text):
                addr = f"[{host}]" if ":" in host else host
                entries.append(pin[:32] + "\n" + pin[32:] + f"\n{addr}:{port}")
            self.preview.set_text("\n\n".join(entries))
        except ValueError:
            self.preview.set_text(tr("Check server addresses.", "Проверьте адреса серверов.") if text else "")
            text = None
        self.set_response_enabled("approve", bool(text))
        return text


class Client(Adw.Application):
    def __init__(self, binary, profile=None, command="", *, connect=False):
        super().__init__(application_id="org.keystone.Network.Scope", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.connect_on_open = connect
        self.selection_error = False
        self.binary = str(binary)
        self.choice_path = Path(GLib.get_user_config_dir()) / "keystone/launcher/last.json"
        try:
            self.choice = read_choice(self.choice_path)
        except (OSError, ValueError, RecursionError):
            self.choice = {}
            self.selection_error = True
        self.prefer_nearby = self.choice.pop("nearby", False) and not profile
        self.initial_profile = str(profile or self.choice.get("profile", ""))
        self.provider_path = self.choice_path.with_name("application-vpn.json")
        try:
            self.provider_choice = read_provider(self.provider_path) if not (profile or command) else {}
        except (OSError, ValueError, RecursionError):
            self.provider_choice = {}
            self.selection_error = True
        self.selected_app = (self.provider_choice or self.choice).get("application", "gnome-web" if has_web() else "")
        self.initial_command = command or self.selected_command()
        self.proc = None
        self.closing = False
        self.stopping = False
        self.current_state = None
        self.manager = None
        self.preference = (0, None)
        self.snapshot = None
        self.nearby_stop = None
        self.link_peer = None
        self.link_local = None
        self.vpn_path = self.choice_path.with_name("vpn.json")
        self.vpn_key = self.vpn_contact = self.vpn_replace = self.vpn_draft = None
        try:
            config = read_vpn(self.vpn_path)
            self.vpn_contact = config["contact"]
            self.vpn_key = vpn_underlay.detect()
            self.vpn_required = config["required"] or bool(self.vpn_key)
        except (OSError, ValueError, RecursionError, vpn_underlay.Unavailable):
            self.vpn_required = True

    def selected_command(self):
        if self.selected_app == "gnome-web":
            return GNOME_WEB if has_web() else ""
        if self.selected_app == KONSOLE_PATH:
            return KONSOLE if has_konsole() else ""
        return shlex.quote(self.selected_app) if self.selected_app else ""

    def select_application(self, path):
        self.selected_app = "gnome-web" if path == "/usr/bin/epiphany" else path
        self.command.set_text(self.selected_command())
        self.summary_changed()

    def summary_changed(self, *_):
        if self.nearby():
            if self.vpn_required:
                self.summary.set_label(tr("Participant via VPN", "Участник через VPN") if self.vpn_contact or self.vpn_draft
                                       else tr("Contact via VPN", "Контакт через VPN"))
            elif self.link_peer:
                address = participant.link_address(self.link_peer)
                self.summary.set_label(tr("Nearby and one contact · ", "Участники рядом и контакт · ") + address)
            else:
                self.summary.set_label(tr("Your Keystone network", "Ваша сеть Keystone"))
            return
        path = self.profile.get_text()
        command = self.command.get_text()
        if not path and not self.provider_only():
            self.summary.set_label(tr("Enter your operator’s code or choose a saved profile in settings.",
                                      "Введите код оператора или выберите сохранённый профиль в настройках."))
            return
        if command == GNOME_WEB:
            app = "GNOME Web"
        elif command == KONSOLE:
            app = "Konsole"
        elif not command:
            app = tr("Choose an application", "Выберите приложение")
        elif command == self.selected_command():
            app = Path(self.selected_app).name
        else:
            app = tr("Manual command", "Своя команда")
        if self.provider_only():
            self.summary.set_label(tr("Existing VPN", "Действующий VPN") + "  ·  " + app)
        else:
            self.summary.set_label(f"{Path(path).stem}  ·  {app}" + ("  ·  VPN" if self.vpn_required else ""))

    def show_state(self, message, icon="network-offline-symbolic", verified=False):
        self.headline.set_label(message)
        self.symbol.set_from_icon_name(icon)
        if verified:
            self.symbol.add_css_class("success")
        else:
            self.symbol.remove_css_class("success")

    def nearby(self):
        return self.connection_mode.get_selected() == 0

    def provider_only(self):
        return self.connection_mode.get_selected() == 2

    def switch_scope(self, *_):
        nearby = self.nearby()
        self.local_options.set_visible(nearby)
        self.link_button.set_visible(not self.vpn_required)
        self.vpn_button.set_visible(self.vpn_required)
        self.exit_options.set_visible(not nearby)
        direct = self.provider_only()
        for item in self.knp_only:
            item.set_visible(not direct)
        self.require_vpn.set_visible(not direct)
        self.notice.set_visible(False)
        if self.proc is None and self.nearby_stop is None:
            self.action.set_label(tr("Open via VPN", "Открыть через VPN") if direct
                                  else tr("Connect", "Подключиться"))
        if direct:
            self.scope.set_label(tr("The new app uses your active VPN and its DNS. No Keystone exit is involved.",
                                    "Новое приложение использует ваш VPN и его DNS. Выход Keystone не используется."))
            self.summary_changed()
            return
        if self.vpn_required:
            self.scope.set_label(tr("VPN required. Local discovery stays off. Peers on the VPN can see your VPN IP and session ID.",
                                    "Для подключения нужен VPN. Поиск в локальной сети выключен. В VPN видны IP и временный ID.")
                                 if nearby else tr("Only the new app uses Keystone through your VPN.",
                                                   "Только новое приложение использует Keystone через ваш VPN."))
            self.summary_changed()
            return
        self.scope.set_label(tr(
            "This device hosts a network. Nearby Keystone hosts on this LAN join automatically. "
            "Your IP and session ID are visible. A private link uses your device ID. No transit or changes to internet access.",
            "Вы станете хостом. Сети Keystone в этой локальной сети объединяются автоматически. "
            "Видны IP и новый ID сеанса. Для частной связи виден ID устройства. Транзит выключен. Доступ в интернет не меняется.")
            if nearby else tr(
                "Only the new application uses Keystone. Other apps keep their usual connection.",
                "Через Keystone работает только новое приложение. Остальные используют обычное подключение."))
        self.summary_changed()

    def save_vpn(self, required, contact):
        value = {"required": required, "contact": contact}
        try:
            if read_vpn(self.vpn_path) != value:
                remember_choice(self.vpn_path, value, read_vpn)
        except (OSError, ValueError, RecursionError):
            self.show_error(tr("Check your private VPN settings. Connection stopped.",
                               "Проверьте приватные настройки VPN. Подключение остановлено."))
            return False
        self.vpn_required, self.vpn_contact = required, contact
        self.require_vpn.set_active(required)
        self.switch_scope()
        return True

    def require_changed(self, button):
        desired = button.get_active()
        if desired == self.vpn_required:
            return
        if not desired:
            try:
                if vpn_underlay.detect():
                    raise vpn_underlay.Unavailable()
            except vpn_underlay.Unavailable:
                button.set_active(True)
                self.show_error(tr("Keystone always uses an active VPN.",
                                   "При включённом VPN Keystone работает через него."))
                return
            self.vpn_key = self.vpn_replace = self.vpn_draft = None
        if not self.save_vpn(desired, None):
            button.set_active(self.vpn_required)

    def refresh_tunnels(self):
        try:
            self.tunnels = vpn_underlay.available(vpn_underlay.read_links())
        except (vpn_underlay.Unavailable, ValueError, TypeError, AttributeError):
            self.tunnels = []
        names = [item.partition("@")[0] for item in self.tunnels]
        self.vpn_picker.set_model(Gtk.StringList.new([tr("VPN · Automatic", "VPN · Автовыбор"), *names]))
        self.vpn_picker.set_selected(0)
        self.vpn_picker.set_visible(len(names) > 1)

    def check_vpn(self, expected=None):
        try:
            index = self.vpn_picker.get_selected()
            if expected is None and 0 < index <= len(self.tunnels):
                expected = self.tunnels[index - 1]
            key = vpn_underlay.detect(expected, required=self.vpn_required or self.provider_only())
            if key and not vpn_underlay.alive(key):
                raise vpn_underlay.Unavailable()
        except vpn_underlay.Unavailable:
            self.refresh_tunnels()
            self.settings.set_expanded(True)
            self.show_error(tr("Check your VPN. If several are active, select one in settings.",
                               "Проверьте VPN. Если их несколько, выберите один в настройках."))
            return False
        self.vpn_key = key
        if key and not self.vpn_required:
            self.vpn_required = True
            self.require_vpn.set_active(True)
            self.switch_scope()
        return True

    def edit_vpn(self, *_, connect=False):
        try:
            previous = participant.registered_peer(nearby_state())
        except participant.IdentityError:
            self.show_error(tr("Restore your original device registration.", "Восстановите регистрацию устройства."))
            return
        key = self.vpn_key
        dialog = VpnContact(self.vpn_draft or self.vpn_contact, connect=connect)

        def respond(d, response):
            if response == "forget":
                self.vpn_replace = self.vpn_draft = None
                self.save_vpn(True, None)
            elif response == "approve" and (contact := d.validate()):
                if connect and not self.check_vpn(key):
                    return
                if self.save_vpn(True, self.vpn_contact):
                    self.vpn_replace, self.vpn_draft = previous, contact
                    if connect:
                        self.first_connection()

        dialog.connect("response", respond)
        dialog.present(self.window)

    def choose_device(self, *_):
        dialog = Gtk.FileChooserNative.new(tr("Original device key folder", "Каталог исходного ключа"),
                                           self.window, Gtk.FileChooserAction.SELECT_FOLDER,
                                           tr("Choose", "Выбрать"), tr("Cancel", "Отмена"))

        def selected(d, result):
            file = d.get_file()
            if result == Gtk.ResponseType.ACCEPT and file and file.get_path():
                self.local_folder.set_text(file.get_path())
                self.notice.set_visible(False)
            d.destroy()

        dialog.connect("response", selected)
        dialog.show()

    def edit_link(self, *_):
        if self.nearby_stop or self.proc is not None or not self.nearby():
            return
        try:
            ours = participant.local_link(nearby_state())
        except (participant.IdentityError, ValueError, OSError):
            if not self.link_peer:
                self.show_error(tr("Connect once on a private network, then disconnect to exchange contacts.",
                                   "Сначала подключитесь в частной сети, затем отключитесь для обмена контактами."))
                return
            ours = None
        if self.link_peer and ours != self.link_local:
            # Do not offer a new address for an approval tied to the previous one.
            ours = None
        dialog = PrivateLink(ours, self.link_peer)

        def respond(d, response):
            if response == "remove":
                self.link_peer = self.link_local = None
            elif response == "approve" and not self.link_peer and d.ours and d.validate():
                self.link_peer, self.link_local = d.remote.get_text(), d.ours
            else:
                return
            self.link_button.set_label(tr("Review linked contact…", "Проверить контакт…") if self.link_peer
                                       else tr("Link two networks…", "Связать две сети…"))
            self.notice.set_visible(False)
            self.summary_changed()

        dialog.connect("response", respond)
        dialog.present(self.window)

    def first_connection(self):
        state = nearby_state()
        folder = self.local_folder.get_text().strip()
        try:
            existing = participant.registered_device(state)
        except participant.IdentityError:
            self.show_error(tr("Restore your original device folder and enrollment record.",
                               "Восстановите исходный каталог устройства и запись о регистрации."))
            return
        # A previous installation might have only a scoped profile or a key folder.
        if not existing and not folder and (self.profile.get_text() or os.path.lexists(self.choice_path)
                or os.path.lexists(self.choice_path.parent.parent / "profiles")
                or os.path.lexists(state.parent / "device")):
            dialog = Adw.AlertDialog(heading=tr("Earlier Keystone settings found", "Найдены настройки Keystone"),
                                     body=tr("Choose your original private key folder to keep your ID. "
                                             "A separate ID appears as a new participant.",
                                             "Чтобы сохранить ID, выберите исходный каталог ключа. "
                                             "С отдельным ID вы появитесь как новый участник."))
            dialog.add_response("cancel", tr("Cancel", "Отмена"))
            dialog.add_response("choose", tr("Choose key folder…", "Выбрать каталог ключа…"))
            dialog.add_response("create", tr("Create separate ID and connect", "Создать отдельный ID и подключиться"))
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")

            def respond(_dialog, response):
                if response == "choose":
                    self.settings.set_expanded(True)
                    self.choose_device()
                elif response == "create":
                    self.start_nearby(None)

            dialog.connect("response", respond)
            dialog.present(self.window)
            return
        self.start_nearby(Path(folder) if folder else None)

    def start_nearby(self, device):
        if self.nearby_stop or self.proc is not None or not self.nearby():
            return
        stop = self.nearby_stop = threading.Event()
        state = nearby_state()
        binary = Path(self.binary).absolute()
        if not self.check_vpn(self.vpn_key):
            self.nearby_stop = None
            return
        vpn = self.vpn_key
        contact = (self.vpn_draft or self.vpn_contact) if vpn else None
        replace = self.vpn_replace if vpn else None
        contacts = tuple(participant.parse_contacts(contact)) if contact else None
        link, local = (None, None) if vpn else (self.link_peer, self.link_local)
        self.begin_connection()
        self.show_state(tr("Connecting via VPN…", "Подключение через VPN…") if vpn
                        else tr("Starting your node…", "Запуск узла…"), "network-transmit-receive-symbolic")

        def deliver(status, count):
            GLib.idle_add(self.nearby_status, stop, status, count)

        def run():
            error = None
            try:
                participant.run(binary, state, contact, stop, deliver, existing_device=device,
                                link_peer=link, expected_link=local, vpn=vpn, replace_peer=replace,
                                approved_contacts=contacts, ephemeral=contact is None and link is None)
            except vpn_underlay.Unavailable:
                error = tr("VPN route unavailable. Discovery outside the VPN stays off.",
                           "Маршрут через VPN недоступен. Поиск вне VPN выключен.")
            except participant.IdentityError:
                error = tr("Check your original key folder and its permissions.",
                           "Проверьте исходный каталог ключа и права доступа к нему.")
            except (ValueError, OSError):
                error = tr("Review your local address and linked contact before reconnecting.",
                           "Перед подключением проверьте локальный адрес и контакт в настройках.")
            except Exception:
                error = tr("VPN discovery requires a shared private subnet with multicast.",
                           "Для поиска через VPN нужна общая частная подсеть с поддержкой multicast.") if vpn and not contact else tr(
                           "Check your VPN and contact.", "Проверьте VPN и контакт.") if vpn else tr(
                           "Your node stopped. Check Keystone and your local network.",
                           "Узел остановлен. Проверьте установку Keystone и локальную сеть.")
            finally:
                GLib.idle_add(self.nearby_finished, stop, error)

        threading.Thread(target=run, name="keystone-participant").start()

    def nearby_status(self, stop, status, count):
        if self.nearby_stop is not stop or stop.is_set():
            return False
        if not self.vpn_key or count > 0:
            self.save_provider({})
        if self.choice and not self.prefer_nearby and (not self.vpn_key or count > 0):
            self.persist_selection(self.choice, nearby=True)
        if not self.vpn_key or not (self.vpn_draft or self.vpn_contact):
            # Local reports begin only after the listener is ready. Losing the
            # last authenticated neighbor leaves that same node running.
            self.show_state(tr("Networks joined", "Сети объединены") if count
                            else tr("Your network is active", "Ваша сеть активна"),
                            "network-wired-symbolic" if count else "computer-symbolic", verified=count > 0)
            self.summary.set_label(tr("Direct neighbors · ", "Прямых соседей · ") + str(count))
            return False
        self.summary_changed()
        if status == "connected" and count > 0:
            self.show_state(tr("Connected", "Подключено"), "network-wired-symbolic", verified=True)
            if self.vpn_draft and not self.save_vpn(True, self.vpn_draft):
                self.stop()
                return False
            self.vpn_replace = self.vpn_draft = None
            self.summary.set_label(tr("Verified participant via VPN", "Участник подтверждён через VPN"))
        elif status == "reconnecting":
            self.show_state(tr("Reconnecting…", "Восстановление связи…"), "network-transmit-receive-symbolic")
        else:
            self.show_state(tr("Connecting via VPN…", "Подключение через VPN…"), "network-transmit-receive-symbolic")
        return False

    def nearby_finished(self, stop, error):
        if self.nearby_stop is not stop:
            return False
        self.nearby_stop = None
        if error and not stop.is_set():
            self.show_error(error)
        self.end_connection()
        return False

    def open_code(self, *_):
        DirectProfile(self.window, self.profile, self.binary, use_code=True).present()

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
        self.review.set_sensitive(bool(self.profile.get_text()) and self.proc is None and not self.nearby_stop)
        self.summary_changed()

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
        details.append(self.profile_card(profile))
        expander.set_child(details)

    @staticmethod
    def profile_card(profile, *, approval=False):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12,
                       margin_start=14, margin_end=14)
        # A visual hyphen at a soft line break would look like part of an ID or address.
        attributes = Pango.AttrList()
        attributes.insert(Pango.attr_insert_hyphens_new(False))
        fields = [(tr("Exit ID", "ID выхода"), profile["exit_id"])]
        if len(profile["contact"]) == 1:
            pin, separator, endpoint = profile["contact"][0].partition("@-,")
            if separator and pin.lower() == profile["exit_id"].lower():
                fields.append((tr("TLS address", "Адрес TLS"), endpoint))
        if not approval:
            fields.append((tr("Assigned addresses", "Назначенные адреса"), "\n".join(profile["assigned"])))
        fields.append((tr("DNS servers", "DNS-серверы"), "\n".join(profile["dns"])))
        for title, value in fields:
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
        if not approval:
            counts = tr("Pinned contacts · {}    Invitation files · {}", "Контакты · {}    Файлы приглашений · {}")
            rows.append(Gtk.Label(label=counts.format(len(profile["contact"]), len(profile["invite"])),
                                  xalign=0, wrap=True, selectable=True))
        card.append(rows)
        return card

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.window = Adw.ApplicationWindow(application=self)
        self.window.set_title("Keystone")
        self.window.set_default_size(460, 458)
        self.window.connect("close-request", self.close_request)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(12)
        body.set_margin_bottom(20)
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar()
        layout.append(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=16, margin_bottom=22,
                       margin_start=24, margin_end=24)
        scroll.set_child(Adw.Clamp(child=main, maximum_size=500))
        layout.append(scroll)
        self.window.set_content(layout)
        self.symbol = Gtk.Image(pixel_size=56, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        main.append(self.symbol)
        self.headline = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, accessible_role=Gtk.AccessibleRole.STATUS)
        self.headline.add_css_class("title-1")
        main.append(self.headline)
        self.show_state(tr("Disconnected", "Не подключено"))
        self.summary = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, justify=Gtk.Justification.CENTER)
        main.append(self.summary)
        self.scope = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.scope.add_css_class("dim-label")
        main.append(self.scope)
        self.action = Gtk.Button(label=tr("Connect", "Подключиться"), margin_top=6)
        self.action.add_css_class("pill")
        self.action.add_css_class("suggested-action")
        self.action.connect("clicked", self.toggle)
        main.append(self.action)
        self.notice = Gtk.Label(wrap=True, visible=False, accessible_role=Gtk.AccessibleRole.ALERT)
        self.notice.add_css_class("error")
        main.append(self.notice)
        self.details = Gtk.Expander(label=tr("Connection details", "Сведения о подключении"), visible=False)
        self.label = Gtk.Label(xalign=0, wrap=True, selectable=True, margin_top=8)
        self.details.set_child(self.label)
        main.append(self.details)
        main.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, margin_top=8))
        self.settings = Gtk.Expander(label=tr("_Settings", "_Настройки"), use_underline=True)
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12)
        self.settings.set_child(options)
        main.append(self.settings)
        self.connection_mode = Gtk.DropDown.new_from_strings([
            tr("Participation", "Участие в сети"),
            tr("Keystone VPN for one app", "VPN Keystone для приложения"),
            tr("App via existing VPN", "Приложение через мой VPN")])
        self.connection_mode.set_selected(2 if self.provider_choice else
                                          (0 if self.prefer_nearby or not self.initial_profile else 1))
        connection_label = Gtk.Label(label=tr("Connection _type", "_Тип подключения"),
                                     use_underline=True, xalign=0)
        connection_label.set_mnemonic_widget(self.connection_mode)
        options.append(connection_label)
        options.append(self.connection_mode)
        self.require_vpn = Gtk.CheckButton(label=tr("Require VPN", "Требовать VPN"), active=self.vpn_required)
        self.require_vpn.set_tooltip_text(tr("Turning this off forgets saved VPN contacts.",
                                            "При отключении Keystone забудет сохранённые контакты VPN."))
        self.require_vpn.connect("toggled", self.require_changed)
        options.append(self.require_vpn)
        self.vpn_picker = Gtk.DropDown()
        self.vpn_picker.update_property([Gtk.AccessibleProperty.LABEL], [tr("VPN interface", "Интерфейс VPN")])
        self.refresh_tunnels()
        options.append(self.vpn_picker)
        self.local_options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.local_options.append(Gtk.Label(xalign=0, wrap=True, label=tr(
            "Nearby mode creates a local ID on first use. To keep an earlier ID, choose its private folder before "
            "connecting. No transit or internet exit is enabled.",
            "При первом подключении Keystone создаст локальный ID. Чтобы сохранить прежний ID, заранее выберите "
            "исходный каталог ключа. Транзит и интернет-выход выключены.")))
        self.local_folder = Gtk.Entry(placeholder_text=tr("Original key folder (optional)",
                                                         "Исходный каталог ключа (необязательно)"))
        self.local_options.append(self.local_folder)
        select_device = Gtk.Button(label=tr("Choose key folder…", "Выбрать каталог ключа…"))
        select_device.connect("clicked", self.choose_device)
        self.local_options.append(select_device)
        self.link_button = Gtk.Button(label=tr("Link two networks…", "Связать две сети…"))
        self.link_button.connect("clicked", self.edit_link)
        self.local_options.append(self.link_button)
        self.vpn_button = Gtk.Button(label=tr("VPN server settings…", "Настройки сервера VPN…"))
        self.vpn_button.connect("clicked", self.edit_vpn)
        self.local_options.append(self.vpn_button)
        options.append(self.local_options)
        self.exit_options = body
        options.append(self.exit_options)
        self.code_button = Gtk.Button(label=tr("Enter connection code…", "Ввести код подключения…"))
        self.code_button.connect("clicked", self.open_code)
        body.append(self.code_button)
        self.new_profile = Gtk.Button(label=tr("Configure manually…", "Настроить вручную…"))
        self.new_profile.connect("clicked", lambda *_: DirectProfile(self.window, self.profile, self.binary).present())
        body.append(self.new_profile)
        self.profile = Gtk.Entry(text=self.initial_profile, hexpand=True)
        self.command = Gtk.Entry(text=self.initial_command, hexpand=True)
        self.command.connect("changed", self.summary_changed)
        self.command.set_placeholder_text("firefox --no-remote -P keystone")
        command_row = Gtk.Box(spacing=8)
        self.app_button = Gtk.Button(label=tr("Choose app…", "Выбрать приложение…"), hexpand=True)
        self.app_button.connect("clicked", self.choose_application)
        command_row.append(self.app_button)
        self.web_button = Gtk.Button(label="GNOME Web", tooltip_text=tr(
            "Fill in the command for a separate GNOME Web session",
            "Подставить команду для отдельного сеанса GNOME Web"))
        self.web_button.set_visible(has_web())
        self.web_button.connect("clicked", lambda *_: self.select_application("gnome-web"))
        command_row.append(self.web_button)
        self.konsole_button = Gtk.Button(label="Konsole", tooltip_text=tr(
            "Open a separate terminal with Bash and a private session bus",
            "Открыть отдельный терминал с Bash и собственной шиной сеанса"))
        self.konsole_button.set_visible(has_konsole())
        self.konsole_button.connect("clicked", lambda *_: self.select_application(KONSOLE_PATH))
        command_row.append(self.konsole_button)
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
        field = Gtk.Label(label=tr("_Connection profile", "_Профиль подключения"), use_underline=True, xalign=0)
        field.set_mnemonic_widget(self.profile)
        body.append(field)
        body.append(row)
        body.append(self.review)
        self.knp_only = [self.code_button, self.new_profile, field, row, self.review]
        body.append(command_row)
        field = Gtk.Label(label=tr("_Application command", "_Команда приложения"), use_underline=True, xalign=0)
        field.set_mnemonic_widget(self.command)
        body.append(field)
        body.append(self.command)
        note = Gtk.Label(xalign=0, wrap=True, label=tr(
            "Choose a program that opens a new process. A window in an existing process stays outside Keystone. "
            "Manual commands are not saved.",
            "Выберите программу, которая откроется в новом процессе. Окно в старом процессе останется вне Keystone. "
            "Своя команда не сохраняется."))
        note.add_css_class("dim-label")
        body.append(note)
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
        self.knp_only.extend([mode_row, self.hint, pacing])
        self.connection_mode.connect("notify::selected", self.switch_scope)
        self.switch_scope()
        self.window.present()
        self.connect_once()

    def connect_once(self):
        # Consume the request before any dialog. Reactivation must never
        # toggle off a live session or retry a cancelled approval.
        if not self.connect_on_open:
            return
        self.connect_on_open = False
        if self.selection_error:
            self.settings.set_expanded(True)
            self.show_error(tr("Check the saved connection before connecting.",
                               "Проверьте сохранённое подключение в настройках."))
        elif not self.closing and self.proc is None and not self.nearby_stop:
            self.toggle(self.action)

    def choose_application(self, _button):
        dialog = Gtk.FileChooserNative.new(tr("Choose an executable", "Выберите исполняемый файл"), self.window,
                                           Gtk.FileChooserAction.OPEN, tr("Choose", "Выбрать"), tr("Cancel", "Отмена"))
        dialog.set_current_folder(Gio.File.new_for_path("/usr/bin"))

        def selected(d, result):
            file = d.get_file()
            if result == Gtk.ResponseType.ACCEPT and file and file.get_path():
                path = Path(file.get_path())
                if path.is_file() and os.access(path, os.X_OK):
                    self.select_application(str(path))
                else:
                    self.show_error(tr("Choose an executable file.", "Выберите исполняемый файл."))
            d.destroy()

        dialog.connect("response", selected)
        dialog.show()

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

    def show_error(self, message):
        self.notice.set_label(message)
        self.notice.set_visible(True)

    def confirm_exit(self, choice, settings):
        dialog = Adw.AlertDialog(heading=tr("Allow this exit?", "Разрешить этот выход?"), body=tr(
            "Check the full ID with the operator through a separate channel. Remember this exit and DNS for the app?",
            "Сверьте полный ID с оператором по отдельному каналу. Запомнить выход и DNS для приложения?"))
        if hasattr(dialog, "set_prefer_wide_layout"):
            dialog.set_prefer_wide_layout(True)
        dialog.set_extra_child(self.profile_card(settings, approval=True))
        dialog.add_response("cancel", tr("Cancel", "Отмена"))
        dialog.add_response("connect", tr("Connect", "Подключиться"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def respond(_dialog, response):
            if response == "connect" and self.proc is None:
                self.toggle(None, choice)

        dialog.connect("response", respond)
        dialog.present(self.window)

    def application_command(self):
        command = self.command.get_text()
        try:
            cmd = shlex.split(command)
            if (not cmd or not shutil.which(cmd[0]) or (command == GNOME_WEB and not has_web())
                    or (command == KONSOLE and not has_konsole())):
                raise ValueError()
            return cmd
        except ValueError:
            self.settings.set_expanded(True)
            self.show_error(tr("Choose a locally installed application in settings.",
                               "Выберите установленное приложение в настройках."))
            return None

    def save_provider(self, choice):
        if self.provider_choice == choice:
            return
        try:
            remember_choice(self.provider_path, choice, read_provider)
            self.provider_choice = choice
        except (OSError, ValueError, RecursionError):
            self.show_error(tr("Could not save your app choice.", "Не удалось запомнить выбор приложения."))

    def start_provider(self, cmd):
        if not shutil.which("pasta"):
            self.show_error(tr("This mode requires pasta from the passt package.",
                               "Для этого режима требуется утилита pasta из пакета passt."))
            return
        rd, wr = os.pipe()
        try:
            self.proc = subprocess.Popen([sys.executable, "-EsB", HERE / "vpn_application.py",
                                          "--vpn-interface", self.vpn_key, "--notify", str(wr), "--", *cmd],
                                         pass_fds=(wr,), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            os.close(rd)
            self.show_error(tr("Launcher could not start", "Ошибка запуска"))
            return
        finally:
            os.close(wr)

        def observe_provider(proc):
            with os.fdopen(rd, "rb") as stream:
                for event in stream:
                    GLib.idle_add(self.provider_state, proc, event.strip())
            proc.wait()
            GLib.idle_add(self.provider_state, proc, None)

        self.begin_connection()
        self.show_state(tr("Starting app…", "Запуск приложения…"), "network-transmit-receive-symbolic")
        threading.Thread(target=observe_provider, args=(self.proc,), daemon=True).start()

    def provider_state(self, proc, event):
        if self.proc is not proc:
            return False
        if event is None:
            self.proc = None
            if proc.returncode and not self.stopping:
                self.show_error(tr("Check the application, VPN routes and VPN DNS.",
                                   "Проверьте приложение, маршруты и DNS вашего VPN."))
            self.end_connection()
        elif not self.stopping and event in (b"4", b"6", b"46"):
            if self.command.get_text() == self.selected_command():
                self.save_provider({"application": self.selected_app})
            families = " + ".join("IPv" + value for value in event.decode())
            self.show_state(tr("App via VPN", "Приложение через VPN"), "network-vpn-symbolic")
            self.summary.set_label(self.vpn_key.partition("@")[0] + "  ·  " + families)
        elif not self.stopping:
            self.show_state(tr("VPN disconnected", "VPN отключён"))
            self.show_error(tr("Traffic stopped. Save your work and reopen the app after reconnecting.",
                               "Трафик остановлен. Сохраните работу и заново откройте приложение после подключения."))
        return False

    def toggle(self, _button, approved=None):
        if self.proc is not None or self.nearby_stop:
            self.stop()
            return
        self.notice.set_visible(False)
        if not self.check_vpn(self.vpn_key if approved else None):
            return
        if self.nearby():
            if self.vpn_key:
                try:
                    current = participant.registered_peer(nearby_state())
                except participant.IdentityError:
                    self.show_error(tr("Restore your device registration.", "Восстановите регистрацию устройства."))
                    return
                selected = self.vpn_draft or self.vpn_contact
                if selected is None and current is None:
                    # Persist the tunnel requirement before starting discovery.
                    # A failed attempt must not auto-start on LAN after a restart.
                    if not self.save_vpn(True, None):
                        return
                    self.start_nearby(None)
                    return
                if selected and current in {pin for pin, _, _ in participant.parse_contacts(selected)}:
                    self.vpn_replace = None
                elif not self.vpn_draft or current != self.vpn_replace:
                    self.show_error(tr("No trusted Keystone server available. Your VPN stays active.",
                               "Нет доверенного сервера Keystone. Ваш VPN остаётся включённым."))
                    return
            self.first_connection()
            return
        if self.provider_only():
            if cmd := self.application_command():
                self.start_provider(cmd)
            return
        if not self.profile.get_text():
            self.open_code()
            return
        if not Path(self.binary).is_file() or not os.access(self.binary, os.X_OK):
            self.show_error(tr("Check the Keystone installation.", "Проверьте установку Keystone."))
            return
        try:
            path = Path(self.profile.get_text()).expanduser().absolute()
            settings = app_profile.load(path)
        except (ValueError, OSError, RuntimeError):
            self.show_error(tr("Choose a valid private connection profile in settings.",
                               "Выберите в настройках корректный приватный профиль."))
            return
        if not app_profile.has_device_key(Path(settings["state_dir"])):
            self.show_error(tr(
                "Restore the original device key and its private permissions before launching.",
                "Восстановите исходный ключ устройства и доступ к нему только для владельца."))
            return
        cmd = self.application_command()
        if not cmd:
            return
        self.rate.update()
        rate = self.rate.get_value_as_int()
        if 0 < rate < 128:
            self.show_error(tr("Choose 0 or at least 128 kbit/s.", "Выберите 0 или не менее 128 кбит/с."))
            return
        app = self.selected_app if self.command.get_text() == self.selected_command() else ""
        digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
        choice = {"profile": str(path), "digest": digest, "application": app}
        if choice != self.choice and choice != approved:
            self.confirm_exit(choice, settings)
            return
        if self.vpn_key:
            try:
                vpn_underlay.require_contacts(self.vpn_key, settings["contact"])
            except vpn_underlay.Unavailable:
                self.show_error(tr("Your VPN must route every contact in this profile.",
                                   "К каждому контакту профиля нужен маршрут через VPN."))
                return
        if self.vpn_key and not self.save_vpn(True, self.vpn_contact):
            return
        vpn_args = ["--require-vpn", "--vpn-interface", self.vpn_key] if self.vpn_key else []
        # Hand off only the settings that were reviewed, even if the original file changes.
        try:
            self.snapshot = tempfile.TemporaryDirectory(prefix="keystone-launch-")
            frozen = Path(self.snapshot.name) / "profile.json"
            app_profile.save(frozen, settings)
        except (OSError, ValueError):
            self.clear_snapshot()
            self.show_error(tr("Could not prepare the private profile.", "Не удалось подготовить приватный профиль."))
            return
        rd, wr = os.pipe()
        try:
            self.proc = subprocess.Popen([sys.executable, "-EsB", HERE / "ip_client.py", "--profile", frozen,
                                          "--binary", self.binary, "--control-port", "0", "--worker-status-fd",
                                          str(wr), "--inner-kbit", str(rate), *vpn_args, "--", *cmd],
                                         pass_fds=(wr,), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            os.close(rd)
            self.clear_snapshot()
            self.show_error(tr("Launcher could not start", "Ошибка запуска"))
            return
        finally:
            os.close(wr)
        self.save_provider({})
        if choice != self.choice or self.prefer_nearby:
            self.persist_selection(choice, nearby=False)
        self.begin_connection()
        self.show_state(tr("Connecting…", "Подключение…"), "network-transmit-receive-symbolic")
        self.details.set_visible(True)
        self.label.set_label(tr("Starting application scope…", "Запуск защиты приложения…"))
        threading.Thread(target=observe, args=(self.proc, rd, self.update, lambda: self.preference),
                         daemon=True).start()

    def clear_snapshot(self):
        if self.snapshot:
            self.snapshot.cleanup()
            self.snapshot = None

    def persist_selection(self, choice, *, nearby):
        try:
            remember_choice(self.choice_path, dict(choice, nearby=nearby))
            self.choice = choice
            self.prefer_nearby = nearby
        except (OSError, ValueError, RecursionError):
            self.show_error(tr("Could not save your choice for next time.",
                               "Не удалось запомнить выбор для следующего запуска."))

    def begin_connection(self):
        self.settings.set_expanded(False)
        self.set_editable(False)
        self.action.set_label(tr("Disconnect", "Отключиться"))
        self.action.remove_css_class("suggested-action")
        self.action.add_css_class("destructive-action")

    def end_connection(self):
        self.stopping = False
        self.show_state(tr("Disconnected", "Не подключено"))
        self.action.set_label(tr("Open via VPN", "Открыть через VPN") if self.provider_only()
                              else tr("Connect", "Подключиться"))
        self.summary_changed()
        self.action.remove_css_class("destructive-action")
        self.action.add_css_class("suggested-action")
        self.action.set_sensitive(True)
        self.set_editable(True)
        if self.closing:
            self.window.destroy()

    def set_editable(self, editable):
        for widget in (self.profile, self.command, self.web_button, self.konsole_button, self.app_button, self.code_button,
                       self.choose_button, self.new_profile, self.rate, self.connection_mode, self.local_options,
                       self.require_vpn, self.vpn_picker):
            widget.set_sensitive(editable)
        self.profile_changed()

    def update(self, proc, status):
        if self.proc is not proc:
            return False
        if proc.poll() is not None:
            self.clear_snapshot()
            self.current_state = None
            self.details.set_visible(False)
            self.details.set_expanded(False)
            if not self.stopping and proc.returncode:
                self.show_error(tr("Launcher exited with code ", "Код завершения процесса ") + str(proc.returncode))
            self.proc = None
            self.end_connection()
        elif not self.stopping and self.vpn_key and not vpn_underlay.alive(self.vpn_key):
            self.current_state = None
            self.show_state(tr("VPN disconnected", "VPN отключён"))
            self.label.set_label(tr("The selected VPN is unavailable. App protection cannot be verified.",
                                    "Выбранный VPN недоступен. Защита приложения не подтверждена."))
        elif not self.stopping and not status:
            self.current_state = None
            self.show_state(tr("Waiting for status…", "Ожидание статуса…"), "network-transmit-receive-symbolic")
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
            if self.current_state == "Connected" and exit_state["identity_verified"] and exit_state["network_reachable"]:
                if exit_state["external"]["state"] == "observed":
                    self.show_state(tr("Connected", "Подключено"), "network-vpn-symbolic", verified=True)
                else:
                    self.show_state(tr("Exit verified, waiting for a reply", "Выход подтверждён, ждём ответа"),
                                    "network-transmit-receive-symbolic")
            elif self.current_state == "Connected":
                self.show_state(tr("Verifying exit…", "Проверка выхода…"), "network-transmit-receive-symbolic")
            else:
                self.show_state(fields[0])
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
        self.show_state(tr("Disconnecting…", "Отключение…"))
        self.label.set_label(tr("Stopping connection…", "Остановка подключения…"))
        if self.nearby_stop:
            self.nearby_stop.set()
        elif self.proc.poll() is None:
            self.proc.terminate()

    def close_request(self, _window):
        if self.proc is None and not self.nearby_stop:
            return False
        self.closing = True
        self.stop()
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connect", action="store_true", help="Request Connect once after opening the window")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--binary", type=Path,
                        default=Path(shutil.which("keystone-node") or HERE.parents[1] / "target/release/keystone-node"))
    args = parser.parse_args()
    client = Client(args.binary, args.profile, connect=args.connect)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(client.window.close) if client.get_active_window() else None)
    return client.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
