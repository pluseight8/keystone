# Android 15 socket continuity during radio changes

**An ordinary TCP stream closed on return to Wi-Fi in both [code 20 paired runs](#android-code-20--timing-within-the-guest).** A new TCP request worked in 5.73 and 5.70 seconds measured by the host. A socket explicitly bound to the VPN completed all 96 exchanges in both runs. Applications should be prepared to reconnect after a network change. Check the outcome of an interrupted operation before submitting it again.

## Code 13 baseline

Both completed cellular-to-Wi-Fi transitions closed the ordinary application's open TCP connection. A new TCP request succeeded in 6.76 and 5.15 seconds respectively. In each pair the socket explicitly bound to Android's VPN completed all 96 exchanges.

The [aggregate](evidence/android-handover-stage-eight.json) covers all three attempts on 12 December 2026 with Keystone 0.1.12-alpha-test, code 13, and the Linux worker from [6b84fa9](https://github.com/pluseight8/keystone/commit/6b84fa9a2347944235d65cb056f59881715fe640). It includes the SHA-256 of both binaries.

## What the two sockets measured

Before each transition the [probe app](../../net/platforms/android/probe/VpnProbe.java) opened two independent IPv4 TCP connections through the same VPN. One used normal Android socket routing. For the other, the app checked that its active network was a VPN and called `Network.bindSocket` before connecting. The app opened the bound socket first in attempt 1 and second in attempts 2 and 3. Both connections had to return a verified echo before the radio change.

| Attempt | Transition | Exit authenticated | Fresh TCP echo | Ordinary replies | Bound replies |
|---|---|---:|---:|---:|---:|
| 1 | Wi-Fi → cellular | 0.77 s | 0.91 s | 96 | 96 |
| 1 | Cellular → Wi-Fi | 6.60 s | 6.76 s | 14, closed | 96 |
| 1 | Wi-Fi → cellular, screen asleep | 0.79 s | 1.02 s | 96 | 96 |
| 3 | Wi-Fi → cellular | 0.80 s | 1.17 s | 96 | 96 |
| 3 | Cellular → Wi-Fi | 5.00 s | 5.15 s | 15, closed | 96 |
| 3 | Wi-Fi → cellular, screen asleep | 0.78 s | 1.27 s | 96 | 96 |

**Attempt 2 timed out** during the 40-second wait for the first authenticated cellular network. After Wi-Fi loss the last recorded network state was `underlay-Unknown`. Neither held socket had a recorded final outcome. The runner exited with status 1. Attempt 3 repeated that opening order on a fresh guest.

Reply counts are cumulative per socket, including replies before the trigger. Each exchange used 8 KiB, a 250 ms pause and an 18-second read timeout. The probe never replayed a failed exchange. Both early closes reported `SocketException`. One verified bound reply took 4,190 ms in attempt 1 on return to Wi-Fi. It was the only verified exchange over 3,500 ms. The two completed runs exited with status 0 because the [runner](../../net/platforms/android/emulator_handover.py) records early closures as outcomes.

Times start before the host requests the radio change and include polling. Authentication requires the selected network and a verified exit on that network generation. The fresh echo uses a third connection. On the sleep rows the runner confirmed Asleep or Dozing before the change and after authentication, then woke the guest before sending the fresh request.

## Direct and application checks

Each completed run tested a reachable direct IPv4 listener before VPN setup and after Disconnect. Eight protected probes per run timed out with no additional connections or bytes at the listener. Checks covered setup before authentication, each radio change, both radios off, restored Wi-Fi, the first application suite and a stopped gateway. Attempt 2 completed only the initial positive control and the protected setup check.

In every attempt the first readiness echo timed out before initial success. With both radios off, the fresh IPv4 echo failed and both VPN defaults remained. After restoring Wi-Fi the next verified echo arrived in 5.41 and 5.49 seconds. Both completed runs saw two further readiness timeouts after the separate gateway restart before a fresh echo succeeded.

Each completed run passed two application suites, one before and one after the gateway restart. Each suite verified system DNS, UDP replies, five-second TCP exchanges and 2 MiB HTTPS downloads by SHA-256 over both address families, plus DoH over IPv6 and rejection of the test certificate outside its configured scope. WebView HTTPS passed once per completed run before the restart. All 134 [service](../../net/platforms/linux/internet_fixture.py) records across the three attempts showed an expected gateway source.

These are emulator observations on one app and one private service. They do not establish why the ordinary sockets closed, guarantee continuity for other apps or measure physical carrier handover. The direct probes sampled one IPv4 listener. Dual-stack checks ran after Wi-Fi restoration and gateway restart.

## Repeat from the checkout

Use the [Android build prerequisites](../../net/platforms/android/README.md#build), [gateway tools](../../net/platforms/android/README.md#full-internet-acceptance) and a fresh English AOSP API 35 x86_64 AVD for each attempt. The original guests ran image AE3A.240806.019 on emulator 37.3.10 with two virtual cores. The emulator raised the requested 1,536 MiB to 2,560 MiB.

```bash
export RUSTUP_TOOLCHAIN=1.99.1
export lab="$(mktemp -d)" KNP_OUTER_NETNS="$(readlink /proc/self/ns/net)"
git archive 6b84fa9a2347944235d65cb056f59881715fe640 net | tar -xf - -C "$lab"
CARGO_TARGET_DIR="$lab/target" cargo build --locked --release --manifest-path "$lab/net/Cargo.toml" -p keystone-node --bin keystone-node
"$lab/net/platforms/android/build.sh" "$lab/code13.apk"
unshare --user --map-root-user --net bash
```

In that shell follow the [isolated guest setup](android-idle-stage-eight.md#repeat-the-measurement) from the namespace check through guest boot, including the dummy modem link. Require empty IPv4 and IPv6 default routes. Use `-no-window -no-skin -memory 1536` and stop before installing either app. The command below uses the example setup's private ADB port and emulator serial.

```bash
python3 "$lab/net/platforms/android/emulator_internet.py" \
  --serial emulator-5578 --adb-port 5187 --apk "$lab/code13.apk" \
  --binary "$lab/target/release/keystone-node" --evidence "$lab/attempt1" \
  --check-backup --check-handover --compare-bound first
```

The [internet runner](../../net/platforms/android/emulator_internet.py) saves and reloads an exit profile with an unreachable primary and imports a signed backup contact for the same gateway. Repeat with `--compare-bound second` on a fresh guest using a new evidence directory each time. Retain failed attempts separately. Keep raw logs private and discard the test guests and private ADB servers.

## Code 17 repeat

[The signed-backup run](evidence/android-v17-stage-eight.json) on an isolated Android 15 emulator used the ordinary probe. Each move to emulated cellular completed the original 96 replies. Fresh TCP worked in 0.95 and 0.96 seconds, including the second move with lockdown. The return to Wi-Fi closed the old socket after 14 replies. The path authenticated in 5.09 seconds and fresh TCP worked in 5.27 seconds. Both VPN default routes remained while both radios were disabled. Restoring Wi-Fi then allowed a fresh TCP exchange after 5.37 seconds. Applications must still handle interrupted connections. No claim is made for physical radios.

## Android code 20 · Timing within the guest

In the [first paired run](evidence/android-v20-paired-first-stage-eight.json), the backup guest completed all three switches and four application suites. A separate setup guest failed its first direct TCP control, so the [Android job](https://github.com/pluseight8/keystone/actions/runs/49114283560/job/151080899427) failed. The runner used the same CI-signed debug APK in each fresh guest. This signature differs from the local test build.

The ordinary socket opened first. A second socket used [Network.bindSocket](https://developer.android.com/reference/android/net/Network#bindSocket(java.net.Socket)) on the active VPN before connecting. Both sockets exchanged verified 8 KiB messages with the same service before the switch. No failed transaction was replayed. Each time below is in milliseconds relative to a [monotonic log marker](https://developer.android.com/tools/logcat) in the guest just before requesting the switch. The separate host timings in the receipt include command and observation delays.

| Destination | Path selected | First dial | Authenticated | Fresh echo | Ordinary replies | Bound replies |
|---|---:|---:|---:|---:|---:|---:|
| Cellular | 271 | 272 | 1,001 | 1,183 | 96 | 96 |
| Wi-Fi | 4,079 | 4,080 | 5,081 | 5,444 | 19 | 96 |
| Cellular, screen asleep | 244 | 245 | 744 | 1,135 | 96 | 96 |

On return to Wi-Fi, 4,079 of the observed 5,444 ms elapsed before Keystone selected that network. The original socket returned its last verified echo at 3,944 ms. A write failed at 4,196 ms with a socket exception, 117 ms after selection and 885 ms before authentication. The bound socket's longest verified exchange took 1,862 ms. The active VPN matched at the start and end of both socket observations. These samples cannot identify who closed the original stream or establish continuous availability in between.

The [second run](evidence/android-v20-paired-second-stage-eight.json) opened the bound socket first. All four fresh guests passed in [the same job](https://github.com/pluseight8/keystone/actions/runs/49117220563/job/151090142607). The two CI jobs built and signed their debug APKs independently.

| Destination | Path selected | First dial | Authenticated | Fresh echo | Ordinary replies | Bound replies |
|---|---:|---:|---:|---:|---:|---:|
| Cellular | 319 | 320 | 820 | 1,082 | 96 | 96 |
| Wi-Fi | 4,127 | 4,130 | 5,136 | 5,503 | 17 | 96 |
| Cellular, screen asleep | 258 | 259 | 759 | 1,152 | 96 | 96 |

The final ordinary reply arrived at 3,988 ms and the write failed at 4,243 ms, 116 ms after selection and 893 ms before authentication. The bound socket's longest exchange took 2,592 ms. The two VPN snapshots matched again. The observed difference survived reversing the socket order. Both ordinary sockets recorded 14 replies from the switch marker onward. An earlier socket can close even while the next connection is recovering.

The [probe](../../net/platforms/android/probe/VpnProbe.java) reports the operation and a fixed error category. The [driver](../../net/platforms/android/emulator_handover.py) checks sequence numbers, complete terminal records and event order. A successful new connection is measured independently of either earlier socket.
