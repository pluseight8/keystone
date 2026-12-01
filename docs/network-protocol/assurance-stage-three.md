# Stage three protocol acceptance records

## Reproduce stage three

From the repository root, build the locked Linux binary and check the frozen vectors. Record the SHA-256 of your executable and use that same binary throughout the Linux fixtures. Record the digest and signing profile of the APK installed on the Android fixture. Local Android builds use a new temporary signing key each time.

```sh
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node
sha256sum net/target/release/keystone-node
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
python3 net/platforms/linux/full_ip_lab.py \
  --binary net/target/release/keystone-node --result /tmp/knp-full-ip.json
```

Read the [Linux fixture prerequisites](../../net/platforms/linux/README.md#reproducible-local-acceptance), then follow the [fixed-underlay system VM check](../../net/platforms/linux/README.md#qemu-vm-acceptance), [Economy packet observer](economy-stage-three.md), and [Android emulator and physical-device procedures](../../net/platforms/android/README.md). Run each network fixture in its documented disposable environment. Use the positive direct-traffic controls before drawing conclusions about blocked traffic. The Android decoy check and the Linux VM capture have different coverage.

Run the [mixed workload](../../net/platforms/linux/README.md#mixed-workload-and-progress) in a fresh output directory with uninterrupted host uptime. While it runs, report the actual duration recorded in `mixed.status.json` with its sample time. After it exits, check `lifecycle.json` for the controller outcome. Require a completed `mixed.json` with the full interval before reporting a 24-hour pass. To publish evidence, copy aggregate counters, UTC times, tool versions, fixture boundaries and public artifact digests. Keep local profiles, packet payloads, private keys, dashboard tokens and host-specific paths in the test environment. [Stage-three report](verification-stage-three.md) · [Public evidence summary](evidence/stage-three.json)

## Legacy TypeScript network checks

Stage two stopped the combined legacy run after 210 seconds while Vitest still showed its startup banner. The first large test in that run explicitly allows 300 seconds. A traced repeat of that first test alone passed after 217.120 seconds, explaining why a 210-second stop can occur during healthy execution. Stage three's first bounded combined run reached test verdicts after 244.95 seconds. Three cases passed and Personal AI host discovery timed out for the tablet in the large test. The successful trace shows the tablet starting a new connection during inference after host restore, while the phone reused its established connection. The stopped stage-two log has no per-command trace to establish which phase it reached.

A deterministic regression delayed transport dispatch beyond the reply timeout. The original implementation failed discovery and produced an unhandled rejection while the transport was still working. The default reply window is five seconds and a disconnected Hyperswarm peer can spend eight seconds on direct connection establishment. The runtime now registers the request before dispatch and starts its reply timer after dispatch succeeds. It accepts a signed reply arriving before dispatch completes and removes pending requests on dispatch failure or close. A combined repeat on the original code passed all four cases in 233.57 seconds, so the baseline tablet failure was intermittent. The deterministic regression establishes one failure mechanism at the affected phase. Exact transport timing for the failed request remains unknown. [Discovery code](../../packages/core/src/ai/personal-mesh.ts) · [Discovery regression](../../packages/core/src/ai/personal-mesh.test.ts) · [Legacy real-network cases](../../packages/core/src/testing/real-network.test.ts)

After the fix, the combined run passed all four cases in 259.62 seconds. The first large test took 211.183 seconds by itself within that run. All eight Personal AI Mesh cases and the core TypeScript type check passed.

From the repository root, run the two legacy files in an isolated loopback network. This command assumes the TypeScript dependencies are installed. Set `KEYSTONE_NETWORK_TIMELINE=1` on `unshare` to record fixture timings during diagnosis. The 490-second process deadline leaves time beyond the longest case's limit for subsequent cases and cleanup.

```sh
cd packages/core
timeout --kill-after=15s 490s unshare -Urn sh -c 'ip link set lo up && exec node_modules/.bin/vitest run src/testing/gateway-real-network.test.ts src/testing/real-network.test.ts --reporter=verbose --testTimeout=180000 --hookTimeout=180000 --pool=threads --maxWorkers=1 --minWorkers=1'
node_modules/.bin/vitest run src/ai/personal-mesh.test.ts --pool=threads --maxWorkers=1 --minWorkers=1
node_modules/.bin/tsc --noEmit -p tsconfig.json
```

## Linux IPv6 path MTU

The fixture exercises a Linux client TUN, a pinned KNP exit, the exit's IPv6 SNAT and a routed UDP and TCP service. A private 1280-byte outer veth carries either TLS over TCP over IPv6 or QUIC over UDP over IPv6. The inner TUN MTU is 1280 bytes. The outer path cannot carry an entire inner packet and the extra transport framing in one IP packet. TCP segmentation and TLS stream framing allow delivery at the inner MTU. QUIC sends frames that exceed its datagram limit through a bounded ordered stream queue. [Linux fixture](../../net/platforms/linux/ipv6_pmtu_lab.py) · [QUIC framing](../../net/crates/keystone-transport/src/quic.rs) · [RFC 8200 §5](https://www.rfc-editor.org/rfc/rfc8200.html#section-5)

A separate routed egress has a 1500-byte uplink and a 1280-byte downlink. The fixture establishes an actual UDP mapping through the tunnel and emits a larger diagnostic datagram on the corresponding translated source tuple. The router kernel generated ICMPv6 Packet Too Big with type 2, code 0 and MTU 1280. The return passed through the exit, crossed the tunnel and reached the original client UDP socket as `EMSGSIZE` in its error queue. The client exchanged 1232-byte UDP payloads before and after the error, and its own kernel rejected 1233 bytes at the configured inner MTU. TCP uploaded and downloaded 1,048,576 bytes each with exact payload comparisons. [RFC 4443 §3.2](https://www.rfc-editor.org/rfc/rfc4443.html#section-3.2) · [RFC 8201](https://www.rfc-editor.org/rfc/rfc8201.html)

The fixture passed with both transports on Linux with a 7.2.15 kernel inside local user and network namespaces and used an IPv6-only topology. Run it from the repository root with `/dev/net/tun`, unprivileged user namespaces, Python 3.12 or newer, iproute2, nftables and util-linux available.

```sh
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node
for outer in tls quic; do
  timeout --kill-after=5s 160s python3 net/platforms/linux/ipv6_pmtu_lab.py \
    --outer "$outer" --binary net/target/release/keystone-node \
    --result "/tmp/keystone-ipv6-pmtu-$outer.json"
done
```

## Crash during epoch change

The Unix integration test starts a new process with a persisted test identity. It sends an epoch-zero record to the existing session and seals the first epoch-one record locally. It receives `SIGKILL` before the peer opens epoch one. The restarted process verifies the same identity and a separately pinned responder identity. It derives a new session and ephemeral X25519 public key. Both sessions use identical plaintext at matching epoch and counter values. Their ciphertext bytes differ even with the AEAD tags removed, which checks that additional authenticated data alone cannot explain the difference. The new session rejects both stale records, retains epoch zero after the failed epoch-one record and accepts one fresh transition. It then rejects a fresh record's duplicate. [Crash regression](../../net/crates/keystone-proto/tests/session_recovery.rs)

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-proto --test session_recovery
```

## Native acceptance still pending

Windows needs a native Windows VM or host and a trusted Wintun runtime with a controlled native peer. Apple needs a macOS build host with Xcode and appropriately provisioned targets and devices. Follow the platform-specific instructions for native build, pairing, OS route verification, packet capture and recovery. [Windows acceptance](../../net/platforms/windows/README.md#native-acceptance-in-a-disposable-windows-vm) · [Apple acceptance](security-verification.md#apple-native-acceptance) · [Native peer fixture](security-verification.md#native-peer-fixture)
