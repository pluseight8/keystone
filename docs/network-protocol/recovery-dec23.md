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

## One-click build 8acd3d4

**Hold the stable release.** [The mandatory Android 15 setup trial](evidence/android-60-kvm-dns.json) failed after forced stop. The independent app had no default network. Its ordinary hostname lookup failed, yet the typed A and AAAA queries received answers directly. Android blocking was enabled. The two completed exit suites and gateway recovery do not compensate for this failure. Recheck on an updated OS and physical device. Keep the protection test mandatory.

[The same Android APK and Linux worker](evidence/android-60-kvm-nearby.json) joined with a single tap in English and Russian. Android observed 0 → 1 → 0 → 1 neighbors through a Linux restart and ended its session on Disconnect. This is LAN participation. The fixture observed no VPN route or VPN dial.

The r538 build from [8acd3d4](https://github.com/pluseight8/keystone/commit/8acd3d4debf18c18c7d23a3e0264d806287fc723) was installed for the desktop user. The release 1 archive digest is `f206f3a250d5f0cefcbe5bd3783f493c2a95108db6eeab755399ea18a7d80576`. Both desktop commands resolved to the portable launcher in a path containing spaces. All eight installer checks passed. The actual desktop entry started a new participant in a fresh private network with GIO, without touching the owner's enrollment. The offline action omits --connect. The [candidate workflow](https://github.com/pluseight8/keystone/actions/runs/51335475893) and long-run receipts must be evaluated separately.

[Saved profile, DNS and UDP checks](evidence/bazzite-recovery-dec23.json) verified the alternate relay and both 2 MiB HTTPS downloads. Recovery took 3.691 s after partition, 3.007 s after worker restart and 7.389 s after exit restart. During a separate IPv6 route removal, all 40 IPv4 controls succeeded. The same IPv6 socket and a new one worked after restoration. During a 2.002 s blackout the short resolver budget expired, the normal one completed in 3.119 s and a fresh short lookup succeeded after recovery. All three captures reported zero plain service packets and zero capture drops.

[Android API 35–37 guest results](evidence/android-60-kvm-matrix.json) reproduced the direct A and AAAA answers on both Android 16 and Android 17 after force-stop. Each setup trial reached two complete suites. On API 35 a separate idle trial passed with 20 authenticated echoes. Screen-off windows of about 135 seconds counted 23 packets in Economy, 37 in Normal and 54 in Low Latency. They do not measure physical battery consumption.

The first backup trial completed three radio changes and three suites before a probe timed out during the lockdown stage after offline boot. The original TCP socket closed on return to Wi-Fi while its VPN-bound counterpart completed 96 replies. A separate repeat failed to select cellular on the first change. These partial observations cannot establish reliable handover.

## Session privacy checkpoint

The [9,000-second Linux trial](evidence/bazzite-9000-dec23.json) reproduced its receipt byte for byte. The [four-hour Android 60 run](evidence/android-60-endurance-dec23.json) passed 121 suites and verified 484 MiB over HTTPS. Both used the previous worker. The 24-hour runs also target that worker.

Android 61 and desktop LAN sessions now generate fresh in-memory keys. Signed multicast announcements remain readable. TLS protects the connection. A private link or a pinned VPN server still uses the enrolled device identity. No public server or directory was deployed. The standard builds cannot locate an unknown peer on an arbitrary VPN. Connect never opens a contact file picker. Server provisioning remains separate in settings. Stable release remains blocked by forced-stop DNS and missing physical-device evidence.

[Session test](evidence/android-61-session-keys.json) on API 35 and the Linux release worker observed one Linux key rotation and two Android rotations on a disconnected TAP. The Android key remained stable during the Linux restart. English and Russian UI checks passed. The desktop tests also covered a private link, existing VPN, loss, DNS bind failure, both IP families and resource modes. All eight portable checks passed. GIO launched the installed r542 desktop entry with a fresh disposable enrollment and listener in a private namespace. Its source tree matches [4242a5f](https://github.com/pluseight8/keystone/commit/4242a5fd7598fb5ee41f92127b033567097a618d). Archive SHA-256 is `de93e26cf4e3d0bdda60c254e37b9dbdd792e43684add4295534f131e1f9f2c7`. The APK has a disposable test signature.

[Repository instructions](../../AGENTS.md) map the source and checks. All 29 relative links resolved locally. Before release, repeat the DNS gate and long runs on the exact candidate, verify a physical Android device and check hosted CI for the final commit.

## Automatic VPN discovery and hybrid TLS

[Android 62 and Linux](evidence/android-62-vpn-discovery.json) joined as equal hosts after one tap with no supplied peer on an isolated multicast VPN. The peer session stopped when the VPN disappeared. Both direct controls were reachable and no extra direct connection occurred. A separate Linux test connected two TUN hosts without persistent enrollment and stopped on interface loss. Reproduce with `unshare -Urn python3 -B net/platforms/linux/vpn_discovery_lab.py /absolute/path/to/keystone-node`. For Android use the existing VPN fixture with `--discovery` instead of `--remember --pool`.

The workspace passed 160 Rust tests with two ignored. The negotiated TLS group test confirmed X25519MLKEM768 between updated peers and X25519 compatibility with a classical peer. Windows GNU cross-build, Android two-ABI build, 287 Android host tests and Linux GTK VPN and paced checks passed. Clippy completed with warnings. Android 61 reproduced the forced-stop DNS issue. The first two Android 62 TAP trials timed out awaiting an authenticated neighbor. Do not release until these failures are resolved.

## Encapsulated path correction

The isolated Android Wi-Fi TAP repeatedly retransmitted full 1,500-byte IPv4 packets during the first hybrid TLS flight. Both sides now set a 1,200-byte TCP MSS before listening or dialing for discovery. The Linux two-TUN regression rejects packets over 1,280 bytes despite a 1,500-byte interface MTU. It passed. [The updated Android and Linux build](evidence/android-62-vpn-mss.json) again joined through the independent VPN in one tap and stopped on tunnel loss. The installed portable archive (release 2, SHA-256 `7fddaab26fc93200e4c25e1b63bfd0377ca0d1fa13813060851cc7133da10a4d`) passed all eight installer tests and a clean GIO launch. The fixed worker passed 160 Rust tests with two ignored. Fresh idle and mixed trials use digest `d320df4b9d859ae79d9a6782cdda6293a2d803e2ffcf3922402040c582b1128c` in the private 5d1f520 snapshot. Validate each receipt with day_evidence.py before counting it.

[The corrected Wi-Fi TAP run](evidence/android-62-lan-mss.json) passed on the same APK and worker as the VPN retest. Both participants confirmed the neighbor, Linux recovered after restart, Android stopped on disconnect and Home, and the fixture observed one Linux and two Android key rotations. The Russian UI check passed. The installed Linux build also passed the paced and existing-VPN GTK suites. The [candidate source](https://github.com/pluseight8/keystone/commit/40bc1f5691f211a95ddfdf82167856a1f52a38a5) matches the local packaging tree.

Continuation on the build host uses user services keystone-android62-setup, keystone-android62-document, keystone-idle-d320df4b and keystone-mixed-d320df4b. Read setup/summary.json and document/summary.json under the private 5d1f520 snapshot. Do not mix the earlier APK with the corrected build. Confirm CI on the exact revision and reproduce DNS behavior on physical hardware before release.
