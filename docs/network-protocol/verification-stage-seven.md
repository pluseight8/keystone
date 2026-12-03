# Stage seven verification

The reference is [b46f4c5](https://github.com/pluseight8/keystone/commit/b46f4c5d499745e381eb5822e0c7447096219e1e). Both the [protocol workflow](https://github.com/pluseight8/keystone/actions/runs/47103526397) and [product workflow](https://github.com/pluseight8/keystone/actions/runs/47103526421) succeeded. KNP 1.0 remains the common wire format.

## What is ready to test

**Controlled Alpha only.** The Android package and Linux worker share [30425004def089b5afa2915cb132dbb41ca6161e](https://github.com/pluseight8/keystone/commit/30425004def089b5afa2915cb132dbb41ca6161e). All eight [protocol jobs](https://github.com/pluseight8/keystone/actions/runs/47157821043) passed there. A subsequent push superseded that commit's product workflow. Local testing passed 112 Rust workspace tests and one JNI test. The ignored workspace case generates disposable update inputs for a VM. Two clean Linux release builds were byte-identical with Rust 1.99.1. [SHA-256 and per-role measurements](evidence/clients-stage-seven.json)

| Item | Tested scope | Limit |
|---|---|---|
| [Reliable transport](latency-stage-seven.md) | Ordered QUIC p99 fell from 50.23 to 1.19 s and from 21.69 to 1.97 s on two lossy-link seeds. | Construction lag reached 41.04 s at p99. Own UDP delivery regressed during heavy voluntary transit. |
| [Application pacing](applications-stage-seven.md) | Three overload repeats, dual-stack TUN, native IP and direct kernel WireGuard controls. | Two-sided pacing saved small packets at a high cost to video delivery. |
| [Sessions](session-stage-seven.md) and [time](clock-stage-seven.md) | 4,096 authenticated identities and controlled UTC changes. | Peer continuity records are volatile. Persistent skew can require operator correction. |
| [Discovery](routing-stage-seven.md) | 24 shared simulated workloads, six policies. | Higher reachability traded off independent backups. Working discovery is unchanged. |
| [Android 0.1.8-alpha-test](../../net/platforms/android/README.md#stage-seven-emulator-acceptance) | Signer-preserving update, VPN scope, user-reviewed export and paired radio changes on an Android 15 emulator. | Physical handset and battery acceptance outstanding. [Owner steps](phone-stage-seven.ru.md) |
| [Arch r107](evidence/arch-package-paced-stage-seven.json) | Per-app GTK, install, upgrade and removal. Launcher is from [c11fea7](https://github.com/pluseight8/keystone/commit/c11fea7891057939c886256df94aa5f2f3f726b6). | Unsigned local package. [System protection](linux-stage-seven.md) tested separately in disconnected Debian guests on a fixed underlay. |
| [Windows and Apple](../../net/platforms/README.md) | Native pump failure propagation, 97-packet ordered Apple batch and host-route checks. | Wintun installation, whole-system WFP policy, signed NetworkExtension and default-route/DNS acceptance remain open. |
| [Private multi-site trial](wan-stage-seven.md) | IPv4 SNAT, routed IPv6, a wrong pin and relay restart rehearsed in four local namespaces. | Independent operators and networks still required. |
| [Security review](audit-stage-seven.md) | Updated source archive, scoped model checks, private reporting enabled. | Independent audit outstanding. |

The older and newer workers exchanged 32 KiB requests and 48 KiB verified replies via a relay with TLS and QUIC in both version assignments. The glibc instrument counted allocations separately from latency testing. In a separate private experiment the new Linux Eco example returned 277,504 own application bytes on a simulated cellular link and 280,576 on metered Wi-Fi. Both recorded zero transit bytes and zero foreign application bytes. Transit resumed on voluntarily approved unmetered Wi-Fi. This establishes policy behavior under that simulated cost signal. The Android client offers neither forwarding nor exit service.

The source and review tree through [0c9e582](https://github.com/pluseight8/keystone/commit/0c9e582c8473f0e78011f6df22b4f8e2abd3e649) passed [eight protocol jobs](https://github.com/pluseight8/keystone/actions/runs/47161883830) and [three enabled product jobs](https://github.com/pluseight8/keystone/actions/runs/47161883680). Testing the extracted review archive with `cargo test --locked --manifest-path net/Cargo.toml --workspace --all-targets` passed 114 tests including the new WAN example, with the same ignored VM fixture generator. Workspace Clippy still reported warnings.

## Completed workloads and a failed day trial

| Executable | Active workload | UTC workload interval | Verified sets | IPv6 UDP retries | Epoch advances | Induced loss windows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Historical, c882f116… | 8,700 s | 65,605.391 s | 870 | 78 | 2 | 48 |
| Stage six, 87e84fa9… | 9,000 s | 65,905.536 s | 900 | 72 | 2 | 50 |

The historical supervisor result equals its final application receipt. Both copies of its transaction journal agree, including the timeout total. Its older schema lacks independent drop and IPv4 UDP counts. The replay crossed 8,579 active seconds. It does not establish the cause of the earlier failure. The stage-six terminal status validator returned zero. Its 900 held TCP, 900 IPv4 UDP and 900 IPv6 UDP echoes matched. All 50 loss intervals recovered. The independent capture counted 172,594 packets, zero drops and zero direct service packets. Both workloads spanned a real host suspend measured at 56,903.413 seconds. UTC also includes scheduling and observation time. [Full digests and aggregate receipts](evidence/duration-stage-seven.json) · [Suspend analysis](udp-stage-six.md)

The subsequent stage-six 24-hour attempt failed with controller and child exit 1. After 188 complete sets, both UDP probes and the held TCP exchange in set 189 returned. The named HTTPS GET then failed with curl exit 6 during a two-second underlay blackout starting at 1,879.936 active seconds. The last heartbeat was at 1,882 seconds with recovery pending. The terminal lifecycle records 1,894.953 controller seconds including setup. No completed day receipt exists for this attempt. Its dependent 72-hour trial never started.

The previous series launcher set `RES_OPTIONS="timeout:1 attempts:1"` to bound service startup. This affected the protected test application too. In four separate runs a new pair of simultaneous HTTPS GETs encountered the same two-second interruption. The shortened resolver budget produced exit 6 every time, whereas the ordinary resolver verified the body after 3.12–3.16 seconds. The shortened budget verified again once the link was healthy. The service now binds its numeric address without a reverse lookup. The application clears inherited resolver overrides. The private HTTPS fixture also sizes its certificate and CA lifetime for a multi-day trial, allowing four calendar days per active day. Certificate verification and the application transaction deadline remain enforced. [Fix and CI reproduction](https://github.com/pluseight8/keystone/commit/f3480f9a9e4430bb5ae096ba8996758223bb1d40)

```sh
RES_OPTIONS="timeout:1 attempts:1" python3 net/platforms/linux/full_ip_lab.py \
  --binary "$STAGE_SIX_WORKER" --dns-diagnose --result "$PRIVATE_DIR/dns.json"
python3 net/platforms/linux/day_run.py --binary "$STAGE_SIX_WORKER" \
  --seconds 86400 --output "$NEW_PRIVATE_DIR"
```

A separate 24-hour attempt uses the same frozen stage-six executable and the fixture from `f3480f9`. A 72-hour attempt requires a valid day receipt from this pair. The new run starts at zero. [Dated retry status](evidence/day-retry-stage-seven.json) · [Status verification](day-stage-six.md)

The retry passed the eleventh outage. In its nominal 1,880-second set, UDP had already verified 21 ms before loss began. The retry crossing the earlier failure time is weaker evidence than the deliberately overlapping DNS controls above.

## Separate stage-seven series

On the frozen new executable the 300 s workload completed 30 sets, two recovered outages, one relay failure, one policy cycle and one worker restart. All TCP, UDP4 and UDP6 replies verified without UDP retry. The observer recorded 28,918 frames with zero drops and zero direct service packets. [Terminal validations and day checkpoint](evidence/regression-stage-seven.json)

The new 9,000 s trial also completed with a valid receipt. Active workload time was 9,000 s, the UTC workload interval 9,000.685 s, host suspend 0 s and controller elapsed time 9,007.670 s. The workload crossed the earlier 8,579 s failure point. All 900 held TCP, 900 IPv4 UDP and 900 IPv6 UDP exchanges verified. Two key epochs advanced, all 50 induced outages recovered, and the worker completed 10 policy cycles, one relay failover and one restart. The observer captured 171,521 frames with zero drops and zero direct service packets. Peak worker RSS was 12,196 KiB. The longest wait from restoration to the next verified sample was 7.984 s, including the sampling interval.

There were **90 IPv6 UDP timeouts across 26 sets**, up to four in a single set. All 26 measured attempt intervals overlapped an injected loss window. The nearest-rank IPv6 p99 including retries was 3,296.843 ms, compared with a 1.235 ms median. IPv4 had zero timeouts. The fixture probes the families sequentially. Their opportunities to overlap each outage differ. To check overlap, subtract each IPv6 duration from its verified monotonic timestamp and intersect that interval with every recorded loss interval. The receipt includes hashes of the three private journals. These observations do not identify the cause of the historical failure.

An independent day run started on the same stage-seven executable after validation. Its receipt and the stage-six day receipt are each prerequisites for that executable's own 72-hour run. Both day trials were unfinished at the dated checkpoint. Obtain a fresh aggregate status using the expected digest for each executable. Exit 3 denotes an unfinished workload.

```sh
python3 net/platforms/linux/public_day_status.py --output "$RUN_DIR" --binary-sha256 "$WORKER_HASH"
```

## Simultaneous local dial regression test

A later [Linux workflow](https://github.com/pluseight8/keystone/actions/runs/47187716499) reported a missing first hop immediately after crossing two TLS dials. With just one CPU available, the original test failed 4 of 450 times. The accepting peer sends Hello before local registration finishes. Only the preferred outbound dial guarantees local readiness at that point. The corrected test asserts that dial's peer ID and transport, establishes one session from its registered sender and verifies both directions. It passed 950 ordinary repetitions including the same 450-run one-CPU control. In a private diagnostic build with an artificial 120 ms delay before registration on the accepting side, the original failed 14 of 30 trials and the corrected test passed 50 of 50. The shipped client logic is unchanged. Applications can still encounter a pending inbound path.

```sh
cargo test --manifest-path net/Cargo.toml -p keystone-node --locked --test internet_tun \
  simultaneous_local_dials_keep_one_mutually_authenticated_path -- --exact
```
