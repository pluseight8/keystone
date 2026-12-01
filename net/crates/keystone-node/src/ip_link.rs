//! Address and protocol restrictions for explicitly authorized IP tunnel links.
use std::collections::HashMap;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{bail, ensure, Result};
use keystone_policy::EgressProtocol;
use keystone_proto::{identity::NodeId, Capabilities};
use tokio::sync::mpsc;

use crate::tun::{parse_ip_header, ParsedIpHeader};

pub const IP_LINK_MTU: usize = 1280;
const MAX_EXIT_IP_FLOWS: usize = 1024;

#[derive(Clone, Debug)]
pub struct IpPair {
    pub local: IpAddr,
    pub remote: IpAddr,
}

#[derive(Clone, Debug)]
enum IpLinkMode {
    Assigned(Vec<IpPair>),
    InternetClient(Vec<IpAddr>),
    InternetGateway(Vec<IpAddr>),
}

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub(crate) struct IpFlow {
    client: SocketAddr,
    service: SocketAddr,
    protocol: u8,
}

impl IpFlow {
    pub(crate) fn service(self) -> (EgressProtocol, SocketAddr) {
        let proto = if self.protocol == 6 {
            EgressProtocol::Tcp
        } else {
            EgressProtocol::Udp
        };
        (proto, self.service)
    }

    fn expiry(self, now: Instant) -> Instant {
        now + Duration::from_secs(if self.protocol == 6 { 7200 } else { 120 })
    }
}

#[derive(Debug)]
struct FlowGrant {
    session: [u8; 16],
    deadline: Instant,
    request_fin: bool,
    reply_fin: bool,
    closing: bool,
}

impl FlowGrant {
    fn new(flow: IpFlow, session: [u8; 16], now: Instant) -> Self {
        Self {
            session,
            deadline: flow.expiry(now),
            request_fin: false,
            reply_fin: false,
            closing: false,
        }
    }

    fn accepts(&self, session: [u8; 16], now: Instant) -> bool {
        self.session == session && self.deadline > now
    }

    fn observe_tcp(&mut self, tcp_flags: u8, request: bool, now: Instant) {
        if tcp_flags & 1 != 0 {
            if request {
                self.request_fin = true;
            } else {
                self.reply_fin = true;
            }
        }
        if !self.closing && (tcp_flags & 4 != 0 || (self.request_fin && self.reply_fin)) {
            self.deadline = now + Duration::from_secs(30);
            self.closing = true;
        }
    }
}

#[derive(Clone, Debug)]
pub struct IpLink {
    pub(crate) peer: NodeId,
    pub(crate) gateway: bool,
    mode: IpLinkMode,
    flows: Arc<Mutex<HashMap<IpFlow, FlowGrant>>>,
    to_os: mpsc::Sender<Vec<u8>>,
}

impl IpLink {
    pub fn new(peer: NodeId, pairs: Vec<IpPair>) -> Result<(Self, mpsc::Receiver<Vec<u8>>)> {
        ensure!(
            !pairs.is_empty() && pairs.len() <= 2,
            "expected one or two IP pairs"
        );
        for pair in &pairs {
            ensure!(
                pair.local.is_ipv4() == pair.remote.is_ipv4() && pair.local != pair.remote,
                "invalid point-to-point IP assignment"
            );
            check_address(pair.local)?;
            check_address(pair.remote)?;
        }
        Ok(Self::channel(peer, false, IpLinkMode::Assigned(pairs)))
    }

    /// Deliver only the exact assigned peer/service pairs to an operator-provided egress interface.
    pub fn as_exit_gateway(mut self) -> Self {
        if matches!(self.mode, IpLinkMode::Assigned(_)) {
            self.gateway = true;
        }
        self
    }

    /// Route packets from the configured inner addresses through one pinned Internet exit.
    pub fn internet_client(
        peer: NodeId,
        local: Vec<IpAddr>,
    ) -> Result<(Self, mpsc::Receiver<Vec<u8>>)> {
        check_assignments(&local)?;
        Ok(Self::channel(
            peer,
            false,
            IpLinkMode::InternetClient(local),
        ))
    }

    /// Permit one pinned client to forward from the exact addresses assigned here.
    /// The caller must enforce kernel input exclusion and stateful forwarding for the TUN.
    pub fn internet_gateway(
        peer: NodeId,
        assigned: Vec<IpAddr>,
    ) -> Result<(Self, mpsc::Receiver<Vec<u8>>)> {
        check_assignments(&assigned)?;
        Ok(Self::channel(
            peer,
            true,
            IpLinkMode::InternetGateway(assigned),
        ))
    }

    fn channel(peer: NodeId, gateway: bool, mode: IpLinkMode) -> (Self, mpsc::Receiver<Vec<u8>>) {
        let (to_os, rx) = mpsc::channel(32);
        (
            Self {
                peer,
                gateway,
                mode,
                flows: Arc::default(),
                to_os,
            },
            rx,
        )
    }

    pub(crate) fn capability(&self) -> u32 {
        if self.is_internet() {
            Capabilities::EXIT_IP_TUN
        } else {
            Capabilities::RAW_IP_TUN
        }
    }

    pub(crate) fn is_internet(&self) -> bool {
        !matches!(self.mode, IpLinkMode::Assigned(_))
    }

    pub(crate) fn internet_client_addresses(&self) -> Option<&[IpAddr]> {
        match &self.mode {
            IpLinkMode::InternetClient(addrs) => Some(addrs),
            _ => None,
        }
    }

    pub(crate) fn service_socket(
        &self,
        packet: &[u8],
        incoming: bool,
    ) -> Result<(EgressProtocol, SocketAddr)> {
        let (_, flow) = self.inspect(packet, incoming)?;
        Ok(flow.service())
    }

    pub(crate) fn check(&self, packet: &[u8], incoming: bool) -> Result<u8> {
        Ok(self.inspect(packet, incoming)?.0)
    }

    pub(crate) fn inspect(&self, packet: &[u8], incoming: bool) -> Result<(u8, IpFlow)> {
        ensure!(packet.len() <= IP_LINK_MTU, "inner MTU exceeded");
        let (ip, header) = inspect_header(packet, false)?;
        let request = incoming == self.gateway;
        let flow = if matches!(ip.protocol, 6 | 17) {
            let payload = &packet[header..];
            match ip.protocol {
                6 => ensure!(
                    payload.len() >= 20
                        && payload[12] >> 4 >= 5
                        && usize::from(payload[12] >> 4) * 4 <= payload.len(),
                    "invalid TCP header"
                ),
                17 => ensure!(
                    payload.len() >= 8
                        && usize::from(u16::from_be_bytes([payload[4], payload[5]]))
                            == payload.len(),
                    "invalid UDP length"
                ),
                _ => unreachable!(),
            }
            flow_tuple(&ip, payload, request)?
        } else if self.is_internet() && !request {
            mtu_reply(&ip, &packet[header..])?
        } else {
            bail!("unsupported upper-layer protocol");
        };

        match &self.mode {
            IpLinkMode::Assigned(pairs) => {
                let (local, remote) = if incoming {
                    (ip.dst, ip.src)
                } else {
                    (ip.src, ip.dst)
                };
                ensure!(
                    pairs
                        .iter()
                        .any(|pair| pair.local == local && pair.remote == remote),
                    "IP assignment mismatch"
                );
            }
            IpLinkMode::InternetClient(addrs) | IpLinkMode::InternetGateway(addrs) => {
                ensure!(
                    addrs.contains(&flow.client.ip()) && !addrs.contains(&flow.service.ip()),
                    "Internet tunnel assignment mismatch"
                );
                ensure!(
                    flow.client.port() != 0 && flow.service.port() != 0,
                    "invalid flow port"
                );
                check_address(flow.service.ip())?;
            }
        }
        Ok((ip.version, flow))
    }

    pub(crate) fn admit_request(
        &self,
        flow: IpFlow,
        session: [u8; 16],
        limit: usize,
        packet: &[u8],
    ) -> Result<()> {
        let mut flows = self
            .flows
            .lock()
            .map_err(|_| anyhow::anyhow!("IP flow state unavailable"))?;
        let limit = limit.min(MAX_EXIT_IP_FLOWS);
        let now = Instant::now();
        ensure!(limit > 0, "IP flow capacity reached");
        let flags = tcp_flags(packet);
        if let Some(grant) = flows
            .get_mut(&flow)
            .filter(|grant| grant.accepts(session, now))
        {
            // A new initial SYN can reuse a closed tuple. A retransmitted FIN/RST
            // gets a grace window for delivery but cannot retain a slot forever.
            if flags.is_some_and(|flags| flags & 0x12 == 0x02) && grant.closing {
                *grant = FlowGrant::new(flow, session, now);
            }
            if !grant.closing {
                grant.deadline = flow.expiry(now);
            }
            if let Some(flags) = flags {
                grant.observe_tcp(flags, true, now);
            }
            return Ok(());
        }
        if flows.len() >= limit {
            flows.retain(|_, grant| grant.accepts(session, now));
        }
        ensure!(flows.len() < limit, "IP flow capacity reached");
        let mut grant = FlowGrant::new(flow, session, now);
        if let Some(flags) = flags {
            grant.observe_tcp(flags, true, now);
        }
        flows.insert(flow, grant);
        Ok(())
    }

    pub(crate) fn check_flow(&self, flow: IpFlow, session: [u8; 16]) -> Result<()> {
        let flows = self
            .flows
            .lock()
            .map_err(|_| anyhow::anyhow!("IP flow state unavailable"))?;
        ensure!(
            flows
                .get(&flow)
                .is_some_and(|grant| grant.accepts(session, Instant::now())),
            "no live request in this session for IP packet"
        );
        Ok(())
    }

    pub(crate) fn observe_reply(
        &self,
        flow: IpFlow,
        session: [u8; 16],
        packet: &[u8],
    ) -> Result<()> {
        let mut flows = self
            .flows
            .lock()
            .map_err(|_| anyhow::anyhow!("IP flow state unavailable"))?;
        let now = Instant::now();
        let grant = flows
            .get_mut(&flow)
            .filter(|grant| grant.accepts(session, now))
            .ok_or_else(|| anyhow::anyhow!("no live request in this session for IP packet"))?;
        if let Some(flags) = tcp_flags(packet) {
            grant.observe_tcp(flags, false, now);
        }
        Ok(())
    }

    pub(crate) fn clear_flows(&self) {
        if let Ok(mut flows) = self.flows.lock() {
            flows.clear();
        }
    }

    pub(crate) fn deliver(&self, peer: NodeId, version: u8, packet: Vec<u8>) -> Result<()> {
        ensure!(peer == self.peer, "IP peer identity mismatch");
        ensure!(self.check(&packet, true)? == version, "IP version mismatch");
        self.to_os.try_send(packet)?;
        Ok(())
    }
}

fn check_address(addr: IpAddr) -> Result<()> {
    ensure!(
        !addr.is_unspecified() && !addr.is_multicast() && !addr.is_loopback(),
        "invalid tunnel address"
    );
    match addr {
        IpAddr::V4(v) if v.is_broadcast() || v.is_link_local() => bail!("invalid IPv4 assignment"),
        IpAddr::V6(v) if v.to_ipv4_mapped().is_some() || v.is_unicast_link_local() => {
            bail!("invalid IPv6 assignment")
        }
        _ => Ok(()),
    }
}

fn check_assignments(addresses: &[IpAddr]) -> Result<()> {
    ensure!(
        !addresses.is_empty() && addresses.len() <= 2,
        "expected one address per family"
    );
    if let [a, b] = addresses {
        ensure!(
            a.is_ipv4() != b.is_ipv4(),
            "multiple addresses of same family"
        );
    }
    for &addr in addresses {
        check_address(addr)?;
    }
    Ok(())
}

fn inspect_header(packet: &[u8], quoted: bool) -> Result<(ParsedIpHeader, usize)> {
    let mut ip = parse_ip_header(packet)
        .or_else(|| {
            if !quoted {
                return None;
            }
            // ICMP often quotes only enough payload to identify the original flow.
            // Normalize a bounded header copy for parsing, then retain the original length.
            let mut header = [0; 40];
            match packet.first()? >> 4 {
                4 if packet.len() >= 24 && u16::from_be_bytes([packet[2], packet[3]]) >= 24 => {
                    header[..20].copy_from_slice(&packet[..20]);
                    header[2..4].copy_from_slice(&20u16.to_be_bytes());
                    let mut ip = parse_ip_header(&header[..20])?;
                    ip.total_len = usize::from(u16::from_be_bytes([packet[2], packet[3]]));
                    Some(ip)
                }
                6 if packet.len() >= 44 && u16::from_be_bytes([packet[4], packet[5]]) >= 4 => {
                    header.copy_from_slice(&packet[..40]);
                    header[4..6].fill(0);
                    let mut ip = parse_ip_header(&header)?;
                    ip.total_len = 40 + usize::from(u16::from_be_bytes([packet[4], packet[5]]));
                    Some(ip)
                }
                _ => None,
            }
        })
        .ok_or_else(|| anyhow::anyhow!("malformed IP header"))?;
    ensure!(quoted || ip.total_len == packet.len(), "IP length mismatch");
    let header = if ip.version == 4 {
        ensure!(
            packet[0] == 0x45 && (packet[6] & !0x40) == 0 && packet[7] == 0,
            "IPv4 options and fragmentation are unsupported"
        );
        20
    } else {
        40
    };
    ensure!(ip.total_len >= header, "invalid IP payload length");
    if quoted {
        ip.total_len = ip.total_len.min(packet.len());
    }
    Ok((ip, header))
}

fn flow_tuple(ip: &ParsedIpHeader, data: &[u8], request: bool) -> Result<IpFlow> {
    ensure!(
        data.len() >= 4 && matches!(ip.protocol, 6 | 17),
        "unsupported or missing flow tuple"
    );
    let src = SocketAddr::new(ip.src, u16::from_be_bytes([data[0], data[1]]));
    let dst = SocketAddr::new(ip.dst, u16::from_be_bytes([data[2], data[3]]));
    let (client, service) = if request { (src, dst) } else { (dst, src) };
    Ok(IpFlow {
        client,
        service,
        protocol: ip.protocol,
    })
}

fn tcp_flags(packet: &[u8]) -> Option<u8> {
    match packet.first()? >> 4 {
        4 if packet.get(9) == Some(&6) => packet.get(20 + 13).copied(),
        6 if packet.get(6) == Some(&6) => packet.get(40 + 13).copied(),
        _ => None,
    }
}

fn mtu_reply(ip: &ParsedIpHeader, data: &[u8]) -> Result<IpFlow> {
    ensure!(
        data.len() >= 8 && !ip.src.is_unspecified() && !ip.src.is_multicast(),
        "invalid IP MTU notification"
    );
    match (ip.version, ip.protocol, data[0], data[1]) {
        (4, 1, 3, 4) => ensure!(
            u16::from_be_bytes([data[6], data[7]]) >= 68,
            "invalid IPv4 MTU"
        ),
        (6, 58, 2, 0) => ensure!(
            u32::from_be_bytes(data[4..8].try_into()?) >= 1280,
            "invalid IPv6 MTU"
        ),
        _ => bail!("unsupported upper-layer protocol"),
    }
    let quoted = &data[8..];
    let (inner, header) = inspect_header(quoted, true)?;
    ensure!(
        inner.version == ip.version && inner.src == ip.dst,
        "unrelated MTU notification"
    );
    flow_tuple(&inner, &quoted[header..inner.total_len], true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_the_pinned_peer_and_assigned_pair_can_inject_packets() {
        let peer = NodeId([1; 32]);
        let (link, mut queue) = IpLink::new(
            peer,
            vec![IpPair {
                local: "192.0.2.1".parse().unwrap(),
                remote: "192.0.2.2".parse().unwrap(),
            }],
        )
        .unwrap();
        let mut packet = vec![0; 28];
        packet[0] = 0x45;
        packet[3] = 28;
        packet[9] = 17;
        packet[12..20].copy_from_slice(&[192, 0, 2, 2, 192, 0, 2, 1]);
        packet[25] = 8;
        assert!(link.deliver(NodeId([2; 32]), 4, packet.clone()).is_err());
        assert!(link.check(&packet, false).is_err());
        assert!(link.deliver(peer, 6, packet.clone()).is_err());
        link.deliver(peer, 4, packet.clone()).unwrap();
        assert_eq!(queue.try_recv().unwrap(), packet);
        for (index, value) in [(0, 0x46), (6, 0x20), (7, 1), (9, 43), (16, 127), (25, 1)] {
            let mut invalid = packet.clone();
            invalid[index] = value;
            assert!(link.deliver(peer, 4, invalid).is_err());
        }
        assert!(queue.try_recv().is_err());
    }
}

/// Drive an already configured IFF_TUN | IFF_NO_PI, O_NONBLOCK descriptor.
/// Descriptor creation, routing, firewall rules and namespace membership belong to the caller.
/// See https://docs.kernel.org/networking/tuntap.html and Tokio's AsyncFd::async_io contract.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub async fn drive_linux_tun(
    node: crate::KeystoneNode,
    fd: std::fs::File,
    mut from_peer: mpsc::Receiver<Vec<u8>>,
) -> Result<()> {
    use std::io::{Read, Write};
    use tokio::io::{unix::AsyncFd, Interest};

    // SAFETY: File owns the stable descriptor and stays inside AsyncFd until drop.
    let fd = unsafe { AsyncFd::register(fd) }?;
    let mut buffer = [0; IP_LINK_MTU + 1];
    loop {
        tokio::select! {
            result = fd.async_io(Interest::READABLE, |file| (&*file).read(&mut buffer)) => {
                let size = result?;
                ensure!(size > 0, "TUN descriptor closed");
                // Out-of-policy packets and temporary loss of a route are local packet drops.
                // No OS socket is ever opened to the packet's destination.
                let _ = node.send_ip_packet(buffer[..size].to_vec()).await;
            }
            inbound = from_peer.recv() => {
                let Some(packet) = inbound else { return Ok(()) };
                loop {
                    let mut ready = fd.writable().await?;
                    let checked = node.write_ip_to_tun(&packet, || ready.try_io(|fd| (&*fd.get_ref()).write(&packet))).await;
                    match checked {
                        // Reject a packet if a session, flow or policy expired before delivery.
                        Err(_) => break,
                        Ok(Err(_)) => continue,
                        Ok(Ok(written)) => {
                            ensure!(written? == packet.len(), "short TUN packet write");
                            break;
                        }
                    }
                }
            }
        }
    }
}
