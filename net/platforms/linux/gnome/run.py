#!/usr/bin/env python3
"""Run GNOME Web inside a disposable copy of the full Linux application lab."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def prepare(work):
    for name in ("app_profile", "cli_lab", "ip_client", "vpn_underlay", "ip_gateway", "netns_lab"):
        shutil.copyfile(HERE.parent / f"{name}.py", work / f"{name}.py")
    shutil.copyfile(HERE / "probe.py", work / "probe.py")

    def adapt(name, changes):
        source = (HERE.parent / name).read_text()
        for before, after in changes:
            if source.count(before) != 1:
                raise RuntimeError(f"review the GNOME Web adapter for {name}")
            source = source.replace(before, after)
        (work / name).write_text(source)

    # Keep the regular --browser path off, including its trust-store setup.
    adapt("full_ip_lab.py", [
        ('    if browser:\n        measurements["browser"] = browser_profile(directory)',
         '    from probe import check_profiles\n    measurements["browser"] = check_profiles(ca)'),
        ('"allowed_ports": [53, 443, ECHO_PORT]', '"allowed_ports": [53, 443, 8127, ECHO_PORT]'),
    ])
    adapt("internet_fixture.py", [(
        "            https = stack.enter_context(server_cls((host, 443), Https))",
        """            from probe import DOM
            http = stack.enter_context(server_cls((host, 8127), DOM))
            threading.Thread(target=http.serve_forever, daemon=True).start()
            https = stack.enter_context(server_cls((host, 443), DOM))""",
    )])


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--xvfb-dir", type=Path, help="directory with Xvfb and xvfb-run")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("run as an ordinary user")
    if not Path("/etc/pki/ca-trust/source/anchors").is_dir():
        parser.error("requires a Fedora-compatible p11-kit trust directory")
    binary = args.binary.resolve(strict=True)
    path = "/usr/bin:/usr/sbin:/bin:/sbin"
    if args.xvfb_dir:
        path += os.pathsep + str(args.xvfb_dir.resolve(strict=True))
    for exe in ("epiphany", "trust", "Xvfb", "xvfb-run", "xauth", "xwininfo", "dbus-run-session"):
        if not shutil.which(exe, path=path):
            parser.error(f"missing executable {exe}")
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with tempfile.TemporaryDirectory(prefix="knp-web-", dir="/tmp") as directory:
        work = Path(directory)
        prepare(work)
        (work / "home").mkdir()
        (work / "runtime").mkdir()
        env = dict(PATH=path, LANG="C.UTF-8", HOME=str(work / "home"), TMPDIR=directory,
                   XDG_RUNTIME_DIR=str(work / "runtime"), PYTHONDONTWRITEBYTECODE="1",
                   DBUS_SYSTEM_BUS_ADDRESS=f"unix:path={work}/no-system-bus")
        subprocess.run([
            "unshare", "--user", "--map-current-user", "--keep-caps", "--net",
            "--pid", "--fork", "--kill-child", "--mount-proc",
            sys.executable, "-B", "full_ip_lab.py", "--isolated", "--binary", binary,
            "--saved-profile", "--result", "result.json",
        ], cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
           timeout=300, check=True)
        result = json.loads((work / "result.json").read_text())
        counts = {name: n for name, n in result["service_observations"].items()
                  if name.startswith("browser-")}
        expected = {f"{prefix}-{kind}-{family}": 1 for prefix in ("browser", "browser-tls")
                    for kind in ("page", "dom") for family in ("v4", "v6")}
        if counts != expected:
            raise RuntimeError("expected one page and one DOM proof for each origin")
        summary = {
            "worker_sha256": digest(binary), "launcher_sha256": digest(work / "ip_client.py"),
            "checks": result["traffic"]["browser"], "service_counts": counts,
            "scope_capture": {k: result[k] for k in ("underlay_capture_packets",
                                                     "capture_dropped_packets",
                                                     "plain_outer_service_packets")},
        }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
