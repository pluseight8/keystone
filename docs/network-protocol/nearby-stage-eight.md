# Joining Keystone as a participant

Open Keystone on a private Wi-Fi or Ethernet segment and choose **Connect**. On a fresh, unconfigured installation the device advertises its presence, listens for other participants and can initiate connections. Every device runs the same code. There is no designated host. An isolated device shows that it is searching. The counter shows current authenticated KNP neighbors only.

**Others on the segment can see your IP address and link your public device ID across visits.** Choose **Disconnect** to stop. Android also stops this mode when its activity leaves the foreground or the selected network changes. Restore an existing device key before registering a newly installed Linux system. Back up the Linux enrollment record with the key folder. [Linux client](../../net/platforms/linux/README.md#participants-nearby) · [Android client](../../net/platforms/android/README.md#nearby-participants)

This mode leaves application routing and DNS alone. It grants no access to the user's files, personal peer channel, internet connection or transit budget. A participant can see neighbors without being able to deliver data to every other member. A permitted path and endpoint authorization still apply. The protected application, Android personal route, relay and internet exit have separate controls.

## Scope of discovery

Discovery uses one private IPv4 subnet with multicast. The network must allow multicast and direct TCP between the devices. Wireless client isolation, a host firewall, a missing route or conflicting listeners can prevent connections. No installer changes the firewall or publishes a service on the public internet.

A router does not carry these announcements between separate LANs. Interconnecting different networks requires a reachable contact and, when needed, explicitly permitted forwarding. The existing [signed invitations and pinned discovery](specification.md#discovery-and-route-selection) remain available for those paths. A public directory, universal NAT traversal, internet-wide connectivity and automatic delivery across arbitrary numbers of relays are outside this result.

## Optional local discovery record, version 1

This datagram is separate from the KNP 1.0 frame registry. Send from the chosen local IPv4 address and UDP port 45718 to multicast group 239.255.75.78 on the same port, with multicast TTL 1. Listen for KNP TLS/TCP on port 45718 of that local address. No hostname, service list, application payload or option to redirect the recipient to another endpoint is carried in this record.

| Offset | Bytes | Value |
| ---: | ---: | --- |
| 0 | 4 | `4b 4e 4c 01` |
| 4 | 4 | Sender's IPv4 address in network byte order |
| 8 | 8 | Unsigned big-endian UTC seconds |
| 16 | 32 | Sender's Ed25519 public key |
| 48 | 64 | KNP [domain signature](../../net/crates/keystone-proto/src/identity.rs) over the first 48 bytes with domain `keystone:nearby:v1` |

Reject any datagram of length other than 112 bytes. Require the exact source address and port, the same private subnet, a time difference of at most 20 seconds in either direction and a valid signature. Exclude the local, network and broadcast addresses and the local identity. Derive the NodeId from the public key. An older or equal timestamp cannot extend a live entry. An announcement is only a candidate. The existing TLS identity check and KNP Hello must complete before either side counts a connection. Incoming admission checks the recent source and the actual authenticated NodeId. Never add a discovered device to the authorized personal device list.

The reference sender announces at startup, at two-second intervals through the first ten seconds, then at 12 seconds and every 12 seconds thereafter subject to background credit. A candidate expires after 48 seconds without a newer valid announcement. The reference receiver processes up to 32 datagrams per second, remembers up to 96 candidates and attempts up to two simultaneous dials, with a four-second minimum spacing per candidate. Existing Economy admission budgets still apply. The candidate list is kept in memory.

## How links are selected

Sort the visible NodeIds including the local ID as unsigned byte strings, wrapping from the last ID to the first. Select up to two neighbors in each direction and the one or two nodes farthest around the ring. Remove duplicates and self. The lower ID initiates TLS and the higher accepts it. This rule limits each participant to six live neighbors and avoids keeping a separate socket to every other device. When the visible group changes, compute the selection again and retire links outside it.

With identical views, each ID is adjacent to its successor, so the resulting graph is connected if all selected links work. The bounded set can differ across devices during loss, clock disagreement, churn or crowding. A signed ID gives no assurance that a person controls only one identity. The selection rule supplies neither consensus nor protection against a party creating many identities. A connected graph alone gives no forwarding rights.

[Rayburst](https://github.com/AnInsomniacy/rayburst#features) separates limits for active work, streams and peer connections. Keystone applies that idea to candidate processing, dial concurrency and live neighbors. [BitTorrent local discovery](https://www.bittorrent.org/beps/bep_0014.html) illustrates multicast discovery using the actual sender address. [Peer exchange](https://www.bittorrent.org/beps/bep_0011.html) distinguishes current connections from stale contacts. KNP uses its own wire encoding, identity and authorization. It neither contacts torrent trackers nor joins a BitTorrent swarm.

## Reproduction

Run in a disposable Linux network namespace. The fixture creates a private switch and three isolated hosts, with no default route. It checks a solitary host, all three connections, departure of two hosts and restoration. The Rust suite checks the selection rule with complete views of one through 97 members and checks the signed record boundaries.

```sh
export RUSTUP_TOOLCHAIN=1.99.1
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --lib nearby
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
python3 -B net/platforms/linux/test_participant.py
unshare -Urn python3 -B net/platforms/linux/participant_lab.py --binary "$PWD/net/target/debug/keystone-node"
```

[Core](../../net/crates/keystone-node/src/nearby.rs) · [Linux command](../../net/crates/keystone-node/src/cli_join.rs) · [Android lifecycle](../../net/platforms/android/LocalParticipant.kt) · [Stage eight journal](verification-stage-eight.md)

## Optional direct internet exit

The operator first admits the client's public ID and allocates its address pair. A direct TLS exit can then prepare a single code. Keep the settings private. Do not send key material. The code only transfers settings, so the recipient must still compare the complete exit ID through an independent channel and approve the exit. It cannot grant an operator access to the client's resources.

```sh
python3 net/platforms/linux/connection_code.py \
    --client "$CLIENT_ID" --exit "$EXIT_ID" --host "$TLS_IP" --port "$TLS_PORT" \
    --v4 "$ASSIGNED_V4" --v6 "$ASSIGNED_V6" --dns "$RESOLVER"
```

This produces `KNP1|client_id|exit_id|host|port|ipv4|ipv6|dns` with two distinct lowercase 64-digit hexadecimal IDs, unbracketed numeric addresses, a decimal port and one resolver. Use **Settings** to import it. A saved, approved profile needs one tap on later launches. Android still controls its VPN consent. On Linux the selected application runs in its own protected network namespace.

## Observed topology

The [eight-host fixture](../../net/platforms/linux/participant_graph_lab.py) verifies the endpoints of every established TCP link on each isolated host. In the [recorded run](evidence/nearby-graph-stage-eight.json) all 33 samples during the stable intervals matched the expected graph. Each interval lasted at least ten seconds. The returning device reused its original identity.

| Change | Hosts | Neighbors per host | Links | Time to full expected graph |
| --- | ---: | ---: | ---: | ---: |
| Simultaneous start | 8 | 5 | 20 | 34.055 s |
| One host stops | 7 | 6 | 21 | 47.960 s |
| Same host rejoins | 8 | 5 | 20 | 26.039 s |

These times include discovery, expiry of stale candidates and handshake budgets. The first connection can happen substantially earlier. This was one shared Linux machine and a private bridge without uplink. No user payload was forwarded between other participants in this experiment.

```sh
TMPDIR=/dev/shm unshare -Urn python3 -B net/platforms/linux/participant_graph_lab.py \
    --binary "$PWD/net/target/release/keystone-node" --output /tmp/knp-nearby-new.json
```
