//! System TUN adapter boundary and unprivileged virtual L3 packet adapter.
//!
//! # Privilege Separation
//! The network engine (`keystone-node`) runs unprivileged. On Linux, creating a
//! `/dev/net/tun` device requires `CAP_NET_ADMIN` (or a tiny privileged helper
//! passing the opened TUN file descriptor over a Unix socket). In isolated testbeds
//! and unit/integration suites, `VirtualTunAdapter` carries real IPv4/IPv6 packets
//! without touching host routing tables.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use tokio::sync::mpsc;

/// Minimal parsed Layer-3 IPv4/IPv6 header summary (for MTU, version, NAT64, and
/// private-destination policy checks without inspecting encrypted payloads).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedIpHeader {
    pub version: u8,
    pub src: IpAddr,
    pub dst: IpAddr,
    pub protocol: u8,
    pub total_len: usize,
}

/// Parse an IPv4 or IPv6 packet header safely (fail-closed on truncated/invalid packets).
pub fn parse_ip_header(packet: &[u8]) -> Option<ParsedIpHeader> {
    if packet.is_empty() {
        return None;
    }
    let version = packet[0] >> 4;
    match version {
        4 => {
            if packet.len() < 20 {
                return None;
            }
            let ihl = ((packet[0] & 0x0f) as usize) * 4;
            if ihl < 20 || packet.len() < ihl {
                return None;
            }
            let total_len = u16::from_be_bytes([packet[2], packet[3]]) as usize;
            if total_len < ihl || total_len > packet.len() {
                return None;
            }
            let protocol = packet[9];
            let src = IpAddr::V4(Ipv4Addr::new(
                packet[12], packet[13], packet[14], packet[15],
            ));
            let dst = IpAddr::V4(Ipv4Addr::new(
                packet[16], packet[17], packet[18], packet[19],
            ));
            Some(ParsedIpHeader {
                version: 4,
                src,
                dst,
                protocol,
                total_len,
            })
        }
        6 => {
            if packet.len() < 40 {
                return None;
            }
            let payload_len = u16::from_be_bytes([packet[4], packet[5]]) as usize;
            let total_len = 40usize.checked_add(payload_len)?;
            if total_len > packet.len() {
                return None;
            }
            let protocol = packet[6];
            let mut src_b = [0u8; 16];
            let mut dst_b = [0u8; 16];
            src_b.copy_from_slice(&packet[8..24]);
            dst_b.copy_from_slice(&packet[24..40]);
            Some(ParsedIpHeader {
                version: 6,
                src: IpAddr::V6(Ipv6Addr::from(src_b)),
                dst: IpAddr::V6(Ipv6Addr::from(dst_b)),
                protocol,
                total_len,
            })
        }
        _ => None,
    }
}

/// Platform-neutral L3 TUN packet interface.
pub trait TunAdapter: Send + Sync {
    fn mtu(&self) -> u16;
    fn try_send_to_os(&self, packet: Vec<u8>) -> bool;
}

/// In-memory virtual TUN adapter for isolated testing and userspace packet pipelines.
pub struct VirtualTunAdapter {
    mtu: u16,
    to_os_tx: mpsc::Sender<Vec<u8>>,
}

impl VirtualTunAdapter {
    pub fn new(mtu: u16, capacity: usize) -> (Self, mpsc::Receiver<Vec<u8>>) {
        let (tx, rx) = mpsc::channel(capacity);
        (Self { mtu, to_os_tx: tx }, rx)
    }
}

impl TunAdapter for VirtualTunAdapter {
    fn mtu(&self) -> u16 {
        self.mtu
    }

    fn try_send_to_os(&self, packet: Vec<u8>) -> bool {
        if packet.len() > self.mtu as usize {
            return false;
        }
        self.to_os_tx.try_send(packet).is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_ipv4_and_ipv6_headers_and_rejects_malformed() {
        // Minimal valid 20-byte IPv4 header (TCP = 6)
        let mut v4 = vec![0u8; 20];
        v4[0] = 0x45;
        v4[2..4].copy_from_slice(&20u16.to_be_bytes());
        v4[9] = 6;
        v4[12..16].copy_from_slice(&[10, 88, 0, 2]);
        v4[16..20].copy_from_slice(&[93, 184, 216, 34]);
        let parsed = parse_ip_header(&v4).unwrap();
        assert_eq!(parsed.version, 4);
        assert_eq!(parsed.protocol, 6);
        assert_eq!(parsed.dst, IpAddr::V4(Ipv4Addr::new(93, 184, 216, 34)));

        // Minimal valid 40-byte IPv6 header (UDP = 17, NAT64 destination 64:ff9b::93.184.216.34)
        let mut v6 = vec![0u8; 40];
        v6[0] = 0x60;
        v6[6] = 17;
        v6[24..40].copy_from_slice(&[
            0x00, 0x64, 0xff, 0x9b, 0, 0, 0, 0, 0, 0, 0, 0, 93, 184, 216, 34,
        ]);
        let parsed6 = parse_ip_header(&v6).unwrap();
        assert_eq!(parsed6.version, 6);
        assert_eq!(parsed6.protocol, 17);

        // Truncated packet fails closed
        assert!(parse_ip_header(&[0x45, 0x00]).is_none());
        assert!(parse_ip_header(&[0x50; 20]).is_none());
    }
}
