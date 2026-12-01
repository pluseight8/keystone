# Endpoint trust and control-plane verification

This review describes the continuation of the KNP workspace checked out at `face91f39aad869c42a43e549712f3b4a484e94b` on 1 December 2026. The new implementation and verification files were worktree changes. Existing desktop and mobile product traffic continues to use the appropriate product transport unless a platform adapter explicitly installs a KNP route. [Protocol](specification.md) · [Threat model](threat-model.md) · [Testbed](verification-and-testbed.md)

## Protected channels and available keys

| Channel | Where protection starts and ends | Keys and information available on the path |
| --- | --- | --- |
| Neighbor link | From the dialing KNP process to the next KNP process. TCP and QUIC both require TLS 1.3. A leaf certificate contains the neighbor's Ed25519 public key. TLS proof of key possession and the KNP Hello must agree. A configured full NodeId is checked on the dialed side. | Adjacent endpoints each hold their own private device key and the link's traffic keys. The underlay can observe addresses, transport choice, timing and lengths. It can observe the KNP SNI used on that link. A relay reads outer routing metadata because it terminates its adjacent links. [TLS configuration](../../net/crates/keystone-transport/src/cert.rs) · [RFC 8446](https://www.rfc-editor.org/rfc/rfc8446.html) |
| KNP client to exit | Inside the neighbor envelope, from the client's device key to the pinned exit identity. Ed25519 authenticates the transcript. Ephemeral X25519 and HKDF-SHA256 derive both directional traffic keys and a rekey secret. ChaCha20-Poly1305 authenticates the payload, session ID, epoch, counter and flags. | The client and exit derive this session's traffic keys. A relay gets the signed public handshake, ephemeral public keys, source/destination NodeIds, routing hints, class, ciphertext length and timing. It can suppress, delay, duplicate or forward this material. Its private key and neighbor-link keys cannot derive the separate endpoint keys from those public fields under the cryptographic assumptions. [Session implementation](../../net/crates/keystone-proto/src/session.rs) · [Blind forwarding](../../net/crates/keystone-node/src/node.rs) · [RFC 8439](https://www.rfc-editor.org/rfc/rfc8439.html) |
| KNP participant to participant | Uses the same endpoint handshake and record protection with the other participant as the final identity. Local peer authorization is a separate check. | The two participants derive the session secrets. Host packet routing and application delivery admit only the traffic allowed by the local profile. Neighbor identity and forwarding role confer no permission to reach local services. [IP checks](../../net/crates/keystone-node/src/ip_link.rs) |
| Exit to external service | Ordinary network packets leave the exit. KNP protection ends there. HTTPS or encrypted DNS still use the application's own connection and certificate validation to its chosen server. | The exit sees the decrypted IP packet and transport metadata. It can see application plaintext where the application uses plaintext. With HTTPS it sees encrypted application records and destination metadata. The external service observes the exit-side address and terminates its application protocol. KNP uses its identity certificates only inside neighbor transports and installs no root CA in ordinary applications. [Exit handling](../../net/crates/keystone-node/src/node.rs) · [Exit policy](../../net/crates/keystone-policy/src/egress.rs) |

## Session lifecycle

The 1.0 initiator signs the target ID, offered version and capabilities, ephemeral key, nonce and random session ID. The responder signs the combined transcript. The initiator checks the pinned responder and offered capability subset. Peers that legitimately advertise fewer capabilities may still authenticate. An application feature requiring a negotiated bit remains unavailable without it. Rewritten signed parameters fail verification. Installing a fresh session after process restart creates a new ephemeral key and a new session ID even if the device's long-term seed stays the same.

An incoming signed initiation now creates a responder candidate before key possession is confirmed. Up to 128 candidates can wait, at most two per source identity, and a candidate is eligible for 12 seconds. A valid AEAD Data envelope proves possession before the receiver can replace an active session. When a newer candidate is confirmed, it discards older pending candidates for that peer. The initiator now confirms with an ordinary authenticated probe before reporting success. An unauthenticated response leaves the legitimate pending initiator state available. This uses existing wire messages. An earlier client can still send a valid Data message or probe as its first encrypted message. A waiting candidate cannot restore an older active session solely by reusing a signed handshake. [Responder state and confirmation](../../net/crates/keystone-node/src/node.rs) · [Transcript verification](../../net/crates/keystone-proto/src/session.rs)

Records have a 64-packet anti-replay window per receiving epoch. The receiver can also admit its previous epoch and derive a tentative next epoch. Authentication and record validation precede installing that next epoch. The default rekey threshold is 1,048,576 sent records. The derived secret supports continuing the session across epoch changes. Fresh X25519 exchange is necessary to obtain new independent session material after session secret exposure. The proof tests use shortened thresholds to observe 23 epoch changes and error cases, independent of production interval timing. There is no independent cryptographic audit. [Replay and key schedule](../../net/crates/keystone-proto/src/session.rs) · [Key recovery test](../../net/crates/keystone-proto/tests/session_recovery.rs)

## Local administration

The server listens on IPv4 loopback and accepts the exact numeric authority and port printed at startup. A hostname that resolves to loopback is outside that authority. A browser Origin, if present, must equal the numeric listener origin. Requests carrying fetch metadata must be same-origin, apart from direct navigation to the initial page. The API requires a per-run 32-byte random bearer credential before JSON parsing. The server sends no CORS permissions or credential cookies. Its content security policy limits scripts, styles and connections to the local origin, denies framing and forbids form submission. Control responses are noncacheable and omit referers. Response headers complement bearer authentication and the authority check. The status card and settings page use DOM text when presenting untrusted values. [Control server](../../net/crates/keystone-node/src/control.rs) · [Fetch and CORS](https://fetch.spec.whatwg.org/#cors-protocol)

An authenticated local control client may read node status, change profile or volunteer roles, and supply underlay properties where the HTTP server is active. The token grants local control authority. Installed clients must use trusted OS properties for automatic eligibility decisions. The endpoint accepts no key export or key replacement. Relay and exit changes require a persistent usage directory, and exit changes require an explicit policy. The HTTP server bounds live connections to 32 and request JSON to 4,096 bytes. An ordinary local process can still contend for those slots. No claim is made against a compromised local user or process, or for a proxy that exposes this local admin endpoint.

## Controlled results

An initial targeted run completed 39 checks across node, protocol and FFI. After adding same-port recovery, the refreshed x64 PE/DLL passed 40 targeted checks under Wine 11.20. The full Linux workspace passed 64. The Windows build and scoped native acceptance steps have a separate record. [Windows results and commands](../../net/platforms/windows/README.md)

| Verification | Observed result and scope |
| --- | --- |
| Authenticated relay manipulation | A real local authenticated TLS relay hop sent records generated by fixture endpoints. The destination delivered intact packets once, including a reordered packet delayed by 15 ms. The destination did not deliver altered ciphertext, a mismatched source or an exact replay sent with a fresh outer packet ID. It declined a redirected or edited initiation and kept the old live session when a genuine alternate initiation went unconfirmed. A valid new handshake replaced it. Data from the earlier session was not delivered after the replacement. [Relay fixture](../../net/crates/keystone-node/src/session_boundary_tests.rs) |
| Version and key lifecycle | The initiator rejected edits to an originally signed capability and major version without losing the authentic response. Twenty-three epoch changes succeeded in both directions. An old pair of epoch keys stopped receiving. Fresh ephemeral keys under the same seed rejected an earlier record and accepted new counter-zero data. The existing pinned-server certificate and wrong-responder tests also passed. [Protocol recovery](../../net/crates/keystone-proto/tests/session_recovery.rs) · [Protocol unit tests](../../net/crates/keystone-proto/src/session.rs) |
| Browser origin and local authorization | Socket-level assertions covered mismatched authority and Origin, duplicate headers, cross-site metadata and preflight, unauthorized malformed JSON, body limit, a valid same-origin JSON update and protected local status. Headless Chromium 155.0.8059.84 blocked a mutation attempted from a separate loopback origin, and the fixture verified that the profile stayed unchanged. The same browser exercised the strict CSP and static assets, five cards, profile/low latency, independent volunteer roles, restored confirmed permissions after exit denial and hidden settings after token loss. [Control tests](../../net/crates/keystone-node/tests/control_boundary.rs) · [Browser fixture](../../net/platforms/linux/dashboard_lab.py) |
| Memory and work admission | Frame payload, announcement size, hop count, stored announcements, duplicate cache, active neighbor/session limits, pending request sizes, relay queues and socket queues are bounded in code. Existing local admission checks exercised the neighbor capacity and a still-working established neighbor. The local HTTP fixture holds all configured connection slots and verifies service resumes on releasing a slot. These limits prevent unbounded state growth for those structures. A sustained authenticated source can still occupy bounded work slots or degrade availability. This review contains no adversarial CPU-load measurement for a live public network. [Protocol constants](../../net/crates/keystone-proto/src/lib.rs) · [Route budgets](../../net/crates/keystone-router/src/table.rs) · [Existing node integration tests](../../net/crates/keystone-node/tests/e2e_verification.rs) |

Reproduce from the repository root. Add `--offline` if Cargo dependencies are already cached. The last two commands need matching ChromeDriver and Chromium and the browser fixture creates an isolated user/network namespace.

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node -p keystone-proto -p keystone-ffi
node net/conformance/check.mjs
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
python3 net/platforms/linux/dashboard_lab.py
```

## Native peer fixture

This fixture is for a disposable Linux lab VM connected to the Windows or Apple target through an isolated test network. All setup commands operate inside that Linux VM. The example uses outer address `10.89.0.2`, which must already belong to the VM's host-only adapter. Bind the KNP peer only to that interface and enroll the full public pin of the test device. Run the rest as the local unelevated operator. The private pair `10.88.0.2,10.88.0.1` is used exclusively within the tunnel.

```sh
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
sudo ip tuntap add dev ks-peer mode tun user "$(id -un)"
sudo ip link set dev ks-peer mtu 1280 up
sudo ip addr add 10.88.0.2/32 dev ks-peer
sudo ip route add 10.88.0.1/32 dev ks-peer src 10.88.0.2
state=$(mktemp -d)
net/target/debug/keystone-node keygen --state-dir "$state"
client_id=PASTE_FULL_PUBLIC_DEVICE_ID
python3 - net/target/debug/keystone-node "$state" "$client_id" <<'PY'
import fcntl, os, struct, sys
binary, state, peer = sys.argv[1:]
fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH22x", b"ks-peer", 0x1001))
os.dup2(fd, 0)
os.close(fd)
os.execv(binary, [binary, "peer", "--peer-id", peer, "--state-dir", state,
                   "--pair", "10.88.0.2,10.88.0.1", "--bind-tls-tcp", "10.89.0.2:7443"])
PY
```

Use a second console in the same VM for the controlled TCP server and a third for UDP echo:

```sh
fixture=$(mktemp -d)
printf '%s\n' 'KNP native fixture' > "$fixture/marker.txt"
python3 -m http.server 9000 --bind 10.88.0.2 --directory "$fixture"
```

```sh
python3 - <<'PY'
import socket
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
    udp.bind(("10.88.0.2", 9001))
    while True:
        data, address = udp.recvfrom(1024)
        if address[0] == "10.88.0.1":
            udp.sendto(data, address)
PY
```

Use the Linux public pin and `10.89.0.2:7443` on the test device, with local inner IP `10.88.0.1` and remote inner IP `10.88.0.2`. Watch the service console, capture the Linux virtual and underlying interfaces independently, and inspect DNS and default routes before and after each connecting attempt. Delete the lab TUN with `sudo ip link delete ks-peer` when the test stops. A disposable Linux namespace reproduced the TUN creation, descriptor handoff and listening socket from this fixture. [Linux CLI](../../net/crates/keystone-node/src/main.rs)

## Apple native acceptance

This Linux checkout has no Swift compiler, Xcode, macOS/iOS SDK or enrolled test device. On Linux, the stage-2 generator produced four project targets and eight parseable property lists. Tree-sitter Swift 0.7.4 parsed the four source files. This verified structure and syntax. Type checking against target frameworks and installation require Xcode. The native Apple scope is the participant route. Use an Apple Silicon Mac with full Xcode, signing for both the app and extension, a shared provisioned Keychain access group, and an enrolled physical iPhone for the iOS run. Install the Rust libraries and generate the Xcode targets first. [Apple build commands](../../net/platforms/apple/README.md) · [Network Extension deployment](https://developer.apple.com/documentation/technotes/tn3134-network-extension-provider-deployment)

After provisioning, build and test each containing app and its embedded extension. Set `IOS_DEVICE_UDID` and `APPLE_TEAM_ID` in the local shell. Choose provisioned identifiers in Xcode that match the app's extension lookup. The generated default identifiers are shown below.

```sh
project=net/platforms/apple/KeystonePeer.xcodeproj
xcodebuild -project "$project" -list
xcodebuild -project "$project" -scheme KeystoneMac -destination 'platform=macOS' \
  -derivedDataPath /tmp/keystone-accept-mac -allowProvisioningUpdates \
  DEVELOPMENT_TEAM="$APPLE_TEAM_ID" CODE_SIGN_STYLE=Automatic build
open /tmp/keystone-accept-mac/Build/Products/Debug/KeystoneMac.app
xcodebuild -project "$project" -scheme KeystoneiOS -destination "id=$IOS_DEVICE_UDID" \
  -derivedDataPath /tmp/keystone-accept-ios -allowProvisioningUpdates \
  DEVELOPMENT_TEAM="$APPLE_TEAM_ID" CODE_SIGN_STYLE=Automatic build
xcrun devicectl device install app --device "$IOS_DEVICE_UDID" \
  /tmp/keystone-accept-ios/Build/Products/Debug-iphoneos/KeystoneiOS.app
xcrun devicectl device process launch --device "$IOS_DEVICE_UDID" org.keystone.net.ios
```

Open the host app to obtain the device's public pairing identity, authorize it in the Linux fixture above and install the single configured host route using the native consent flow. Safari should return the controlled marker from `http://10.88.0.2:9000/marker.txt`. Verify that the peer sees `10.88.0.1`, then repeat with the wrong pin, the peer stopped and after sleep/wake. Verify both the UI state and the test-network capture. On macOS, compare `route -n get 10.88.0.2` and `scutil --dns` before connecting, while connected and after stopping. On iOS, use the controlled underlay capture or an authorized USB remote virtual interface alongside the Linux service log. The scoped profile leaves system DNS and the default route in the ordinary OS network policy. A managed full-device VPN policy, system exceptions, Wi-Fi-to-mobile handover and any macOS relay deployment need separate acceptance. [Xcode tool reference](https://developer.apple.com/documentation/xcode/xcode-command-line-tool-reference) · [Apple VPN routing](https://developer.apple.com/documentation/networkextension/routing-your-vpn-network-traffic)
