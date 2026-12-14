# Apple participant host

The iOS 16+ and macOS 13+ app-extension targets each contain a SwiftUI app and an embedded packet tunnel. Both use a device-only Keychain seed. The user supplies a pinned peer ID and a numeric IPv4 or IPv6 TCP endpoint. Inside the tunnel, each peer needs an IPv4 address and may also have an IPv6 address. After peer authentication the extension requests a /32 to the IPv4 peer and, when configured, a /128 to the IPv6 peer. These hosts implement the participant role. The app reports the system tunnel status and can stop the saved profile. The macOS target uses Apple's app-extension packaging for Mac App Store distribution. A separately signed Developer ID system extension and a transit daemon remain future work. [Apple deployment table](https://developer.apple.com/documentation/technotes/tn3134-network-extension-provider-deployment)

## Connect to a paired device

Open Keystone and choose **Connect** for a saved peer. The app reloads the enabled, manual VPN profile and starts it directly if the provider, endpoint, full peer ID, tunnel addresses and peer-only scope still match. This leaves the profile and device key in place. **Disconnect** also works while a tunnel is starting or recovering. Opening the app alone never starts a tunnel.

On first use, **Peer settings** opens for pairing. Exchange the displayed public device ID with the peer owner over a trusted channel. Enter their full 64-digit hexadecimal ID, numeric TCP endpoint and agreed tunnel addresses. Choose **Connect**, check the complete remote ID, endpoint and destination addresses in the review, then choose **Save and connect**. Grant the system VPN permission when prompted. Expand **Peer settings** while disconnected to make changes. Cancelling the review leaves the stored profile untouched. If another window changes the stored profile before a quick start, the app stops and asks you to review the latest settings.

The status comes from the system VPN connection. The provider completes startup after authenticating the pinned peer and applying the host routes. A connected VPN status gives no continuous reachability check. This mode connects to one configured device, performs no nearby discovery, and leaves system DNS and ordinary internet traffic on the existing network.

On a provisioned test device, disconnect, close and reopen the app. Check that the settings are collapsed and one tap starts the same profile without saving it again. Disconnect during startup and after connection. Change one address while disconnected, cancel the review, and reopen to check that the original profile and public ID remain. Confirm an edited profile separately. Verify that a malformed ID, the device’s own ID or an incomplete IPv6 pair cannot be saved. A well-formed pin for a different peer should fail during authentication.

## Optional foreground host

The standard build keeps the paired tunnel and its existing entitlements. For a build whose app is provisioned for local discovery, generate the project with `KEYSTONE_NEARBY=1 ruby net/platforms/apple/generate-project.rb` and use the build commands below. This adds the [LAN participant](NearbyHost.swift) to the containing app only. No packet tunnel, system routes or DNS settings are required to run it. The app uses the existing Keychain identity.

**Connect** makes the public ID visible on the chosen private LAN. Start alone, then join another authorized test device on the same Wi-Fi or Ethernet segment. Verify that both devices show one direct neighbor. Stop the first and confirm that the second continues listening with zero. Confirm that backgrounding the app, changing networks or starting the configured tunnel ends participation. No neighbor gains application access, forwarding or internet exit permission.

The [selector](NearbyLAN.swift) requires one usable private IPv4 address on a single active physical path. It checks the system path and visible tunnel interfaces. These observations cannot rule out every third-party VPN. Use a known private LAN. A prompt or a change to the path can require another tap. For an existing paired profile, keep the configured tunnel selected unless you specifically intend to advertise on this network.

On iOS the containing app needs Apple's multicast entitlement and a matching provisioning profile. On macOS the optional app requests sandbox permissions to receive and initiate connections. Both include the local network purpose string. A generated entitlement file does not grant system permission. See [Apple TN3179 on local network privacy](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy).

The [C API test](../linux/participant_ffi_lab.py) uses two isolated Linux network namespaces. The [Swift test](nearby_lan_check.swift) checks address selection. Neither covers real Apple multicast routing, signed installation, lifecycle notifications, privacy prompts or actual traffic on iOS or macOS. Those require provisioned devices and a permitted LAN.

## Build on Apple silicon

Install Xcode with the iPhoneOS SDK, Ruby with the xcodeproj gem, and the Rust targets for the platforms being built. From the repository root run the following for unsigned compiler and linker checks.

```sh
gem install xcodeproj -v 1.27.0
ruby net/platforms/apple/generate-project.rb
rustup target add aarch64-apple-darwin aarch64-apple-ios
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-ffi --target aarch64-apple-darwin
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-ffi --target aarch64-apple-ios
xcodebuild -project net/platforms/apple/KeystonePeer.xcodeproj -target KeystoneMac -sdk macosx -configuration Release CODE_SIGNING_ALLOWED=NO build
xcodebuild -project net/platforms/apple/KeystonePeer.xcodeproj -target KeystoneiOS -sdk iphoneos -configuration Release CODE_SIGNING_ALLOWED=NO build
```

For installation, provision distinct app and extension identifiers, the Network Extension entitlement and the shared Keychain access group for your development team. Keep the extension identifier equal to the containing app identifier plus `.Tunnel`. The app and extension must agree on the expanded access group. Pair with a controlled Linux responder using the inverse IP pair and the app's public pin. See the [provider integration](../../../docs/network-protocol/platforms-and-ui.md) and [C ABI](../../crates/keystone-ffi/include/keystone_net.h).

On Linux the Ruby generator produced four Xcode targets, two embedded extensions and their property lists. The Linux tests executed the Rust packet ABI. Swift grammar can be checked separately. The stage-four workflow compiled and linked the unsigned Apple targets. Signing, VPN consent, device traffic and lifecycle behavior require provisioned Apple devices.
## Stage-four platform boundary

Apple's packet tunnel API can set IPv4 and IPv6 routes, DNS, MTU and virtual addresses in `NEPacketTunnelNetworkSettings`. Default included routes still interact with more specific system routes. A full KNP client needs dual-stack and resolver acceptance on an installed provider, including verification that its pinned transport does not recurse into the tunnel. A default-route configuration is insufficient evidence of system lockdown. [Apple VPN routing](https://developer.apple.com/documentation/networkextension/routing-your-vpn-network-traffic) · [Network settings](https://developer.apple.com/documentation/networkextension/nepackettunnelnetworksettings)

On iOS the packet tunnel provider is an entitled app extension, with managed-device requirements for per-app deployment. On macOS, the app extension is App Store-only. Developer ID distribution uses the supported system-extension packaging. Xcode compile and link results establish unsigned build coverage. The current reference remains a pinned participant. Signed installation, traffic capture, resolver behavior, background and reconnect behavior need provisioned devices and an authorized operator. A packet tunnel extension represents the client lifecycle and supplies no general-purpose always-on relay role. [Apple TN3134](https://developer.apple.com/documentation/technotes/tn3134-network-extension-provider-deployment) · [Packet tunnel entitlement](https://developer.apple.com/documentation/networkextension/nepackettunnelprovider)


## Dual-stack peer acceptance

Enter the peer's TCP endpoint as `192.0.2.9:4400` or `[2001:db8::9]:4400`, substituting your peer's actual address and port. The saved `peer_tcp` and the JSON sent to Rust retain the full endpoint. The provider passes only `192.0.2.9` or `2001:db8::9` to `tunnelRemoteAddress`. Either transport family supports an IPv4-only or dual-stack tunnel. Existing IPv4 profiles keep the same fields.

The app validates addresses before saving. The provider checks them again on load. The port must be a decimal number from 1 to 65535. The endpoint must differ from every assigned tunnel address, even when two spellings represent the same IPv6 address. Hostnames, zone identifiers, IPv6 link-local addresses, IPv4-mapped IPv6 addresses, multicast, unspecified addresses and IPv4 limited broadcast are rejected. Loopback endpoints remain available for isolated tests.

On a provisioned iOS or macOS test device, save the two inner IPv4 addresses. To add IPv6, enter both local and remote addresses, for example `fd71::1` and `fd71::2`. Configure the Linux peer with the reverse assignments using two `keystone-node peer --pair LOCAL_IP,REMOTE_IP` arguments. Verify the app pin independently before connecting. Repeat these checks with both TCP endpoint families.

1. With the profile connected, inspect the assigned addresses and routing through the test device or its authorized development tools. Expect the peer /32 and optional /128 on the tunnel. The TCP endpoint and ordinary destinations should stay on the original network.
2. Run an ordinary client against controlled TCP and UDP echo services bound to each peer address. Compare byte markers at the peer and on return at the app. Inbound writes to Apple packetFlow carry the actual address family derived from the validated IP header. An outbound family/header mismatch is dropped.
3. Disconnect during traffic and repeat with the optional pair removed and the IPv4-only profile reloaded. Confirm that the remote IPv6 host route is gone, the IPv4 peer still works, and DNS and default routes retain their system configuration. Test disconnect during initial connection, a second stop, sleep/wake and cold restart independently.
4. Save an incomplete pair or wrong peer pin. Check that the profile or authentication is rejected before OS routes activate. Preserve only anonymized counts, route scope and application observations.

A Linux loopback test sent and received IPv4 and IPv6 packets through one C ABI v2 handle and refused an extra host. It checks the Rust packet channel. Signed Apple packet delivery and route removal need the device procedure. [Apple IPv6 settings](https://developer.apple.com/documentation/networkextension/neipv6settings) · [Apple packet flow](https://developer.apple.com/documentation/networkextension/nepackettunnelflow)

The macOS runner can instantiate the provider's actual NetworkExtension settings before signing. For each transport and tunnel combination the executable checks the remote address without brackets or port, the exact remote /32 and optional /128, no excluded routes, MTU 1280, unchanged DNS and serialization into the native peer configuration. It rejects malformed endpoints, address collisions, incomplete pairs and a full-network flag. Signed activation, packet delivery on a physical interface, sleep recovery and uninstall still require the provisioned-device procedure above.

```sh
xcrun swiftc -parse-as-library net/platforms/ios/KeystonePacketSession.swift \
    net/platforms/ios/KeystonePeerProfile.swift net/platforms/apple/peer_profile_check.swift \
    -o /tmp/keystone-profile-check
/tmp/keystone-profile-check
```

## Packet failure and restart

Both extensions retire a failed channel on the provider's serial queue. The first failed read, write or send interrupts native I/O. The provider waits for both workers to return, closes the handle and [reports the tunnel error](https://developer.apple.com/documentation/networkextension/nepackettunnelprovider/canceltunnelwitherror(_:)). A concurrent stop waits for the same close. Callbacks for the old channel cannot stop a replacement. Recovery requires a new authenticated start. The provider never retries a failed packet.

The macOS check above also exercises lifecycle ordering with a simulated drain. On Linux, Swift runs the shared profile parser, serialization, packet batch and lifecycle checks. NetworkExtension settings require the macOS check.

```sh
swiftc -parse-as-library net/platforms/ios/KeystonePacketSession.swift \
    net/platforms/ios/KeystonePeerProfile.swift net/platforms/apple/peer_profile_check.swift \
    -o /tmp/keystone-profile-check
/tmp/keystone-profile-check
```

On each provisioned device, interrupt the pinned peer during bidirectional traffic, observe a failed send and check that the provider disconnects. Repeat while stopping from the app. Restore the peer, reconnect with the same pin and verify fresh IPv4 and IPv6 markers. Include a sleep/wake cycle and check extension memory and open handles across restarts. A simulated drain only checks callback ordering.
