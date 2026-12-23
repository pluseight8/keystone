# Bazzite KDE and Android 60 verification

Controlled alpha. Start from the newer verification branch at 0fa8908. The previous registration was absent on this host. Restore the matching enrollment and identity together before reconnecting. No existing profile was replaced.

| Scope | Observation | Remaining gate |
| --- | --- | --- |
| Bazzite 45 KDE | Rust 1.99.1, Node 22, Python 3.15 and the Android tools are available locally. The desktop doctor checked private TUN, IPv4, IPv6, DNS and dropped capabilities. | Existing identity and real exit require owner setup. |
| Desktop | The Konsole action starts a separate terminal and a private session bus for Bash. X11 and Wayland checks on the baseline worker exercised curl over both families, private DNS, UDP and disconnect. | Start fresh applications. Existing desktop processes remain outside this scope. |
| Shared TUN | A full write queue stalled a second outbound packet on the baseline. Independent futures delivered the second packet before the pending reply drained. All six internet TUN tests and 15 extra repeats of the regression passed. Workspace tests passed 159 with two ignored. | Performance and long-run evidence must identify the worker separately. |
| System guard | [Fedora 45 guest receipts](evidence/bazzite-kvm-dec23.json) cover early lockdown across reboot, resolver and NSS changes, NetworkManager fallback, worker loss, A and AAAA, route restoration and zero capture drops. Nine routing tests passed. | VM only. No desktop-wide rule changes. |
| Android | Code 60 checks specific routes in addition to default routes. A missing or mismatched route report changes the recovery message. The API 35 identity fixture and 287 host tests passed. | Force-stop DNS remains a release blocker. This reporting change cannot enforce routes while the service is absent. |
| Dependencies and platforms | RustSec database 29d9e4e checked the workspace and fuzz locks. MinGW built all seven Windows artifacts. | Hosted checks, signed Apple devices and Windows driver acceptance remain separate. |

## Continuing the trials

Use the user units `keystone-mixed-cd0dc2c7` and `keystone-idle-cd0dc2c7` on the test host. The private root is `~/.local/state/keystone-tests/0fa8908/dec23`. Its worker digest is in the guest receipt. The Linux fixture snapshot precedes the supervisor preflight change. The earlier run without tc failed at the first fault. The new service includes the directory containing tc on PATH. The mixed series starts new intervals of 300, 9000 and 86400 seconds, checking each receipt before advancing. The three-host idle run is independent. A reboot or missing terminal receipt earns no credit. Never combine intervals.

Run day_evidence.py with the matching worker hash and each mixed directory. Compare the output with the service's JSON before publishing aggregates. Check idle.json for passed, duration, final graph count and file digests. Keep raw journals and identities private.
