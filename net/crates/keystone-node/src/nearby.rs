//! Optional, single-link KNP discovery. No discovery message grants application,
//! DNS, IP, relay or exit access. Only the dedicated participant installs Admission.
use super::{
    KeystoneNode, NodeConfig, NodeId, NodeIdentity, ServiceAdmission, SocketClass, TrafficBucket,
    UnderlayState,
};
use anyhow::{ensure, Result};
use ipnet::Ipv4Net;
use keystone_proto::identity::verify_domain;
use socket2::{Domain, Socket, Type};
use std::collections::{BTreeMap, HashMap};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tokio::net::{TcpSocket, UdpSocket};
use tokio::task::JoinHandle;

pub const GROUP: Ipv4Addr = Ipv4Addr::new(239, 255, 75, 78);
const PORT: u16 = 45718;
const DOMAIN: &[u8] = b"keystone:nearby:v1";
const SIZE: usize = 112;
const MAX_VISIBLE: usize = 96;
const LEASE: Duration = Duration::from_secs(48);
const MAX_CHECKS_PER_SECOND: usize = 32;

fn interface(text: &str) -> Result<Ipv4Net> {
    let net: Ipv4Net = text.parse()?;
    ensure!(
        net.prefix_len() <= 30
            && net.network().is_private()
            && net.broadcast().is_private()
            && net.addr() != net.network()
            && net.addr() != net.broadcast(),
        "select a private IPv4 LAN address"
    );
    Ok(net)
}

// The address is signed and must equal the datagram source. The sender
// cannot ask us to try another host, an arbitrary port or a DNS name.
fn encode(id: &NodeIdentity, addr: Ipv4Addr, now: u64) -> [u8; SIZE] {
    let mut out = [0; SIZE];
    out[..4].copy_from_slice(b"KNL\x01");
    out[4..8].copy_from_slice(&addr.octets());
    out[8..16].copy_from_slice(&now.to_be_bytes());
    out[16..48].copy_from_slice(&id.public_key());
    let signature = id.sign_domain(DOMAIN, &out[..48]);
    out[48..].copy_from_slice(&signature);
    out
}

fn decode(
    data: &[u8],
    source: SocketAddr,
    net: Ipv4Net,
    now: u64,
) -> Option<(NodeId, Ipv4Addr, u64)> {
    let SocketAddr::V4(src) = source else {
        return None;
    };
    let ip = *src.ip();
    if data.len() != SIZE
        || &data[..4] != b"KNL\x01"
        || src.port() != PORT
        || !net.contains(&ip)
        || [net.addr(), net.network(), net.broadcast()].contains(&ip)
        || data[4..8] != ip.octets()
    {
        return None;
    }
    let stamp = u64::from_be_bytes(data[8..16].try_into().ok()?);
    if now.abs_diff(stamp) > 20 {
        return None;
    }
    let key = data[16..48].try_into().ok()?;
    verify_domain(key, DOMAIN, &data[..48], data[48..].try_into().ok()?).ok()?;
    Some((NodeId::from_public_key(key), ip, stamp))
}

#[derive(Clone, Copy)]
struct Seen {
    ip: Ipv4Addr,
    stamp: u64,
    heard: Instant,
}

// Each member chooses the same two successors and predecessors and the
// opposite side of the sorted ring. This stays symmetric as the group grows.
fn adjacent(ours: NodeId, visible: &BTreeMap<NodeId, Seen>) -> Vec<NodeId> {
    let mut ids: Vec<_> = visible.keys().copied().collect();
    let index = ids.partition_point(|id| *id < ours);
    ids.insert(index, ours);
    let n = ids.len();
    ids.into_iter()
        .enumerate()
        .filter_map(|(i, id)| {
            let d = i.abs_diff(index);
            let distance = d.min(n - d);
            (d > 0 && (distance <= 2 || distance == n / 2)).then_some(id)
        })
        .collect()
}

#[derive(Default)]
pub(super) struct Admission(Mutex<HashMap<NodeId, Seen>>);

impl Admission {
    pub(super) fn permits(&self, remote: SocketAddr, id: Option<NodeId>) -> bool {
        self.0.lock().unwrap().iter().any(|(peer, seen)| {
            id.is_none_or(|id| *peer == id)
                && remote.ip() == seen.ip
                && seen.heard.elapsed() < LEASE
        })
    }
}

/// A nearby participant has no IP adapter, control API or permission to serve peers.
pub struct Nearby {
    node: KeystoneNode,
    worker: JoinHandle<Result<()>>,
}

impl Nearby {
    pub async fn start(identity: NodeIdentity, address: &str) -> Result<Self> {
        let net = interface(address)?;
        let sender = Socket::new(Domain::IPV4, Type::DGRAM, None)?;
        sender.bind(&SocketAddrV4::new(net.addr(), PORT).into())?;
        sender.set_multicast_if_v4(&net.addr())?;
        sender.set_multicast_ttl_v4(1)?;
        sender.set_multicast_loop_v4(false)?;
        sender.set_nonblocking(true)?;
        let sender = UdpSocket::from_std(sender.into())?;
        let receiver = UdpSocket::bind((GROUP, PORT)).await?;
        receiver.join_multicast_v4(GROUP, net.addr())?;
        let mut cfg = NodeConfig::test_participant("Keystone");
        cfg.initial_underlay = UnderlayState::unknown();
        cfg.bind_tls_tcp = SocketAddr::from((net.addr(), PORT));
        cfg.router.max_neighbors = 6;
        let node = KeystoneNode::start(identity, cfg).await?;
        node.inner.nearby.get_or_init(Admission::default);
        let worker = tokio::spawn(discover(node.clone(), net, sender, receiver));
        Ok(Self { node, worker })
    }

    pub async fn neighbors(&self) -> Result<usize> {
        ensure!(!self.worker.is_finished(), "discovery stopped");
        Ok(self.node.inner.neighbors.lock().await.len())
    }

    pub async fn shutdown(self) {
        self.worker.abort();
        let _ = self.worker.await;
        self.node.shutdown().await;
    }
}

async fn discover(
    node: KeystoneNode,
    net: Ipv4Net,
    sender: UdpSocket,
    receiver: UdpSocket,
) -> Result<()> {
    let mut tick = tokio::time::interval(Duration::from_secs(1));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut seen = BTreeMap::<NodeId, Seen>::new();
    let mut buffer = [0; SIZE + 1];
    let mut checks = 0;
    let mut rounds = 0u64;
    let mut attempts = tokio::task::JoinSet::new();
    let mut pending = HashMap::<NodeId, Instant>::new();
    let ours = node.node_id();
    let admission = node.inner.nearby.get().unwrap();
    loop {
        tokio::select! {
            biased;
            _ = tick.tick() => {
                let now=node.inner.clock.utc()?;
                checks=0;
                if (rounds<12 && rounds%2==0 || rounds%12==0) &&
                    node.take_service_credit(ServiceAdmission::Background,SIZE as u64).await {
                    let bytes=encode(&node.inner.identity,net.addr(),now);
                    let count=sender.send_to(&bytes,(GROUP,PORT)).await?;
                    node.record_bytes(TrafficBucket::PathMaintenance,0,count as u64).await;
                }
                rounds=rounds.saturating_add(1);
                seen.retain(|_,entry|entry.heard.elapsed()<LEASE);
                pending.retain(|_,time|time.elapsed()<Duration::from_secs(4));
                let selected=adjacent(ours,&seen);
                *admission.0.lock().unwrap()=selected.iter().map(|id|(*id,seen[id])).collect();
                let active:Vec<_>=node.inner.neighbors.lock().await.keys().copied().collect();
                for peer in active {
                    if !selected.contains(&peer) {node.disconnect_neighbor(peer).await;}
                }
                // Independent limits on handles, dial concurrency and work per second.
                // Only one end dials. Both ends are hosts.
                for peer in selected {
                    if attempts.len()>=2 {break}
                    if ours>=peer || pending.contains_key(&peer) || node.has_neighbor(peer).await {continue}
                    let remote=SocketAddr::from((seen[&peer].ip,PORT));
                    let participant=node.clone();
                    pending.insert(peer,Instant::now());
                    attempts.spawn(async move {
                        let dial=async {
                            let socket=TcpSocket::new_v4()?;
                            socket.bind((net.addr(),0).into())?;
                            let stream=socket.connect(remote).await?;
                            participant.connect_neighbor_tls_stream(peer,stream,remote,SocketClass::Own).await?;
                            Ok::<_,anyhow::Error>(())
                        };
                        let _ =tokio::time::timeout(Duration::from_secs(3),dial).await;
                    });
                }
            },
            _=attempts.join_next(),if !attempts.is_empty()=>{},
            received=receiver.recv_from(&mut buffer), if checks<MAX_CHECKS_PER_SECOND=>{
                let (size,source)=received?;
                checks+=1;
                node.record_bytes(TrafficBucket::PathMaintenance,size as u64,0).await;
                if let Some((id,ip,stamp))=decode(&buffer[..size],source,net,node.inner.clock.utc()?) {
                    if id!=ours && seen.get(&id).map_or(seen.len()<MAX_VISIBLE,|old|stamp>old.stamp) {
                        seen.insert(id,Seen{ip,stamp,heard:Instant::now()});
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_current_signature_for_the_observed_local_address_is_a_candidate() {
        let net = interface("192.168.3.8/24").unwrap();
        for bad in [
            "10.0.0.1/7",
            "192.168.3.0/24",
            "172.16.0.255/24",
            "127.0.0.1/8",
            "169.254.1.1/24",
            "10.0.0.2/31",
            "2001:db8::1/64",
        ] {
            assert!(interface(bad).is_err());
        }
        let id = NodeIdentity::generate().unwrap();
        let addr = Ipv4Addr::new(192, 168, 3, 7);
        let src = (addr, PORT).into();
        let mut data = encode(&id, addr, 420);
        assert_eq!(
            decode(&data, src, net, 420),
            Some((id.node_id(), addr, 420))
        );
        for source in [
            (addr, 1).into(),
            (net.addr(), PORT).into(),
            ([192, 168, 4, 7], PORT).into(),
        ] {
            assert!(decode(&data, source, net, 420).is_none());
        }
        for time in [399, 441] {
            assert!(decode(&data, src, net, time).is_none());
        }
        for n in 0..SIZE {
            assert!(decode(&data[..n], src, net, 420).is_none());
        }
        data[111] ^= 1;
        assert!(decode(&data, src, net, 420).is_none());
    }

    #[test]
    fn complete_views_form_one_connected_graph_without_quadratic_links() {
        for size in 1..=MAX_VISIBLE + 1 {
            let ids: Vec<_> = (0..size).map(|i| NodeId([i as u8; 32])).collect();
            let edges: BTreeMap<_, _> = ids
                .iter()
                .map(|&id| {
                    let view = ids
                        .iter()
                        .filter(|&&other| other != id)
                        .map(|&other| {
                            (
                                other,
                                Seen {
                                    ip: Ipv4Addr::LOCALHOST,
                                    stamp: 1,
                                    heard: Instant::now(),
                                },
                            )
                        })
                        .collect();
                    (id, adjacent(id, &view))
                })
                .collect();
            for (i, id) in ids.iter().enumerate() {
                let adjacent = &edges[id];
                assert_eq!(
                    adjacent.len(),
                    (size - 1).min(if size % 2 == 0 { 5 } else { 6 })
                );
                assert!(!adjacent.contains(id));
                assert!(adjacent.iter().all(|other| edges[other].contains(id)));
                if size > 1 {
                    assert!(adjacent.contains(&ids[(i + 1) % size]));
                }
            }
        }
    }
}
