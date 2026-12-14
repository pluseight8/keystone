import Combine
import NetworkExtension
import SwiftUI

@main
struct KeystonePeerApp: App {
    var body: some Scene {
        #if KEYSTONE_NEARBY && os(macOS)
        Window("Keystone", id: "keystone") { PeerSettings() }
        #else
        WindowGroup { PeerSettings() }
        #endif
    }
}

private struct PeerDraft {
    var pin: String
    var endpoint: String
    var local: String
    var remote: String
    var localIPv6: String
    var remoteIPv6: String

    init(_ settings: [String: String] = [:]) {
        pin = settings["peer_id"] ?? ""
        endpoint = settings["peer_tcp"] ?? ""
        local = settings["local_ip"] ?? "10.71.0.1"
        remote = settings["remote_ip"] ?? "10.71.0.2"
        localIPv6 = settings["local_ipv6"] ?? ""
        remoteIPv6 = settings["remote_ipv6"] ?? ""
    }

    var settings: [String: String] {
        var values = ["peer_id": pin, "peer_tcp": endpoint, "local_ip": local, "remote_ip": remote]
        if !localIPv6.isEmpty { values["local_ipv6"] = localIPv6 }
        if !remoteIPv6.isEmpty { values["remote_ipv6"] = remoteIPv6 }
        return values
    }

    var destinations: String {
        remoteIPv6.isEmpty ? remote : "\(remote) and \(remoteIPv6)"
    }

    func validationError(identity: String) -> String? {
        guard pin.count == 64, pin.allSatisfy({ $0.isASCII && $0.isHexDigit }),
              pin.lowercased() != identity.lowercased() else {
            return "Enter the other device’s complete 64-digit hexadecimal peer ID."
        }
        guard localIPv6.isEmpty == remoteIPv6.isEmpty else {
            return KeystoneTunnelConfiguration.Failure.incompleteIPv6Pair.errorDescription
        }
        guard (try? PeerProfile(settings: settings)) != nil else {
            return KeystoneTunnelConfiguration.Failure.invalidAddresses.errorDescription
        }
        return nil
    }
}

private struct PeerSettings: View {
    @State private var manager: NETunnelProviderManager?
    @State private var draft = PeerDraft()
    @State private var identity = ""
    @State private var status = "Loading profile"
    @State private var busy = true
    @State private var loadFailed = false
    @State private var state: NEVPNStatus = .invalid
    @State private var expanded = false
    @State private var reviewing = false
    @State private var changedOnDisk = false
    #if KEYSTONE_NEARBY
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var host = NearbyHost()
    @State private var useLocal = false
    #endif

    private var providerID: String { (Bundle.main.bundleIdentifier ?? "") + ".Tunnel" }
    private var active: Bool { [.connected, .connecting, .reasserting, .disconnecting].contains(state) }
    private var actionTitle: String {
        if loadFailed { return "Try again" }
        return active ? "Disconnect" : "Connect"
    }

    private var tunnelControls: some View {
        Group {
            Section("Peer tunnel") {
                Text(status).font(.headline)
                if !draft.endpoint.isEmpty {
                    Text(draft.endpoint).font(.system(.body, design: .monospaced))
                }
                Button(actionTitle, action: toggle)
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(busy || (!loadFailed && state == .disconnecting))
                Text("Only TCP and UDP to the configured peer addresses use this tunnel. Other destinations and system DNS use your ordinary network.")
                    .font(.callout).foregroundStyle(.secondary)
            }
            DisclosureGroup("Peer settings", isExpanded: $expanded) {
                Text("This device’s public ID").font(.caption)
                publicID(identity)
                TextField("Remote peer ID", text: $draft.pin)
                TextField("Peer TCP endpoint", text: $draft.endpoint)
                Text("Use a numeric address, such as 192.0.2.9:4400 or [2001:db8::9]:4400.")
                    .font(.caption).foregroundStyle(.secondary)
                TextField("This device’s tunnel IPv4 address", text: $draft.local)
                TextField("Peer’s tunnel IPv4 address", text: $draft.remote)
                TextField("This device’s tunnel IPv6 address (optional)", text: $draft.localIPv6)
                TextField("Peer’s tunnel IPv6 address (optional)", text: $draft.remoteIPv6)
            }
            .autocorrectionDisabled()
            .disabled(active || busy || loadFailed)
        }
    }

    #if KEYSTONE_NEARBY
    @ViewBuilder private var localControls: some View {
        Section("Your Keystone network") {
            Text(host.phase.title).font(.headline)
            if case .running(let count) = host.phase {
                Text("Direct neighbors · \(count)")
            }
            Text("This device starts its own network. Keystone networks on this LAN join automatically. Other participants can see your public device ID. No transit or changes to internet access.")
                .font(.callout).foregroundStyle(.secondary)
            Button(host.engaged ? "Disconnect" : "Connect") {
                if host.engaged { host.stop() }
                else if !active && scenePhase == .active { host.start() }
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(busy || host.phase == .stopping || host.phase == .blocked || (!host.engaged && active))
            Text("Use one private Wi-Fi or Ethernet network. Local participation is unavailable with a VPN. Keep Keystone in the foreground.")
                .font(.caption).foregroundStyle(.secondary)
        }
        DisclosureGroup("This device’s public ID") { publicID(identity) }
    }
    #endif

    var body: some View {
        Form {
            #if KEYSTONE_NEARBY
            Picker("Mode", selection: $useLocal) {
                Text("Local network").tag(true)
                Text("Peer tunnel").tag(false)
            }
            .disabled(busy || loadFailed || active || reviewing || host.engaged)
            if useLocal && !loadFailed {
                localControls
            } else {
                tunnelControls.disabled(host.engaged)
            }
            #else
            tunnelControls
            #endif
        }
        .formStyle(.grouped)
        .onAppear { load() }
        #if KEYSTONE_NEARBY
        .onChange(of: scenePhase) { phase in
            if phase == .background { host.stop("Stopped in the background. Press Connect to restart.") }
        }
        .onChange(of: host.engaged) { engaged in
            if !engaged && active { useLocal = false }
        }
        .onDisappear { host.stop() }
        #endif
        .onReceive(NotificationCenter.default.publisher(for: .NEVPNStatusDidChange)) { notification in
            if !busy && !loadFailed { updateStatus() }
            #if KEYSTONE_NEARBY
            let vpn = (notification.object as? NEVPNConnection)?.status ?? .disconnected
            if active || ![.invalid, .disconnected].contains(vpn) {
                host.stop("VPN changed. Check the connection before starting again.")
            }
            if active && !host.engaged { useLocal = false }
            #endif
        }
        .sheet(isPresented: $reviewing) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("Verify the peer").font(.title2.bold())
                    Text("Check the full peer ID with its owner over a trusted channel before connecting.")
                    publicID(draft.pin)
                    Text("TCP endpoint  \(draft.endpoint)")
                    Text("The tunnel will carry TCP and UDP only to \(draft.destinations). System DNS stays unchanged.")
                    Button(matches(manager) ? "Connect" : "Save and connect", action: confirm)
                        .buttonStyle(.borderedProminent)
                        .disabled(active || busy)
                    Button("Cancel", role: .cancel) { reviewing = false }
                }.padding()
            }
            #if os(macOS)
            .frame(minWidth: 420, minHeight: 420)
            #endif
        }
    }

    private func publicID(_ value: String) -> some View {
        Text(value).font(.system(.body, design: .monospaced))
            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
    }

    private func matches(_ profile: NETunnelProviderManager?) -> Bool {
        guard let profile = profile, profile.isEnabled, !profile.isOnDemandEnabled,
              let proto = profile.protocolConfiguration as? NETunnelProviderProtocol,
              proto.providerBundleIdentifier == providerID, !proto.includeAllNetworks,
              proto.serverAddress == draft.endpoint,
              let settings = proto.providerConfiguration as? [String: String] else { return false }
        return settings == draft.settings && draft.validationError(identity: identity) == nil
    }

    private func toggle() {
        if loadFailed {
            load()
        } else if active {
            manager?.connection.stopVPNTunnel()
        } else if let problem = draft.validationError(identity: identity) {
            expanded = true
            status = problem
        } else if matches(manager) && !changedOnDisk {
            // Another window or System Settings may have changed the saved profile.
            load(connectIfUnchanged: true)
        } else {
            reviewing = true
        }
    }

    private func failLoad(_ reason: String) {
        status = reason
        busy = false
        loadFailed = true
    }

    private func load(connectIfUnchanged: Bool = false) {
        busy = true
        loadFailed = false
        status = "Loading profile"
        if identity.isEmpty {
            do { identity = try KeystoneDeviceIdentity.publicNodeID() }
            catch { failLoad(error.localizedDescription); return }
        }
        NETunnelProviderManager.loadAllFromPreferences { profiles, error in
            DispatchQueue.main.async {
                if let error = error { failLoad(error.localizedDescription); return }
                let matchesProvider = (profiles ?? []).filter {
                    ($0.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier == providerID
                }
                guard matchesProvider.count <= 1 else { failLoad("Multiple profiles for this extension"); return }
                busy = false
                manager = matchesProvider.first
                updateStatus()
                #if KEYSTONE_NEARBY
                if !connectIfUnchanged { useLocal = manager == nil }
                #endif
                if connectIfUnchanged, matches(manager), let profile = manager {
                    changedOnDisk = false
                    expanded = false
                    start(profile)
                    return
                }
                let proto = manager?.protocolConfiguration as? NETunnelProviderProtocol
                draft = PeerDraft(proto?.providerConfiguration as? [String: String] ?? [:])
                changedOnDisk = connectIfUnchanged
                expanded = connectIfUnchanged || !matches(manager)
                if connectIfUnchanged && !active { status = "Saved profile changed. Review peer settings." }
            }
        }
    }

    private func confirm() {
        reviewing = false
        if matches(manager) {
            load(connectIfUnchanged: true)
            return
        }
        busy = true
        status = "Saving peer profile"
        KeystoneTunnelConfiguration.save(providerBundleID: providerID, peerID: draft.pin, peerTCP: draft.endpoint,
                                         localIP: draft.local, remoteIP: draft.remote,
                                         localIPv6: draft.localIPv6, remoteIPv6: draft.remoteIPv6) { result in
            DispatchQueue.main.async {
                busy = false
                do {
                    let profile = try result.get()
                    manager = profile
                    updateStatus()
                    guard matches(profile) else { status = "Review the saved profile before connecting."; return }
                    changedOnDisk = false
                    expanded = false
                    start(profile)
                } catch { status = error.localizedDescription }
            }
        }
    }

    private func start(_ profile: NETunnelProviderManager) {
        guard !active else { return }
        do {
            try profile.connection.startVPNTunnel()
            updateStatus()
        } catch { status = error.localizedDescription }
    }

    private func updateStatus() {
        state = manager?.connection.status ?? .invalid
        switch state {
        case .connected: status = "VPN tunnel connected"
        case .connecting: status = "Connecting"
        case .reasserting: status = "Restoring VPN tunnel"
        case .disconnecting: status = "Disconnecting"
        case .disconnected: status = "VPN tunnel disconnected"
        case .invalid: status = manager == nil ? "Pair a device to connect" : "VPN profile unavailable"
        @unknown default: status = "System status unavailable"
        }
    }
}
