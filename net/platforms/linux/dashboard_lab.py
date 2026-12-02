#!/usr/bin/env python3
"""Exercise the local dashboard in system Chromium with a private loopback network."""

import argparse
import contextlib
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from cli_lab import control, process, read_node


@contextlib.contextmanager
def browser(directory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def command(path, body=None, method=None):
        req = urllib.request.Request(
            endpoint + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=15) as result:
            return json.load(result)["value"]

    with process(["chromedriver", f"--port={port}", "--log-level=OFF"]) as driver:
        for _ in range(80):
            if driver.poll() is not None:
                raise RuntimeError("ChromeDriver exited before startup")
            try:
                if command("/status")["ready"]:
                    break
            except urllib.error.URLError:
                time.sleep(0.05)
        chrome = {
            "args": [
                "--headless=new",
                "--no-sandbox",
                "--disable-background-networking",
                "--disable-dev-shm-usage",
                "--disable-component-update",
                "--no-first-run",
                "--user-data-dir=" + str(directory),
            ]
        }
        session = command(
            "/session",
            {
                "capabilities": {
                    "alwaysMatch": {
                        "browserName": "chrome",
                        "goog:chromeOptions": chrome,
                    }
                }
            },
        )
        base = "/session/" + session["sessionId"]
        try:
            yield lambda path, body=None: command(base + path, body)
        finally:
            command(base, method="DELETE")


class OtherOrigin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>Other local origin</title>")

    def log_message(self, *_):
        pass


@contextlib.contextmanager
def separate_origin():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OtherOrigin) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


def until(test, message):
    for _ in range(100):
        if test():
            return
        time.sleep(0.05)
    raise AssertionError(message)


def exercise(binary):
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        run = stack.enter_context(browser(Path(work, "browser")))
        other_origin = stack.enter_context(separate_origin())

        def element(selector):
            elem = run("/element", {"using": "css selector", "value": selector})
            return "/element/" + elem["element-6066-11e4-a52e-4f735466cecf"]

        def click(selector):
            run(element(selector) + "/click", {})

        def text(selector):
            return run(element(selector) + "/text")

        def verify_contrast():
            ratios = run("/execute/sync", {"script": r"""
                function luminance(rgb) {
                    const v = rgb.match(/\d+/g).slice(0, 3).map(n => Number(n) / 255);
                    return v.map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
                            .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
                }
                function ratio(a, b) {
                    const l = [luminance(a), luminance(b)].sort((x, y) => y - x);
                    return (l[0] + 0.05) / (l[1] + 0.05);
                }
                const panel = getComputedStyle(document.querySelector('.overview'));
                const button = getComputedStyle(document.getElementById('refresh'));
                const token = getComputedStyle(document.getElementById('tok'));
                const text = getComputedStyle(document.getElementById('status'));
                return [ratio(text.color, panel.backgroundColor),
                        ratio(button.color, button.backgroundColor),
                        ratio(token.borderColor, panel.backgroundColor)];
                """, "args": []})
            assert ratios[0] >= 4.5 and ratios[1] >= 4.5 and ratios[2] >= 3, ratios

        policy = {
            "allow_tcp": True,
            "allow_udp": False,
            "allow_dns": False,
            "allow_ipv4": True,
            "allow_ipv6": False,
            "allow_nat64": False,
            "allowed_ports": [443],
            "denied_ports": [],
            "max_concurrent_flows": 1,
            "max_bandwidth_bps": 65536,
            "region_hint": "isolated",
        }
        policy_path = Path(work, "local-exit-policy.json")
        policy_path.write_text(json.dumps(policy))
        for configured in (False, True):
            args = [binary, "start", "--state-dir", Path(work, str(configured))]
            if configured:
                args += ["--exit-policy", policy_path]
            node = read_node(stack.enter_context(process(args)))
            run("/url", {"url": other_origin})
            assert run("/title") == "Other local origin"
            result = run(
                "/execute/async",
                {
                    "script": """
                    const [url, token, done] = arguments;
                    fetch(url + 'api/profile', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
                        body: JSON.stringify({preferred_profile: 'Economy', low_latency_mode: true})
                    }).then(_ => done('accepted')).catch(_ => done('blocked'));
                    """,
                    "args": [node["control_url"], node["bearer_token"]],
                },
            )
            assert result == "blocked"
            assert control(node, "status")["low_latency_mode"] is False
            run("/url", {"url": node["control_url"]})
            assert not run(element("#settings") + "/displayed")
            run(element("#tok") + "/value", {"text": "invalid-fixture-token"})
            click("#refresh")
            until(lambda: "HTTP 401" in text("#status"), "status accepted invalid token")
            assert not run(element("#settings") + "/displayed")
            run(element("#tok") + "/clear", {})
            run(element("#tok") + "/value", {"text": node["bearer_token"] + "\ue007"})
            until(lambda: run(element("#settings") + "/displayed"), "status hidden")
            assert run("/title") == "Keystone Network — Node Status"
            assert (
                len(
                    run(
                        "/elements",
                        {"using": "css selector", "value": "#out > section"},
                    )
                )
                == 7
            )
            assert "Awaiting a verified route" in text("#out")
            assert run("/execute/sync", {"script": """
                const section = routeCard({state: 'Connected', path_hops: 3}, {identity_verified: true});
                return Array.from(section.querySelectorAll('li'), el => el.textContent).join('/') ===
                    'This device/Relay 1/Relay 2/Exit' &&
                    routeCard({state: 'Connected', path_hops: 3}, {identity_verified: false}).querySelector('ol') === null;
            """, "args": []})
            assert "Economy" in text(
                "#out"
            ) and "Awaiting an authenticated sample" in text("#out")
            assert "OS protection unverified" == text("#summary")
            click("#language option[value=ru]")
            assert "Внешняя доступность" in text("#out")
            assert "Экономия" in text("#out")
            assert "состояние узла" in run("/title")
            click("#theme option[value=dark]")
            click("#diagnostics > summary")
            assert "external" in text("#hist")
            assert run("/execute/sync", {"script": """
                const root = document.documentElement;
                const token = document.getElementById('tok');
                return root.lang === 'ru' && token.labels.length === 1 &&
                       getComputedStyle(root).colorScheme === 'dark' &&
                       document.querySelectorAll('main').length === 1 &&
                       document.getElementById('status').getAttribute('role') === 'status';
                """, "args": []})
            verify_contrast()
            run("/goog/cdp/execute", {"cmd": "Emulation.setDeviceMetricsOverride", "params": {
                "width": 320, "height": 700, "deviceScaleFactor": 1, "mobile": False,
            }})
            assert run("/execute/sync", {"script": """
                const root = document.documentElement;
                return window.innerWidth === 320 && root.scrollWidth === root.clientWidth;
                """, "args": []})
            run("/goog/cdp/execute", {"cmd": "Emulation.clearDeviceMetricsOverride", "params": {}})
            click("#theme option[value=light]")
            assert run("/execute/sync", {"script": "return getComputedStyle(document.documentElement).colorScheme === 'light'", "args": []})
            click("#language option[value=en]")
            verify_contrast()
            run(element("#tok") + "/value", {"text": "\ue004"})
            assert run("/execute/sync", {"script": """
                const focused = document.activeElement;
                return focused.id === 'refresh' && focused.matches(':focus-visible') &&
                       getComputedStyle(focused).outlineStyle !== 'none';
                """, "args": []})

            # Only the node's local cost input changes. The namespace has no public route.
            underlay = control(node, "status")["underlay"]
            underlay.update(
                link_type="Ethernet",
                interface_id="fixture",
                metered=False,
                roaming=False,
                os_data_saver=False,
                captive_portal=False,
                charging=True,
                battery_percent=100,
                thermal="Nominal",
                own_app_active_load=False,
            )
            control(node, "underlay", underlay)
            click("#profile option:nth-child(3)")
            click("#latency")
            click("#save-profile")
            until(lambda: "MaxAssist" in text("#out"), "profile card failed to update")
            status = control(node, "status")
            assert (
                status["active_profile"] == "MaxAssist" and status["low_latency_mode"]
            )
            if not configured:
                click("#relay")
                click("#save-roles")
                until(
                    lambda: "Relay permitted" in text("#out"), "relay remained disabled"
                )
                assert control(node, "status")["roles"] == {
                    "participant": True,
                    "relay": True,
                    "exit": False,
                }
                click("#relay")
                click("#exit")
                click("#save-roles")
                until(
                    lambda: "Set an exit policy" in text("#status"),
                    "missing exit-policy error",
                )
                assert control(node, "status")["roles"] == {
                    "participant": True,
                    "relay": True,
                    "exit": False,
                }
                assert run(element("#relay") + "/selected")
                assert not run(element("#exit") + "/selected")
                assert run(element("#settings") + "/displayed")
                run(element("#tok") + "/clear", {})
                click("#save-profile")
                until(
                    lambda: "HTTP 401" in text("#status"), "lost authorization not shown"
                )
                assert not run(element("#settings") + "/displayed")
                assert not run(
                    "/elements", {"using": "css selector", "value": "#out > section"}
                )
            else:
                for selector, relay, exit_enabled in [
                    ("#exit", False, True),
                    ("#relay", True, True),
                    ("#relay", False, True),
                    ("#exit", False, False),
                ]:
                    click(selector)
                    click("#save-roles")
                    until(
                        lambda relay=relay, exit_enabled=exit_enabled: (
                            ("Internet exit permitted" if exit_enabled else "Internet exit unavailable")
                            in text("#out")
                            and ("Relay permitted" in text("#out")) == relay
                        ),
                        "role card mismatch",
                    )
                    assert control(node, "status")["roles"] == {
                        "participant": True,
                        "relay": relay,
                        "exit": exit_enabled,
                    }
    print(
        "Dashboard passed: authentication and cross-origin boundary, keyboard submit and focus, EN/RU, theme contrast, 320 CSS px, settings authorization and diagnostics"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "target/debug/keystone-node",
    )
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.isolated:
        exercise(args.binary)
    else:
        os.execvp(
            "unshare",
            [
                "unshare",
                "--user",
                "--map-root-user",
                "--net",
                sys.executable,
                __file__,
                "--isolated",
                *sys.argv[1:],
            ],
        )
