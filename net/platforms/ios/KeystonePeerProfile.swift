import Darwin
import Foundation
import NetworkExtension

// The containing app and extension import keystone_net.h through a bridging header.
// Both use the same explicitly provisioned Keychain access group.
enum TunnelError: Error { case profile, peerUnavailable, cancelled, packetFlow }

struct PeerProfile {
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

// The provider owns only one OS batch while this synchronous sink runs.
// Visit packets in order without copying or truncating the batch.
enum PeerBatch {
    static func send(_ packets: [Data], _ families: [NSNumber],
                     sink: (Data) -> Bool) -> Bool {
        guard packets.count == families.count, packets.count <= 1024 else { return false }
        for (packet, family) in zip(packets, families) {
            guard let first = packet.first, packet.count <= 1280 else { continue }
            let v4 = first >> 4 == 4 && family.int32Value == AF_INET && packet.count >= 20
            let v6 = first >> 4 == 6 && family.int32Value == AF_INET6 && packet.count >= 40
            guard v4 || v6 else { continue }
            let kind = packet[packet.startIndex + (v4 ? 9 : 6)]
            guard kind == 6 || kind == 17 else { continue }
            // The core checks assignment and the complete packet before transmission.
            if !sink(packet) { return false }
        }
        return true
    }
}
