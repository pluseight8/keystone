"""Private service and application hooks for the GNOME Web fixture."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from internet_fixture import Https, NAME4, NAME6, SERVICE4, observed

ANCHORS = Path("/etc/pki/ca-trust/source/anchors")
CHECKS = {
    "untrusted": (f"https://{NAME4}/dom", "Security Violation"),
    "v4": (f"http://{NAME4}:8127/", "KNP v4 DOM verified"),
    "v6": (f"http://{NAME6}:8127/", "KNP v6 DOM verified"),
    "tls-v4": (f"https://{NAME4}/dom", "KNP HTTPS v4 DOM verified"),
    "tls-v6": (f"https://{NAME6}/dom", "KNP HTTPS v6 DOM verified"),
    "untrusted-again": (f"https://{NAME4}/dom", "Security Violation"),
}


class DOM(Https):
    def do_GET(self):
        tls = self.server.server_port == 443
        if tls and self.path != "/dom" and not self.path.startswith("/proof/"):
            return super().do_GET()
        v4 = self.server.server_address[0] == SERVICE4
        host, family = (NAME4, "v4") if v4 else (NAME6, "v6")
        if self.headers.get("Host") != (host if tls else host + ":8127"):
            return self.send_error(404)
        prefix = "browser-tls-" if tls else "browser-"
        origin = "https://" + host if tls else "http://" + host + ":8127"
        if self.path == ("/dom" if tls else "/"):
            observed(prefix + "page-" + family, self.client_address)
            label = f"KNP HTTPS {family}" if tls else f"KNP {family}"
            page = f"""<!doctype html><meta charset=utf-8><title>Loading</title>
            <main><p id="probe">{label}</p></main>
            <script>
            window.addEventListener("DOMContentLoaded", async () => {{
                const label = document.querySelector("main #probe").textContent;
                if (label !== '{label}' || location.origin !== '{origin}') return;
                const reply = await fetch('/proof/{family}');
                if (reply.ok && await reply.text() === "verified") document.title = label + " DOM verified";
            }});
            </script>"""
            self.send_body(page.encode(), "text/html")
        elif self.path == "/proof/" + family:
            observed(prefix + "dom-" + family, self.client_address)
            self.send_body(b"verified", "text/plain")
        else:
            self.send_error(404)


def trusted_command(profile, ca, command):
    # Keep every existing anchor. Only this process tree sees the additional
    # test CA, through a read-only mount private to its own mount namespace.
    anchors = shutil.copytree(ANCHORS, Path(profile, "anchors"), symlinks=True)
    anchors.chmod(0o700)
    with (anchors / "keystone-fixture.crt").open("xb") as file:
        file.write(ca.read_bytes())
    return [
        "unshare", "--user", "--map-current-user", "--keep-caps",
        "--mount", "--propagation", "private", "sh", "-eu", "-c",
        '''mount --no-mtab --bind -o ro "$1" "$2"
shift 2
exec setpriv --bounding-set=-all --inh-caps=-all --ambient-caps=-all --no-new-privs -- "$@"''',
        "knp-trust", anchors, ANCHORS, *command,
    ]


def check_profiles(ca):
    results = {}
    for test, (_, title) in CHECKS.items():
        with tempfile.TemporaryDirectory(prefix="profile-") as profile:
            runtime = Path(profile, "run")
            runtime.mkdir(mode=0o700)
            env = dict(os.environ, HOME=profile, TMPDIR=str(runtime), XDG_RUNTIME_DIR=str(runtime),
                       XDG_DATA_HOME=profile + "/data", XDG_CONFIG_HOME=profile + "/config",
                       XDG_CACHE_HOME=profile + "/cache", GDK_BACKEND="x11", GTK_A11Y="none",
                       GSK_RENDERER="cairo", LIBGL_ALWAYS_SOFTWARE="1")
            trust = subprocess.check_output(["trust", "list", "--filter=ca-anchors"], env=env)
            assert b"Keystone isolated test CA" not in trust
            command = [sys.executable, "-B", __file__, test]
            if test.startswith("tls-"):
                command = trusted_command(profile, ca, command)
            session = subprocess.run([
                "xvfb-run", "-a", "-s", "-screen 0 1280x720x24", "dbus-run-session", "--",
                *command,
            ], cwd=profile, env=env, timeout=30, check=True, capture_output=True)
            if title.encode() not in session.stdout.splitlines():
                raise RuntimeError(f"missing sandboxed browser observation for {test}")
            results[test] = {"title": title, "web_process_sandbox": True,
                             "fixture_ca_visible": test.startswith("tls-")}
    return results


def descendants(pid):
    for file in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children = file.read_text().split()
        except OSError:
            continue
        for child in children:
            yield Path("/proc", child)
            yield from descendants(child)


def sandboxed(pid):
    for proc in descendants(pid):
        try:
            if (proc / "comm").read_text().strip() != "WebKitWebProces":
                continue
            flags = dict(row.split(":", 1) for row in (proc / "status").read_text().splitlines())
            if (int(flags["NoNewPrivs"]) == 1 and int(flags["Seccomp"]) == 2
                    and int(flags["CapEff"], 16) == 0
                    and not (proc / "ns/pid").samefile("/proc/self/ns/pid")):
                return True
        except OSError:
            continue
    return False


def observe(test):
    from full_ip_lab import protected_status
    from ip_client import stop

    if Path.home() != Path.cwd() or Path.home().parent != Path(__file__).parent:
        raise RuntimeError("expected a disposable browser profile")
    protected_status()
    trust = subprocess.check_output(["trust", "list", "--filter=ca-anchors"])
    trusted = test.startswith("tls-")
    assert (b"Keystone isolated test CA" in trust) == trusted
    if trusted:
        assert ANCHORS.samefile(Path.home() / "anchors")
        assert os.statvfs(ANCHORS).f_flag & os.ST_RDONLY
    url, expected = CHECKS[test]
    with subprocess.Popen(["epiphany", "--private-instance", url],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
        try:
            deadline = time.monotonic() + 16
            while browser.poll() is None and time.monotonic() < deadline:
                tree = subprocess.check_output(["xwininfo", "-root", "-tree"], text=True)
                titles = {row.split('"')[1] for row in tree.splitlines()
                          if '("epiphany" "epiphany")' in row}
                if expected in titles and sandboxed(browser.pid):
                    print(expected, flush=True)
                    return
                time.sleep(0.2)
            raise RuntimeError(f"{test} failed to show the expected title in sandboxed WebKit")
        finally:
            stop(browser)


if __name__ == "__main__":
    observe(sys.argv[1])
