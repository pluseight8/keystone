# Low latency under backpressure

On the lossy 4 Mbit/s link, the historical ordered QUIC client again produced a multi-second tail. Small-frame p99 fell from **50.23 to 1.19 seconds** on seed 311 and from **21.69 to 1.97 seconds** on seed 71. The new reliable transports verified every submitted echo in both 90-second trials. Backpressure reduced submissions below the offered rate. Mixed relay tests also found a delivery regression for the relay's own UDP traffic when the shared QUIC path suffered burst loss. [Neighbor results](evidence/latency-stage-seven.jsonl) · [Mixed relay results](evidence/relay-load-stage-seven.jsonl)

## Neighbor trials

Each direction had 12 ms netem delay, 4 Mbit/s capacity, a 64-packet queue and Gilbert–Elliott loss. State transition probabilities were 1% into and 25% out of the bad state. Loss probabilities were 80% in that state and 0.1% otherwise. The echo peer used the next integer after the sender's seed. Each 90-second run offered 54,000 frames, with 64-byte payloads every twentieth frame and 900 bytes otherwise. The offered payload alone was 4.119 Mbit/s per direction. Processes shared a host and ran in separate disposable Linux network namespaces. Different scheduling and packet boundaries change the observed loss sequence.

| Mode | Seed | Verified / submitted, six | Verified / submitted, seven | Small p50 / p95 s, seven | Small p99 s, six → seven | Goodput Mbit/s, six → seven |
|---|---:|---:|---:|---:|---:|---:|
| QUIC ordered | 311 | 12,922 / 13,758 | 31,428 / 31,428 | 0.209 / 0.389 | 50.233 → 1.188 | 0.939 → 2.390 |
| QUIC ordered | 71 | 23,206 / 23,826 | 29,270 / 29,270 | 0.216 / 0.402 | 21.694 → 1.971 | 1.698 → 2.227 |
| TLS/TCP | 311 | 13,187 / 15,233 | 40,606 / 40,606 | 1.137 / 1.450 | 2.975 → 1.540 | 1.006 → 3.072 |
| TLS/TCP | 71 | 3,571 / 5,377 | 40,762 / 40,762 | 0.796 / 1.395 | 2.752 → 1.562 | 0.272 → 3.083 |
| QUIC DATAGRAM | 311 | 11,779 / 54,000 | 21,373 / 54,000 | 0.091 / 0.132 | 3.651 → 0.191 | 0.881 → 1.625 |
| QUIC DATAGRAM | 71 | 21,890 / 54,000 | 25,854 / 54,000 | 0.093 / 0.130 | 2.042 → 0.182 | 1.629 → 1.967 |

Goodput counts payload received within the sending window once. Verification includes three extra seconds to drain. Reliable echoes must arrive in sequence. A difference between submitted and verified counts at cutoff includes outstanding work. QUIC DATAGRAM can additionally lose packets on the link or discard buffered frames. The new DATAGRAM client still saw individual small echoes as late as 11.09 and 8.76 seconds.

RTT starts at frame construction and includes waiting for admission. The sender works through its schedule in order. When it blocks, later scheduled frames are constructed late or never submitted. In stage seven the p99 construction lag for submitted frames reached **37.46 and 41.04 seconds** for ordered QUIC and **22.03 and 21.84 seconds** for TLS. An application with its own unbounded producer queue could still accumulate that delay. The reported RTT measures the experience of submitted traffic.

## Where the wait occurs

The original 58.04-second result had a final path estimate of 59 ms. Replaying the exact stage-six ELF on seed 311 gave 50.23 seconds and 65.8 ms, with a single send call waiting 47.15 seconds. A path sample measures acknowledged QUIC packets. The application waits for every preceding byte on its stream, the echo service and the return stream. The original recording lacks the intermediate timestamps needed to assign a cause to that particular 58-second event. [Original workload](transport-stage-six.md) · [QUIC RTT and loss recovery](https://www.rfc-editor.org/rfc/rfc9002.html)

The following controls run the same instrumented stream workload on stage seven with individual limits restored to their previous values. Each cell lists seeds 311 / 71. The last two columns are maxima at the sender.

| Limits | Small p99 s | Goodput Mbit/s | Unsent STREAM kB | Dispatch wait s |
|---|---:|---:|---:|---:|
| Historical reliable limits | 17.49 / 19.65 | 1.65 / 1.90 | 1235.66 / 1235.10 | 13.26 / 7.74 |
| Smaller FIFOs only | 28.01 / 26.86 | 1.61 / 1.74 | 1243.90 / 1219.53 | 20.59 / 5.30 |
| FIFOs + adaptive sender | 6.61 / 7.56 | 1.85 / 2.04 | 119.98 / 73.55 | 3.55 / 1.39 |
| Both + fixed 64 KiB credit | 1.39 / 2.69 | 2.39 / 2.11 | 27.47 / 43.04 | 5.31 / 0.80 |
| Both + adaptive credit | 1.13 / 1.22 | 2.34 / 2.31 | 18.48 / 17.50 | 2.47 / 0.60 |

Shrinking only the application FIFO left about 1.2 MB already submitted to Quinn and awaiting first transmission. Reducing the retained write window reduced that backlog. Limiting incoming stream credit reduced the delay further. The moving bottleneck is visible at both endpoints. In the legacy-limits replay on seed 311, a writer call waited 10.73 s and a received out-of-order fragment waited 9.78 s at the echo peer. The sender generated 927,712 repeated STREAM payload bytes across 51 reported congestion events. Its sampled congestion window ranged from 2,904 to 202,199 bytes. The peak sampled qdisc backlog was 179,280 bytes. The 20 ms task timer was at most 1.73 ms late at the sender and 3.97 ms late at the echo peer.

With the final limits on seed 311 the instrumented sender retained at most 18,485 submitted bytes awaiting first transmission. It still saw a 4.45 s receive gap and the echo peer's longest receive FIFO wait reached 5.73 s. A tighter local byte budget cannot impose a wall-clock deadline on a reliable stream during loss. The measurements support interacting transport buffering, congestion, missing stream prefixes and reverse-path backpressure as contributors in these replays.

| Observation | Boundary |
| --- | --- |
| Send call and output FIFO | Application call to admission, then admission to writer dequeue. FIFO maxima include a pending oldest entry at cutoff. |
| Transport write | Writer start to completion of Quinn write-all or TLS socket submission. Includes readiness, flow-control waits and rescheduling. |
| Quinn dispatch | Write completion to the first generated STREAM range covering the frame's final byte. A write can submit fragments before completion. |
| Repeated bytes and head-of-line wait | Repeated transmitted STREAM offsets count retransmitted payload. Later received ranges are timed until the missing prefix becomes contiguous. |
| Receiver and echo | Decode to application delivery, then delivery to echo admission, including any prescribed reader pause. |
| Kernel and executor | Qdisc backlog and Linux TCP queues sampled about every 100 ms. A separate 20 ms timer measures executor lateness. |

The benchmark-only observer reads numeric lengths and offsets for one reliable stream in each direction. Maxima describe different frames and can overlap. TCP send queues include unacknowledged bytes. The measurements leave exact kernel residence, individual QUIC pacing waits and transit-processor time unresolved. A wide-link trial had incomplete echo telemetry, marked in the evidence. Installing the observer before the handshake and rejecting incomplete reports produced two complete repeats. [Observer](../../net/crates/keystone-transport/examples/observe/mod.rs)

## Implementation and tradeoffs

Reliable sends share a FIFO with 16 waiting slots and a 16 KiB byte budget held through the write. A legal larger frame holds the budget exclusively. Cancellation before admission releases the reservation without emitting a prefix. The receive channel holds 32 frames. These limits exclude buffers retained by callers waiting for admission. Both transports preserve framing and FIFO order. The limits apply to all local modes. Existing Low Latency routing and own-load policy remain separate decisions. Foreign interactive labels still enter the transit budget. [Implementation](https://github.com/pluseight8/keystone/commit/a897443a9ba6e0cfa1b379c7764f7a74d03646fa)

- QUIC keeps the existing single ordered stream, CUBIC and pacing. Every 16 writes, the retained send limit tracks the congestion window plus 4 KiB within 16–512 KiB. Receive credit starts at 32 KiB. After delivery of one window and at least two minimum RTTs and 20 ms, its target is twice the measured delivery rate times minimum RTT, bounded at 32–512 KiB. Changes require a 25% difference. Previously granted credit can remain in flight. DATAGRAM buffers are 16 KiB for sending and 64 KiB for receiving. [Quinn limits](https://docs.rs/quinn/0.11.12/quinn/struct.TransportConfig.html) · [Flow control](https://www.rfc-editor.org/rfc/rfc9000.html#section-4.2)
- TLS can continue reading during a partial write and writing while application reads are blocked. Linux and Android request a 16 KiB unsent-data threshold per socket where supported. The first small-queue prototype stalled at 184 verified echoes. The reverse-write regression timed out after three seconds on stage six and passed on stage seven. On a 50 Mbit/s link with 50 ms nominal RTT, a fixed 64 KiB TCP receive buffer cut goodput to 11.60 Mbit/s. Kernel receive autotuning delivered 37.23 Mbit/s. [TCP unsent-data threshold](https://docs.kernel.org/networking/ip-sysctl.html#tcp-notsent-lowat)
- Fixed 64 KiB QUIC receive credit gave 8.69 Mbit/s on the wide link. Adaptive credit restored 37.23 Mbit/s, matching the historical workload. The 512 KiB ceiling can limit larger bandwidth-delay products. Packet-drop AQM inside the ordered ciphertext stream would break framing or delivery. Per-flow scheduling needs an appropriate boundary before encryption or authenticated neighbor-level accounting. The transport makes no payload-based priority decisions. [FQ-CoDel](https://www.rfc-editor.org/rfc/rfc8290.html)

## Other loads

The 8-second matrix includes low and near-capacity burst workloads at 120 and 500 frames/s, a rate-only control and 1% random loss. Synthetic game, voice and video sizes and rates exercise jitter without collecting application traffic. Under a 4 ms echo-reader pause, small ordered QUIC p99 dropped from 3.36 s to 202 ms and TLS from 2.59 s to 249 ms. On the video DATAGRAM trace p99 fell from 1,446 to 181 ms while verification fell from 2,856 to 2,216 of 3,040. On the game trace both builds verified 476 of 480 datagrams. At low loads the measurements show little consistent advantage. The slow DATAGRAM workload also contains 8 KiB frames that take the reliable fallback.

In clean 8-second runs all modes verified 4,800 frames. Whole-client CPU seconds for TLS / stream / DATAGRAM were 0.171 / 0.336 / 0.314 on stage six and 0.265 / 0.393 / 0.363 on stage seven. Peak RSS was about 15 MiB including pre-exec overhead. Separate 5-second glibc allocation counts were 42,036 / 45,401 / 39,343 and 39,013 / 48,049 / 39,217 respectively. Host contention and the separate observer binaries affect these small samples. Stock iperf3 3.22.1 ran independent simultaneous paced flows. On the same burst profile its forward TCP / UDP rates were 3.664 / 3.746 Mbit/s. This reference counts one-way reception and excludes Keystone processing.

## Own application sharing a relay with two clients

The shared relay generated 50 authenticated exit UDP transactions/s with 96-byte payloads while relaying two independent clients offering 0, 120 or 300 transactions/s each at 768 bytes. All three used the same pinned exit and verified replies from its isolated loopback UDP service. The clients used one or two approved relays, with TLS on local legs. The last relay-to-exit leg crossed the shaped veth using QUIC or TLS. Each client checked the selected route length. Low Latency and the own-load signal were active on the shared relay. The node API classifies these transactions as interactive. The relay charged forwarded traffic as transit. [Load generator](../../net/crates/keystone-node/examples/relay_load.rs) · [Runner](../../net/platforms/linux/relay_load_lab.py)

One-relay runs lasted 16 seconds and two-relay runs 14 seconds. Each origin allowed 96 outstanding requests, skipped scheduled work when full and imposed an outer four-second deadline per call. The evidence distinguishes offered work, attempts and correct replies. An absent reply may reflect a timeout or policy refusal as well as packet loss. RTT percentiles describe successful replies. Jain's fairness index compares the two clients' verified payload bytes arriving within the window. Equal service scores 1 even when both clients receive little.

With no added loss and two transit clients at 120/s, stage seven verified every own and transit reply on both transports and both route lengths. With one relay and 300/s, its own p95 was 452 ms over TLS and 269 ms over QUIC. The relay charged about 27 MB of transit, 361–368 kB of its own traffic and 2.1–2.3 kB of KNP overhead per run. KNP accounting excludes other network layers.

The following burst-loss runs offered 300/s per client on the shared QUIC link. Both seeds and both route lengths produced fewer successful own transactions with the new default limits. For the reduced-budget control the shared relay's locally configured transit ceiling was 2,000,000 bytes/s. The existing 15% own-load share thus allowed 300,000 bytes/s in place of the default 1.5 MiB/s. The accounting charges both relay legs.

| Relays | Seed | Build / budget | Own verified / attempted / offered | Own p95 ms | Transit replies | Transit fairness |
|---:|---:|---|---:|---:|---:|---:|
| 1 | 311 | Six | 767 / 800 / 800 | 419 | 6,247 | 1.000 |
| 1 | 311 | Seven | 646 / 800 / 800 | 643 | 4,277 | 1.000 |
| 1 | 311 | Seven, reduced | 719 / 800 / 800 | 80 | 841 | 1.000 |
| 1 | 71 | Six | 595 / 745 / 800 | 1934 | 3,794 | 1.000 |
| 1 | 71 | Seven | 507 / 768 / 800 | 915 | 3,298 | 1.000 |
| 1 | 71 | Seven, reduced | 700 / 800 / 800 | 141 | 989 | 1.000 |
| 2 | 311 | Six | 637 / 700 / 700 | 1102 | 3,986 | 1.000 |
| 2 | 311 | Seven | 455 / 684 / 700 | 165 | 3,476 | 1.000 |
| 2 | 311 | Seven, reduced | 639 / 700 / 700 | 128 | 843 | 0.879 |
| 2 | 71 | Six | 510 / 655 / 700 | 461 | 3,464 | 1.000 |
| 2 | 71 | Seven | 272 / 645 / 700 | 147 | 2,003 | 0.999 |
| 2 | 71 | Seven, reduced | 629 / 700 / 700 | 88 | 618 | 0.986 |

The reduced budget improved own delivery in all four high-load runs, with fewer forwarded replies. At 120/s on seed 71 with one relay it instead reduced own verification from 671 to 416 of 800 offered and transit fairness to 0.798. In the seed-311 TLS burst runs at 300/s stage seven verified all 800 own replies with one relay and all 700 with two. Mixed traffic shares congestion and service delays. Small DATAGRAM buffers, rate limits and reliable upstream queues have different effects on admission, final delivery and latency. These trials leave the individual cause of each failed application transaction unresolved.

For the reduced-budget control, add `cfg.policy.max_transit_bytes_per_sec = 2_000_000;` alongside the shared relay's Low Latency setting in a temporary copy of the example. Use both seeds, both hop counts, `--profiles burst --modes quic --rates 120 300` and the same durations. The policy and all comparison builds use the core from their corresponding revision.

## Reproduction

The original stage-six measurement ELF has SHA-256 `db408b326d690fd51fc932932f1d4c0575b925797ab6ba9b46ff2ef4766f48d4`. The stage-seven reference ELF from `a897443` has SHA-256 `4690da306c0f4fac008e51ce45754aebc862439196c05e7bf09644ce8eaa4d83`. An independent clean target reproduced that digest. Each evidence row identifies its own executable. The early-observer correction has a separate digest and changes only the measurement entry point and report checks. Run each command with unused output filenames. The Linux harness needs Python with `os.unshare`, user and network namespaces, iproute2 and netem. For a baseline build use the transport sources at stage six with the same harness. [Stage-six revision](https://github.com/pluseight8/keystone/commit/b46f4c5d499745e381eb5822e0c7447096219e1e)

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-transport
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-transport \
  --features benchmark-observer --example transport_observe
runner=net/platforms/linux/transport_lab.py
exe=net/target/release/examples/transport_observe
python3 "$runner" --binary "$exe" --seconds 90 --seeds 311 71 --profiles burst --output long.jsonl
python3 "$runner" --binary "$exe" --seconds 90 --seeds 311 71 --profiles burst --stages --output stages.jsonl
python3 "$runner" --binary "$exe" --seconds 8 --seeds 311 \
  --profiles clean random slow game voice video burst-low burst-near rate-only --output short.jsonl
python3 "$runner" --binary "$exe" --seconds 14 --profiles wide --modes stream tls --output wide.jsonl
python3 "$runner" --binary "$exe" --seconds 5 --profiles clean --heap --output heap.jsonl
python3 "$runner" --binary "$(command -v iperf3)" --iperf3 --seconds 8 --seeds 311 \
  --profiles game voice video rate-only burst-low burst-near burst --output reference.jsonl
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node --example relay_load
relay=net/target/release/examples/relay_load
python3 net/platforms/linux/relay_load_lab.py --binary "$relay" --seconds 16 \
  --profiles rate-only burst --output one-relay.jsonl
python3 net/platforms/linux/relay_load_lab.py --binary "$relay" --seconds 14 \
  --hops 2 --profiles rate-only burst --rates 120 300 --output two-relays.jsonl
```

Use `--seed 71 --profiles burst --modes quic --rates 120 300` for the mixed repeats. To reproduce the historical relay comparison, copy the same `relay_load.rs` example into an export of the stage-six workspace and build in a separate Cargo target directory.

<details>
<summary>Build the instrumented ordered QUIC controls</summary>

Export the reference into a new temporary directory. Save the following Python code as `controls.py` in that directory and run it there. It changes only this disposable export. The legacy control restores the previous reliable queue and window sizes. All controls use the same synthetic workload.

```sh
study=$(mktemp -d)
git archive a897443a9ba6e0cfa1b379c7764f7a74d03646fa net | tar -x -C "$study"
```

```python
from pathlib import Path
import shutil
import subprocess

root = Path(__file__).resolve().parent
work = root / "net"
src = work / "crates/keystone-transport/src"
quic = (src / "quic.rs").read_text()
queue = (src / "queue.rs").read_text()
for name in ("legacy", "fifo", "sender", "static64"):
    q, f = quic, queue
    credit = "64 * 1024" if name == "static64" else "1_250_000"
    q = q.replace("INITIAL_CREDIT: u32 = 32 * 1024", "INITIAL_CREDIT: u32 = " + credit)
    q = q.replace("MAX_CREDIT: u32 = 512 * 1024", "MAX_CREDIT: u32 = " + credit)
    q = q.replace("tc.receive_window(VarInt::from_u32(INITIAL_CREDIT));", "")
    if name in ("legacy", "fifo"):
        q = q.replace("cwnd.saturating_add(4 * 1024).clamp(16 * 1024, 512 * 1024)",
                      "let _ = cwnd; 10_000_000")
    if name == "legacy":
        f = f.replace("FRAMES: usize = 16", "FRAMES: usize = 256")
        f = f.replace("FRAMES: usize = 32", "FRAMES: usize = 256")
        f = f.replace("BYTES: usize = 16 * 1024", "BYTES: usize = 257 * 65540")
    (src / "quic.rs").write_text(q)
    (src / "queue.rs").write_text(f)
    subprocess.run(["cargo", "build", "--locked", "--release", "--manifest-path",
                    work / "Cargo.toml", "-p", "keystone-transport", "--features",
                    "benchmark-observer", "--example", "transport_observe"], check=True)
    shutil.copy(work / "target/release/examples/transport_observe", root / name)
```

```sh
python3 "$study/controls.py"
for control in legacy fifo sender static64; do
  python3 "$runner" --binary "$study/$control" --modes stream --stages \
    --seconds 90 --profiles burst --seeds 311 71 --output "$control.jsonl"
done
```

</details>
