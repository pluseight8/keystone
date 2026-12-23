# Separate exit latency from Android runtime costs

This Linux experiment compiles the same [LoadProbe.java](../probe/LoadProbe.java)
as the Android probe. It runs the Java process inside the Linux application
client, with a pinned TLS contact and a private copy of the Android exit fixture.
Use a disposable Linux machine with user namespaces, TUN, IPv6, nftables,
iproute2, util-linux, OpenSSL, Python 3.12+ and JDK 17.

From the repository root, as an unprivileged user, point `JAVA_HOME` at the
JDK. Build outside the isolated test. Use a new namespace for each trial.

```bash
cargo build --locked --manifest-path net/Cargo.toml --release -p keystone-node
worker="$PWD/net/target/release/keystone-node"
export KNP_OUTER_NETNS="$(readlink /proc/self/ns/net)"
run_keystone_jvm_load() {
  unshare -Urnpf --mount-proc --kill-child \
    python3 -IB net/platforms/android/latency-test/run.py \
      --jdk "$JAVA_HOME" --client "$worker" "$@"
}
run_keystone_jvm_load
run_keystone_jvm_load --upload
run_keystone_jvm_load --bridge-nodelay
```

The runner refuses a shared network, an external interface, a default route
or a mapping of host root. The private namespace starts with loopback alone.
The temporary certificate store is passed only to the test JVM. No system CA,
physical interface, host route or public service is needed. The worker traffic
ledger is the one from the binary being tested. Rebuilds must be kept separate
from binaries used in ongoing runs.

Use `--gateway /absolute/path/to/second/keystone-node` to change only the
gateway build. Keep the bridge setting fixed across that comparison. The
optional `--bridge-nodelay` flag requests TCP_NODELAY on both sides of the
fixture's intermediate connection. The Android controller's default stays
unchanged. `--queue 64` changes only the disposable gateway TUN's transmit queue.
Check the recorded TX drops before interpreting any latency improvement.

Each successful latency measurement prints one JSON record with input SHA-256 digests,
link counter deltas and both address families. The controller requires 24 idle
and 24 concurrent echoes per family. Each HTTPS body is 2 MiB and the client
checks its digest. A transfer can finish before all the echoes fit. The probe
then starts another transfer. `transfers` reports each body duration and the
number of complete echoes inside it. `outside_window_ms` keeps exchanges that
straddled the final byte, outside the loaded percentiles.

With `--upload`, the client uses fixed-length POSTs and requires the exact
32-byte SHA-256 receipt for each new 2 MiB body. The exit's RX count must
cover the uploaded bytes. Both `write_ms` and `receipt_ms` start after the
first 8 KiB flush. The first ends at the last flush and the second ends with
verification of the received digest. Only the first interval contributes
overlapping echoes. These times include local scheduling. TCP and TLS buffers
can retain data after the last application write.

Alternate the order across independent trials and retain failures. Compare
both families, body durations, counts and drops. Linux JVM results do not
measure Android VPN permission, mobile radio behaviour, WebView, battery use
or Android's choice of the underlying network. Run the separate
[Android acceptance tests](../README.md#full-internet-acceptance) for that client.

## Resume a file across loss of the exit

Run `run_keystone_jvm_load --resume v4` and `run_keystone_jvm_load --resume v6`
separately. The server holds the suffix of a 2 MiB HTTPS file until the exit
process has stopped. The reader requires a verified 512 KiB prefix on disk,
an interrupted read, a conditional byte range after restart and a matching
SHA-256 for the complete file. The harness checks both echo services and the
same application interface before it resumes. It also checks that the private
server observed exactly one initial request, one release and one range request
from the expected exit. The [Android variant](../emulator_resume.py) additionally
restarts the test app. These runs use the same Java reader.

## Compare the Android native modes on Linux

To exercise the Android policy implementation with a fixed transport rate, use
the Linux test build of the Android native crate. This requires the Linux
`fq` qdisc, `tc`, `jq`, Python 3.12+, OpenSSL and a JDK with `javac` and
`keytool`. Run from the repository root as an unprivileged user.

```bash
bash net/platforms/android/check_session.sh --load --jdk "$JAVA_HOME" \
  --mode 'Low Latency' --transport 6 --mbit 12 --upload
```

The test places the ordinary JVM app and HTTPS service in separate namespaces,
connected to two real TUNs. The workers use a single authenticated TLS connection
over IPv4 or IPv6 loopback in a third private namespace. Only that loopback
receives a rate limit, applied by Linux per flow. Each run verifies both inner
IP families and checks the selected mode before and after the transfer. Repeat
with `Normal`, `Economy` and the first selection again. Omit `--upload` for
downstream measurements. No test setting is compiled into the Android APK.

This test uses a JVM-local host file, a private CA and direct TUN endpoints.
It measures scheduling and transport under load. It does not exercise NAT,
Android DNS, Android's VPN service or the phone's radio. The separate
Android guest tests cover the OS controls.
