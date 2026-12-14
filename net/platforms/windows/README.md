# Windows x64 participant and Wintun adapter

## Nearby window

Keep `Keystone.exe` and `nearby_windows.exe` from the same build together. Run `Keystone.exe` as an ordinary user. This pair uses the [nearby participant](../../crates/keystone-node/src/nearby.rs) directly. It needs no Wintun driver, adapter changes, route configuration, elevated shell or firewall changes.

**Connect** makes your public ID visible to other participants on one private Ethernet or Wi-Fi network. The window requires a single eligible RFC 1918 address on an active physical adapter that Windows classifies as Private. After startup the first report from the companion shows **Your network is active** with zero neighbors or **Networks joined** with the direct authenticated count. The local host continues listening when the last neighbor leaves. Nearby mode grants no application, internet exit or transit access. **Disconnect** or closing the window ends the session. A change to the selected Windows network, adapter or address, or a suspend event requires an explicit reconnect.

The [window](nearby.c) sends only the local address, prefix and periodic liveness signals to its [companion](../../crates/keystone-node/examples/nearby_windows.rs) through inherited pipes. The companion reports the neighbor count, stops on input closure and times out after five seconds without a signal. It uses the existing current-user DPAPI adapter for its own `%LOCALAPPDATA%\Keystone\Nearby\identity.dpapi`. A later start reuses that key. The window leaves unrelated CLI and IP profiles untouched. Preserve the file to keep this participant's identity.

Native acceptance remains open. On two authorized Windows test hosts, confirm zero neighbors before joining the other host, a positive count on both, then loss of the neighbor after Disconnect and window close. Repeat on Wi-Fi and Ethernet. Check refusal on a Public network. Confirm that the policy already permits the test traffic. Stop if Windows policy blocks it. The shared discovery implementation binds its receive socket to the multicast group. A successful cross-build does not establish that Winsock accepts this binding or that multicast reaches the other machine.

The CLI provides application-level TCP forwarding through a pinned exit and a loopback testbed. The separate IP participant transfers TCP and UDP for one configured IPv4 host route and an optional explicitly assigned IPv6 host route. The operator owns the adapter, routes and firewall.

## Build

Install the Rust x64 Windows GNU standard library with `rustup target add x86_64-pc-windows-gnu` and provide an x64 MinGW-w64 compiler on PATH. The build outputs appear under `net/target/x86_64-pc-windows-gnu/release/`. Keep `keystone_ffi.dll` beside `ip-participant.exe`.

```sh
net/platforms/windows/build-gnu.sh
```

## CLI verification

From the binaries directory, in PowerShell, use an ordinary user account. Choose a directory accessible only to the profile owner for local state, including traffic accounting. Each seed file contains a current-user DPAPI ciphertext. The second keygen opens the original key. Corrupt or unreadable ciphertext stops startup. A roaming Windows profile and enterprise recovery policy can affect which systems or administrators have access. [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

```powershell
$state = Join-Path $env:LOCALAPPDATA "KeystoneLab"
.\keystone-node.exe keygen --state-dir $state
.\keystone-node.exe keygen --state-dir $state
.\keystone-node.exe test-vectors
.\keystone-node.exe demo-testbed
.\neighbor-cost.exe 192.0.2.1
```

The cost helper asks Network List Manager about the route to that one numeric neighbor address. It makes no connection. Fixed, variable, roaming, congested and unavailable estimates all yield `cost_sensitive=true`. The output is a diagnostic snapshot. Production assistance requires a live, trusted underlay feed and power policy. [GetCost](https://learn.microsoft.com/en-us/windows/win32/api/netlistmgr/nf-netlistmgr-inetworkcostmanager-getcost)

## IP interface in a Windows lab

Prepare a disposable Windows VM with a trusted Wintun runtime in System32 and an existing dedicated adapter. Assign a unique RFC 1918 IPv4 address, MTU 1280 and only the remote peer /32 route on that adapter. Set Windows Firewall to permit only the intended test application between this pair. Keep the neighbor TCP socket on its physical interface. Use a peer running the same experimental IP protocol with the Windows public NodeId and reversed inner addresses configured. Windows WFP, system-wide leak protection, internet NAT, DNS redirection and physical-device behavior remain open. No installer is included. [Wintun API](https://git.zx2c4.com/wintun/tree/api/wintun.h)

1. In the adapter operator console, start `wintun-broker.exe KeystoneLab 10.88.0.1 10.88.0.2` and copy its one-use pipe ID. The broker opens the existing adapter. It checks each packet against the local and remote addresses and TCP/UDP headers. It reads no seed, accepts no network connections and changes no routes. The participant has two minutes to attach. Prepare the profile first or restart the broker for a new ID if the wait expires.
2. In an unelevated console under the same Windows account, create a UTF-8 JSON file without BOM using the fields below. The neighbor TCP socket must be its actual reachable address. Replace PEER_NODE_ID with its full 64-digit public ID.
3. Run `ip-participant.exe PIPE_ID peer.json PATH_TO_IDENTITY.dpapi`. The participant checks the direct TLS identity, E2E identity, IP capability and authenticated probe before joining the broker pipe.
4. Send traffic to the peer /32. Ending either process disconnects the other packet pump. Decommission the preconfigured adapter and its host route through the operator environment.

```json
{"peer_id":"PEER_NODE_ID","peer_tcp":"192.0.2.10:7443","local_ip":"10.88.0.1","remote_ip":"10.88.0.2"}
```

The TLS endpoint can also be a bracketed numeric IPv6 address such as `[2001:db8::10]:7443`. Replace this documentation address with the peer's reachable address. The participant accepts either transport family independently of the optional inner IPv6 host pair. It rejects a zero port, names, scoped or link-local IPv6, IPv4-mapped IPv6, multicast, unspecified addresses, IPv4 limited broadcast and either assigned address in each pair. The tunnel routes stay limited to the configured peers. Check both directions over an IPv6-capable lab link with `Find-NetRoute` confirming the outer address still uses the original interface.

The pipe admits one local client under the operator SID and rejects remote pipe access. Its message boundary is one packet with a maximum length of 1280 bytes. The participant refuses to run elevated. Wintun code loads only in the broker from the protected System32 library directory. Helpers exchange no routing commands or executable code. [Windows named-pipe access control](https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights)

## Verification scope

Linux cross-compilation produced x64 PE binaries and a DLL. The Wine checks exercise the executable, current-user DPAPI operations and the loopback transport on Linux. Native Windows network cost reporting, elevation and pipe ACLs, the signed Wintun driver and actual packet delivery via a Windows adapter require a separate native Windows run.

On 2026-12-01, Rust 1.99.1 and MinGW-w64 GCC 16.2.0 on Linux built the CLI and C ABI for `x86_64-pc-windows-gnu`. In an isolated Wine 11.20 prefix, 23 node/FFI checks passed, including 14 E2E integration tests, 5 node unit tests, 3 FFI tests and one multi-writer DPAPI profile test. Tests covered restarting through a surviving pinned contact, replacing a live TLS neighbor, rejecting stale measurements and preserving stricter exit requirements through a background recovery cycle. Linux also exercised a live TLS-to-QUIC replacement. The FFI transferred validated packets to another local node and interrupted a blocked reader. The Windows executable produced the same JSON test vectors as Linux. The demo reached both loopback TCP markers through different relays using TLS/TCP, then paused assistance on a simulated cost-sensitive link. Wine reported WSAEOPNOTSUPP for the QUIC listener. The testbed automatically advertised TLS/TCP in this configuration.

The MinGW builds of the worker and broker accepted `--help`. The broker returned a failure when the System32 driver runtime was absent. The native cost helper returned a structured result under Wine and rejected a nonnumeric address. This run exercised no native Windows kernel interface, physical underlay change, real roaming event or reboot.

To repeat the Rust checks in an isolated Wine environment after building the release binaries, set `WINEPREFIX` to a new absolute directory and run from the repository root:

```sh
CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUNNER=wine cargo test \
    --locked --target x86_64-pc-windows-gnu --manifest-path net/Cargo.toml \
    -p keystone-node -p keystone-ffi --lib --bins --tests -- --test-threads=1
```

## Native acceptance in a disposable Windows VM

Use a VM with a host-only test network, a second lab machine, and a precreated Wintun adapter called `KeystoneLab`. Set `$peerUnderlay` to the controlled Linux neighbor's address on the host-only network. Use a single host route and leave the VM's DNS and default routes outside this test. The Linux setup and known TCP marker are in the [native peer fixture](../../../docs/network-protocol/security-verification.md#native-peer-fixture).

First run the CLI's `keygen --state-dir` command as the unelevated account that will run the participant. Pair the printed public NodeId and transfer the peer's public pin separately. Then in the elevated console:

```powershell
$peerUnderlay = '10.89.0.2'
$adapter = Get-NetAdapter -Name KeystoneLab
New-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress 10.88.0.1 -PrefixLength 32 -PolicyStore ActiveStore
Set-NetIPInterface -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -NlMtuBytes 1280 -PolicyStore ActiveStore
New-NetRoute -InterfaceIndex $adapter.ifIndex -DestinationPrefix 10.88.0.2/32 -NextHop 0.0.0.0 -PolicyStore ActiveStore
Find-NetRoute -RemoteIPAddress 10.88.0.2
Find-NetRoute -RemoteIPAddress $peerUnderlay
pktmon start --capture --comp nics --pkt-size 0 --file-name keystone-peer.etl
.\wintun-broker.exe KeystoneLab 10.88.0.1 10.88.0.2
```

The inner route must select `KeystoneLab` and the outer neighbor must select the host-only NIC. Run the participant in the unelevated console with the broker's pipe ID, the configured peer JSON and the profile's DPAPI identity. The JSON in the earlier example needs the real Linux underlay address and port `7443`.

```powershell
$state = Join-Path $env:LOCALAPPDATA 'KeystoneLab'
.\ip-participant.exe PIPE_ID peer.json (Join-Path $state 'identity.dpapi')
```

From another unelevated shell, the controlled Linux fixture should return `KNP native fixture` on both protocols:

```powershell
curl.exe --noproxy '*' --fail --max-time 4 http://10.88.0.2:9000/marker.txt
$udp = [Net.Sockets.UdpClient]::new()
try {
    $udp.Client.ReceiveTimeout = 4000
    $udp.Connect('10.88.0.2',9001)
    $payload = [Text.Encoding]::ASCII.GetBytes('KNP native fixture')
    [void]$udp.Send($payload,$payload.Length)
    $source = [Net.IPEndPoint]::new([Net.IPAddress]::Any,0)
    [Text.Encoding]::ASCII.GetString($udp.Receive([ref]$source))
} finally {
    $udp.Dispose()
}
```

Record whether the inner requests arrive at the controlled peer and the originating address there. Repeat with the worker stopped and with the broker stopped, then test a clean restart and a guest reboot. Stop capture from the elevated console with `pktmon stop` and convert with `pktmon etl2pcap keystone-peer.etl --out keystone-peer.pcapng`. Examine the outer NIC and the peer capture independently of application logs. Examine WFP state with `netsh wfp show state file=keystone-wfp.xml` and record whether a Keystone-owned filter exists. The current programs implement the scoped Wintun packet path. Broad DNS, full-device IPv4/IPv6 routes, cleanup of operator-provisioned routes and a WFP service still require implementation and their own tests. The manually installed VM route and any operator firewall rules are independent of program behavior. [Windows route inspection](https://learn.microsoft.com/en-us/powershell/module/nettcpip/find-netroute) · [Packet Monitor](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/pktmon) · [WFP lifetimes](https://learn.microsoft.com/en-us/windows/win32/fwp/basic-operation)

## Stage 2 results from Linux and Wine

On 1 December 2026 the refreshed x86_64 PE/DLL build succeeded with Rust 1.99.1 and MinGW-w64 GCC 16.2.0. All five binary SHA-256 checks matched after copying the outputs. A fresh Wine 11.20 prefix on a private Linux network namespace ran 40 Rust checks across node, FFI and protocol. These include the relay integrity and replay fixture, the HTTP authority and connection limits, session restart and rekey, and the transport-independent exit packet policy. The executable matched the frozen protocol vectors. Its demonstration received both controlled service replies through different relays on TLS/TCP and showed zero admitted simulated metered transit. The Wintun broker and participant help commands also executed. The simulated transition covers policy events and counters under Wine.

The shell command above can include `-p keystone-proto` before `--lib --bins --tests` to cover the same protocol tests. The native Windows path still depends on Wintun provisioning. Full-system route and DNS ownership and the WFP service remain implementation work on Windows.


## Optional IPv6 host pair

The existing IPv4-only broker invocation remains available. To add IPv6 in the disposable Windows VM, preconfigure the Wintun adapter with one local /128, one route to the remote /128, MTU 1280 and corresponding scoped firewall permission. Choose two distinct locally assigned ULA addresses under `fd00::/8`. This example supplies both address pairs to the broker.

```powershell
.\wintun-broker.exe KeystoneLab 10.88.0.1 10.88.0.2 fd71::1 fd71::2
```

Add both `"local_ipv6": "fd71::1"` and `"remote_ipv6": "fd71::2"` to the worker JSON. Confirm that `Find-NetRoute -RemoteIPAddress fd71::2` selects the test adapter and the numeric IPv4 neighbor selects the original underlay. Exchange distinct TCP and UDP application markers over each family. Repeat with IPv6 omitted from the broker while leaving it in the worker profile. The broker must drop IPv6 in that case. The filter only accepts the configured pair in the proper direction and direct TCP/UDP headers. It rejects IPv4 fragments and options, IPv6 extension/fragment headers and inconsistent packet or transport lengths. Stop both processes and remove the operator-created host routes after the test.

The portable broker classifier was exercised on Linux under AddressSanitizer and UndefinedBehaviorSanitizer. The x64 PE broker and participant cross-built. The x64 Windows Rust FFI test also exchanged both assigned families and rejected an extra host under Wine in an isolated loopback namespace. The cross-build runs the classifier regression suite automatically on Linux. A signed native Wintun device, Windows routing and WFP remain target-host acceptance items.

## Broker attachment and pump shutdown

The broker starts its Wintun session only after a local client attaches. When authentication fails before attachment or the participant exits early, the broker stops waiting after 120 seconds. It requests cancellation and joins its worker before closing the pipe and adapter. A connection that finishes during cancellation cannot start the packet pumps. Cancellation and cleanup can take additional time. The deadline only applies to initial attachment. [ConnectNamedPipe](https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-connectnamedpipe) · [CancelSynchronousIo](https://learn.microsoft.com/en-us/windows/win32/api/ioapiset/nf-ioapiset-cancelsynchronousio)

Run the check from a Visual Studio x64 developer prompt. It uses a short attachment timeout and checks failure propagation in both pump directions. After a marker reaches an early client, the test keeps that client connected and silent. Failure in the opposite pump must signal shutdown, interrupt once and cancel the pending read before either pipe handle closes. A new pipe with the same test name then repeats the marker and shutdown checks. The test needs no adapter or elevation.

```bat
cl /std:c17 /W4 /Fe:pumps.exe net\platforms\windows\tests\pumps.c
pumps.exe
```

In the Wintun VM also leave the broker idle until it exits with an error. Verify that the old ID can no longer attach. Start a fresh broker and participant and repeat the two-family marker checks.

## Native filter lifetime check

On a disposable elevated Windows VM with the Visual Studio x64 developer prompt and Windows SDK, compile the two checks below. The host-pair checker exercises the same packet classifier as the broker. The WFP check creates one uniquely identified dynamic filter, observes it from a second process, terminates the owning process and waits for BFE to remove it. Its scope is the test executable's own outbound IPv4 UDP to loopback port 9. It exercises BFE object ownership and crash cleanup. Production boot-time blocking, a signed Wintun driver, enforcement against bypass traffic, DNS, a service installer and privileged policy authorization remain acceptance gates. [BFE session and object lifetimes](https://learn.microsoft.com/en-us/windows/win32/fwp/object-management)

```bat
cl /std:c17 /Fe:host-pair.exe net\platforms\windows\tests\host_pair.c
host-pair.exe
cl /std:c17 /Fe:wfp-session.exe net\platforms\windows\tests\wfp_session.c /link fwpuclnt.lib rpcrt4.lib uuid.lib
powershell -NoProfile -File net\platforms\windows\tests\wfp_session.ps1 -Executable "%CD%\wfp-session.exe"
```
