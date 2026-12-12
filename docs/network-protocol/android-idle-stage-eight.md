# Android peer traffic with the screen off

Economy exchanged 3,682 IP bytes in 135 seconds on the emulator's private peer link. Normal exchanged 5,630 and Low Latency 8,292. This was one fixed-order comparison on 12 December 2026. It cannot establish battery drain, mobile billing, prolonged Doze behavior or a latency benefit.

The [aggregate](evidence/android-idle-stage-eight.json) identifies both binaries from [c6042ed](https://github.com/pluseight8/keystone/commit/c6042edd02be118abd5110215c30317489f33115) by SHA-256. One Android 15/API 35 x86_64 AVD (AE3A.240806.019, emulator 37.3.10, KVM, two vCPUs, 2 GiB, 720 × 1280 at 320 dpi, GPU off) kept the same identity and paired Linux worker. Mobile data was off. AndroidWifi was unmetered. Each row started a new authenticated personal peer connection.

| Mode in run order | Screen-off seconds | IP bytes up / down | IP packets | TCP payload bytes, both ways | UI seconds | New RTT observations |
|---|---:|---:|---:|---:|---:|---:|
| Economy | 134.9978 | 1,867 / 1,815 | 27 | 2,278 | 140.29 | 1 |
| Normal | 135.0023 | 2,895 / 2,735 | 41 | 3,498 | 140.36 | 7 |
| Low Latency | 134.9999 | 4,438 / 3,854 | 57 | 5,328 | 140.32 | 14 |

Up means Android to peer. The Linux namespace's loopback output counters selected only the peer's TLS port. IP totals include headers and ACKs. TCP payload is the change in the peer socket's encrypted bytes received and sent. Each interval had 28 observations spaced five seconds apart. The same socket was present at every check. Android reported Asleep at both boundaries. The runner made no ADB calls during sampling.

The [client's counters](../../net/platforms/android/MainActivity.kt) span the slightly longer interval from before backgrounding to after waking. Own application and transit byte deltas were zero. There were no observed redials, path losses or reauthentications. Each wake delivered four fresh echoes over IPv4 and IPv6 using TCP and UDP. Each Disconnect removed the guest TUN routes. These checks cover fresh transactions. They leave continuity of an existing application socket untested.

## Automated comparison on code 14

A [second comparison](evidence/android-idle-v14-stage-eight.json) used the test APK and Linux worker from [5596d2b](https://github.com/pluseight8/keystone/commit/5596d2bb941ae49f5a10fe7ee36262bd73d3ffdd) on 12 December. The guest ran Android 15/API 35 x86_64 AE3A.240806.019 on emulator 37.3.10 with KVM, two cores and GPU off. The emulator raised the requested 1,536 MB of RAM to 2,560 MB. A fresh AVD had no public uplink. The runner disabled mobile data, used unmetered AndroidWifi and checked the mode selector and effective resource profile separately.

| Mode | Screen-off seconds | IP bytes up / down | Total IP bytes | Packets | TCP payload bytes | UI seconds | New RTT observations |
|---|---:|---:|---:|---:|---:|---:|---:|
| Economy | 135.0000 | 1,611 / 1,558 | 3,169 | 23 | 1,973 | 140.38 | 1 |
| Normal | 135.0007 | 2,639 / 2,478 | 5,117 | 37 | 3,193 | 140.28 | 7 |
| Low Latency | 135.0012 | 4,694 / 4,163 | 8,857 | 62 | 5,633 | 140.21 | 14 |

Each interval started on its own authenticated connection. All 84 socket checks were consistent within their interval. Both screen state checks per interval returned Asleep. Own and transit counters did not increase. The runner observed no new path events and verified all 12 wake echoes and all three TUN removals. The two comparisons used the same mode order. Background traffic timing and guest configuration can affect the byte totals. These data cannot measure battery life or establish a change in energy consumption between releases.

To repeat, use a fresh English guest with the isolated setup below, stopping before APK installation. Use the current runner, a matching peer binary and the APK under test. Set `KNP_OUTER_NETNS` before entering the namespace. Keep the emulator, ADB and peer there. The automated comparison runs after the ordinary peer smoke checks and requires a new output file. The result contains aggregates only.

```bash
python3 net/platforms/android/emulator_smoke.py \
  --serial emulator-5578 --adb-port 5187 --binary "$WORKER" --apk "$APK" \
  --compare-idle "$lab/idle.json"
python3 net/platforms/android/idle_counters.py --check "$lab/idle.json"
```

## Code 15 repeat

In the [code 15 emulator test](evidence/android-idle-v15-stage-eight.json), each mode kept the authenticated personal peer socket at the five-second checks. During roughly 135 seconds with the screen off, Economy used 3,169 IP bytes, Normal used 5,117 and Low Latency used 8,672. The interface recorded 1, 7 and 14 new RTT samples respectively. New TCP and UDP transactions succeeded on both IP families after each wake. This measures a personal peer over virtual Wi-Fi. Foreground-only nearby participation stops on Home. Neither result measures electrical energy.

## Code 16 repeat

The [code 16 comparison](evidence/android-idle-v16-stage-eight.json) recorded 3,169 IP bytes over 23 packets in Economy, 5,117 over 37 in Normal and 8,159 over 56 in Low Latency. UI RTT sample counts increased by 1, 7 and 14 across the slightly longer observation intervals. The guest used unmetered virtual Wi-Fi and mobile data was off. The foreground-only local discovery session was inactive. The repeated order and single short sample per mode limit comparisons.

## Check the published numbers

From the repository root, run the [counter helper](../../net/platforms/android/idle_counters.py) offline. It recomputes directional sums and checks the recorded timing, connection state and wake results. The aggregate contains no raw time series.

```bash
python3 net/platforms/android/idle_counters.py --check docs/network-protocol/evidence/android-idle-stage-eight.json
python3 net/platforms/android/idle_counters.py --check docs/network-protocol/evidence/android-idle-v14-stage-eight.json
python3 net/platforms/android/idle_counters.py --check docs/network-protocol/evidence/android-idle-v15-stage-eight.json
python3 net/platforms/android/idle_counters.py --check docs/network-protocol/evidence/android-idle-v16-stage-eight.json
```

## Repeat the measurement

Use the [Android build prerequisites](../../net/platforms/android/README.md#build), Rust 1.99.1, KVM, Python 3.12+, iproute2, nftables and a fresh disposable English AVD named KNPIdle. The commands below rebuild the measured sources with a new test signer. Record the new hashes. The original run drove a headless guest through UI automation. This repeat uses the same controls manually in a visible guest. Keep the emulator, ADB and peer in the same private namespace.

```bash
export RUSTUP_TOOLCHAIN=1.99.1
export lab="$(mktemp -d)" KNP_OUTER_NETNS="$(readlink /proc/self/ns/net)"
git archive c6042edd02be118abd5110215c30317489f33115 net | tar -xf - -C "$lab"
export CARGO_TARGET_DIR="$lab/target"
cargo build --locked --release --manifest-path "$lab/net/Cargo.toml" -p keystone-node --bin keystone-node
"$lab/net/platforms/android/build.sh" "$lab/client.apk"
sha256sum "$lab/client.apk" "$lab/target/release/keystone-node"
unshare --user --map-root-user --net --pid --fork --mount-proc bash
```

Inside that shell, use the [isolated modem fixture](../../net/platforms/android/README.md#stage-three-handover-fixture). Verify the namespace changed before configuring its links. Both default-route queries must be empty.

```bash
[[ -n $KNP_OUTER_NETNS && $(readlink /proc/self/ns/net) != "$KNP_OUTER_NETNS" ]] || exit 1
ip link set lo up
ip link add modem-fixture type dummy
ip link set modem-fixture up
ip -6 addr add fd73:1::1/128 dev modem-fixture nodad
ip route show default
ip -6 route show default
export PATH="$ANDROID_HOME/platform-tools:$PATH" ANDROID_ADB_SERVER_PORT=5187
adb -P 5187 start-server
"$ANDROID_HOME/emulator/emulator" -avd KNPIdle -port 5578 -no-audio -no-snapshot -no-boot-anim \
  -no-metrics -gpu off -feature -Vulkan -cores 2 -memory 2048 -accel on &
guest=(adb -P 5187 -s emulator-5578)
"${guest[@]}" wait-for-device
until [[ $("${guest[@]}" shell getprop sys.boot_completed) == 1 ]]; do sleep 1; done
"${guest[@]}" install "$lab/client.apk"
"${guest[@]}" shell svc data disable
"${guest[@]}" shell svc wifi enable
"${guest[@]}" shell am start -W -n org.keystone.net/.MainActivity
read -r -p 'Test device NodeId > ' pin
python3 net/platforms/android/emulator_peer.py --binary "$lab/target/release/keystone-node" \
  --device-id "$pin" > "$lab/peer.json" &
```

Read the [peer helper's](../../net/platforms/android/emulator_peer.py) local JSON in `$lab/peer.json`. Enter its `node_id` and `10.0.2.2` with the port from `tls`. Keep internet exit mode off. Repeat the following steps for Economy, Normal and Low Latency on the same pair.

1. Select the resource mode, connect, approve the first Android VPN prompt and wait for **Authenticated peer route**. Confirm unmetered Wi-Fi and record the displayed counters. Low Latency uses the Normal profile with a shorter [peer probe interval](../../net/platforms/android/native/src/lib.rs). Record the selected mode separately.
2. Set `mode` to `economy`, `normal` or `low-latency` for the output file. Run the block below. Require Asleep at both checks. The helper creates temporary counter rules in the isolated namespace and removes them after the interval.

```bash
port=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tls"].rsplit(":",1)[1])' "$lab/peer.json")
output="$lab/${mode:?set mode}.json"
"${guest[@]}" shell input keyevent KEYCODE_HOME
"${guest[@]}" shell input keyevent KEYCODE_SLEEP
sleep 1
"${guest[@]}" shell dumpsys power | grep mWakefulness=
python3 net/platforms/android/idle_counters.py --sample "$port" > "$output"
"${guest[@]}" shell dumpsys power | grep mWakefulness=
"${guest[@]}" shell input keyevent KEYCODE_WAKEUP
"${guest[@]}" shell wm dismiss-keyguard
"${guest[@]}" shell am start -W -n org.keystone.net/.MainActivity
```

3. Before sending traffic, wait two seconds and read the counters again. Check for new connection events in the guest's `KeystonePath` log. Follow the [peer smoke test](../../net/platforms/android/emulator_smoke.py) to send `ks-verify` to port 9000 on `192.0.2.2` and `2001:db8:1::2` with Android's `nc` and `nc -u`. Require the exact replies `TCP peer: ks-verify` and `UDP peer: ks-verify`. Disconnect, verify that `ip route show table all` in the guest contains no `dev tun0`, then begin the next mode.

After the final row, stop the test emulator with `"${guest[@]}" emu kill`, stop its private ADB server with `adb -P 5187 kill-server` and exit the disposable PID and network namespaces. Retain only aggregate measurements for publication.

## Code 17 repeat

[The next run](evidence/android-idle-v17-stage-eight.json) recorded 3,169, 5,117 and 7,831 IP bytes over 23, 37 and 54 packets, respectively. All three 135-second windows had zero UI transit bytes. The counter changes in the longer UI interval were 1, 7 and 14 RTT samples. Each wake was followed by successful TCP and UDP echoes on both address families. These short virtual Wi-Fi observations cannot predict phone battery use.
