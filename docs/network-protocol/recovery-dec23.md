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

## Candidate results on 23 December

The installed r537 worker SHA-256 was `cd0dc2c76ff1c4f7d23df476503581b2dfa0c4492f96a2d6b26bcefd100f185a`. Eight portable lifecycle checks passed. The installed Wayland fixtures passed Konsole with curl, private DNS and dual-stack traffic, all three modes, exit loss, existing VPN and disconnect. Isolated portals reported teardown warnings. The new primary desktop entry uses the ordinary Connect path once. A fresh isolated desktop launch via GIO created a disposable enrollment and started its LAN listener without a second click. The secondary action opens offline. Invalid saved selections prevent automatic connection.

The [five-minute receipt](evidence/bazzite-mixed-dec23.json) verified twice byte for byte. It covers 30 complete sets, one relay switch, one worker restart, two recovered losses, 11,424 KiB peak worker RSS, 15 descriptors, eight sockets and no plain service packets or capture drops. The longer intervals remain unverified.

[Mixed application measurements](evidence/bazzite-latency-dec23.json) use full_ip_lab.py with --performance and, for the last column, --underlay-budget both. Each cell gives the p95 round trip in ms for returned small UDP echoes and the count missing at cutoff out of 1,440. Measurements are single 24-second windows on a shared machine.

| Load | Baseline | Updated worker | Updated with pacing |
| --- | ---: | ---: | ---: |
| Light | 114 / 0 | 130 / 0 | Unmeasured |
| Near capacity | 581 / 5 | 761 / 11 | 161 / 0 |
| Heavy | 4541 / 904 | 4804 / 551 | 138 / 0 |
| Mobile | 1055 / 77 | 1504 / 35 | 387 / 0 |

Without pacing, the tail latency increased in these samples. Pacing both endpoints at 2,600 kbit/s (1,300 for mobile) protects small echoes at the expense of bulk delivery. The fixtures use known rates. No fixed cap was applied to arbitrary real connections.

The [Android native policy measurements](evidence/bazzite-modes-dec23.json) cover Economy, Normal and Low Latency with an IPv4 download underlay and IPv6 upload underlay at 12 Mbit/s. Each inner family returned 24 loaded echoes per mode and direction. Linux TUN and a JVM generated the traffic. The Android 60 test APK has digest `5eb7c55edfeaa52f2cea12f90903024423c00dd2983c35141201646b84576ae1`, a disposable v3 signer and verified 16 KiB ZIP alignment. A separate four-hour document trial uses the unit `keystone-android60-document` and the private subdirectory `android/trial`. Check its terminal summary before crediting any duration.

[Hosted checks on the shared worker](https://github.com/pluseight8/keystone/actions/runs/51334344238) include the Android protection gate. Do not mark the product stable until that gate and the device checks pass.
