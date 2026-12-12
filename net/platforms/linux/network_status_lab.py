#!/usr/bin/env python3
"""Exercise privacy and change detection in disposable network/mount namespaces."""

import json
import os
import selectors
import subprocess
import sys
import tempfile
from pathlib import Path

import app_profile

HERE = Path(__file__).resolve().parent


def run(*args, **kw):
    return subprocess.run(list(map(str, args)), check=True, **kw)


def profile_checks(work):
    pin = "ab" * 32
    path = work / "application.json"
    args = [sys.executable, HERE / "ip_client.py", "--save-profile", path, "--state-dir", work,
            "--exit-id", pin, "--contact", pin + "@-,192.0.2.1:99",
            "--assigned", "10.1.1.1", "--assigned", "fd00::1", "--dns", "192.0.2.53"]
    run(*args)
    assert path.stat().st_mode & 0o777 == 0o600
    profile = app_profile.load(path)
    assert profile["exit_id"] == pin and profile["contact"] == [pin + "@-,192.0.2.1:99"]
    missing = subprocess.run([sys.executable, HERE / "ip_client.py", "--profile", path, "--", "true"],
                             stderr=subprocess.PIPE, text=True, timeout=5)
    assert missing.returncode == 2 and "restore the provisioned device key" in missing.stderr
    assert not (work / "identity.seed").exists()
    assert subprocess.run(args, stderr=subprocess.DEVNULL).returncode
    previous = path.read_bytes()
    for payload in (previous.replace(b'"schema": 1', b'"schema": 1, "schema": 1'),
                    previous.replace(b'"schema": 1', b'"schema": true'), b" " * 32769):
        path.write_bytes(payload)
        try:
            app_profile.load(path)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted invalid profile")
    path.write_bytes(previous)
    path.chmod(0o644)
    try:
        app_profile.load(path)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted shared profile")
    path.chmod(0o600)
    symlink = work / "link"
    symlink.symlink_to(path)
    try:
        app_profile.load(symlink)
    except OSError:
        pass
    else:
        raise AssertionError("accepted symlink")
    return "private round trip, exclusive creation, schema, size, mode, symlink"


def scenario(work):
    def event():
        assert selector.select(10), "watch did not emit a state change"
        line = child.stdout.readline()
        assert line and not any(value in line for value in ("kwtest0", "kwtest1", "192.0.2.", "2001:db8:"))
        return json.loads(line)

    resolver = work / "resolver"
    resolver.write_text("nameserver 192.0.2.53\n")
    run("mount", "--bind", resolver, Path("/etc/resolv.conf").resolve(strict=True))
    for name in ("kwtest0", "kwtest1"):
        run("ip", "link", "add", name, "type", "dummy")
        run("ip", "link", "set", name, "up")
    run("ip", "addr", "add", "192.0.2.31/32", "dev", "kwtest0")
    run("ip", "-4", "route", "add", "default", "dev", "kwtest0", "proto", "dhcp")
    run("ip", "-6", "route", "add", "default", "dev", "kwtest0", "proto", "ra")
    with subprocess.Popen([sys.executable, HERE / "network_status.py", "watch", "--interval", "0.1"],
                          stdout=subprocess.PIPE, text=True) as child, selectors.DefaultSelector() as selector:
        try:
            selector.register(child.stdout, selectors.EVENT_READ)
            first = event()
            assert first["state"]["ipv4_default_routes"]["dhcp"] == 1
            assert first["state"]["ipv6_default_routes"]["ra"] == 1
            run("ip", "-4", "route", "replace", "default", "dev", "kwtest1", "proto", "dhcp")
            route = event()
            assert "ipv4_default_routes" in route["changed"]
            assert first["state"]["ipv4_default_routes"] == route["state"]["ipv4_default_routes"]
            resolver.write_text("nameserver 192.0.2.54\n")
            dns = event()
            assert "resolver" in dns["changed"] and first["state"]["resolver"] == dns["state"]["resolver"]
            run("ip", "addr", "add", "192.0.2.32/32", "dev", "kwtest1")
            assert "global_addresses" in event()["changed"]
            run("ip", "-6", "rule", "add", "priority", "123", "table", "100")
            assert "ipv6_rules" in event()["changed"]
            run("ip", "link", "set", "kwtest0", "down")
            assert "links" in event()["changed"]
            run("nft", "add", "table", "inet", "keystone_scope")
            nft = event()
            assert nft["state"]["visible_keystone_tables"] == ["keystone_scope"]
        finally:
            child.terminate()
    return {"changes": ["same-count route handover", "same-count DNS change", "assigned address", "IPv6 rule", "carrier", "table"],
            "private_profile": profile_checks(work), "observed_identifiers_in_output": False}


if __name__ == "__main__":
    if "--isolated" not in sys.argv:
        os.execvp("unshare", ["unshare", "-Urn", sys.executable, __file__, "--isolated"])
    os.unshare(os.CLONE_NEWNET | os.CLONE_NEWNS)
    run("mount", "--make-rprivate", "/")
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(scenario(Path(work))))
