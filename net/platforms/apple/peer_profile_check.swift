// SPDX-License-Identifier: Apache-2.0 OR MIT
import Foundation
#if os(Linux)
import Glibc
#else
import Darwin
import NetworkExtension
#endif

@main
struct PeerProfileCheck {
    static func main() throws {
        checkPacketSession()
        let v4 = ["peer_id": String(repeating: "a", count: 64), "peer_tcp": "192.0.2.9:4400",
                  "local_ip": "10.77.0.1", "remote_ip": "10.77.0.2"]
        var dual = v4
        dual["local_ipv6"] = "fd77::1"
        checkRejected(dual)
        dual["remote_ipv6"] = "fd77::2"
        for (endpoint, host) in [("192.0.2.9:4400", "192.0.2.9"), ("[2001:db8::9]:4400", "2001:db8::9"),
                                 ("[fd77::3]:00440", "fd77::3"), ("127.0.0.1:1", "127.0.0.1"),
                                 ("[::1]:65535", "::1")] {
            for var profile in [v4, dual] {
                profile["peer_tcp"] = endpoint
                let parsed = try PeerProfile(settings: profile)
                precondition(parsed.underlay == host)
                precondition(parsed.local == profile["local_ip"] && parsed.remote == profile["remote_ip"])
                precondition(parsed.ipv6?.local == profile["local_ipv6"] && parsed.ipv6?.remote == profile["remote_ipv6"])
                let encoded = try JSONSerialization.jsonObject(with: parsed.configJSON) as? [String: String]
                precondition(encoded == profile)
                #if !os(Linux)
                try checkRoutes(profile, host: host)
                #endif
            }
        }
        for endpoint in [
            "peer.test:4400", "192.0.2.9", "192.0.2.9:0", "192.0.2.9:+4400", "192.0.2.9:65536",
            "192.0.002.9:4400", "192.0.2.9:4400 ", "[2001:db8::9:4400", "[::1]:-1",
            "0.0.0.0:4400", "224.0.0.1:4400", "255.255.255.255:4400", "[192.0.2.9]:4400",
            "10.77.0.1:4400", "10.77.0.2:4400", "2001:db8::9:4400", "[2001:db8::9]", "[::1]:",
            "[::1]:0", "[::1]:65536", "[::]:4400", "[ff02::1]:4400", "[::ffff:192.0.2.9]:4400",
            "[::FFFF:c000:209]:4400", "[fe80::1]:4400", "[febf::1]:4400", "[2001:db8::9%0]:4400",
            "[2001:db8::9%en0]:4400", "[2001:db8::9\0x]:4400", "[fd77::1]:4400",
            "[FD77:0:0:0:0:0:0:2]:4400"
        ] {
            var invalid = dual
            invalid["peer_tcp"] = endpoint
            checkRejected(invalid)
        }
        for (key, address) in [("remote_ip", "10.77.0.1"), ("local_ip", "127.0.0.1"),
                               ("remote_ipv6", "FD77::01"), ("local_ipv6", "fe80::2")] {
            var invalid = dual
            invalid[key] = address
            checkRejected(invalid)
        }
        print("Verified numeric IPv4 and IPv6 endpoints, profile serialization and address rejection.")
        checkPacketBatch()
    }

    static func checkRejected(_ profile: [String: String]) {
        precondition((try? PeerProfile(settings: profile)) == nil, "Accepted \(profile)")
        #if !os(Linux)
        let proto = NETunnelProviderProtocol()
        proto.includeAllNetworks = false
        proto.providerConfiguration = profile
        precondition((try? PeerProfile(proto)) == nil)
        #endif
    }

    #if !os(Linux)
    static func checkRoutes(_ profile: [String: String], host: String) throws {
        let proto = NETunnelProviderProtocol()
        proto.includeAllNetworks = false
        proto.providerConfiguration = profile
        let parsed = try PeerProfile(proto)
        let settings = parsed.networkSettings()
        precondition(settings.tunnelRemoteAddress == host && settings.mtu == 1280)
        precondition(settings.ipv4Settings?.addresses == ["10.77.0.1"])
        precondition(settings.ipv4Settings?.includedRoutes?.map(\.destinationAddress) == ["10.77.0.2"])
        precondition(settings.ipv4Settings?.includedRoutes?.first?.destinationSubnetMask == "255.255.255.255")
        precondition(settings.ipv4Settings?.excludedRoutes?.isEmpty != false)
        if profile["remote_ipv6"] != nil {
            precondition(settings.ipv6Settings?.addresses == ["fd77::1"])
            precondition(settings.ipv6Settings?.includedRoutes?.map(\.destinationAddress) == ["fd77::2"])
            precondition(settings.ipv6Settings?.includedRoutes?.first?.destinationNetworkPrefixLength == 128)
            precondition(settings.ipv6Settings?.excludedRoutes?.isEmpty != false)
        } else {
            precondition(settings.ipv6Settings == nil)
        }
        precondition(settings.dnsSettings == nil)
        let encoded = try JSONSerialization.jsonObject(with: parsed.configJSON) as? [String: String]
        precondition(encoded == profile)
        proto.includeAllNetworks = true
        precondition((try? PeerProfile(proto)) == nil)
    }
    #endif

    static func checkPacketBatch() {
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
        print("Verified outbound packet ordering and failure handling.")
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
