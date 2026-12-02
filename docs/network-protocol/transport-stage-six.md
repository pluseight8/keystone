# Neighbor transport under loss and receiver backpressure

The corrected TLS/TCP and ordered QUIC links delivered all 14,400 submitted echoes across three short 1% loss trials. QUIC DATAGRAM returned 14,112 of 14,400. At the same offered rate, a bandwidth-limited link with burst losses produced large delays on all three paths. A 90-second ordered QUIC trial reached 58 seconds at the 99th percentile for small echo frames. [Individual trials](evidence/transport-stage-six.jsonl)

## What was measured

Two processes used Keystone's actual certificate handshake, wire codec and neighbor transport. The client pinned the server's generated identity. The processes ran in separate local network namespaces, connected by a single veth pair. Both directions used Linux netem and a 1,500-byte software segmentation limit. Each process had a 192 MiB virtual address limit. Trial sets for different builds and durations shared a host, with separate namespaces and queues. Scheduling variation contributes to run-to-run differences. [Runner](../../net/platforms/linux/transport_lab.py) · [Rust workload](../../net/crates/keystone-transport/examples/transport_observe.rs)

The clean and impaired workloads offered 600 frames/s. Every twentieth frame carried 64 bytes and the others carried 900 bytes, giving 4.119 Mbit/s of application payload per direction. The echo check verified the sequence, length and body. Goodput counts the application bytes echoed inside the sending window once. The receiver then allowed three extra seconds to check late replies. An outstanding reliable echo at the cutoff has an unknown final outcome. Timing starts just before the sender constructs each frame, so the echo RTT includes local queuing, transit and echo service time.

| Netem profile | Per-direction setting | Trials per mode and build |
|---|---|---:|
| Clean | 1 ms delay, 20 Mbit/s, 128-packet queue | One × 8 s |
| Random loss | 8 ms delay, 8 Mbit/s, independent 1% packet loss, 128-packet queue | Three × 8 s |
| Burst loss and limited bandwidth | 12 ms delay, 4 Mbit/s, 64 packets. Gilbert–Elliott parameters 1% entry, 25% exit, 80% loss in the bad state and 0.1% loss in the good state | Three × 8 s |
| Slow reader | 2 ms delay, 20 Mbit/s, 64 packets. Offered 300 frames/s with 8,192-byte bulk frames and a 4 ms delay before each echo | One × 8 s |

The loss trials used seeds 27, 71 and 137 on the sender and the next integer on the echo host. Different segmentation and congestion responses produce different packet sequences under the same kernel loss configuration. Separate longer trials used seed 311. The read-only Quinn counters are available only with the example's build feature. [Quinn statistics](https://docs.rs/quinn/0.11.12/quinn/struct.ConnectionStats.html) · [QUIC DATAGRAM delivery and congestion control](https://www.rfc-editor.org/rfc/rfc9221.html#section-5)

## Corrected transport results

Percentiles are per trial. For three-seed rows, the table gives the median of each trial's percentile and goodput, and sums the submitted and verified frame counts across trials. Jitter is the median absolute difference between successive successful echo RTTs. It includes local scheduling effects.

| Condition | Path | Echo RTT p50 / p95 / p99, ms | Jitter, ms | Goodput, Mbit/s | Verified / submitted by cutoff |
|---|---|---:|---:|---:|---:|
| Clean | TLS/TCP | 2.99 / 3.09 / 3.38 | 0.03 | 4.118 | 4,800 / 4,800 |
| Clean | QUIC stream | 3.11 / 4.15 / 6.02 | 0.09 | 4.118 | 4,800 / 4,800 |
| Clean | QUIC DATAGRAM | 3.15 / 4.44 / 5.91 | 0.13 | 4.118 | 4,800 / 4,800 |
| Random loss | TLS/TCP | 18.45 / 41.45 / 60.03 | 0.26 | 4.109 | 14,400 / 14,400 |
| Random loss | QUIC stream | 110.25 / 291.93 / 322.03 | 1.86 | 4.049 | 14,400 / 14,400 |
| Random loss | QUIC DATAGRAM | 57.09 / 324.35 / 353.63 | 1.10 | 3.966 | 14,112 / 14,400 |
| Burst loss | TLS/TCP | 1,642 / 2,028 / 2,061 | 1.08 | 2.934 | 12,740 / 12,740 |
| Burst loss | QUIC stream | 2,309 / 3,540 / 3,620 | 2.07 | 2.568 | 10,068 / 12,819 |
| Burst loss | QUIC DATAGRAM | 827 / 1,176 / 1,217 | 2.08 | 2.403 | 9,082 / 14,400 |
| Slow reader | TLS/TCP | 642 / 2,440 / 2,525 | 2.12 | 5.876 | 755 / 1,585 |
| Slow reader | QUIC stream | 1,934 / 3,384 / 3,419 | 1.93 | 12.187 | 2,155 / 2,235 |
| Slow reader | QUIC DATAGRAM preferred | 1,861 / 3,410 / 3,447 | 2.00 | 12.024 | 2,155 / 2,229 |

For the slow reader the DATAGRAM-preferred client emitted 112 DATAGRAM and 12,578 STREAM frames. The 8 KiB messages exceeded the negotiated datagram size and followed the stream branch, while the small messages remained eligible for datagrams. STREAM frame counts reflect transport segmentation and repeat transmissions, so they cannot be equated to application messages. The historical pre-fix TLS client closed with an error on its slow-reader trial. The corrected client remained open and still had 830 submitted echoes outstanding at cutoff. The deterministic Rust regression separately checked 48 ordered messages across one-byte fragments, incomplete TLS records and coalesced reads, with payloads from 64 to 16,300 bytes. [Corrected TLS record pump and regression](../../net/crates/keystone-transport/src/tls_tcp.rs)

### Sustained burst loss

| 90 seconds, seed 311 | Offered / submitted / verified | Goodput, Mbit/s | Small-frame p99 | Sampled peak sender / echo qdisc queue |
|---|---:|---:|---:|---:|
| TLS/TCP | 54,000 / 17,767 / 15,563 | 1.187 | 3.03 s | 53 / 43 packets |
| QUIC stream | 54,000 / 12,499 / 12,194 | 0.845 | 58.04 s | 61 / 45 packets |
| QUIC DATAGRAM | 54,000 / 54,000 / 20,078 | 1.510 | 2.12 s | 64 / 11 packets |

The two namespaces counted 494 and 420 retransmitted TCP segments. The QUIC stream sender reported 429 lost QUIC packets, 29 congestion events and an end-of-trial path RTT estimate of 59 ms. Small echoes on its single ordered stream waited several orders of magnitude longer than that path estimate. The endpoint and kernel counters do not isolate time spent in the application queue, the stream send window and head-of-line waiting after loss.

With 60 seconds of random 1% loss at 8 Mbit/s using the same seed, TLS/TCP and QUIC stream each verified all 36,000 echoes. QUIC DATAGRAM verified 35,339. Goodput was respectively 4.118, 4.115 and 4.042 Mbit/s. Small-frame p99 was 145 ms, 1,467 ms and 423 ms. The two longer profiles change both available capacity and the loss process, so their difference cannot be attributed to burstiness alone.

The DATAGRAM sender reported 24,593 transmitted DATAGRAM frames by the deadline for 54,000 locally accepted sends. It reported 933 lost QUIC packets and the local sender qdisc reached its 64-packet limit. Missing echoes therefore have multiple potential causes, including frames that had not reached the wire counter at cutoff. Quinn's unreliable send buffer can discard earlier datagrams under pressure. An echo can also be lost in either direction. Quinn exposes lost QUIC packets and transmitted frame counts here. Retransmitted stream payload bytes require additional tracing. [Keystone QUIC send path](../../net/crates/keystone-transport/src/quic.rs) · [Quinn send API](https://docs.rs/quinn/0.11.12/quinn/struct.Connection.html#method.send_datagram)

### Memory and comparisons

Separate five-second clean client runs used glibc allocation instrumentation. TLS/TCP made 42,031 allocation calls requesting 20.03 MB cumulatively, QUIC stream made 45,347 requesting 23.21 MB, and QUIC DATAGRAM made 39,305 requesting 14.61 MB. Peak requested heap was 0.252, 3.295 and 3.300 MB respectively. The eight-second untraced clean clients used 0.256, 0.478 and 0.512 CPU seconds to verify 4,800 echoed frames each, or 53, 100 and 107 µs of client CPU per echo respectively. These whole-process figures include startup, peer authentication, bookkeeping and teardown. Untraced rows report peak process RSS, send-call latency and scheduling lateness. Peak RSS includes the process's pre-exec lifetime.

The original stage-five transport and corrected implementation used the same example and settings. Clean trials for both returned 4.118 Mbit/s in all modes. Under burst loss, median goodput in TLS / QUIC stream / QUIC DATAGRAM order was 2.910 / 1.993 / 2.534 Mbit/s for the historical build, and 2.934 / 2.568 / 2.403 Mbit/s for the corrected build. The TLS change fixes buffered record handling. The QUIC implementation and lockfile were identical across these revisions for this comparison, illustrating the spread even with fixed netem seeds.

Stock iperf3 3.22.1 ran two simultaneous, independently paced flows in the same kind of isolated veth pair. Median forward receive throughput for TCP / UDP was 4.117 / 4.118 Mbit/s clean, 4.107 / 4.067 Mbit/s under random loss and 3.614 / 3.805 Mbit/s under burst loss. This reference measures bulk throughput in each direction without Keystone framing, encryption or round-trip application verification. [iperf3 invocation and reporting](https://software.es.net/iperf/invoking.html)

## Reproduction

```sh
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-transport \
  --features benchmark-observer --example transport_observe
example=net/target/release/examples/transport_observe
python3 net/platforms/linux/transport_lab.py --binary "$example" --seconds 8 --output matrix.jsonl
python3 net/platforms/linux/transport_lab.py --binary "$example" --seconds 90 \
  --profiles burst --seeds 311 --output sustained-burst.jsonl
python3 net/platforms/linux/transport_lab.py --binary "$example" --seconds 60 \
  --profiles random --seeds 311 --output sustained-random.jsonl
python3 net/platforms/linux/transport_lab.py --binary "$example" --seconds 5 \
  --profiles clean --heap --output heap.jsonl
python3 net/platforms/linux/transport_lab.py --iperf3 --binary "$(command -v iperf3)" \
  --seconds 6 --profiles clean random burst --output reference.jsonl
cargo test --locked --manifest-path net/Cargo.toml -p keystone-transport
```

For the historical comparison, export the network workspace at `df64e2c303cf3daf07117545543b56101f224cb7`. Apply only the observer commit's example, its optional feature declaration and the read-only Quinn statistics accessor to the export. Build the example there and pass that binary to the same runner. The measured Linux ELF digests were `182d7c6ec4de40bfa0670adac2752af89699d50a3e59752cce4362aa2528b77d` for the older transport and `db408b326d690fd51fc932932f1d4c0575b925797ab6ba9b46ff2ef4766f48d4` for the corrected transport. Each runner invocation writes to a new file, retains failed trials and returns a failing exit status after any trial error. The matrix uses local per-neighbor echo traffic. End-to-end tunneled applications and public Internet paths have different workloads.

## Selected exit under ordinary application traffic

The per-neighbor echo benchmark above bypasses exit authorization. These eight trials sent ordinary TCP and UDP from the Linux application scope through its TUN, a relay and the authorized exit to a separately namespaced service. The candidate checks the selected route when sending each `ExitIpRequest` and checks availability before delivering packets back to the client TUN. All trials verified the expected HTTPS bodies and UDP replies. The service saw both gateway address families. The underlay observer counted zero direct application packets and zero capture drops. [Packet admission](../../net/crates/keystone-node/src/node.rs) · [Trial results and ELF hashes](evidence/exit-gate-cost-stage-six.json)

| Neighbor links | Worker | HTTPS Mbit/s | Client CPU ns/byte | UDP RTT p95 ms |
| --- | --- | ---: | ---: | ---: |
| TLS/TCP | Baseline | 15.47–15.57 | 20.38 | 0.471–0.480 |
| TLS/TCP | Candidate | 13.94–15.44 | 21.26–21.41 | 0.468–0.470 |
| QUIC | Baseline | 13.92–14.00 | 31.45–34.11 | 0.510–1.417 |
| QUIC | Candidate | 13.98–14.12 | 33.81–36.03 | 0.522–2.210 |

Each range spans two trials on a shared Linux x86-64 host. Builds ran in baseline, candidate, candidate, baseline order, with TLS/TCP followed by QUIC each time. Across a trial the application fetched 32 verified 2 MiB HTTPS bodies, alternating IPv4 and IPv6. Immediately before each fetch it sent 16 sequential 600-byte UDP echoes to the same address family. HTTPS goodput counts body bytes divided by the summed fetch times, including DNS, TLS and curl startup. CPU includes the client worker's user and system time during both workloads divided by 67,723,264 verified application bytes across both directions. UDP p95 uses the 487th of 512 sorted round trips. These whole-worker measurements include protocol processing and host scheduling variation. The candidate also contains the clock-recovery change, so the two-build difference cannot isolate the time inside the new route check.

To reproduce, use the [full IP fixture at the measured revision](https://github.com/pluseight8/keystone/blob/1c148979e7e6fa24a4e219cd344068b83e2d4191/net/platforms/linux/full_ip_lab.py) and the two release workers identified in the JSON. In a temporary copy of the Linux fixture directory, replace its `--udp-diagnose` application and supervisor hooks as described below. Keep its certificate, readiness checks, gateway policy, capture and namespace teardown. For TLS/TCP use the existing pinned contacts. For QUIC change only the relay-to-exit and both client-to-relay contact specifications to `<node_id>@<quic_addr>,-` for the same nodes. Leave both relay choices configured. Start each trial with `taskset -c 10-12 python3 full_ip_lab.py --binary /absolute/path/to/keystone-node --udp-diagnose --result /private/path/trial.json`. All client worker threads used CPU 15. CPU affinity did not reserve the cores against other host tasks.

<details>
<summary>Application and CPU sampling procedure</summary>

In the diagnostic application, wait for the supervisor's start signal. Run this loop with the fixture's constants, helper functions and private work directory. Time each socket exchange with `time.monotonic_ns()` from immediately before send until immediately after receive. Time each curl with `time.monotonic()` around the subprocess call. The HTTP timer excludes the subsequent SHA-256 comparison.

```python
for i in range(32):
    v6 = bool(i % 2)
    family, host, name = (socket.AF_INET6, SERVICE6, NAME6) if v6 else (socket.AF_INET, SERVICE4, NAME4)
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(4)
        sock.connect((host, ECHO_PORT))
        for _ in range(16):
            data = os.urandom(600)
            start = time.monotonic_ns()
            sock.send(data)
            reply = sock.recv(2048)
            udp_ms.append((time.monotonic_ns() - start) / 1e6)
            assert reply == data
    start = time.monotonic()
    body = run("curl", "--silent", "--show-error", "--fail", "--noproxy", "*",
               "--max-time", "22", "--cacert", str(work / "ca.pem"),
               f"https://{name}/bulk", capture_output=True).stdout
    https_seconds += time.monotonic() - start
    assert hashlib.sha256(body).hexdigest() == BULK_SHA256
```

The supervisor gets the client worker pid from `process_pid(client.pid)`. Set each thread's affinity through `os.sched_setaffinity(tid, {15})` for all entries in `/proc/<pid>/task`. Sample `process_sample(pid)["cpu_ms"]` before signalling the start and again when the application signals completion, before it exits. Check that the worker's start tick and thread affinity still match. Use the difference between samples with the host's 10 ms CPU accounting tick. Exclude fixture startup and service processes. In the second pair, three-second TCP and UDP counter samples in the private outer namespace independently confirmed the configured transport on each run.

</details>
