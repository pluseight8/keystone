"""Per-app language changes during a real VPN session on a fresh AOSP 35 emulator."""

import re

from emulator_endurance import process_sample
from emulator_nearby import check_secure_windows, require, wait


def notification_matches(report, package, title, status, channel):
    """Match one active service record. Ignore queued and historical notifications."""
    sections = re.split(r"(?m)^  Notification List:[ \t]*$", report)
    if len(sections) != 2:
        return False
    active = re.split(r"(?m)^  (?:[^ \t\n]|$)", sections[1], maxsplit=1)[0]
    records = re.split(r"(?m)^    NotificationRecord\(", active)[1:]
    found = []
    for record in records:
        header, _, body = record.partition("\n")
        if f" pkg={package} user=UserHandle{{0}} id=1 tag=null " in header:
            found.append((header, [line.strip() for line in body.splitlines()]))
    if len(found) != 1:
        return False
    header, lines = found[0]
    names = [line for line in lines if line.startswith("effectiveNotificationChannel=")]
    return (re.search(r"\bvis=PRIVATE\b", header) is not None
            and len(names) == 1
            and names[0].startswith("effectiveNotificationChannel=NotificationChannel{mId='keystone', mName="
                                    + channel + ",")
            and [line for line in lines if line.startswith("android.title=")] == [f"android.title=String ({title})"]
            and [line for line in lines if line.startswith("android.text=")] == [f"android.text=String ({status})"])


def session(guest, page_size):
    require(guest.notification_permission() is True, "Notification grant changed during language check")
    return vpn_session(guest, page_size)


def vpn_session(guest, page_size):
    require(guest.tunnel_routes() == (True, True), "VPN routes changed during session check")
    # The stock ADB shell can read addresses even where RTM_GETLINK is
    # denied. The address header carries the same kernel interface index.
    links = re.findall(r"(?m)^([1-9][0-9]*): tun[0-9]+:", guest.shell("ip", "addr", "show"))
    require(len(links) == 1, "Expected one active Android VPN interface")
    return links[0], process_sample(guest, page_size)[0]


class ExitNotices:
    """Observe only the current private notification while the probe owns the screen."""

    def __init__(self, guest):
        self.pages = int(guest.shell("getconf", "PAGESIZE"))
        require(self.pages in (4096, 16384, 65536), "Unexpected Android kernel units")
        self.original = session(guest, self.pages)

    def check(self, guest, stage):
        from emulator_tile import resumed
        require(stage in ("active", "gateway-down", "recovered"), "Unexpected notification stage")
        if stage == "gateway-down":
            title, text = guest.label, "Recovering · internet traffic blocked"
        else:
            title, text = guest.label + " · internet via exit", "Authenticated internet exit"

        def boundary():
            require(session(guest, self.pages) == self.original, "VPN changed during notification check")
            require(resumed(guest.shell("dumpsys", "activity", "activities")),
                    "Probe Activity lost the foreground during notification check")

        boundary()
        wait(lambda: notification_matches(guest.shell("dumpsys", "notification", "--noredact",
                                                      "--package", guest.app), guest.app, title, text,
                                         guest.label + " tunnel"),
             "Background VPN notification did not match " + stage, 30)
        boundary()
        print("KNP:notice:" + stage, flush=True)


def check_languages(guest, identity, *, review=None):
    page_size = int(guest.shell("getconf", "PAGESIZE"))
    require(page_size in (4096, 16384, 65536), "Unexpected Android kernel units")
    original = session(guest, page_size)

    def verify(locale):
        if locale == "ru-RU":
            button, state = "Отключиться", "Выход подтверждён"
            channel, title = "Туннель " + guest.label, guest.label + " · интернет через выход"
        else:
            button, state = "Disconnect", "Authenticated internet exit"
            channel, title = guest.label + " tunnel", guest.label + " · internet via exit"

        def visible():
            nodes = [n for n in guest.nodes() if n.get("package") == guest.app]
            return (any(n.get("text") == state for n in nodes)
                    and any(n.get("text") == button and n.get("enabled") == "true"
                            and n.get("clickable") == "true" for n in nodes))

        wait(visible, "Localized VPN status did not become visible")
        check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=False)
        print("KNP:phase:language-notification", flush=True)
        # Never write the notification dump to logs or evidence.
        wait(lambda: notification_matches(guest.shell("dumpsys", "notification", "--noredact",
                                                      "--package", guest.app), guest.app, title, state, channel),
             "Localized service notification did not match", 30)
        require(session(guest, page_size) == original, "VPN session restarted during language check")

    print("KNP:phase:language-ui", flush=True)
    guest.start_app()
    if any(n.get("package") == guest.app and n.get("text") == "Done" for n in guest.nodes()):
        guest.click("Done", package=guest.app)
    verify("en-US")
    for tag in ("ru-RU", "en-US"):
        print("KNP:phase:language-switch", flush=True)
        guest.shell("cmd", "locale", "set-app-locales", guest.app, "--user", "0", "--locales", tag)
        result = guest.shell("cmd", "locale", "get-app-locales", guest.app, "--user", "0").strip()
        require(result == f"Locales for {guest.app} for user 0 are [{tag}]", "Android app locale did not change")
        print("KNP:phase:language-ui", flush=True)
        verify(tag)
        if tag == "ru-RU" and review is not None:
            from emulator_profile import profile_check
            from emulator_protection import check_dns_help
            profile_check(guest, review, "ru")
            check_dns_help(guest, russian=True)
    print("KNP:phase:language-session", flush=True)
    require(guest.device_id() == identity, "Android identity changed during language check")
    guest.click("Done", package=guest.app)
    guest.ready()
    require(session(guest, page_size) == original, "VPN session restarted during language check")
    print("KNP:languages:en-ru-en", flush=True)
