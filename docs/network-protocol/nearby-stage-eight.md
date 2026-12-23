# Joining Keystone as a participant

Open Keystone on a private Wi-Fi or Ethernet segment and choose **Connect**. On a fresh, unconfigured installation the device advertises its presence, listens for other participants and can initiate connections. Each participant is a host from the moment its listener is ready. A single host is already a live network. Independently started groups join automatically when they can hear one another and authenticate. No founder has a special role or needs to stay online. The counter shows current direct KNP neighbors only.

The Linux, Android (from version code 21) and Windows clients distinguish three stages. Startup ends when the worker reports a running participant. **Your network is active** means the host is listening with no neighbors. **Networks joined** means there is at least one authenticated direct connection. A host returns to the first active state if its last neighbor leaves. No new key, manual invitation or second press is needed while staying on the same LAN. A positive count cannot establish the size or connectivity of the whole graph.

**Others can see your IP and public session key. Ordinary desktop and Android connections rotate the key. Private links and default CLI sessions use a persistent identity.** Choose **Disconnect** to stop. Android also stops this mode when its activity leaves the foreground or the selected network changes. Restore an existing device key before registering a newly installed Linux system. Back up the Linux enrollment record with the key folder. [Linux client](../../net/platforms/linux/README.md#participants-nearby) · [Android client](../../net/platforms/android/README.md#nearby-participants)

This mode leaves application routing and DNS alone. It grants no access to the user's files, personal peer channel, internet connection or transit budget. A participant can see neighbors without being able to deliver data to every other member. A permitted path and endpoint authorization still apply. The protected application, Android personal route, relay and internet exit have separate controls.

When a supported [existing VPN](existing-vpn-stage-eight.md) is active, clients with no approved peer attempt discovery only inside the VPN. A saved peer uses a pinned connection.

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

Sort the visible NodeIds including the local ID as unsigned byte strings, wrapping from the last ID to the first. Select up to two neighbors in each direction and the one or two nodes farthest around the ring. Remove duplicates and self. Initiate TLS toward an ID when the forward distance around the ring is shorter than the backward distance. On an exact tie the smaller ID initiates. If a selected peer has not connected after six seconds, allow the other end to try, then wait at least twelve seconds between reverse attempts. Both directions share the same two dial slots. This supports peers that still compare IDs alone.

This rule limits each participant to six local neighbors and avoids keeping a separate socket to every other device. When the visible group changes, compute the selection again and retire links outside it.

With identical views, each ID is adjacent to its successor, so the resulting graph is connected if all selected links work. The bounded set can differ across devices during loss, clock disagreement, churn or crowding. A signed ID gives no assurance that a person controls only one identity. The selection rule supplies neither consensus nor protection against a party creating many identities. A connected graph alone gives no forwarding rights.

[Rayburst](https://github.com/AnInsomniacy/rayburst#features) separates limits for active work, streams and peer connections. Keystone applies that idea to candidate processing, dial concurrency and live neighbors. [BitTorrent local discovery](https://www.bittorrent.org/beps/bep_0014.html) illustrates multicast discovery using the actual sender address. [Peer exchange](https://www.bittorrent.org/beps/bep_0011.html) distinguishes current connections from stale contacts. KNP uses its own wire encoding, identity and authorization. It neither contacts torrent trackers nor joins a BitTorrent swarm.

## Starting separately and joining automatically

A [six-host run](evidence/participant-merge-stage-eight.json) used the same Linux worker as the Bazzite r147 package. Each device had a private network namespace, an empty registration directory and no default route. Three virtual Ethernet switches shared an IPv4 subnet. Connecting or cutting a virtual cable changed which groups could hear each other. The [fixture](../../net/platforms/linux/participant_merge_lab.py) supplied no contact list or host selection.

| Event | Group sizes | Direct connections | Seconds to stable match |
| --- | --- | ---: | ---: |
| First host starts | 1 | 0 | 0.104 |
| Other hosts start on two separate segments | 3 + 3 | 6 | 6.218 |
| Join segments | 6 | 15 | 13.936 |
| Separate segments | 3 + 3 | 6 | 45.861 |
| Restore the link | 6 | 15 | 17.928 |
| Isolate the first host | 1 + 5 | 10 | 47.771 |
| Restore the first host's link | 6 | 15 | 19.831 |
| Shut down the first host | 5 | 10 | 2.074 |

Each time is measured to the start of a matching interval of at least ten seconds. All 88 samples in these intervals matched both TCP endpoints for each link and the authenticated counts from the workers. Every running host kept the original TCP listener, both discovery sockets and its own registration. The first host stayed active alone during isolation. The other five each had four direct neighbors after its shutdown.

Silent separation can take up to the discovery lease and polling interval to appear in the count. The check measures adjacency after convergence. It does not measure continuous application delivery during interruptions. Six participants fit in the local neighbor limit. Larger groups use a subset of direct links.

```sh
out=$(mktemp -d)
TMPDIR=/dev/shm unshare -Urn python3 -B net/platforms/linux/participant_merge_lab.py \
    --binary "$PWD/net/target/release/keystone-node" --output "$out/merge.json"
```

## Joining two private networks

Two Linux participants can hold one extra link between their local groups. Other participants on each LAN can continue to use **Connect**. Any two participants with the necessary connectivity and permission can form a pair. This is a link between ordinary hosts. Neither participant acquires a transit role.

Choose a private routed path on which both owners permit direct UDP and TCP on port 45718. Each address must belong to a different LAN, be a unicast host address in RFC 1918 space and match the actual source on the other side. The reference parser also excludes last octets 0 and 255. No address translation is supported here. The owners independently verify full public IDs.

### Exchange contacts in GNOME

1. On both Linux devices, use **Connect** once on the intended private network. Restore the original key first if the device was previously enrolled. Disconnect and leave Keystone open.
2. Open **Settings → Participants nearby → Link two networks…**. Each owner chooses **Copy my ID and address**. Exchange the contacts privately. The copied line contains the public device ID and local IPv4 endpoint. Clipboard history may retain this information.
3. Paste the other contact in **Their contact**. Verify the two lines of the ID and the address through an independent channel. Both owners choose **Allow**. The app keeps the selection only in this window. Approval does not start the connection.
4. Choose **Connect**. Local discovery continues alongside announcements to the selected address, even while the remote peer is unavailable. The counter includes all authenticated neighbors. It cannot confirm which network they belong to. **Disconnect** stops both activities and keeps the selected contact available for the next press.
5. While disconnected, **Settings → Review linked contact… → Remove** clears the selection. Closing Keystone clears it as well. If the local address changes, review the new contact on both devices before trying again. An address alone does not identify a network. Close Keystone before moving to another network.

### Command line

Each owner can also run the following command using their own existing device directory and the other participant's ID and address. Stop the GUI session on that device first. The CLI uses the same listener.

```sh
keystone-node join --state-dir "$DEVICE_DIR" --link-peer "$OTHER_NODE_ID@$OTHER_PRIVATE_IPV4:45718"
```

The other participant and observers along the path can see your IP and public ID. The command keeps sending announcements until stopped, even if the other party is offline. Stop with Ctrl+C. A missing contact does not stop local discovery. The counter reports the sum of local and explicitly paired neighbors. A positive count alone does not confirm that both networks are connected.

The optional unicast record has the same field widths as the local record, with magic `4b 4e 42 01` and signature domain `keystone:private-link:v1`. Sign bytes 0 through 47 followed by the **recipient's** 32 raw NodeId bytes. Only the 112-byte record goes on the wire. On receipt require the configured sender address, port and public key hash, a valid signature for this recipient, a strictly increasing timestamp and the same 20-second clock tolerance. This record never enters the multicast candidate list. A configured peer has one reserved slot outside the local ring and expires after 48 seconds without a newer valid record. Process at most four unicast records per second. Charging, announcement cadence, TLS identity checks, KNP Hello and dial limits also apply to this link.

The [six-host test](evidence/participant-sites-stage-eight.json) used two three-host LANs and an isolated router. With no contact or either one-sided setting it observed six local TCP connections, two per participant. With mutual approval it observed a seventh connection. The first matching sample occurred after 13.033 seconds. After a routing interruption the extra link disappeared in 41.742 seconds. It returned 10.949 seconds after restoring the route. All six local links were present at each check during that interruption. This measures adjacency. End-to-end user traffic between the two sites requires separately authorized routing.

```sh
TMPDIR=/dev/shm unshare -Urn python3 -B net/platforms/linux/participant_sites_lab.py \
    --binary "$PWD/net/target/release/keystone-node" --output /tmp/knp-sites-new.json
```

## Three private networks

The [triangle test](../../net/platforms/linux/participant_triangle_lab.py) connects three private LANs with three hosts each. Three pairs explicitly approve one remote participant per endpoint. The remaining device at each site uses ordinary local discovery. The network has no designated central host.

```text
 Site A           Site B
   2                5
  / \              / \
 1---0------------3---4
  \                  /
   \                /
    7--------------6
     \            /
      \----------8
          Site C
```

The [recorded trial](evidence/participant-triangle-stage-eight.json) checked both ends of each TCP socket and the neighbor counts from the KNP workers. All nine devices reached the expected twelve links in 6.294 s. The test stopped one of the six endpoints with a remote contact at a time, then restarted it using the same identity. The surviving eight devices retained all nine of their links in all 316 samples during departures and returns. There was still a path through the third site. The returning device took time to rejoin.

| Event | Devices connected in sampled graph | Time to first stable match |
| --- | ---: | ---: |
| Cold start | 9 in 21 of 25 samples | 6.294 s |
| Six departures | 8 in 101 of 101 samples | 1.588–2.133 s |
| Six returns | 9 in 145 of 215 samples | 7.878–13.584 s |

Each stable match held for at least six seconds and required counts no older than five seconds. The 172.126-second run used two logical CPUs. Peak sampled RSS was 10,728 KiB per worker and 93,712 KiB summed across workers. The sum can count shared pages more than once. Sampling cannot rule out events between checks. [The two-site control](evidence/participant-sites-repeat-stage-eight.json) passed again after sharing the test helpers. These measurements cover peer links. No application data crossed the links in these tests.

```sh
out=$(mktemp -d)
unshare -Urn python3 -B net/platforms/linux/participant_triangle_lab.py \
    --binary "$PWD/net/target/release/keystone-node" --output "$out/triangle.json"
```

## Delivery to every other participant with consent

A [separate test](../../net/crates/keystone-node/tests/peer_ring.rs) uses five explicitly paired devices in a ring. Each accepts application messages from the other four test identities. Each maintains only two TLS neighbors. With forwarding disabled the ten directed exchanges between adjacent peers work. A request to prepare a path from device 0 to device 2 fails. After all five authorize transit on the test interface, the ten other directions use one consenting relay each. The test checks the sender ID, channel and all 256 payload bytes for each distinct direction. It also checks the actual intermediate node, forwarding counters and absence of exit traffic.

Each of [five consecutive runs](evidence/peer-ring-stage-eight.json) verified 5,120 bytes in these 20 exchanges, with fresh identities in a single process on isolated loopback. Nearby discovery never grants these permissions. Arbitrary host counts, NAT traversal and internet-wide delivery remain open.

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --test peer_ring -- --nocapture
```

## Native foreground hosts

The [optional Apple app](../../net/platforms/apple/README.md#optional-foreground-host) and [C interface](../../net/crates/keystone-ffi/include/keystone_net.h) use the same local discovery implementation. A caller supplies the existing 32-byte device seed and the approved physical interface address with its prefix. A zero handle indicates failure. On a live handle, a count of zero indicates a lone host. A negative count is an error. The caller must stop on failure, network change or leaving the foreground.

The nearby handle exposes only the neighbor count and shutdown. It shares the 16-slot v2 limit and close barrier with packet sessions. It cannot change transport policy, request a general snapshot or access IP packets. The [Linux fixture](../../net/platforms/linux/participant_ffi_lab.py) starts two instances through the C interface and checks the graph in both namespaces, a restart with the same test key and rejection of the old handle.

```sh
cargo build --locked --manifest-path net/Cargo.toml -p keystone-ffi
unshare -Urn python3 -B net/platforms/linux/participant_ffi_lab.py \
    --library "$PWD/net/target/debug/libkeystone_ffi.so"
```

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

## Observed topology before balancing dials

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

## Balanced initiators in a mixed group

The [paired comparison](evidence/nearby-comparison-stage-eight.json) used the same eight disposable device IDs in three sequential runs. The participant of rank 3 in ascending ID order, starting at rank 0, left and rejoined each time. In the mixed run, the four lowest IDs used the new worker. The script compares both ends of all live TCP connections and the neighbor counts over a hold of at least ten seconds. All 99 checks during those holds matched.

| Group in test order | Eight devices start | One leaves | Same ID returns | TX bytes over whole trial | Mean TX bytes/s |
| --- | ---: | ---: | ---: | ---: | ---: |
| Four old and four new | 44.069 s | 49.947 s | 12.022 s | 174,080 | 1,275.8 |
| Balanced initiators | 16.027 s | 53.923 s | 14.029 s | 167,393 | 1,464.1 |
| Earlier lower-ID rule | 34.059 s | 45.960 s | 11.928 s | 171,504 | 1,402.7 |

The balanced group connected sooner at cold start. Its departure and rejoin phases took longer than with the earlier rule. The mixed group took longest to form. These are elapsed times to the start of the final stable interval. Reports are normally two seconds apart. A different departure rank, announcement phase or machine load may change the result. Traffic counts include all packets transmitted by the isolated host interfaces over trials of different lengths. Fewer total bytes in the balanced trial coincided with a higher mean byte rate.

Use the Linux binary from commit `208561051842d412a6ba1775212c62ee9e3e0c68` for `BASELINE` and the current Linux release worker for `CANDIDATE`. Run with a fresh output path.

```sh
TMPDIR=/dev/shm unshare -Urn python3 -B net/platforms/linux/participant_compare_lab.py \
    --baseline "$BASELINE" --candidate "$CANDIDATE" --output /tmp/knp-comparison-new.json
```

## Idle participation

The [idle fixture](../../net/platforms/linux/participant_idle_lab.py) starts three isolated hosts and waits for all three authenticated links. It then samples both ends of each TCP socket, participant heartbeats, process resource counters and transmitted interface bytes. A missed link, a late heartbeat or an excessive sample gap fails the test. The totals cover operating system traffic on the private interfaces. They exclude initial discovery and do not estimate phone battery consumption.

In the [60-second control](evidence/nearby-idle-short-stage-eight.json), all 61 graph checks succeeded and each host transmitted 910 bytes in seven packets. Each worker delivered 30 status reports. The maximum sample gap was 1.004 seconds.

```sh
worker="$PWD/net/target/release/keystone-node"
out=$(mktemp -d)
TMPDIR=/dev/shm unshare -Urn python3 -B net/platforms/linux/participant_idle_lab.py \
  --binary "$worker" --sha256 "$(sha256sum "$worker" | cut -d' ' -f1)" \
  --seconds 60 --output "$out/idle.json"
```

### Thirty minutes on three hosts

After an interrupted terminal session, the [replacement run](evidence/nearby-idle-stage-eight.json) started from zero. It ran from 22:50:39 to 23:20:39 UTC on 12 December 2026 with no suspend. The release executable matched `05ed51cb3d3fd63d4395a17c40654b3e63d9c5e5891ea903223c62103c1b518a`. For the recorded harness, use the idle script in [e92319e](https://github.com/pluseight8/keystone/commit/e92319ec939e0fab1058487030cd5d7cf7834f8d) and the [earlier participant helper](https://github.com/pluseight8/keystone/blob/1a4338e700e228c2e183fcaa5e170e23bf3d4cd4/net/platforms/linux/participant.py) with `--seconds 1800`. The dialog and application routes were inactive.

All 1,801 graph samples showed three edges. Each process reported two authenticated neighbors 900 times. The maximum heartbeat gap was 2.003 seconds. Each isolated interface sent 23,520 bytes over 156 packets. The workers used 300, 270 and 250 ms of CPU time. Peak RSS ranged from 10,032 to 10,368 KiB per worker, with 17 file descriptors, including nine sockets. The separate route observers each used up to five descriptors and at most 3,860 KiB RSS. They consumed less than a full recorded CPU tick at 100 Hz. Short-lived peaks can fall between samples.
