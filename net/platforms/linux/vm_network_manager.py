# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Opt-in NetworkManager and Polkit fixtures for a disconnected QEMU guest."""

import os
import subprocess
from pathlib import Path

from full_ip_lab import OUTER, UNDERLAY
from internet_fixture import SERVICE4, SERVICE6
from vm_managed_underlay import check_link, manage_device, output, run

MARKER = Path("/mnt/knp-seed/knp-nm-acceptance")
FIXED_MARKER = Path("/mnt/knp-seed/knp-fixed-nm-acceptance")
PROFILE = "keystone-fixed-fixture"


def require_guest(marker=MARKER):
    if (
        os.geteuid() != 0
        or not marker.is_file()
        or output("systemd-detect-virt", "--vm").strip() not in {"kvm", "qemu"}
        or any(
            output("ip", f, "route", "show", "default").strip() for f in ("-4", "-6")
        )
    ):
        raise SystemExit("dedicated disconnected guest required")


def setup_fixed():
    """Keep Fedora's running services and existing NetworkManager configuration."""
    require_guest(FIXED_MARKER)
    for service in ("NetworkManager", "systemd-resolved"):
        run("systemctl", "is-active", "--quiet", service)
    return {
        "network_manager": output("nmcli", "--version").strip(),
        "network_manager_scope": "fixed_profile_only",
    }


def setup(stack):
    require_guest()
    run("systemctl", "start", "systemd-resolved")
    conf = Path("/etc/NetworkManager/conf.d/90-knp-fixture.conf")
    with conf.open("x") as file:
        file.write(
            "[main]\ndns=systemd-resolved\nrc-manager=unmanaged\nno-auto-default=*\n"
            "[keyfile]\nunmanaged-devices=*,except:interface-name:ks-five-*,except:interface-name:under0\n"
        )
    stack.callback(conf.unlink)
    run("systemctl", "restart", "NetworkManager")
    first = check_link(2, network_manager=True)
    second = check_link(3, network_manager=True)
    for key in (
        "global_addresses",
        "links",
        "ipv4_default_routes",
        "ipv6_default_routes",
    ):
        assert first[key] != second[key], key

    # The test guest has no interactive authentication agent. Only its
    # ordinary test account can drive these exact operations. Never install
    # this test rule with a desktop or the system adapter.
    rule = Path("/etc/polkit-1/rules.d/10-knp-fixture.rules")
    with rule.open("x") as file:
        file.write("""polkit.addRule(function(action, subject) {
  if (action.id !== "org.freedesktop.systemd1.manage-units" || subject.user !== "debian") return;
  var unit = action.lookup("unit");
  var verb = action.lookup("verb");
  if ((unit === "keystone-system-client.service" && (verb === "start" || verb === "stop")) ||
      (unit === "keystone-system-restore.service" && verb === "start"))
    return polkit.Result.YES;
});\n""")
    stack.callback(rule.unlink)
    run("systemctl", "restart", "polkit")
    return {
        "network_manager": output("nmcli", "--version").strip(),
        "dynamic_links_before_enforcement": 2,
        "dhcp_and_ra_defaults_per_family": 2,
        "resolved_dns_updates_per_family": 2,
    }


def activate_fixed(stack):
    manage_device("under0")
    run(
        "nmcli",
        "connection",
        "add",
        "type",
        "ethernet",
        "ifname",
        "under0",
        "con-name",
        PROFILE,
        "ipv4.method",
        "manual",
        "ipv4.may-fail",
        "no",
        "ipv4.addresses",
        OUTER + "/30",
        "ipv4.routes",
        f"{SERVICE4}/32 {UNDERLAY}",
        "ipv6.method",
        "manual",
        "ipv6.may-fail",
        "no",
        "ipv6.addresses",
        "2001:db8:11::1/64",
        "ipv6.routes",
        f"{SERVICE6}/128 2001:db8:11::2",
    )
    stack.callback(run, "nmcli", "connection", "delete", PROFILE)
    run("nmcli", "--wait", "25", "connection", "up", PROFILE)
    assert fixed_active()


def fixed_active():
    return output("nmcli", "-g", "GENERAL.CONNECTION", "device", "show", "under0").strip() == PROFILE


def exercise_gui(action):
    subprocess.run(
        [
            "runuser",
            "-u",
            "debian",
            "--",
            "xvfb-run",
            "-a",
            "dbus-run-session",
            "--",
            "env",
            "GDK_BACKEND=x11",
            "GSK_RENDERER=cairo",
            "GTK_A11Y=none",
            "/usr/bin/python3",
            Path(__file__).with_name("vm_system_gui_lab.py"),
            action,
        ],
        check=True,
        timeout=40,
    )


def remove_fixture_units():
    # Remove only exact seed copies after restoration. Never touch identity,
    # the private service profile or the Rust worker used by other scopes.
    require_guest()
    files = {}
    for name in ("client", "guard", "lockdown", "restore"):
        unit = f"keystone-system-{name}.service"
        files[unit] = Path("/etc/systemd/system") / unit
    if Path("/run/keystone-system").exists():
        raise RuntimeError("fixture protection has not been released")
    for unit, path in files.items():
        if (
            path.is_symlink()
            or path.read_bytes() != (MARKER.parent / unit).read_bytes()
        ):
            raise RuntimeError("refusing to remove a changed guest unit")
    run("systemctl", "disable", *list(files)[:3])
    for path in files.values():
        path.unlink()
    run("systemctl", "daemon-reload")
    for unit in files:
        assert (
            output("systemctl", "show", "-p", "LoadState", "--value", unit).strip()
            == "not-found"
        )
    assert Path("/etc/keystone/system-client.json").is_file()
    assert Path("/var/lib/keystone-tunnel").is_dir()
