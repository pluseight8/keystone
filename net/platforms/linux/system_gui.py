#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Unprivileged console for services provisioned in a dedicated Linux VM."""

import os
import subprocess
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

WORKER = "keystone-system-client.service"
GUARD = "keystone-system-guard.service"
LOCKDOWN = "keystone-system-lockdown.service"
RESTORE = "keystone-system-restore.service"


def tr(en, ru):
    return (
        ru if any(lang.startswith("ru") for lang in GLib.get_language_names()) else en
    )


class Console(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.keystone.Network.System")
        self.busy = False
        self.states = ()
        self.dialog = None

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="Keystone · VM")
        self.window.set_default_size(420, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_start(24)
        box.set_margin_end(24)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        self.window.set_child(box)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.add_css_class("heading")
        box.append(self.status)
        box.append(
            Gtk.Label(
                xalign=0,
                wrap=True,
                label=tr(
                    "Service state only. Verify the exit before relying on this VM’s connection.",
                    "Здесь показано состояние служб. Перед использованием сети виртуальной машины проверьте выход.",
                ),
            )
        )
        self.notice = Gtk.Label(xalign=0, wrap=True)
        self.notice.add_css_class("error")
        box.append(self.notice)
        self.start = Gtk.Button(label=tr("Start connection", "Запустить подключение"))
        self.pause = Gtk.Button(
            label=tr(
                "Stop worker and keep filter",
                "Остановить подключение и сохранить фильтр",
            )
        )
        self.restore = Gtk.Button(
            label=tr("Restore previous network…", "Вернуть прежнюю сеть…")
        )
        self.refresh = Gtk.Button(label=tr("Refresh status", "Обновить состояние"))
        self.start.add_css_class("suggested-action")
        self.start.connect("clicked", lambda _: self.invoke("start", WORKER))
        self.pause.connect("clicked", lambda _: self.invoke("stop", WORKER))
        self.restore.connect("clicked", self.confirm_restore)
        self.refresh.connect(
            "clicked", lambda _: self.invoke("is-active", WORKER, GUARD, LOCKDOWN)
        )
        self.buttons = (self.start, self.pause, self.restore, self.refresh)
        for button in self.buttons:
            box.append(button)
        self.window.present()
        self.refresh.emit("clicked")

    def confirm_restore(self, _button):
        self.dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            text=tr(
                "Release protection for this VM?",
                "Отключить защиту виртуальной машины?",
            ),
        )
        self.dialog.set_property(
            "secondary-text",
            tr(
                "Applications may access the network directly. Enabled boot services can run again after restart.",
                "Приложения смогут обращаться к сети напрямую. При перезагрузке включённые службы запустятся снова.",
            ),
        )
        self.dialog.add_button(tr("Cancel", "Отмена"), Gtk.ResponseType.CANCEL)
        self.dialog.add_button(
            tr("Release protection", "Отключить защиту"), Gtk.ResponseType.ACCEPT
        )
        self.dialog.set_default_response(Gtk.ResponseType.CANCEL)
        self.dialog.connect("response", self.restore_response)
        self.dialog.present()

    def restore_response(self, dialog, response):
        dialog.destroy()
        self.dialog = None
        if response == Gtk.ResponseType.ACCEPT:
            self.invoke("start", RESTORE)

    def invoke(self, verb, *units):
        if self.busy:
            return
        self.busy = True
        if verb != "is-active":
            self.notice.set_text("")
        for button in self.buttons:
            button.set_sensitive(False)
        self.status.set_text(
            tr("Contacting system services…", "Обращение к системным службам…")
        )
        try:
            proc = Gio.Subprocess.new(
                ["/usr/bin/systemctl", "--system", "--no-pager", verb, *units],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE,
            )
            proc.communicate_utf8_async(None, None, self.finished, verb)
        except GLib.Error:
            self.show_states(())

    def finished(self, proc, result, verb):
        try:
            _, output, _ = proc.communicate_utf8_finish(result)
        except GLib.Error:
            self.show_states(())
            return
        if verb == "is-active":
            self.show_states(tuple(output.splitlines()))
            return
        if not proc.get_successful():
            self.notice.set_text(
                tr(
                    "Action failed. Check administrator authorization and the service journal.",
                    "Операция не выполнена. Проверьте права администратора и журнал службы.",
                )
            )
        self.busy = False
        self.invoke("is-active", WORKER, GUARD, LOCKDOWN)

    def show_states(self, states):
        self.states = states
        self.busy = False
        for button in self.buttons:
            button.set_sensitive(True)
        labels = {
            ("active", "active", "active"): tr(
                "Worker and guard services active",
                "Службы подключения и защиты активны",
            ),
            ("inactive", "active", "active"): tr(
                "Worker stopped · guard services active",
                "Подключение остановлено · службы защиты активны",
            ),
            ("inactive", "inactive", "inactive"): tr(
                "Services stopped · filters may remain",
                "Службы остановлены · фильтры могут сохраняться",
            ),
        }
        self.status.set_text(
            labels.get(
                states,
                tr(
                    "Check VM service health and configuration",
                    "Проверьте состояние и настройки служб виртуальной машины",
                ),
            )
        )


def check_environment():
    if os.geteuid() == 0:
        raise SystemExit("Run the console as an ordinary desktop user")
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True)


if __name__ == "__main__":
    check_environment()
    sys.exit(Console().run(sys.argv))
