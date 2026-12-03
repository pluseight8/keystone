# Stage seven verification

The reference is [b46f4c5](https://github.com/pluseight8/keystone/commit/b46f4c5d499745e381eb5822e0c7447096219e1e). Both the [protocol workflow](https://github.com/pluseight8/keystone/actions/runs/47103526397) and [product workflow](https://github.com/pluseight8/keystone/actions/runs/47103526421) succeeded. KNP 1.0 remains the common wire format.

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
