// SPDX-License-Identifier: Apache-2.0 OR MIT
import Foundation
#if !os(Linux)
import Darwin
import NetworkExtension
#endif

@main
struct PeerProfileCheck {
    static func main() throws {
        checkPacketSession()
        #if !os(Linux)
        let proto = NETunnelProviderProtocol()
        let v4 = ["peer_id": String(repeating: "a", count: 64), "peer_tcp": "192.0.2.9:4400",
                  "local_ip": "10.77.0.1", "remote_ip": "10.77.0.2"]
        proto.includeAllNetworks = false
        proto.providerConfiguration = v4
        let single = try PeerProfile(proto).networkSettings()
        precondition(single.tunnelRemoteAddress == "192.0.2.9" && single.mtu == 1280)
        precondition(single.ipv4Settings?.includedRoutes?.map(\.destinationAddress) == ["10.77.0.2"])
        precondition(single.ipv4Settings?.includedRoutes?.first?.destinationSubnetMask == "255.255.255.255")
        precondition(single.ipv6Settings == nil && single.dnsSettings == nil)

        var dual = v4
        dual["local_ipv6"] = "fd77::1"
        proto.providerConfiguration = dual
        precondition((try? PeerProfile(proto)) == nil)
        dual["remote_ipv6"] = "fd77::2"
        proto.providerConfiguration = dual
        let pair = try PeerProfile(proto)
        let settings = pair.networkSettings()
        precondition(settings.ipv6Settings?.includedRoutes?.map(\.destinationAddress) == ["fd77::2"])
        precondition(settings.ipv6Settings?.includedRoutes?.first?.destinationNetworkPrefixLength == 128)
        precondition(settings.dnsSettings == nil)
        let encoded = try JSONSerialization.jsonObject(with: pair.configJSON) as? [String: String]
        precondition(encoded == dual)
        proto.includeAllNetworks = true
        precondition((try? PeerProfile(proto)) == nil)
        let packets: [Data] = (0..<97).map { i in
            var packet = Data(repeating: 0, count: 48)
            packet[0] = 0x60
            packet[6] = 17
            packet[47] = UInt8(i)
            return packet
        }
        let families = Array(repeating: NSNumber(value: AF_INET6), count: packets.count)
        var received = [Data]()
        precondition(PeerBatch.send(packets, families) { received.append($0); return true })
        precondition(received == packets)
        var attempted = 0
        precondition(!PeerBatch.send(packets, families) { _ in attempted += 1; return attempted < 33 })
        precondition(attempted == 33)
        precondition(!PeerBatch.send(packets, []) { _ in false })
        print("Verified IPv4/IPv6 host routes, MTU, DNS scope, and invalid profile rejection.")
        #endif
    }

    static func checkPacketSession() {
        final class Channel {}
        var drains = 0
        var drained: (() -> Void)?
        var events = [String]()
        let session = PacketSession<Channel> { _, done in
            drains += 1
            drained = done
        }
        let first = Channel()
        let second = Channel()
        session.begin(first)
        // The first failed direction retires the channel before waking its peer.
        session.finish(first) { events.append("failed") }
        precondition(session.active == nil && !session.canStart)
        session.finish(first) { preconditionFailure("duplicate error") }
        session.stop { events.append("stop 1") }
        session.stop { events.append("stop 2") }
        precondition(drains == 1 && events.isEmpty)
        drained!()
        drained = nil
        precondition(events == ["failed", "stop 1", "stop 2"] && session.canStart)

        session.begin(second)
        session.finish(first) { preconditionFailure("stale error") }
        precondition(session.active === second && drains == 1)
        session.stop { events.append("normal stop") }
        session.finish(second) { preconditionFailure("expected interrupt") }
        precondition(drains == 2 && events.count == 3)
        drained!()
        drained = nil
        session.stop { events.append("already stopped") }
        precondition(session.canStart && drains == 2)
        precondition(events.suffix(2) == ["normal stop", "already stopped"])
        print("Verified packet failure, concurrent stop, restart and late callback handling.")
    }
}
