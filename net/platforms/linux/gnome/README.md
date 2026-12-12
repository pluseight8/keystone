# GNOME Web in an isolated application scope

Run from the repository root as an ordinary user on Bazzite or a compatible
Fedora host. Use a trusted local worker compatible with the launcher. No
existing Keystone identity, profile, desktop session or external server is
required.

```sh
python3 -IB net/platforms/linux/gnome/run.py --binary net/target/release/keystone-node
```

The [full application lab](../full_ip_lab.py) needs Python 3.12+, user and
network namespaces, TUN, iproute2, nftables, util-linux, OpenSSL and curl
with DoH. This check also needs native Epiphany, WebKitGTK with its sandbox,
`trust`, `dbus-run-session`, `xwininfo`, `xauth`, `Xvfb` and `xvfb-run`.
Use `--xvfb-dir /absolute/path/to/bin` for a separate Xvfb installation.
The runner searches system executable directories before that directory.
The host must allow nested rootless mount namespaces. HTTPS requires a
GnuTLS backend that reads p11-kit policy from `/etc/pki/ca-trust/source/anchors`.

The runner copies the lab into a private directory under `/tmp`. It checks
three exact insertion points in the copies to add the browser workload,
permit port 8127 and serve HTTP and HTTPS on both fixture addresses. It leaves
the lab's built-in browser option off. The test uses a new user, network,
mount and PID namespace, a temporary Keystone profile and a clean environment.
Each page gets its own private Epiphany instance, home, XDG directories,
Xvfb display and D-Bus session.

Only the two positive HTTPS runs copy the existing anchor directory into
their temporary profiles and add the public fixture CA there. Each gets
a further private mount namespace. Inside it, the copy appears read-only at
the p11-kit anchor path. The launcher drops capabilities before starting
the probe, which checks the mount, CA visibility and scoped routes. The host
trust store stays unchanged. All six sessions keep normal TLS verification
and WebKit sandboxing.

The command prints JSON after the full lab succeeds and removes the temporary
directory. Verify these observations on GNOME Web 51.2 with WebKitGTK 2.54.3.

- Fresh profiles before and after the positive checks reject the same
  certificate at `https://v4.knp.test/dom` with the title `Security Violation`.
- Both `v4.knp.test` and `v6.knp.test` run a DOMContentLoaded handler over
  HTTP on port 8127 and trusted HTTPS on port 443. It checks the page text
  and origin, fetches a same-origin proof and updates the title. The service
  must observe exactly one page and one proof per origin.
- Only `tls-v4` and `tls-v6` report `fixture_ca_visible` as true.
- Each title requires a descendant WebKit web process in a distinct PID
  namespace with `NoNewPrivs=1`, `Seccomp=2` and zero effective capabilities.
- The entire lab captures underlay traffic with zero capture drops and zero
  direct service packets. Browser checks finish before the recovery exercises.

Other browser versions can use different window titles or process names.
A missing observation fails the run. This check covers private test domains.
Public websites, the user's desktop profile and real roaming remain untested.
