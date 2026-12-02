//! Locally scoped permission to dial a peer whose signed endpoint is introduced
//! by a particular authenticated neighbor. Route preparation drives all dials.

use std::{
    collections::HashMap,
    net::{IpAddr, SocketAddr},
    str::FromStr,
    sync::Mutex,
    time::{Duration, Instant},
};

use anyhow::{bail, ensure, Context, Result};
use ipnet::IpNet;
use keystone_proto::{
    identity::NodeId,
    wire::{NodeAnnouncement, TransportKind},
};
use tokio::sync::Semaphore;

const MAX_RULES: usize = 16;
const GLOBAL_INTERVAL: Duration = Duration::from_secs(2);
const PEER_INTERVAL: Duration = Duration::from_secs(30);

#[derive(Clone, Debug)]
pub struct IntroductionRule {
    introducer: NodeId,
    subject: NodeId,
    network: IpNet,
    port: u16,
    allow_relay: bool,
}

impl FromStr for IntroductionRule {
    type Err = anyhow::Error;
    fn from_str(value: &str) -> Result<Self> {
        let fields: Vec<_> = value.split(',').take(6).collect();
        let [mode, via, peer, net, port] = fields.as_slice() else {
            bail!("expected direct|relay,INTRODUCER_ID,SUBJECT_ID,NUMERIC_PREFIX,TLS_PORT");
        };
        let allow_relay = match *mode {
            "direct" => false,
            "relay" => true,
            _ => bail!("expected direct or relay scope"),
        };
        ensure!(
            via.len() == 64 && peer.len() == 64,
            "full NodeId pins required"
        );
        let introducer = NodeId::from_hex(via)?;
        let subject = NodeId::from_hex(peer)?;
        ensure!(introducer != subject, "introducer must differ from subject");
        let network: IpNet = net.parse().context("numeric endpoint prefix required")?;
        let bits = if network.addr().is_ipv4() { 32 } else { 128 };
        ensure!(
            network.prefix_len() >= bits - 4 && network == network.trunc(),
            "provide a canonical prefix covering at most 16 addresses"
        );
        let port: u16 = port.parse()?;
        ensure!(port != 0, "fixed nonzero TLS port required");
        Ok(Self {
            introducer,
            subject,
            network,
            port,
            allow_relay,
        })
    }
}

impl IntroductionRule {
    fn accepts(&self, address: SocketAddr) -> bool {
        if address.port() != self.port
            || !self.network.contains(&address.ip())
            || address.ip().is_unspecified()
            || address.ip().is_multicast()
        {
            return false;
        }
        match address {
            SocketAddr::V4(v4) => {
                let ip = *v4.ip();
                !ip.is_broadcast()
                    && !ip.is_link_local()
                    && (self.network.prefix_len() >= 31
                        || (IpAddr::V4(ip) != self.network.network()
                            && IpAddr::V4(ip) != self.network.broadcast()))
            }
            SocketAddr::V6(v6) => {
                v6.scope_id() == 0
                    && !v6.ip().is_unicast_link_local()
                    && v6.ip().to_ipv4_mapped().is_none()
            }
        }
    }
}

struct Hint {
    seq: u64,
    signature: [u8; 64],
    issued: u64,
    expires: u64,
    tls: Option<SocketAddr>,
    relay_advertised: bool,
}

#[derive(Default)]
struct State {
    // At most one authenticated claim per local rule and one timestamp per subject.
    hints: HashMap<usize, Hint>,
    last_peer: HashMap<NodeId, Instant>,
    last_global: Option<Instant>,
}

pub(crate) struct IntroductionBook {
    rules: Vec<IntroductionRule>,
    state: Mutex<State>,
    pub(crate) dial: Semaphore,
}

impl IntroductionBook {
    pub(crate) fn new(local: NodeId, rules: Vec<IntroductionRule>) -> Result<Self> {
        ensure!(
            rules.len() <= MAX_RULES
                && rules
                    .iter()
                    .all(|r| r.subject != local && r.introducer != local),
            "provide at most sixteen introductions, excluding this node"
        );
        for (index, rule) in rules.iter().enumerate() {
            ensure!(
                rules[..index]
                    .iter()
                    .all(|other| other.subject != rule.subject
                        || other.allow_relay == rule.allow_relay),
                "choose one relay permission per introduced identity across all introducers"
            );
        }
        Ok(Self {
            rules,
            state: Mutex::new(State::default()),
            dial: Semaphore::new(1),
        })
    }

    pub(crate) fn enabled(&self) -> bool {
        !self.rules.is_empty()
    }

    pub(crate) fn relay_allowed(&self, id: NodeId) -> bool {
        self.rules.iter().any(|r| r.subject == id && r.allow_relay)
            || !self.rules.iter().any(|r| r.subject == id)
    }

    pub(crate) fn accepts_from(&self, via: NodeId, subject: NodeId) -> bool {
        self.rules
            .iter()
            .any(|r| r.subject == subject && r.introducer == via)
    }

    /// Caller supplies the exact current signed record from the verified router cache.
    pub(crate) fn observe(&self, via: NodeId, ann: &NodeAnnouncement, wall: u64) {
        let Ok(signature) = ann.signature.as_slice().try_into() else {
            return;
        };
        let body = &ann.body;
        if !(body.issued_at_secs..body.expires_at_secs).contains(&wall) {
            return;
        }
        let mut state = self.state.lock().unwrap();
        for (index, rule) in self
            .rules
            .iter()
            .enumerate()
            .filter(|(_, rule)| rule.subject == body.node_id && rule.introducer == via)
        {
            if state.hints.get(&index).is_some_and(|h| {
                (h.expires > wall && body.seq_no <= h.seq) || body.issued_at_secs < h.issued
            }) {
                continue;
            }
            let tls = body
                .transports
                .iter()
                .filter(|ep| ep.kind == TransportKind::TlsTcp)
                .filter_map(|ep| ep.addr.parse().ok())
                .find(|addr| rule.accepts(*addr));
            state.hints.insert(
                index,
                Hint {
                    signature,
                    seq: body.seq_no,
                    issued: body.issued_at_secs,
                    expires: body.expires_at_secs,
                    tls,
                    relay_advertised: body.roles.relay,
                },
            );
        }
    }

    pub(crate) fn next(
        &self,
        target: NodeId,
        live: &[NodeId],
        auxiliary: bool,
        wall: u64,
        now: Instant,
        current: impl Fn(NodeId, &[u8; 64]) -> bool,
    ) -> Option<(NodeId, SocketAddr)> {
        let mut state = self.state.lock().unwrap();
        if state
            .last_global
            .is_some_and(|last| now.duration_since(last) < GLOBAL_INTERVAL)
        {
            return None;
        }
        let (_, subject, address) = self
            .rules
            .iter()
            .enumerate()
            .filter_map(|(index, rule)| {
                let hint = state.hints.get(&index)?;
                let previous = state.last_peer.get(&rule.subject).copied();
                if !current(rule.subject, &hint.signature)
                    || live.contains(&rule.subject)
                    || !(hint.issued..hint.expires).contains(&wall)
                    || (rule.subject != target
                        && !(auxiliary && rule.allow_relay && hint.relay_advertised))
                    || previous.is_some_and(|last| now.duration_since(last) < PEER_INTERVAL)
                {
                    return None;
                }
                // Stable ties follow the local rule order. Select the least recently attempted eligible peer.
                Some((
                    (rule.subject != target, previous, index),
                    rule.subject,
                    hint.tls?,
                ))
            })
            .min_by_key(|item| item.0)?;
        state.last_global = Some(now);
        state.last_peer.insert(subject, now);
        Some((subject, address))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_proto::{
        identity::NodeIdentity,
        wire::{NodeAnnouncementBody, RoleFlags, TransportEndpoint},
        Capabilities, ProtocolVersion,
    };

    fn announce(signer: &NodeIdentity, seq: u64, addr: &str) -> NodeAnnouncement {
        NodeAnnouncement::sign(
            signer,
            NodeAnnouncementBody {
                version: ProtocolVersion::CURRENT,
                node_id: signer.node_id(),
                public_key: signer.public_key(),
                seq_no: seq,
                issued_at_secs: 100,
                expires_at_secs: 200,
                capabilities: Capabilities::new(Capabilities::RELAY),
                roles: RoleFlags::RELAY_NODE,
                exit_policy: None,
                advertised_capacity_hint_kbps: None,
                transports: vec![TransportEndpoint {
                    kind: TransportKind::TlsTcp,
                    addr: addr.into(),
                    mtu: 1280,
                }],
            },
        )
        .unwrap()
    }

    #[test]
    fn only_a_current_authorized_scoped_hint_can_schedule_a_dial() {
        let local = NodeId([1; 32]);
        let via = NodeId([2; 32]);
        let other = NodeId([3; 32]);
        let signer = NodeIdentity::generate().unwrap();
        let peer = signer.node_id();
        let parse = |mode: &str, prefix: &str, port: &str| {
            format!("{mode},{},{},{prefix},{port}", via.to_hex(), peer.to_hex())
                .parse::<IntroductionRule>()
        };
        assert!(parse("direct", "10.0.0.0/8", "3200").is_err());
        assert!(parse("relay", "2001:db8::/64", "3200").is_err());
        assert!(parse("relay", "2001:db8::/124", "0").is_err());
        let v6 = parse("relay", "2001:db8::/124", "3200").unwrap();
        assert!(v6.accepts("[2001:db8::5]:3200".parse().unwrap()));
        assert!(!v6.accepts("[2001:db8::5%2]:3200".parse().unwrap()));
        let r = parse("relay", "192.0.2.0/28", "3200").unwrap();
        assert!(!r.accepts("192.0.2.15:3200".parse().unwrap()));
        let direct = parse("direct", "192.0.2.0/28", "3200").unwrap();
        assert!(IntroductionBook::new(local, vec![r.clone(), direct]).is_err());
        let book = IntroductionBook::new(local, vec![r]).unwrap();
        let ann = announce(&signer, 3, "192.0.2.7:3200");
        ann.verify(110).unwrap();
        let now = Instant::now();
        let current = |_: NodeId, _: &[u8; 64]| true;
        book.observe(other, &ann, 110);
        assert!(book.next(peer, &[], false, 110, now, current).is_none());
        book.observe(via, &ann, 110);
        assert!(book
            .next(peer, &[], false, 110, now, |_, _| false)
            .is_none());
        assert!(book.next(other, &[], false, 110, now, current).is_none());
        assert!(book.next(peer, &[peer], false, 110, now, current).is_none());
        assert_eq!(
            book.next(other, &[], true, 110, now, current),
            Some((peer, "192.0.2.7:3200".parse().unwrap()))
        );
        book.observe(via, &announce(&signer, 4, "192.0.2.8:3200"), 111);
        assert!(book
            .next(peer, &[], false, 111, now + GLOBAL_INTERVAL, current)
            .is_none());
        assert!(book
            .next(peer, &[], false, 200, now + PEER_INTERVAL, current)
            .is_none());
        assert!(book
            .next(peer, &[], false, 99, now + PEER_INTERVAL, current)
            .is_none());
        assert_eq!(
            book.next(peer, &[], false, 140, now + PEER_INTERVAL, current),
            Some((peer, "192.0.2.8:3200".parse().unwrap()))
        );
        book.observe(via, &announce(&signer, 5, "198.51.100.7:3200"), 150);
        book.observe(via, &ann, 151);
        assert!(book
            .next(peer, &[], false, 180, now + PEER_INTERVAL * 2, current)
            .is_none());
    }
}
