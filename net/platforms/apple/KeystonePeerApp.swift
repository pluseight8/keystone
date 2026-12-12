import Combine
import NetworkExtension
import SwiftUI

@main
struct KeystonePeerApp: App {
    var body: some Scene {
        WindowGroup { PeerSettings() }
    }
}

private struct PeerSettings: View {
    @State private var manager: NETunnelProviderManager?
    @State private var pin = ""
    @State private var endpoint = ""
    @State private var local = "10.71.0.1"
    @State private var remote = "10.71.0.2"
    @State private var localIPv6 = ""
    @State private var remoteIPv6 = ""
    @State private var identity = ""
    @State private var status = "Loading profile"
    @State private var busy = true
    @State private var connected = false

    private var providerID: String { (Bundle.main.bundleIdentifier ?? "") + ".Tunnel" }

    var body: some View {
        Form {
            Section("Pair this device") {
                Text(identity).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                TextField("Remote peer ID", text: $pin)
                TextField("Peer TCP endpoint", text: $endpoint)
                Text("Use a numeric address, such as 192.0.2.9:4400 or [2001:db8::9]:4400.")
                    .font(.caption).foregroundStyle(.secondary)
                TextField("This device's tunnel IPv4 address", text: $local)
                TextField("Peer's tunnel IPv4 address", text: $remote)
                TextField("This device's tunnel IPv6 address (optional)", text: $localIPv6)
                TextField("Peer's tunnel IPv6 address (optional)", text: $remoteIPv6)
            }
            .disabled(connected || busy)
            Section("Peer tunnel") {
                Text(status)
                Text("Only TCP and UDP to the configured peer addresses use this tunnel. Other destinations and system DNS use your ordinary network.")
                Button("Save and connect", action: connect)
                    .disabled(busy || connected || pin.count != 64 || endpoint.isEmpty || localIPv6.isEmpty != remoteIPv6.isEmpty)
                Button("Disconnect") { manager?.connection.stopVPNTunnel() }
                    .disabled(busy || !connected)
            }
        }
        .padding()
        .onAppear(perform: load)
        .onReceive(NotificationCenter.default.publisher(for: .NEVPNStatusDidChange)) { _ in
            if !busy { updateStatus() }
        }
    }

    private func load() {
        busy = true
        do { identity = try KeystoneDeviceIdentity.publicNodeID() }
        catch { status = error.localizedDescription; return }
        NETunnelProviderManager.loadAllFromPreferences { profiles, error in
            DispatchQueue.main.async {
                busy = false
                if let error = error { status = error.localizedDescription; return }
                let matches = (profiles ?? []).filter {
                    ($0.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier == providerID
                }
                guard matches.count <= 1 else { busy = true; status = "Multiple profiles for this extension"; return }
                manager = matches.first
                if let proto = manager?.protocolConfiguration as? NETunnelProviderProtocol,
                   let config = proto.providerConfiguration as? [String: String] {
                    pin = config["peer_id"] ?? ""
                    endpoint = config["peer_tcp"] ?? ""
                    local = config["local_ip"] ?? local
                    remote = config["remote_ip"] ?? remote
                    localIPv6 = config["local_ipv6"] ?? ""
                    remoteIPv6 = config["remote_ipv6"] ?? ""
                }
                updateStatus()
            }
        }
    }

    private func connect() {
        busy = true
        status = "Saving peer profile"
        KeystoneTunnelConfiguration.save(providerBundleID: providerID, peerID: pin, peerTCP: endpoint,
                                         localIP: local, remoteIP: remote,
                                         localIPv6: localIPv6, remoteIPv6: remoteIPv6) { result in
            DispatchQueue.main.async {
                busy = false
                do {
                    let profile = try result.get()
                    manager = profile
                    try profile.connection.startVPNTunnel()
                    updateStatus()
                } catch { status = error.localizedDescription }
            }
        }
    }

    private func updateStatus() {
        let state = manager?.connection.status ?? .invalid
        connected = [.connected, .connecting, .reasserting, .disconnecting].contains(state)
        switch state {
        case .connected: status = "Connected to the configured peer"
        case .connecting: status = "Authenticating peer"
        case .reasserting: status = "Restoring peer tunnel"
        case .disconnecting: status = "Disconnecting"
        case .disconnected, .invalid: status = "Peer tunnel disconnected"
        @unknown default: status = "System status unavailable"
        }
    }
}
