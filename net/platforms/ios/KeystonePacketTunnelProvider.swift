import Darwin
import Foundation
import NetworkExtension

// The containing app and extension import keystone_net.h through a bridging header.
// Both use the same explicitly provisioned Keychain access group.
private enum TunnelError: Error { case profile, peerUnavailable, cancelled, packetFlow }

private struct PeerProfile {
    let local: String
    let remote: String
    let ipv6: (local: String, remote: String)?
    let underlay: String
    let configJSON: Data

    init(_ configuration: NEVPNProtocol) throws {
        guard let proto = configuration as? NETunnelProviderProtocol,
              !proto.includeAllNetworks,
              let settings = proto.providerConfiguration,
              let peer = settings["peer_id"] as? String,
              let tcp = settings["peer_tcp"] as? String,
              let local = settings["local_ip"] as? String,
              let remote = settings["remote_ip"] as? String else { throw TunnelError.profile }
        self.local = local
        self.remote = remote
        self.underlay = String(tcp.prefix { $0 != ":" })
        var json = ["peer_id": peer, "peer_tcp": tcp, "local_ip": local, "remote_ip": remote]
        switch (settings["local_ipv6"], settings["remote_ipv6"]) {
        case (nil, nil):
            ipv6 = nil
        case let (local6 as String, remote6 as String):
            ipv6 = (local6, remote6)
            json["local_ipv6"] = local6
            json["remote_ipv6"] = remote6
        default:
            throw TunnelError.profile
        }
        self.configJSON = try JSONSerialization.data(withJSONObject: json)
    }

    func networkSettings() -> NEPacketTunnelNetworkSettings {
        let settings = NEPacketTunnelNetworkSettings(tunnelRemoteAddress: underlay)
        settings.mtu = 1280
        let ipv4 = NEIPv4Settings(addresses: [local], subnetMasks: ["255.255.255.255"])
        ipv4.includedRoutes = [NEIPv4Route(destinationAddress: remote, subnetMask: "255.255.255.255")]
        settings.ipv4Settings = ipv4
        if let pair = ipv6 {
            let prefix = NSNumber(value: 128)
            let ipv6Settings = NEIPv6Settings(addresses: [pair.local], networkPrefixLengths: [prefix])
            ipv6Settings.includedRoutes = [NEIPv6Route(destinationAddress: pair.remote, networkPrefixLength: prefix)]
            settings.ipv6Settings = ipv6Settings
        }
        return settings
    }
}

// One blocking native reader and at most one outstanding outbound packet batch.
// Lifecycle and packetFlow calls use the provider's serial queue. I/O completion
// releases its group references before the native handle can be freed.
private final class PacketChannel {
    let handle: KeystoneHandleV2
    let readers = DispatchQueue(label: "org.keystone.net.receive")
    let writers = DispatchQueue(label: "org.keystone.net.send")
    let io = DispatchGroup()

    init(profile: PeerProfile) throws {
        let result = try KeystoneDeviceIdentity.withSeed { seed, length in
            profile.configJSON.withUnsafeBytes { bytes in
                ks_v2_ip_connect(seed, length, bytes.bindMemory(to: UInt8.self).baseAddress, bytes.count)
            }
        }
        guard result != 0 else { throw TunnelError.peerUnavailable }
        self.handle = result
    }

    func stop(on queue: DispatchQueue, completion: @escaping () -> Void) {
        ks_v2_ip_interrupt(handle)
        io.notify(queue: queue) { [self] in
            ks_v2_node_stop(handle)
            completion()
        }
    }
}

final class KeystonePacketTunnelProvider: NEPacketTunnelProvider {
    private let state = DispatchQueue(label: "org.keystone.net.lifecycle")
    private var active: PacketChannel?
    private var startCompletion: ((Error?) -> Void)?

    // A second OS stop joins the same drain. The next start must wait until
    // callbacks that already entered native I/O have returned.
    private var stopWaiters: [() -> Void]?

    private func drain(_ channel: PacketChannel, completion: @escaping () -> Void) {
        stopWaiters = [completion]
        channel.stop(on: state) {
            let waiters = self.stopWaiters ?? []
            self.stopWaiters = nil
            waiters.forEach { $0() }
        }
    }

    override func startTunnel(options: [String: NSObject]?, completionHandler: @escaping (Error?) -> Void) {
        state.async {
            guard self.active == nil, self.startCompletion == nil, self.stopWaiters == nil else {
                completionHandler(TunnelError.profile)
                return
            }
            do {
                let profile = try PeerProfile(self.protocolConfiguration)
                let channel = try PacketChannel(profile: profile)
                self.active = channel
                self.startCompletion = completionHandler
                self.setTunnelNetworkSettings(profile.networkSettings()) { error in
                    self.state.async {
                        guard self.active === channel, let complete = self.startCompletion else { return }
                        self.startCompletion = nil
                        if let error = error {
                            self.active = nil
                            self.drain(channel) { complete(error) }
                            return
                        }
                        self.receive(channel)
                        self.readBatch(channel)
                        complete(nil)
                    }
                }
            } catch {
                completionHandler(error)
            }
        }
    }

    private static func family(of packet: Data) -> Int32? {
        guard let first = packet.first else { return nil }
        switch first >> 4 {
        case 4: return AF_INET
        case 6: return AF_INET6
        default: return nil
        }
    }

    private func receive(_ channel: PacketChannel) {
        channel.io.enter()
        channel.readers.async {
            defer { channel.io.leave() }
            var buffer = [UInt8](repeating: 0, count: 1280)
            while true {
                let size = buffer.withUnsafeMutableBufferPointer {
                    ks_v2_ip_read(channel.handle, $0.baseAddress, $0.count)
                }
                if size <= 0 {
                    self.state.async {
                        if self.active === channel { self.cancelTunnelWithError(TunnelError.packetFlow) }
                    }
                    return
                }
                let packet = Data(buffer.prefix(Int(size)))
                // Synchronous handoff avoids an unbounded queue of replies.
                let delivered = self.state.sync {
                    guard self.active === channel, let family = Self.family(of: packet) else { return false }
                    return self.packetFlow.writePackets([packet], withProtocols: [NSNumber(value: family)])
                }
                if !delivered {
                    self.state.async {
                        if self.active === channel { self.cancelTunnelWithError(TunnelError.packetFlow) }
                    }
                    return
                }
            }
        }
    }

    private func readBatch(_ channel: PacketChannel) {
        packetFlow.readPackets { [weak self, weak channel] packets, families in
            guard let self = self, let channel = channel else { return }
            self.state.async {
                guard self.active === channel else { return }
                // packetFlow can return a large batch. Admit bounded packets before dispatch.
                let admitted = zip(packets, families).prefix(32).compactMap { item -> Data? in
                    let (data, family) = item
                    guard data.count <= 1280, let expected = Self.family(of: data), family.int32Value == expected else { return nil }
                    return data
                }
                channel.io.enter()
                channel.writers.async {
                    defer { channel.io.leave() }
                    for packet in admitted {
                        let result = packet.withUnsafeBytes {
                            ks_v2_ip_send(channel.handle, $0.bindMemory(to: UInt8.self).baseAddress, $0.count)
                        }
                        if result == -3 { return }
                    }
                    self.state.async {
                        if self.active === channel { self.readBatch(channel) }
                    }
                }
            }
        }
    }

    override func stopTunnel(with reason: NEProviderStopReason, completionHandler: @escaping () -> Void) {
        state.async {
            let starting = self.startCompletion
            self.startCompletion = nil
            let channel = self.active
            self.active = nil
            if self.stopWaiters != nil {
                self.stopWaiters?.append(completionHandler)
                return
            }
            guard let channel = channel else { completionHandler(); return }
            self.drain(channel) {
                starting?(TunnelError.cancelled)
                completionHandler()
            }
        }
    }
}
