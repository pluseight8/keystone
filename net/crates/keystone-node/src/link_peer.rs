//! A single explicit, reciprocal link between routed private networks.
//! A unicast announcement is signed for one recipient and has no forwarding rights.
use super::{verify_domain, Seen, PORT, SIZE};
use anyhow::{ensure, Context, Result};
use ipnet::Ipv4Net;
use keystone_proto::identity::{NodeId, NodeIdentity};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4};
use std::str::FromStr;
use std::time::Instant;

const DOMAIN: &[u8] = b"keystone:private-link:v1";

#[derive(Clone, Copy, Debug)]
pub struct LinkPeer {
    pub(super) id: NodeId,
    pub(super) ip: Ipv4Addr,
}

impl FromStr for LinkPeer {
    type Err = anyhow::Error;
    fn from_str(text: &str) -> Result<Self> {
        let (pin, addr) = text.split_once('@').context("expected ID@IPv4:45718")?;
        ensure!(pin.len() == 64, "full peer ID required");
        let id = NodeId::from_hex(pin)?;
        let addr: SocketAddrV4 = addr.parse()?;
        let ip = *addr.ip();
        ensure!(
            ip.is_private() && addr.port() == PORT,
            "expected private IPv4:45718"
        );
        ensure!(!matches!(ip.octets()[3], 0 | 255), "reserved last octet");
        Ok(Self { id, ip })
    }
}

fn message(prefix: &[u8], recipient: NodeId) -> [u8; 80] {
    let mut signed = [0; 80];
    signed[..48].copy_from_slice(prefix);
    signed[48..].copy_from_slice(&recipient.0);
    signed
}

impl LinkPeer {
    pub(super) fn validate(&self, net: Ipv4Net, ours: NodeId) -> Result<()> {
        ensure!(self.id != ours, "link requires a different ID");
        ensure!(
            !net.contains(&self.ip),
            "use local discovery on the same subnet"
        );
        Ok(())
    }

    pub(super) fn encode(&self, id: &NodeIdentity, addr: Ipv4Addr, now: u64) -> [u8; SIZE] {
        let mut out = [0; SIZE];
        out[..4].copy_from_slice(b"KNB\x01");
        out[4..8].copy_from_slice(&addr.octets());
        out[8..16].copy_from_slice(&now.to_be_bytes());
        out[16..48].copy_from_slice(&id.public_key());
        let sig = id.sign_domain(DOMAIN, &message(&out[..48], self.id));
        out[48..].copy_from_slice(&sig);
        out
    }

    pub(super) fn receive(
        &self,
        seen: &mut Option<Seen>,
        data: &[u8],
        source: SocketAddr,
        ours: NodeId,
        now: u64,
    ) {
        if data.len() != SIZE
            || source != SocketAddr::from((self.ip, PORT))
            || &data[..4] != b"KNB\x01"
            || data[4..8] != self.ip.octets()
        {
            return;
        }
        let stamp = u64::from_be_bytes(data[8..16].try_into().unwrap());
        if now.abs_diff(stamp) > 20 || seen.is_some_and(|old| stamp <= old.stamp) {
            return;
        }
        let key = data[16..48].try_into().unwrap();
        if NodeId::from_public_key(key) != self.id
            || verify_domain(
                key,
                DOMAIN,
                &message(&data[..48], ours),
                data[48..].try_into().unwrap(),
            )
            .is_err()
        {
            return;
        }
        *seen = Some(Seen {
            ip: self.ip,
            stamp,
            heard: Instant::now(),
        });
    }
}

#[cfg(test)]
mod tests {
    use super::super::{decode, encode};
    use super::*;
    #[test]
    fn only_a_different_private_network_and_identity_can_be_configured() {
        let local: Ipv4Net = "192.168.9.8/24".parse().unwrap();
        let id = NodeId([1; 32]);
        let pin = id.to_hex();
        for address in [
            "192.168.10.0:45718",
            "10.0.0.255:45718",
            "10.0.0.1:45717",
            "192.0.2.1:45718",
            "127.0.0.1:45718",
            "224.1.1.1:45718",
            "[::1]:45718",
            "localhost:45718",
        ] {
            assert!(format!("{pin}@{address}").parse::<LinkPeer>().is_err());
        }
        let peer: LinkPeer = format!("{pin}@172.16.0.1:45718").parse().unwrap();
        assert!(peer.validate(local, id).is_err());
        assert!(peer.validate(local, NodeId([2; 32])).is_ok());
        assert!(peer
            .validate("172.16.0.7/16".parse().unwrap(), NodeId([2; 32]))
            .is_err());
        assert!("00@10.0.0.1:45718".parse::<LinkPeer>().is_err());
    }
    #[test]
    fn directed_announcements_require_both_pins_and_expire_without_refresh() {
        let a = NodeIdentity::generate().unwrap();
        let b = NodeIdentity::generate().unwrap();
        let c = NodeIdentity::generate().unwrap();
        let left = LinkPeer {
            id: a.node_id(),
            ip: Ipv4Addr::new(10, 1, 1, 1),
        };
        let right = LinkPeer {
            id: b.node_id(),
            ip: Ipv4Addr::new(10, 2, 2, 2),
        };
        let source = (left.ip, PORT).into();
        let bytes = right.encode(&a, left.ip, 120);
        let mut current = None;
        for len in 0..SIZE {
            left.receive(&mut current, &bytes[..len], source, right.id, 120);
        }
        for (msg, src, us, now) in [
            (bytes, source, right.id, 141),
            (bytes, source, right.id, 99),
            (bytes, source, c.node_id(), 120),
            (bytes, (left.ip, PORT - 1).into(), right.id, 120),
            (bytes, (right.ip, PORT).into(), right.id, 120),
            (right.encode(&a, right.ip, 120), source, right.id, 120),
            (right.encode(&c, left.ip, 120), source, right.id, 120),
            (encode(&a, left.ip, 120), source, right.id, 120),
        ] {
            left.receive(&mut current, &msg, src, us, now);
            assert!(current.is_none());
        }
        assert!(decode(&bytes, source, "10.1.1.2/24".parse().unwrap(), 120).is_none());
        left.receive(&mut current, &bytes, source, right.id, 120);
        let first = current.unwrap();
        assert_eq!(first.ip, left.ip);
        left.receive(&mut current, &bytes, source, right.id, 130);
        assert_eq!(current.unwrap().heard, first.heard);
        left.receive(
            &mut current,
            &right.encode(&a, left.ip, 119),
            source,
            right.id,
            130,
        );
        assert_eq!(current.unwrap().stamp, 120);
        left.receive(
            &mut current,
            &right.encode(&a, left.ip, 132),
            source,
            right.id,
            132,
        );
        assert_eq!(current.unwrap().stamp, 132);
    }
}
