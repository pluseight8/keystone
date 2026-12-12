import Foundation
#if os(Linux)
import Glibc
#else
import Darwin
import NetworkExtension
#endif

// The containing app and extension import keystone_net.h through a bridging header.
// Both use the same explicitly provisioned Keychain access group.
enum TunnelError: Error { case profile, peerUnavailable, cancelled, packetFlow }

struct PeerProfile {
    let local: String
    let remote: String
    let ipv6: (local: String, remote: String)?
    let underlay: String
    let configJSON: Data

    // Validate before saving in the app and again before connecting in the extension.
    init(settings: [String: Any]) throws {
        guard let peer = settings["peer_id"] as? String,
              let tcp = settings["peer_tcp"] as? String,
              let local = settings["local_ip"] as? String,
              let remote = settings["remote_ip"] as? String else { throw TunnelError.profile }
        let endpoint = try Self.endpoint(tcp)
        try Self.checkPair(local, remote, family: AF_INET, endpoint: endpoint.bytes)
        self.local = local
        self.remote = remote
        self.underlay = endpoint.host
        var json = ["peer_id": peer, "peer_tcp": tcp, "local_ip": local, "remote_ip": remote]
        switch (settings["local_ipv6"], settings["remote_ipv6"]) {
        case (nil, nil):
            ipv6 = nil
        case let (local6 as String, remote6 as String):
            try Self.checkPair(local6, remote6, family: AF_INET6, endpoint: endpoint.bytes)
            ipv6 = (local6, remote6)
            json["local_ipv6"] = local6
            json["remote_ipv6"] = remote6
        default:
            throw TunnelError.profile
        }
        self.configJSON = try JSONSerialization.data(withJSONObject: json)
    }

    private static func endpoint(_ tcp: String) throws -> (host: String, bytes: [UInt8]) {
        guard let separator = tcp.lastIndex(of: ":") else { throw TunnelError.profile }
        let port = tcp[tcp.index(after: separator)...]
        guard port.utf8.allSatisfy({ (48...57).contains($0) }),
              let number = UInt16(port), number > 0 else { throw TunnelError.profile }
        let literal = tcp[..<separator]
        let v6 = literal.hasPrefix("[") && literal.hasSuffix("]")
        let host = v6 ? String(literal.dropFirst().dropLast()) : String(literal)
        return (host, try address(host, family: v6 ? AF_INET6 : AF_INET, tunnel: false))
    }

    // Compare parsed addresses so a different spelling of the same IPv6 host
    // cannot put the peer's TCP connection on its own tunnel route.
    private static func checkPair(_ local: String, _ remote: String, family: Int32,
                                  endpoint: [UInt8]) throws {
        let a = try address(local, family: family, tunnel: true)
        let b = try address(remote, family: family, tunnel: true)
        guard a != b, endpoint != a, endpoint != b else { throw TunnelError.profile }
    }

    private static func address(_ host: String, family: Int32, tunnel: Bool) throws -> [UInt8] {
        guard !host.utf8.contains(0), !host.contains("%") else { throw TunnelError.profile }
        var bytes = [UInt8](repeating: 0, count: family == AF_INET ? 4 : 16)
        let parsed = host.withCString { inet_pton(family, $0, &bytes) }
        guard parsed == 1, bytes.contains(where: { $0 != 0 }) else { throw TunnelError.profile }
        if family == AF_INET {
            guard host == bytes.map(String.init).joined(separator: "."),
                  !(224...239).contains(bytes[0]), !bytes.allSatisfy({ $0 == 255 }),
                  !tunnel || (bytes[0] != 127 && !bytes.starts(with: [169, 254]))
            else { throw TunnelError.profile }
        } else {
            let linkLocal = bytes[0] == 0xfe && bytes[1] & 0xc0 == 0x80
            let mapped = bytes.prefix(10).allSatisfy { $0 == 0 } && bytes[10] == 255 && bytes[11] == 255
            let loopback = bytes.dropLast().allSatisfy { $0 == 0 } && bytes[15] == 1
            guard bytes[0] != 0xff, !linkLocal, !mapped, !tunnel || !loopback else { throw TunnelError.profile }
        }
        return bytes
    }

    #if !os(Linux)
    init(_ configuration: NEVPNProtocol) throws {
        guard let proto = configuration as? NETunnelProviderProtocol,
              !proto.includeAllNetworks,
              let settings = proto.providerConfiguration else { throw TunnelError.profile }
        try self.init(settings: settings)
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
    #endif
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
