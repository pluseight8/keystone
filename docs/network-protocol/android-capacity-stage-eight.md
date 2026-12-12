# Android exit recovery and gateway flow capacity

On 12 December 2026 a temporary diagnostic gateway reproduced the [early IPv6 HTTPS timeout](android-relay-stage-eight.md#separate-checks-during-the-first-16-seconds) with the same code 12 Android APK and relay binaries. **The gateway had used all 32 permitted IP flow entries.** It rejected requests for new flows even though the client had already authenticated the backup relay and the selected exit. Later IPv4 and DNS requests also hit the limit.

## What filled the table

At the first denial in each run, the gateway had already checked for expired entries and entries from other sessions. These counts describe the entries remaining in the current session.

| Entry class | First run | DNS confirmation run |
|---|---:|---:|
| DNS over UDP with a reply | 24 | 24 |
| Other UDP with a reply | 4 | 4 |
| TCP in closing grace | 3 | 2 |
| TCP with one FIN | 1 | 1 |
| Other TCP with a reply and a client ACK | 0 | 1 |
| All other entries | 0 | 0 |
| Total | 32 | 32 |

The [flow table](https://github.com/pluseight8/keystone/blob/c6042edd02be118abd5110215c30317489f33115/net/crates/keystone-node/src/ip_link.rs) keeps UDP entries for 120 seconds after the last request. Closing TCP connections retain a slot for 30 seconds after a reset or FIN in both directions. The configured capacity remained 32 throughout.

A reply here means the gateway observed a return packet on the flow. Delivery to the requesting application is a separate observation.

## First run and controls

The times below use the Linux host clock relative to the phase marker just before the runner cut relay A’s gateway link. The application echo times in the aggregate use a separate monotonic timer starting with the cut itself. Each denial is an admission event. Retransmissions can generate several events for a single application request.

| Seconds | Observation |
|---:|---|
| 15.702 | After a successful fresh IPv4 echo through B, the runner started the full suite. |
| 41.022–45.107 | Five attempts to open the IPv6 HTTPS flow were denied. The first saw 4.467 seconds until the closest expiry. The last saw 0.382 seconds. The app hit its five-second connect timeout. |
| 46.424 | Cleanup freed one slot and the next numeric IPv4 TCP echo succeeded. |
| 49.449–73.725 | The retry encountered seven IPv4 DNS denials, five IPv6 DNS denials and two other IPv4 TCP denials. Android could not resolve the IPv4 test name. The next numeric IPv4 echo timed out. |
| 132.241 | The first new request of the delayed control freed 20 entries, leaving 12 before admission. All 20 new-flow admissions in that suite succeeded. |

Both failure checks found the same incoming client socket at B, the gateway still connected to B and both VPN defaults present. Android logged no new path events during either suite. The delayed control ran on B without restarting a relay, changing the client or increasing capacity. It passed system DNS, UDP, five-second TCP exchanges, 2 MiB HTTPS downloads with verified SHA-256 over both address families and DoH over IPv6. The runner preserved the initial failure and exited with status 1.

## DNS confirmation run

In a second run the gateway removed one expired entry at 45.327 seconds, admitting the IPv6 HTTPS flow. At 48.743 seconds it denied a new IPv4 DNS flow. Of the 32 occupied slots, **24 held one DNS request and one matching reply each**. All 24 replies were at least two seconds old, 22 at least five seconds old and 14 at least a minute old. No answered DNS entry at this check had a repeated request or more than one reply.

The second gateway counted a match only when the UDP request to port 53 and the reply were on the same flow, with the same transaction ID, one question, standard opcode and the expected QR bits. It compared these fields in memory. It did not compare the question text. DNS counts can include Android background traffic.

Five IPv4 and two IPv6 DNS admissions failed. At 66.771 seconds the next cleanup removed nine entries. The application suite completed successfully and the runner exited with status 0. The two runs show how expiry timing can shift the visible symptom. Both runs kept the same gateway limit.

## Diagnostic method

The [aggregate](evidence/android-capacity-stage-eight.json) identifies the client APK, relay and gateway binaries and modified diagnostic sources by SHA-256. Each run used a fresh Android 15/API 35 x86_64 emulator in isolated Linux namespaces without a public uplink. The APK and the base [test harness](https://github.com/pluseight8/keystone/tree/c28b138a061680093f53c947b6d7f239d65193bc/net/platforms/android) came from `c28b138`. The two relays used the original `c6042ed` worker.

Only the gateway used a temporary binary with counters in `ip_link.rs`. The two local harness changes selected that executable and added phase markers and a delayed control. Both diagnostic builds used Rust 1.99.1 on Linux x86_64 and `cargo build --locked --offline --release -j2 --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node` in a separate archive of `c6042ed`. The diagnostic sources are local. The following steps describe the instrumentation.

1. For each flow entry record whether the gateway saw a reply and a client TCP acknowledgement. For the second run, count repeated DNS requests, multiple replies and single matches separately. At each attempt to create a grant, count occupancy before and after the existing cleanup. Immediately before admission, classify the remaining entries, record time to the earliest expiry and count denials by service and IP family. Preserve the existing lifetime, capacity and admission rules.
2. Follow the [early direct test](android-relay-stage-eight.md#repeat-from-the-checkout) with the gateway command in the [emulator fixture](../../net/platforms/android/emulator_internet.py) using the diagnostic executable. Mark the beginning of each phase. Record only counts and relative times.
3. If the retry also fails, start one further suite at 132 seconds after the cut. Require the original direct IPv4 listener to work before VPN setup and after Disconnect. Keep the failed initial response in the result even if the late suite passes.

In each run the direct IPv4 listener received one connection and one byte before the VPN and again after Disconnect. No protected probe reached it. These samples cover one listener on a private test network. The diagnostic counters add processing time. Neither the recovery time nor the observed mix of DNS and TCP traffic predicts behavior on a physical handset or other gateways.

## Recovery checks with the revised worker

**All five runs passed the first full application suite through B without a retry.** The [revised flow table](../../net/crates/keystone-node/src/ip_link.rs) can retire one eligible DNS entry when the table remains full after normal cleanup. It selects the oldest matching reply at least five seconds old. A repeated request on that flow makes it ineligible. The fixture kept the 32-entry limit.

The [recovery aggregate](evidence/android-capacity-recovery-stage-eight.json) identifies the APKs and Linux workers by SHA-256. These were five new isolated Android 15 x86_64 guests on 12 December 2026. Each run used the indicated worker for both relays and the gateway. The [early test](../../net/platforms/android/emulator_relay_direct.py) measured elapsed seconds from requesting the cut of A's gateway link. The times include polling and probe startup.

| Run | APK code | Worker | Client observed at B | Exit authenticated | Fresh IPv4 TCP echo | Direct probes with A confirmed at both ends |
|---|---:|---|---:|---:|---:|---:|
| 1 | 12 | Preliminary | 14.4986 s | 14.8512 s | 15.3986 s | 3/3 |
| 2 | 13 | Preliminary | 15.7420 s | 16.2038 s | 16.5168 s | 3/3 |
| 3 | 13 | Final | 14.7194 s | 15.2429 s | 15.6014 s | 3/3 |
| 4 | 14 | Final | 15.1374 s | 15.5379 s | 15.9100 s | 3/3 |
| 5 | 12 | Final | 13.2387 s | 13.6252 s | 14.1088 s | 2/3 |

Each run passed the same checks through A before the cut and B immediately after the fresh echo. The probe verified system DNS, UDP replies, five-second TCP exchanges and 2 MiB HTTPS downloads by SHA-256 over both address families, plus DoH over IPv6 and certificate scope. This covered 20 verified downloads. DNS record counts in the aggregate describe the transport family used for the query. At each backup check, B still saw the gateway and the same incoming client socket, A still lacked the gateway, both VPN defaults were present and Android had logged no new path events during the suite.

All 15 early direct IPv4 probes and the 10 direct checks after the suites timed out. The listener saw zero connections and zero bytes from them. It received one connection and one byte before VPN setup and again after Disconnect in each run. Fourteen early probes confirmed the original client path through A at both boundaries. The last probe in run 5, from 8.0568 to 10.8813 seconds, confirmed it only at the start. In all five runs a separate echo to the unavailable exit timed out while the original path was confirmed at both ends. These checks cover discrete samples at one direct listener.

In the [earlier code 12 comparison](android-relay-stage-eight.md#separate-checks-during-the-first-16-seconds), all three runs that reached the immediate backup suite timed out on IPv6 HTTPS. The same code 12 APK passed here with each revised worker. The new runs changed the workers on both relays and the gateway together. They did not count reclaimed entries or isolate the effect of one code change. This small emulator series cannot establish a recovery deadline or physical handset reliability.
