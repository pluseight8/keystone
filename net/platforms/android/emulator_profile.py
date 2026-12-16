# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Review the active profile independently of editable drafts and stored preferences."""

import ipaddress

from emulator_language import vpn_session
from emulator_nearby import check_secure_windows, require, wait


def matches_profile(message, pin, port, russian):
    """Exact direct-exit profile in the private guest. Never log the dialog."""
    lines = message.splitlines()
    expected = [
        ("Параметры текущего сеанса VPN. Состояние подключения показано на главном экране." if russian else
         "Configured for this VPN session. Check the main screen for connection status."),
        "", "NodeId выхода" if russian else "Exit NodeId", pin, "",
        "Основной адрес TLS" if russian else "Primary TLS address", f"10.0.2.2:{port}", "",
        "", "DNS  11.77.0.10", "", "Сохранённый режим · Обычный" if russian else "Saved mode · Normal",
    ]
    if len(lines) != len(expected) or lines[:8] != expected[:8] or lines[9:] != expected[9:]:
        return False
    prefix = "IP  10.77.0.2, "
    try:
        return lines[8].startswith(prefix) and (
            ipaddress.ip_address(lines[8][len(prefix):]) == ipaddress.ip_address("fd42:77::2"))
    except ValueError:
        return False


def profile_check(guest, fixture, stage):
    require(stage in ("ru", "en", "retry"), "Unexpected Android profile stage")
    print("KNP:phase:profile-view-" + stage, flush=True)
    size = int(guest.shell("getconf", "PAGESIZE"))
    require(size in (4096, 16384, 65536), "Unexpected Android kernel units")
    one = vpn_session(guest, size)
    russian = stage == "ru"
    settings, done, label = (("Настройки", "Готово", "Профиль сеанса VPN") if russian else
                             ("Settings", "Done", "VPN session profile"))
    guest.start_app()
    if any(n.get("package") == guest.app and n.get("text") == done for n in guest.nodes()):
        guest.click(done, package=guest.app)
    guest.click(settings, package=guest.app)

    def visible():
        nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
        require(not any(n.get("class") in ("android.widget.EditText", "android.widget.Spinner",
                                            "android.widget.CheckBox") for n in nodes),
                "Editable draft visible during VPN session")
        if any(n.get("text") == label and n.get("enabled") == "true" for n in nodes):
            return True
        if any(n.get("class") == "android.widget.ScrollView" and n.get("scrollable") == "true" for n in nodes):
            guest.swipe()
        return False

    wait(visible, "Missing Android session profile", 25)
    guest.click(label, package=guest.app)

    def approved():
        nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
        messages = [n.get("text", "") for n in nodes if n.get("resource-id") == "android:id/message"]
        return (len(messages) == 1
                and matches_profile(messages[0], fixture.pin, fixture.protected_port, russian)
                and any(n.get("resource-id") == "android:id/button1" for n in nodes))

    wait(approved, "Android session profile did not match the active exit", 20)
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
    guest.shell("input", "keyevent", "KEYCODE_BACK")
    guest.click(done, package=guest.app)
    require(vpn_session(guest, size) == one, "VPN restarted during profile review")
    print("KNP:session-profile:" + stage, flush=True)


def stopped_check(guest):
    print("KNP:phase:profile-view-stopped", flush=True)
    guest.tunnel(False)
    guest.start_app()
    guest.open_form()

    def editable():
        nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
        require(not any(n.get("text") == "VPN session profile" for n in nodes),
                "Android exposed the previous VPN profile after disconnect")
        if any(n.get("class") == "android.widget.EditText" and n.get("enabled") == "true" for n in nodes):
            return True
        if any(n.get("class") == "android.widget.ScrollView" and n.get("scrollable") == "true" for n in nodes):
            guest.swipe()
        return False

    wait(editable, "Profile editor did not return after disconnect", 30)
    guest.click("Done", package=guest.app)
    guest.tunnel(False)
    print("KNP:session-profile:stopped", flush=True)
