# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare the internet VPN's protection indicator with Android on a fresh AOSP guest."""

from emulator_nearby import check_secure_windows, require, wait


LABELS = {
    "off": "Block without VPN · off",
    "always": "Always-on · blocking off",
    "blocked": "Block without VPN · on",
    "reboot": "Block without VPN · on",
}
UNKNOWN = "Check blocking without VPN"


def agrees_with_android(guest, state):
    package = guest.shell("settings", "get", "secure", "always_on_vpn_app").strip()
    blocked = guest.shell("settings", "get", "secure", "always_on_vpn_lockdown").strip()
    if state == "off":
        return package == "null" and blocked in ("null", "0")
    if state not in ("always", "blocked", "reboot"):
        return False
    return package == guest.app and (blocked in ("0", "null") if state == "always" else blocked == "1")


def state_button(tree, package, state):
    buttons = [n for n in tree if n.get("package") == package and n.get("class") == "android.widget.Button"]
    policy = [n for n in buttons if n.get("text") in (*LABELS.values(), UNKNOWN)]
    stop = [n for n in buttons if n.get("text") == "Disconnect"]
    if (len(policy) != 1 or policy[0].get("text") != LABELS[state] or policy[0].get("enabled") != "true"
            or policy[0].get("clickable") != "true" or len(stop) != 1
            or stop[0].get("enabled") != ("true" if state == "off" else "false")):
        return None
    return policy[0]


def check_protection(guest, state):
    """Read system settings on both sides of the actual Activity observation."""
    print(f"KNP:phase:protection-{state}", flush=True)
    require(guest.shell("getprop", "ro.kernel.qemu").strip() == "1"
            and guest.shell("am", "get-current-user").strip() == "0", "Expected the disposable Android user")
    wait(lambda: agrees_with_android(guest, state), "Unexpected system VPN protection state", 20)
    guest.tunnel(True)
    guest.start_app(return_from_settings=state in ("always", "blocked"))
    wait(lambda: any(n.get("package") == guest.app and n.get("text") in ("Settings", "Done")
                     for n in guest.nodes()), "Missing VPN protection screen", 20)
    if any(n.get("package") == guest.app and n.get("text") == "Done" for n in guest.nodes()):
        guest.click("Done", package=guest.app)

    def visible():
        tree = guest.nodes()
        if state_button(tree, guest.app, state) is not None:
            return True
        if any(n.get("package") == guest.app and n.get("class") == "android.widget.ScrollView"
               and n.get("scrollable") == "true" for n in tree):
            guest.swipe()
        return False

    wait(visible, "Android VPN protection indicator did not follow system policy", 25)
    require(agrees_with_android(guest, state), "Android policy changed during the protection check")
    if state == "off":
        guest.click(LABELS[state], package=guest.app)
        wait(lambda: any(n.get("package") == guest.app and n.get("text") == "If the VPN stops"
                         for n in guest.nodes()), "Missing VPN blocking explanation", 12)
        check_secure_windows(guest.shell("dumpsys", "window", "windows"), guest.app, dialog=True)
        guest.click("Android VPN settings", package=guest.app)
        wait(lambda: any(n.get("package") == "com.android.settings" and
                         guest.label in (n.get("text"), n.get("content-desc")) for n in guest.nodes()),
             "The VPN settings shortcut did not show the expected application", 20)
        require(agrees_with_android(guest, state), "Opening VPN settings changed system policy")
    guest.tunnel(True)
    print(f"KNP:protection:{state}", flush=True)
