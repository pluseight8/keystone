# UTC changes and authority in KNP 1.0

A node keeps the largest local UTC second it has observed. An earlier second blocks signing, signed discovery, protected route selection and gateway or relay permission. The same check runs during admission of packets to a previously selected Internet exit. Advancing UTC by hours after sleep can expire every retained route. Moving the clock back cannot make such a route current again. Two consecutive active seconds with an unchanged UTC second also block these decisions. Nodes never set their clocks from gossip.

When UTC resumes at or above the recorded floor and advances, the normal maintenance loop requests a new signed publication and retries exit selection with a bounded backoff. A signature still needs to pass the ordinary compatibility, age, role, identity and policy checks. The protocol permits up to 120 seconds of future issue-time skew for an announcement. Its expiry is exclusive. Hello timestamps allow a symmetric 120-second difference. Pinned introductions require an already started validity interval. A new sequence after an expired withdrawal must not overlap that withdrawal if it resets the sequence number. This sequence check lasts while the directory retains the participant.

## Diagnostics

The local status snapshot exposes one string, `clock_status`. Older snapshots deserialize with `ok`. The health of the active protected route is reported separately by `exit_connectivity`.

| Value | Meaning and response |
| --- | --- |
| `local_time_rollback` | Device UTC is behind an observed second, before the Unix epoch or has stalled. Check automatic date and time. |
| `peer_time_mismatch` | A signed hello outside its time window or a future announcement from the pinned exit was rejected. Check both clocks. A stale signed record can also trigger this warning. |
| `announcement_expired` | The selected exit's retained announcement has expired and there is no working path. Check connectivity and time synchronization. |
| `ok` | The worker has no current indication of a clock problem. |

The peer hint lasts at most 120 active seconds, clears on fresh evidence and is hidden while a protected path is healthy. A rejected message cannot authorize a route. A peer that closes the link before replying may supply no diagnostic evidence. The worker does not have an independent UTC source or a measurement of NTP synchronization quality.

## What persists

Quota windows use UTC calendar dates. A private traffic ledger saves the latest observed UTC second at its existing persistence points, including transit reservations and orderly shutdown. Older records supply their day boundary as a minimum. New transit reservations are refused while UTC is behind the saved floor. Known inbound traffic remains counted. A crash can lose observations since the last durable write. An in-memory participant loses its local time floor on restart. Moving the clock far ahead can consume future calendar windows and block recovery until UTC catches up. Deleting the ledger loses quota history.

Route measurement age, cooldowns, RTT, session lifetimes and replay bookkeeping use local monotonic intervals or authenticated counters. Route history uses UTC with second precision. Monotonic time can pause during suspend on some platforms. A restored clock cannot reset an AEAD counter or authorize a replay under a surviving session. Fresh handshakes and replay windows retain their separate session guarantees.

TLS 1.3 checks X.509 validity and client/server purpose with webpki at the time of each new handshake. The self-issued certificate's Ed25519 identity and expected pin still apply. Resumption is disabled. The default generated certificate has a broad 1975–4096 interval. Its dates provide little assurance of clock accuracy. An existing link is not a continuous certificate-validity monitor.

The Linux portable updater records device UTC in its locked private store before verifying a candidate. It rechecks after staging, immediately before activation, against both UTC and elapsed active time. Expired or future manifests, decreasing device time and invalid version floors block installation. Integrity checks on the already committed artifact still authenticate its archived manifest at issue time. The installation and node ledgers have separate trust boundaries. Their guarantees require trustworthy first use and intact private storage.

## Reproduction

Eight disconnected Linux trials covered two frozen builds. All reported zero direct service packets and zero observer drops. The table shows the later worker from `30425004def089b5afa2915cb132dbb41ca6161e`. Times are sampled seconds after applying the offset. A probe set ran every five seconds. Selection and successful application delivery were observed separately. [Worker source](https://github.com/pluseight8/keystone/commit/30425004def089b5afa2915cb132dbb41ca6161e) · [Hashes, timing witnesses and per-protocol counts](evidence/clock-stage-seven.json)

| UTC change | Observed outcome |
| --- | --- |
| Client −35,712 s, corrected after 30 s | `local_time_rollback` and stopped protected traffic. Selection returned at 37.395 s. New TCP and UDP on both families succeeded by 40.653 s and the held TCP stream by 59.954 s. Final status was `ok`. |
| All workers +35,712 s | A transient mismatch appeared while workers adopted the offset. Selection returned at 8.897 s. New TCP and UDP succeeded by 10.655 s and held TCP by 14.975 s. |
| Client alone +35,712 s | `announcement_expired`. No successful post-step probe in 28 sets. |
| Gateway and relays +35,712 s | The slow client initially used a locally current grant. Selection was absent by 278.269 s. The final status was `peer_time_mismatch`. Each protocol succeeded in 54 of 68 post-step sets. |

Run the Rust suite for signed withdrawal, rollback, pinned skew, route recovery, ledger reopening, TLS date checks and update expiry during staging.

```sh
cargo test --locked --manifest-path net/Cargo.toml --workspace
```

For a Linux integration run, use a frozen executable and the distribution's multithreaded libfaketime. The fixture changes UTC only in selected workers of a disposable namespace. The observer and local monotonic timers stay on their ordinary clocks. Start each run with a new private output path.

```sh
python3 net/platforms/linux/udp_clock_lab.py --binary "$FROZEN_WORKER" \
  --clock-library "$FAKETIME_MT" --step -35712 --scope client --restore-after 30 \
  --recovery --output "$UNUSED_PRIVATE_DIR"
```

Inspect the per-protocol results, diagnostic states, timing witnesses, direct-traffic counter and observer drops. A successful observer exit alone does not establish payload delivery. A time step is a controlled symptom reproduction. The cause of the historical failure at 8,579 active seconds remains open. Physical hibernation, hardware clock failure, clock rollback across a complete restore of persistent storage and synchronized external time remain outside these checks. [Previous investigation](udp-stage-six.md)
