# Apple participant host

The iOS 16+ and macOS 13+ app-extension targets each contain a SwiftUI app and an embedded packet tunnel. Both use a device-only Keychain seed. The user supplies a pinned peer ID, a numeric IPv4 TCP endpoint and a pair of IPv4 addresses. The extension asks the OS for one /32 route after authentication. These hosts implement the participant role. The app reports the system tunnel status and can stop the saved profile. The macOS target uses Apple's app-extension packaging for Mac App Store distribution. A separately signed Developer ID system extension and a transit daemon remain future work. [Apple deployment table](https://developer.apple.com/documentation/technotes/tn3134-network-extension-provider-deployment)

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

On Linux the Ruby generator produced four Xcode targets, two embedded extensions and their property lists. The Linux tests executed the Rust packet ABI. Swift grammar can be checked separately. An Apple SDK build, signing, system VPN consent, device traffic and lifecycle behavior have yet to be verified on Apple systems.
## Stage-four platform boundary

Apple's packet tunnel API can set IPv4 and IPv6 routes, DNS, MTU and virtual addresses in `NEPacketTunnelNetworkSettings`. Default included routes still interact with more specific system routes. A full KNP client needs dual-stack and resolver acceptance on an installed provider, including verification that its pinned transport does not recurse into the tunnel. A default-route configuration is insufficient evidence of system lockdown. [Apple VPN routing](https://developer.apple.com/documentation/networkextension/routing-your-vpn-network-traffic) · [Network settings](https://developer.apple.com/documentation/networkextension/nepackettunnelnetworksettings)

On iOS the packet tunnel provider is an entitled app extension, with managed-device requirements for per-app deployment. On macOS, the app extension is App Store-only. Developer ID distribution uses the supported system-extension packaging. Xcode compile and link results establish unsigned build coverage. The current reference remains a pinned participant. Signed installation, traffic capture, resolver behavior, background and reconnect behavior need provisioned devices and an authorized operator. A packet tunnel extension represents the client lifecycle and supplies no general-purpose always-on relay role. [Apple TN3134](https://developer.apple.com/documentation/technotes/tn3134-network-extension-provider-deployment) · [Packet tunnel entitlement](https://developer.apple.com/documentation/networkextension/nepackettunnelprovider)
