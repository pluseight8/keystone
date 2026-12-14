// SPDX-License-Identifier: Apache-2.0 OR MIT
@main
struct NearbyLANCheck {
    static func main() {
        func select(_ ip: UInt32, _ mask: UInt32 = 0xffffff00) -> String? {
            NearbyLAN.select(interfaces: ["en0"], addresses: [("en0", ip, mask)], tunnel: false)?.cidr
        }
        precondition(select(0x0a010203) == "10.1.2.3/24")
        precondition(select(0x0a010203, 0xff000000) == "10.1.2.3/8")
        precondition(select(0xac1ffffe, 0xfff00000) == "172.31.255.254/12")
        precondition(select(0xc0a80102, 0xfffffffc) == "192.168.1.2/30")
        precondition(select(0x0a010203, 0xff00ff00) == nil) // noncontiguous
        precondition(select(0xac101234, 0xffe00000) == nil) // spans public ranges
        precondition(select(0xc0a80102, 0xfffffffe) == nil)
        for ip: UInt32 in [0x0a010200, 0x0a0102ff, 0x7f000001, 0xa9fe0001, 0xac200001, 0xc0000201] {
            precondition(select(ip) == nil)
        }
        let rows: [(String, UInt32, UInt32)] = [("en0", 0x0a010203, 0xffffff00)]
        precondition(NearbyLAN.select(interfaces: ["en0"], addresses: rows, tunnel: true) == nil)
        precondition(NearbyLAN.select(interfaces: ["en1"], addresses: rows, tunnel: false) == nil)
        precondition(NearbyLAN.select(interfaces: ["en0", "en1"], addresses: rows, tunnel: false) == nil)
        precondition(NearbyLAN.select(interfaces: ["en0"], addresses: rows + rows, tunnel: false) == nil)
        print("Verified private LAN selection, subnet boundaries, ambiguity and tunnel rejection.")
    }
}
