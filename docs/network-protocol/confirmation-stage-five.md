# Stage five endpoint session confirmation

An explicit new KNP 1.0 handshake still uses a fresh random session ID, nonces, ephemeral X25519 keys, the signed capability transcript and independent traffic keys and counters. The initiator now keeps the resulting keys in a provisional slot. A signed handshake response alone cannot publish the new session to application senders.

A probe sealed with the new keys must receive an authenticated response on the same candidate session with the exact probe ID and echoed timestamp. Provisional keys can only accept this small confirmation record. The node records the path measurement against the initiating link generation. Promotion checks that the original active session ID still matches and that the replacement preserves the authenticated security requirements. One local attempt per endpoint and 128 total are permitted. Signature checks for responses to one outstanding offer are limited to sixteen per rolling second and eight per authenticated ingress. Separate per-offer locks keep verification off the pending-table lock.

Each caller owns its provisional state. The signed response phase has a three-second deadline and the proof phase an 800 ms deadline, including their sends. Cancellation, send failure, timeout, supersession and shutdown release provisional keys or waiting channels. A crossed authenticated offer uses a deterministic tie break. When attempts overlap, the lower endpoint ID initiates and the higher one can accept the winning attempt. An unauthenticated offer cannot cancel a locally initiated exchange. There is no automatic handshake retry loop.

An explicit refresh is deferred while either side has a local handle to an open KNP exit TCP stream or the initiating node is serving a TCP stream for that peer. The stream can continue on its original session. A restarted owner can establish a fresh session with its existing pinned identity. Once its new key is proved, its abandoned old upstream sockets are closed; application bytes are never resubmitted. TCP inside raw IP, UDP and application-level reconnects have separate state and are outside this stream policy.

## Loss and interoperability

A lost confirmation request leaves both original sessions active. A lost final response leaves the original session active at the initiator. The responder has already received a valid request under the fresh key and can have promoted its session. A subsequent explicit fresh handshake restores agreement when the permitted route is available. The final-message loss case prevents a guarantee of atomic distributed cutover in KNP 1.0. Periodic automatic re-handshakes and transparent migration across a session change remain open. No negotiation bit, message tag or primitive changed. Mixed-version behavior under loss still needs independent verification.

The local tests exercise the normal node API over authenticated sockets with crossed offers, loss of a chosen flight in each direction and successful recovery. A controlled endpoint test submits an authenticated application record and incorrect confirmations before promotion, then a late valid confirmation after cancellation. The existing multi-hop TCP fixture attempts an explicit refresh from each end while a real stream is open and confirms the same stream still delivers application bytes. This evidence covers the implementation and fixtures. An independent external cryptographic audit remains outstanding.

```sh
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --lib node::session_boundary_tests
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --test e2e_verification
```
