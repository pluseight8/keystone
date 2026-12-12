# KNP platform adapters

The [five-platform matrix](../../docs/network-protocol/platforms-and-ui.md) describes the scope of each adapter, the OS privileges involved, and the hardware or emulator checks performed.

- [Bazzite GNOME](../../docs/network-protocol/bazzite-stage-eight.md) supports a GTK client that joins [nearby participants](../../docs/network-protocol/nearby-stage-eight.md) or launches a protected application. [Linux packages](linux/README.md) include a Fedora RPM and an Arch build. The system service stays restricted to [dedicated virtual machines](../../docs/network-protocol/linux-vm-stage-eight.md).
- [Linux namespace testbed](linux/netns_lab.py) configures exact service routes, two kernel TUN interfaces and gateway source NAT in disposable namespaces. The [separate-process test](linux/cli_lab.py) drives the normal node, forwarding and control entry points.
- [Android](android/README.md) includes local participation, the Kotlin foreground VPN client, Rust JNI bridge, APK build and emulator tests.
- [Windows](windows/README.md) includes the CLI, DPAPI storage, an unprivileged peer worker, a Wintun broker and a neighbor cost query. Driver provisioning and WFP enforcement require native Windows validation.
- [iOS and macOS](apple/README.md) share a SwiftUI containing app, a Keychain identity, a Packet Tunnel Provider, a generated Xcode project and the Rust C ABI. Target builds, provisioning and device tests require Xcode and Apple entitlements.
