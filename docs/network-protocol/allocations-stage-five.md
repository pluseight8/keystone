# Linux allocation and resource measurements

Five alternating pairs compared the stage-four CLI (`68ebb99`, ELF SHA-256 `1de1f7ef…`) with the release candidate (`df64e2c`, ELF `efce15ea…`). Each `demo-testbed` ran four nodes and an echo service in one process with two Tokio workers. Both distinct TCP application markers returned over QUIC before and after the chosen relay stopped. Each run also exercised the metered-policy transition. All sockets used a private loopback network. [Full hashes and individual measurements](evidence/allocations-stage-five.json)

| Median across successful trials | Stage four | Stage five |
| --- | ---: | ---: |
| Heap allocation calls | 6,415 | 6,517 |
| Cumulative requested bytes | 27,011,465 | 27,083,999 |
| Peak requested heap, decimal MB | 26.28 | 26.32 |
| Whole-process user + system CPU, ms | 26.87 | 26.30 |
| Process peak RSS, KiB | 10,216 | 10,512 |
| Maximum observed kernel threads | 3 | 4 |

Heaptrack recorded eight allocations of exactly 3,014,656 bytes in every trial. The unmerged candidate stacks put four in Quinn client endpoint construction and four in server endpoint construction. Those eight requests account for 24,117,248 bytes, about 89% of cumulative requested bytes in this short scenario. The allocation counts include startup, handshake, selection, data, failover and shutdown. An allocator reservation can exceed resident memory. Heaptrack classifies outstanding allocations at exit separately, which does not establish a growing leak. [Heaptrack](https://github.com/KDE/heaptrack)

CPU and peak RSS came from `wait4` on separate uninstrumented repetitions. A sampler read `Threads` and the namespace's kernel TCP/UDP queue counters roughly every 25 ms. The candidate recorded zero queued bytes at those instants. One baseline receive sample reached 960 bytes. This sampling can miss short queues. The measurements do not identify per-task CPU, Tokio channel depth or allocator contention.

## Impaired QUIC with other loss seeds

A separate 24-run check used the same two `tun_lab` binaries as the [release-candidate throughput comparison](performance-stage-five.md#release-candidate-comparison). Only the netem seed changed. Each seed had four alternating pairs at 2 ms delay and 1% random outer packet loss. Each run verified between 65,536 and 1,294,336 bytes of bidirectional TCP application payload. The table shows median TCP goodput in Mbit/s.

| Loss seed | Stage four | Stage five | Pairs where stage five was faster |
| ---: | ---: | ---: | ---: |
| 71 | 5.042 | 4.592 | 1/4 |
| 137 | 3.506 | 4.320 | 3/4 |
| 311 | 2.104 | 5.912 | 2/4 |

Stage five was faster in six of twelve pairs. The median of paired goodput ratios was 1.025. DNS probes lost 15 of 768 replies before and 8 of 768 after. The previously observed seed-27 slowdown remains reproducible for that condition. Its direction varied across these three seeds. More seeds and sustained transfers are required to quantify a general impairment effect.

## Reproduction

Run these commands for each frozen CLI, alternating invocation order across five pairs. Use a fresh output stem every time. `heaptrack_print -H` produces size/count bins. Sum their products for cumulative requested bytes. Repeat without Heaptrack for CPU and RSS using GNU time or `wait4`.

```sh
unshare -Urn sh -c 'ip link set lo up; TOKIO_WORKER_THREADS=2 heaptrack --record-only -o "$1" "$2" demo-testbed' sh "$stem" "$binary"
heaptrack_print -f "$stem.zst" -H "$stem.hist"
heaptrack_print -m0 -p1 -a0 -T0 -n12 -f "$stem.zst"
unshare -Urn sh -c 'ip link set lo up; TOKIO_WORKER_THREADS=2 /usr/bin/time -v "$1" demo-testbed' sh "$binary"
```

For each extra seed, copy `net/platforms/linux/netns_lab.py` and its sibling `killswitch.nft` to an isolated temporary directory. Replace the single `"27",` netem argument in the copy with `"71",`, `"137",` or `"311",`. Run `python3 netns_lab.py --binary "$tun_lab" --benchmark --netem` for each frozen example, alternating order across four pairs. Output contains the per-run TCP byte count, elapsed time, DNS samples and UDP echoes. Raw allocator traces stay local.
