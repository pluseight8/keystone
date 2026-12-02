// SPDX-License-Identifier: Apache-2.0 OR MIT
import Foundation
import NetworkExtension

@main
struct PeerProfileCheck {
    static func main() throws {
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
        print("Verified IPv4/IPv6 host routes, MTU, DNS scope, and invalid profile rejection.")
    }
}
