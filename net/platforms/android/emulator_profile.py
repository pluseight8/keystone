# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Review the active profile independently of editable drafts and stored preferences."""

import ipaddress

from emulator_language import vpn_session
from emulator_nearby import check_secure_windows, require, wait
from emulator_protection import dns_notice


def matches_backup_review(tree, package, api, pin, port, resolvers):
    messages = [node.get("text", "") for node in tree if node.get("package") == package
                and node.get("resource-id") == "android:id/message"]
    if len(messages) != 1:
        return False
    lines = messages[0].splitlines()
    expected = [
        dns_notice(api, version=54), "",
        "Check the exit NodeId independently with its operator.", pin, "", "TLS  10.0.2.2:1", "",
        "Keystone can switch to these saved contacts automatically. Check each NodeId and TLS address.", "",
        "Backup contact 1", pin, f"TLS  10.0.2.2:{port}",
    ]
    tail = ["", "While connected, internet traffic and system DNS use this exit. "
            "Its operator can read unencrypted traffic."]
    index = len(expected)
    return (lines[:index] == expected and lines[index + 2:] == tail
            and address_mismatch(lines[index], lines[index + 1], resolvers) is None)


def check_backup_review(guest, fixture):
    """Require the exact fallback before approving this fresh test exit."""
    api = int(guest.shell("getprop", "ro.build.version.sdk"))
    wait(lambda: matches_backup_review(guest.nodes(), guest.app, api, fixture.pin, fixture.protected_port,
                                       fixture.profile_resolvers),
         "Android exit review did not match the saved backup contact", 20)
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
    print("KNP:backup-review:verified", flush=True)


def profile_mismatch(message, pin, port, russian, *, resolvers, backup=False, offline=False):
    """Return only a fixed category. Never log profile values or Android UI text."""
    lines = message.splitlines()
    if offline:
        contact = "Контакт TLS не подтверждён" if russian else "TLS contact unconfirmed"
    elif backup:
        contact = "Подтверждённый контакт TLS · Резервный 1" if russian else "Verified TLS contact · Backup 1"
    else:
        contact = "Подтверждённый контакт TLS · Основной" if russian else "Verified TLS contact · Primary"
    route = "адрес и основной маршрут совпадают" if russian else "address and default route match"
    expected = [
        contact, "Android VPN", f"IPv4 · {route}", f"IPv6 · {route}",
        "DNS · список серверов совпадает" if russian else "DNS · server list matches", "",
        ("Параметры текущего сеанса VPN. Состояние подключения показано на главном экране." if russian else
         "Configured for this VPN session. Check the main screen for connection status."),
        "", "NodeId выхода" if russian else "Exit NodeId", pin, "",
        "Основной адрес TLS" if russian else "Primary TLS address", f"10.0.2.2:{1 if backup else port}", "",
    ]
    if backup:
        expected.extend(["Резервный контакт 1" if russian else "Backup contact 1", pin,
                         f"TLS  10.0.2.2:{port}", ""])
    index = len(expected)
    tail = ["", "Сохранённый режим · Обычный" if russian else "Saved mode · Normal"]
    for i, field in enumerate(("contact", "vpn", "ipv4-route", "ipv6-route", "dns-servers")):
        if len(lines) <= i or lines[i] != expected[i]:
            return field
    if len(lines) > 5 and lines[5] in ("Android reports Private DNS. The resolver may differ.",
                                      "В Android включён частный DNS. Запросы могут идти к другому серверу."):
        return "private-dns"
    if lines[:index] != expected or lines[index + 2:] != tail:
        return "details"
    return address_mismatch(lines[index], lines[index + 1], resolvers)


def address_mismatch(assigned, dns, resolvers):
    # Compare the ordered list from this connection's input, independently
    # of the live server-list status above. Android can expand IPv6 zeros.
    label = "DNS  "
    if not dns.startswith(label):
        return "profile-dns"
    try:
        actual = tuple(map(ipaddress.ip_address, dns[len(label):].split(", ")))
    except ValueError:
        return "profile-dns"
    if actual != tuple(map(ipaddress.ip_address, resolvers)):
        return "profile-dns"
    prefix = "IP  10.77.0.2, "
    try:
        if assigned.startswith(prefix) and (
                ipaddress.ip_address(assigned[len(prefix):]) == ipaddress.ip_address("fd42:77::2")):
            return None
    except ValueError:
        pass
    return "addresses"


def matches_profile(message, pin, port, russian, *, resolvers, backup=False, offline=False):
    return profile_mismatch(message, pin, port, russian, resolvers=resolvers, backup=backup, offline=offline) is None


def matches_route_report(tree, package, russian):
    """Require the exit status and independent Android route report on the same main screen."""
    own = [node for node in tree if node.get("package") == package]
    if any(n.get("class") == "android.widget.EditText" for n in own):
        return False
    text = [node.get("text", "") for node in own]
    title = "Выход подтверждён" if russian else "Authenticated internet exit"
    report = ("VPN в Android · IPv4, IPv6 и DNS совпадают с профилем." if russian
              else "Android VPN · IPv4, IPv6 and DNS match the profile.")
    return text.count(title) == 1 and sum(row.partition("\n")[0] == report for row in text) == 1


def profile_check(guest, fixture, stage):
    require(stage in ("ru", "en", "retry", "backup-outage", "backup-restored"), "Unexpected Android profile stage")
    backup = stage.startswith("backup-")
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
    wait(lambda: matches_route_report(guest.nodes(), guest.app, russian),
         "Missing Android route confirmation on the main screen", 25)
    print("KNP:route-report:" + stage, flush=True)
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

    mismatch = "dialog"

    def approved(offline=False):
        nonlocal mismatch
        nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
        messages = [n.get("text", "") for n in nodes if n.get("resource-id") == "android:id/message"]
        mismatch = "dialog"
        if len(messages) == 1 and any(n.get("resource-id") == "android:id/button1" for n in nodes):
            mismatch = profile_mismatch(messages[0], fixture.pin, fixture.protected_port, russian,
                                        resolvers=fixture.profile_resolvers, backup=backup, offline=offline)
        return mismatch is None

    error = "Android session profile did not match the active exit"
    try:
        wait(approved, error, 20)
    except TimeoutError as exc:
        if str(exc) != error:
            raise
        raise TimeoutError(f"{error} ({mismatch})") from None
    check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
    if stage == "backup-outage":
        print("KNP:session-profile:backup-connected", flush=True)
        fixture.stop(fixture.node)
        # Keep this same dialog open. A newly opened dialog could conceal
        # an old success indicator left behind on the existing screen.
        wait(lambda: approved(offline=True), "Android kept a stale verified contact during gateway loss", 45)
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


def disconnect_dialog(tree, package):
    """Accept only the protected English review with its two distinct actions."""
    own = [n for n in tree if n.get("package") == package]
    expected = ("Apps and DNS queries may immediately use the network outside Keystone. "
                "Pause sensitive transfers first.")
    if [n.get("text") for n in own if n.get("resource-id") == "android:id/message"] != [expected]:
        return False
    if sum(n.get("text") == "Disconnect internet VPN?" for n in own) != 1:
        return False
    buttons = {}
    for key, label in (("button1", "disconnect vpn"), ("button2", "cancel")):
        matches = [n for n in own if n.get("resource-id") == "android:id/" + key]
        if (len(matches) != 1 or matches[0].get("enabled") != "true" or
                matches[0].get("text", "").casefold() != label):
            return False
        buttons[key] = matches[0]
    return buttons


def disconnect_exit(guest, version, *, review):
    if version < 59:
        require(not review, "Missing Android disconnect review")
        guest.click("Disconnect", package=guest.app)
        return

    def open_dialog():
        guest.click("Disconnect", package=guest.app)
        wait(lambda: disconnect_dialog(guest.nodes(), guest.app), "Missing Android disconnect warning", 15)
        check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
        buttons = disconnect_dialog(guest.nodes(), guest.app)
        require(buttons, "Android disconnect warning changed")
        return buttons

    if review:
        size = int(guest.shell("getconf", "PAGESIZE"))
        original = vpn_session(guest, size)
        guest.tap(open_dialog()["button2"])
        wait(lambda: any(n.get("package") == guest.app and n.get("text") == "Disconnect"
                         and n.get("enabled") == "true" for n in guest.nodes()),
             "Android disconnect cancellation did not return to the active session", 15)
        require(vpn_session(guest, size) == original, "Android disconnect cancellation changed the session")
        print("KNP:disconnect-review:cancelled", flush=True)
    confirm = open_dialog()["button1"]
    if review:
        require(vpn_session(guest, size) == original, "Android VPN changed during disconnect review")
    guest.tap(confirm)
    if review:
        print("KNP:disconnect-review:confirmed", flush=True)


def approval_dialog(tree, package, api, pin, port, resolvers, *, reconnect=False):
    """Inspect the selection locally. Only the result may leave the emulator controller."""
    messages = [node.get("text", "") for node in tree if node.get("package") == package
                and node.get("resource-id") == "android:id/message"]
    if len(messages) != 1:
        return False
    lines = messages[0].splitlines()
    tls = f"TLS  10.0.2.2:{port}"
    if not reconnect:
        return lines == [
            "NodeId", pin, "", tls, "",
            "Keystone will ask again before connecting. Always-on cannot reconnect until you approve an exit. "
            "Android may continue blocking connections. Your key, contacts and profiles will stay on this device."]
    prefix = [dns_notice(api, version=56), "", "Check the exit NodeId independently with its operator.",
              pin, "", tls]
    tail = ["", "While connected, internet traffic and system DNS use this exit. "
            "Its operator can read unencrypted traffic."]
    return (lines[:len(prefix)] == prefix and lines[len(prefix) + 2:] == tail
            and address_mismatch(lines[len(prefix)], lines[len(prefix) + 1], resolvers) is None)


def check_exit_approval(guest, fixture, identity):
    """After manual disconnect on a disposable guest, cancel, revoke and retry in a new process."""
    print("KNP:phase:exit-approval", flush=True)
    api = int(guest.shell("getprop", "ro.build.version.sdk"))

    def check_dialog(*, reconnect=False):
        wait(lambda: approval_dialog(guest.nodes(), guest.app, api, fixture.pin, fixture.protected_port,
                                     fixture.profile_resolvers, reconnect=reconnect),
             "Android did not display the expected saved exit for approval", 20)
        check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
        guest.tunnel(False)

    def select_revoke():
        own = [n for n in guest.nodes() if n.get("package") == guest.app]
        choices = [n for n in own if n.get("text") == "Revoke exit approval" and n.get("enabled") == "true"]
        require(len(choices) <= 1, "Ambiguous Android exit approval button")
        if choices:
            guest.tap(choices[0])
            return True
        if any(n.get("class") == "android.widget.ScrollView" and n.get("scrollable") == "true" for n in own):
            guest.swipe()
        return False

    guest.tunnel(False)
    guest.click("Settings", package=guest.app)
    wait(select_revoke, "Missing Android exit approval button", 30)
    check_dialog()
    guest.click("Cancel", package=guest.app)
    wait(select_revoke, "Cancellation removed Android exit approval", 30)
    check_dialog()
    print("KNP:exit-approval:cancelled", flush=True)
    guest.click("Revoke", package=guest.app)
    text = "Exit approval revoked. Review the exit before connecting again."
    wait(lambda: any(n.get("package") == guest.app and n.get("text") == text for n in guest.nodes()),
         "Android did not confirm exit approval removal", 20)
    guest.click("OK", package=guest.app)
    guest.tunnel(False)
    print("KNP:exit-approval:revoked", flush=True)

    # The previous process's in-memory preferences are insufficient evidence.
    old = guest.shell("pidof", guest.app).strip()
    guest.shell("am", "force-stop", guest.app)
    guest.start_app()
    current = guest.shell("pidof", guest.app).strip()
    require(old.isdecimal() and current.isdecimal() and old != current, "Expected a new Android exit process")
    require(guest.device_id() == identity, "Android device identity changed after exit approval removal")
    guest.click("Done", package=guest.app)
    guest.tunnel(False)
    print("KNP:exit-approval:reopened", flush=True)
    guest.click("Connect", package=guest.app)
    check_dialog(reconnect=True)
    guest.click("Cancel", package=guest.app)
    wait(lambda: any(n.get("package") == guest.app and n.get("text") == "Connect"
                     and n.get("enabled") == "true" for n in guest.nodes()),
         "Android did not return to the disconnected state after review", 20)
    guest.tunnel(False)
    print("KNP:exit-approval:review-required", flush=True)
