#!/usr/bin/env python3
"""Check the Russian Nearby home screen on a fresh isolated AOSP 35 emulator."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_nearby import check_layout_protection, fresh_nodes

APP = "org.keystone.net"
STOPPED = "Не подключено"
SEARCH = "Поиск участников…"
CONNECT = "Подключиться"
DISCONNECT = "Отключиться"
SCOPE = "Участники этой сети увидят ваш публичный ID. Подключение к интернету не изменится."
FOREGROUND = "При сворачивании приложения связь прервётся."
HOST = "Ваша сеть активна"
JOINED = "Сети объединены"
HOST_DISCLOSURE = ("Устройство создаст свою сеть. Участники Keystone в этой локальной сети увидят ваш "
                   "публичный ID и смогут подключаться автоматически. Интернет не изменится.")
HOST_SCOPE = ("Прямых соседей · {count}\nУчастники рядом подключаются автоматически. "
              "Чужой трафик не пересылается. При сворачивании сеть отключится.")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def bounds(node):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
    require(match, "element has no screen bounds")
    left, top, right, bottom = map(int, match.groups())
    require(left < right and top < bottom, "element has empty bounds")
    return left, top, right, bottom


def set_russian(shell):
    shell("cmd", "locale", "set-app-locales", APP, "--user", "0", "--locales", "ru-RU")
    require("ru-RU" in shell("cmd", "locale", "get-app-locales", APP, "--user", "0"), "ru-RU not applied")


def check_layout(nodes, version, neighbors=None):
    """Check a single UI snapshot. None is stopped, zero is a running host."""
    active = neighbors is not None
    title, action = (SEARCH, DISCONNECT) if active else (STOPPED, CONNECT)
    if version >= 21:
        if active:
            title = JOINED if neighbors else HOST
        summary = HOST_SCOPE.format(count=neighbors) if active else HOST_DISCLOSURE
        if version >= 61 and not active:
            summary = "В локальной сети видны IP и новый ID сеанса. Участники Keystone подключаются автоматически. Интернет не изменится."
    else:
        summary = SCOPE + ("\n" + FOREGROUND if active else "")
    expected = ["Keystone", "Настройки", title, summary, action]
    texts = [n.get("text") for n in nodes if n.get("text")]
    require(sorted(texts) == sorted(expected), "unexpected labels or state, expected " + title)
    require(not any(n.get("class") in ("android.widget.EditText", "android.widget.Spinner",
                                       "android.widget.CheckBox") for n in nodes), "profile controls visible")
    for node in nodes:
        if node.get("text"):
            bounds(node)
    button = next(n for n in nodes if n.get("text") == action)
    scroller = next(n for n in nodes if n.get("class") == "android.widget.ScrollView")
    x1, y1, x2, y2 = bounds(button)
    left, _, right, bottom = bounds(scroller)
    require(button.get("class") == "android.widget.Button" and button.get("clickable") == "true"
            and button.get("enabled") == "true" and button not in scroller.iter()
            and left <= x1 < x2 <= right and bottom <= y1, "main action unavailable or outside footer")
    print(title, "·", action, "· expected labels and compact layout", flush=True)
    return str((x1 + x2) // 2), str((y1 + y2) // 2)


def main():
    from idle_counters import require_isolation

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-port", type=int, default=5037)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--layout-shot", type=Path, help="new PNG files for a disposable guest running code 34 or older")
    args = parser.parse_args()
    require_isolation()
    require(re.fullmatch(r"emulator-[0-9]+", args.serial), "use a disposable emulator")
    adb = ["adb", "-P", str(args.adb_port), "-s", args.serial]

    def run(*cmd):
        return subprocess.check_output(adb + list(cmd), text=True, encoding="utf-8", timeout=20)

    def shell(*cmd):
        return run("shell", *cmd).strip()

    def screen(active=False):
        xml = "/data/local/tmp/keystone-russian.xml"
        deadline = time.monotonic() + 12
        while True:
            nodes = [n for n in fresh_nodes(shell, xml) if n.get("package") == APP]
            if not (active and version >= 21 and time.monotonic() < deadline and
                    any(n.get("text") == "Запуск вашей сети…" for n in nodes)):
                break
            time.sleep(.5)
        tap = check_layout(nodes, version, 0 if active else None)
        check_layout_protection(shell, APP, version, args.layout_shot)
        print("Visible bounds:", [bounds(n) for n in nodes if n.get("text")], flush=True)
        if active and args.layout_shot:
            active_png = args.layout_shot.with_suffix(".search.png")
            if not active_png.exists():
                with active_png.open("xb") as target:
                    subprocess.run(adb + ["exec-out", "screencap", "-p"], stdout=target, timeout=8, check=True)
        return tap

    def routes():
        return {family: sorted(re.sub(r"expires [0-9.]+sec", "expires", line)
                               for line in shell("ip", family, "route", "show", "table", "all").splitlines())
                for family in ("-4", "-6")}

    def check_network():
        require_isolation()
        current = routes()
        for family in baseline:
            delta = set(current[family]) ^ set(baseline[family])
            if delta:
                devices = {m[1] for line in delta if (m := re.search(r"\bdev (\w+)", line))}
                print(f"{family} changed routes: {len(delta)}, interfaces: {sorted(devices)}", flush=True)
        require(current == baseline, "guest routes changed")
        require("KeystoneVpnService" not in shell("dumpsys", "activity", "services", APP), "VPN service active")
        require("stage=dial" not in run("logcat", "-d", "-s", "KeystonePath:I"), "unexpected VPN dial")
        print("Unchanged guest routes, no active VPN service or dial event", flush=True)

    def launch():
        shell("am", "start", "-W", "-n", APP + "/.MainActivity")

    require(shell("getprop", "ro.kernel.qemu") == "1"
            and shell("getprop", "ro.build.version.sdk") == "35"
            and shell("id", "-u") == "2000", "expected API 35 emulator with ordinary shell")
    require(APP not in shell("pm", "list", "packages", APP), "install only on a fresh emulator")
    print("APK SHA-256", hashlib.sha256(args.apk.read_bytes()).hexdigest(), flush=True)
    require("Success" in run("install", str(args.apk)), "installation failed")
    version = int(re.search(r"\bversionCode=(\d+)\b", shell("dumpsys", "package", APP))[1])
    require(version >= 16, "expected APK code 16 or newer")
    set_russian(shell)
    print("API 35 · APK code", version, "· ru-RU", flush=True)
    shell("wm", "dismiss-keyguard")
    # Wait for the fresh emulator to finish configuring its initial Wi-Fi and cellular routes.
    baseline = routes()
    for _ in range(5):
        time.sleep(6)
        next_routes = routes()
        if baseline == next_routes:
            break
        baseline = next_routes
    else:
        raise RuntimeError("guest routes did not settle before opening the app")
    require(all(baseline.values()) and not any("dev tun" in route for rows in baseline.values() for route in rows),
            "expected visible IPv4 and IPv6 routes without a VPN")
    launch()
    connect = screen()
    check_network()
    if args.layout_shot:
        with args.layout_shot.open("xb") as target:
            subprocess.run(adb + ["exec-out", "screencap", "-p"], stdout=target, timeout=8, check=True)
    for leave in ("Disconnect", "HOME"):
        shell("input", "tap", *connect)
        time.sleep(2)
        disconnect = screen(active=True)
        check_network()
        if leave == "Disconnect":
            shell("input", "tap", *disconnect)
        else:
            shell("input", "keyevent", "KEYCODE_HOME")
            time.sleep(2)
            require(APP not in shell("dumpsys", "activity", "top").split("ACTIVITY ")[-1].splitlines()[0],
                    "HOME did not leave the activity")
            check_network()
            launch()
        connect = screen()
        check_network()
        print("Stopped after", leave, flush=True)


if __name__ == "__main__":
    main()
