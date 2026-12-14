// SPDX-License-Identifier: Apache-2.0 OR MIT
// Host-order IPv4 values. Keep selection independent of the OS for offline tests.
struct NearbyLAN: Equatable {
    let interface: String
    let cidr: String

    static func select(interfaces: [String], addresses: [(String, UInt32, UInt32)], tunnel: Bool) -> Self? {
        guard !tunnel, interfaces.count == 1 else { return nil }
        let matches = addresses.filter { $0.0 == interfaces[0] }
        guard matches.count == 1, let (name, ip, mask) = matches.first else { return nil }
        let prefix = mask.nonzeroBitCount
        guard prefix <= 30, mask == UInt32.max << (32 - prefix),
              (ip >> 24 == 10 && prefix >= 8) ||
              (ip >> 20 == 0xac1 && prefix >= 12) ||
              (ip >> 16 == 0xc0a8 && prefix >= 16),
              ip & ~mask != 0, ip & ~mask != ~mask else { return nil }
        let address = [24, 16, 8, 0].map { String((ip >> $0) & 255) }.joined(separator: ".")
        return Self(interface: name, cidr: "\(address)/\(prefix)")
    }
}

#if KEYSTONE_NEARBY
import Darwin
import Network

extension NearbyLAN {
    static func current(_ path: NWPath) -> Self? {
        guard path.status == .satisfied, path.supportsIPv4, !path.usesInterfaceType(.cellular) else { return nil }
        let physical = path.availableInterfaces.filter { $0.type == .wifi || $0.type == .wiredEthernet }
        guard physical.count == 1, path.usesInterfaceType(physical[0].type) else { return nil }
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0, let head = first else { return nil }
        defer { freeifaddrs(head) }
        func ipv4(_ pointer: UnsafePointer<sockaddr>) -> UInt32 {
            pointer.withMemoryRebound(to: sockaddr_in.self, capacity: 1) {
                UInt32(bigEndian: $0.pointee.sin_addr.s_addr)
            }
        }
        var addresses = [(String, UInt32, UInt32)]()
        var cursor = first
        while let item = cursor {
            let row = item.pointee
            cursor = row.ifa_next
            guard row.ifa_flags & UInt32(IFF_UP) != 0, let addr = row.ifa_addr else { continue }
            let name = String(cString: row.ifa_name)
            let family = Int32(addr.pointee.sa_family)
            // Apple also creates link-local-only utun interfaces for OS services.
            if ["utun", "tun", "tap", "ppp", "ipsec", "wg"].contains(where: { name.hasPrefix($0) }) {
                if family == AF_INET { return nil }
                if family == AF_INET6 {
                    let ip = addr.withMemoryRebound(to: sockaddr_in6.self, capacity: 1) { $0.pointee.sin6_addr }
                    guard withUnsafeBytes(of: ip, { $0[0] == 0xfe && $0[1] & 0xc0 == 0x80 }) else { return nil }
                }
            }
            guard family == AF_INET, name == physical[0].name else { continue }
            let required = UInt32(IFF_RUNNING | IFF_MULTICAST)
            guard row.ifa_flags & required == required, row.ifa_flags & UInt32(IFF_POINTOPOINT) == 0,
                  let mask = row.ifa_netmask else { return nil }
            addresses.append((name, ipv4(addr), ipv4(mask)))
        }
        return select(interfaces: physical.map(\.name), addresses: addresses, tunnel: path.usesInterfaceType(.other))
    }
}
#endif
