# Android recovery when a relay stays online

On 12 December 2026 the [code 11 client](https://github.com/pluseight8/keystone/commit/967680076ab9ee499d6670d16d666117f374ac80) stayed connected to relay A after A lost its route to the selected exit. Code 12 recovered through approved relay B without changing exits, switching radios, stopping A or needing user input.

The [Android worker](../../net/platforms/android/native/src/lib.rs) checks the selected exit every three seconds. Code 11 attempted repair through the same reachable neighbor. With an approved alternative, code 12 lets the node repair the route and moves to the next contact after three consecutive inactive checks. A successful check resets the count. Recovery time includes failure detection, retry delay and authentication.

The [follow-up capacity tests](android-capacity-stage-eight.md) explain why a successful fresh TCP echo could be followed by an IPv6 HTTPS timeout. Those tests used an updated gateway. The observations below describe the earlier gateway.

## Measured recovery

Both relays reached the same pinned test gateway inside an isolated Linux lab with no public uplink. We approved B's signed invitation through Android's file picker. Separate TCP bridges kept both gateway links open while idle. After verifying service through A, we closed only its gateway link and refused new connections there.

| Run | Scheduled echoes with A cut off from the exit | First observation of client at B | Android authenticated the exit | First fresh echo completed | Scheduled echoes on healthy B |
|---|---:|---:|---:|---:|---:|
| Code 11 | 0/10 | None | None through B | None | 10/10 after stopping A |
| Code 12 | 8/10 | 15.2045 s | 15.7044 s | 16.1024 s | 10/10 |

Each interval lasted 130 seconds. We ran code 12 first. We scheduled fresh IPv4 TCP echoes at 4, 12, 22, 32, 45, 60, 78, 97, 117 and 127 seconds with a 1.5-second connect timeout. The first two code 12 attempts timed out. The next eight succeeded. The [aggregate](evidence/android-relay-stage-eight.json) includes actual probe times and binary hashes.

The code 12 times use a host monotonic clock starting at the request to cut A's gateway link. They include polling delay. B last reported no client at 15.0479 seconds. Android's exit authentication was still unconfirmed at 15.5765 seconds. The extra echo began at 15.7795 seconds on the same clock, once both were confirmed on the original network generation. Its completion includes probe startup.

For code 11, all 119 checks saw the original incoming TLS socket at A. At each check B still saw the gateway and had no client. After this interval we stopped A for a separate positive control. A fresh echo succeeded 8.4032 seconds after A stopped, including two timeouts and retry delays.

The [probe app](../../net/platforms/android/probe/VpnProbe.java) verified system DNS, UDP, five-second TCP exchanges and 2 MiB HTTPS downloads by SHA-256 over both families through each relay. It also checked DoH over IPv6 and certificate scope. Both VPN defaults were present at every scheduled attempt.

Each run had four protected checks against a direct IPv4 listener, one per suite and one at least 36 seconds into each interval. None reached it. It received one connection and one byte before the VPN and again after Disconnect. The direct checks missed the initial code 12 outage and can miss brief drops between samples. Stream continuity, worst-case recovery time, carrier behavior and battery cost remain open.

## Separate checks during the first 16 seconds

The [early check](../../net/platforms/android/emulator_relay_direct.py) used four fresh guests on code 12. It started the backup suite immediately after the fresh echo. The main comparison waited until the 130-second interval ended. The early runner scheduled up to three direct IPv4 TCP probes with a 2.5-second connect timeout. A test exit echo between probes one and two timed out in each run. For the timed attempts below, both checks around each request found both VPN defaults, the original client socket at A, the missing A-to-exit link and no client at B.

| Run | Direct attempts in seconds after the cut | Client at B, s | Fresh echo, s |
|---|---|---:|---:|
| 1 | 0.193–2.809, 4.606–7.347, 7.429–10.129 | 14.639 | 15.402 |
| 2 | 0.193–2.823, 4.807–7.547, 7.613–10.275 | 15.003 | 15.733 |
| 4 | 0.193–2.990, 4.988–7.719, 7.824–10.787 | 13.469 | 14.268 |

All 9 timed direct attempts timed out. The listener saw zero connections and zero bytes from them. It worked before connecting in each run and after Disconnect in the last run. Only attempts with matching path checks at both ends are counted. The checks cover one IPv4 listener and leave gaps before the switch.

Runs 1 and 2 stopped before Disconnect. IPv4 passed. IPv6 DNS, UDP and five-second TCP passed, then the IPv6 HTTPS connection timed out after five seconds both times.

Run 3 stopped earlier because it could no longer confirm the original path after probe three. Its timings were unavailable. For run 4 the runner recorded the path at both boundaries of each probe, requiring at least two direct attempts before the transition. The same IPv6 HTTPS timeout recurred. The next IPv4 echo succeeded. A repeat of the suite failed during resolution of the IPv4 test name. The following numeric IPv4 echo timed out. Both status checks found the same incoming client socket at B, the gateway still connected to B, both VPN defaults and no new path events. The runner exited with an error after checking Disconnect. The [later diagnostic runs](android-capacity-stage-eight.md) recorded new-flow denials at the gateway during these symptoms.

## In-place update

On a separate fresh guest, the [upgrade test](../../net/platforms/android/emulator_upgrade.py) used the same two Stage Eight test APKs. Android rejected a differently signed code 12 copy (`INSTALL_FAILED_UPDATE_INCOMPATIBLE`) and kept code 11 and its public NodeId intact. The genuine code 12 installed in place and retained that NodeId.

The [peer smoke test](../../net/platforms/android/emulator_smoke.py) repeated the upgrade on another guest after manually entering a peer, connecting and disconnecting. Code 12 retained the device NodeId, peer pin and TLS contact. It stayed stopped until Connect. TCP and UDP echoes matched on both IP families before and after the update. Each Disconnect removed guest tunnel routes. Named profile collections, exit profiles, Stage Seven upgrades and physical arm64 devices remain unverified.

## Repeat from the checkout

Use the [Android build prerequisites](../../net/platforms/android/README.md#build), [gateway tools](../../net/platforms/android/README.md#full-internet-acceptance) and a fresh English AOSP API 35 x86_64 AVD for each run. Prepare both APKs before entering the private namespace. Default builds use a different temporary test signer each time.

```bash
export RUSTUP_TOOLCHAIN=1.99.1
export lab="$(mktemp -d)" KNP_OUTER_NETNS="$(readlink /proc/self/ns/net)"
export TOKIO_WORKER_THREADS=2
git archive c6042edd02be118abd5110215c30317489f33115 net | tar -xf - -C "$lab"
CARGO_TARGET_DIR="$lab/target" cargo build --locked --release --manifest-path "$lab/net/Cargo.toml" -p keystone-node --bin keystone-node
mkdir "$lab/old"
git archive 967680076ab9ee499d6670d16d666117f374ac80 net | tar -xf - -C "$lab/old"
"$lab/old/net/platforms/android/build.sh" "$lab/code11.apk"
mkdir "$lab/code12"
git archive c28b138a061680093f53c947b6d7f239d65193bc net | tar -xf - -C "$lab/code12"
"$lab/code12/net/platforms/android/build.sh" "$lab/code12.apk"
unshare --user --map-root-user --net --pid --fork --mount-proc bash
```

Follow the [private emulator setup](android-idle-stage-eight.md#repeat-the-measurement) from the namespace check through guest boot. Require no IPv4 or IPv6 default route. Add `-no-window -no-skin` and use `-memory 1536`. Emulator 37.3.10 raised RAM to 2,560 MiB. Stop before APK installation. The [runner](../../net/platforms/android/emulator_live_relay.py) installs both apps, disables virtual mobile data and selects AndroidWifi.

```bash
python3 net/platforms/android/emulator_live_relay.py \
  --serial emulator-5578 --adb-port 5187 --apk "$lab/code12.apk" \
  --binary "$lab/target/release/keystone-node" --evidence "$lab/result12"
```

On a second empty guest use `--apk "$lab/code11.apk" --evidence "$lab/result11" --expect-stalled`. This requires the historical failure and then stops A. The default run fails if recovery requires stopping A. Each new evidence directory receives a summary. Keep raw logs private. Discard test guests and stop private ADB servers afterwards.

For the early checks, use a fresh guest each time. Choose a new evidence directory for each run. If the initial backup suite fails, the runner records the relay status, tries one fresh echo and repeats the suite once. It saves the follow-up alongside the failed result and exits with an error even if the retry succeeds. Keep raw logs private.

```bash
python3 net/platforms/android/emulator_relay_direct.py \
  --serial emulator-5578 --adb-port 5187 --apk "$lab/code12.apk" \
  --binary "$lab/target/release/keystone-node" --evidence "$lab/early12"
```

For the update check, build both APKs with the [same dedicated test signer](../../net/platforms/android/README.md#android-alpha-test-client) and a second code 12 APK with the default temporary signer. Use a fresh guest.

```bash
python3 net/platforms/android/emulator_upgrade.py \
  --serial emulator-5578 --adb-port 5187 --from-version 11 --to-version 12 \
  --baseline "$lab/code11.apk" --upgrade "$lab/code12.apk" --foreign "$lab/other12.apk"
```

For the populated peer profile, use another fresh guest and the two APKs signed with the same test key.

```bash
python3 net/platforms/android/emulator_smoke.py \
  --serial emulator-5578 --adb-port 5187 --upgrade-from "$lab/code11.apk" \
  --apk "$lab/code12.apk" --binary "$lab/target/release/keystone-node"
```
