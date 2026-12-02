//! Operator-approved introduction from a signed, short-lived reachability record.
use crate::StaticContact;
use anyhow::{ensure, Context, Result};
use keystone_proto::identity::NodeId;
use keystone_proto::wire::{NodeAnnouncement, TransportKind};
use std::net::SocketAddr;

pub const MAX_INVITATION_BYTES: usize = 32 * 1024;

/// The expected identity comes from an independent operator decision. The returned
/// endpoints grant only permission to attempt authenticated adjacency.
pub fn verify_invitation(bytes: &[u8], expected: NodeId, now_secs: u64) -> Result<StaticContact> {
    ensure!(bytes.len() <= MAX_INVITATION_BYTES, "invite too large");
    let announcement: NodeAnnouncement = serde_json::from_slice(bytes)?;
    ensure!(announcement.body.node_id == expected, "invite pin mismatch");
    announcement.verify(now_secs)?;
    endpoints(&announcement)
}

pub fn endpoints(announcement: &NodeAnnouncement) -> Result<StaticContact> {
    let mut quic_addr = None;
    let mut tls_tcp_addr = None;
    for ep in &announcement.body.transports {
        let addr: SocketAddr = ep
            .addr
            .parse()
            .context("invite needs a numeric socket address")?;
        ensure!(
            addr.port() != 0 && !addr.ip().is_unspecified() && !addr.ip().is_multicast(),
            "invite requires a concrete unicast address and nonzero port"
        );
        let slot = match ep.kind {
            TransportKind::QuicDatagram => &mut quic_addr,
            TransportKind::TlsTcp => &mut tls_tcp_addr,
        };
        ensure!(
            slot.replace(addr).is_none(),
            "multiple invite endpoints of the same kind"
        );
    }
    ensure!(
        quic_addr.is_some() || tls_tcp_addr.is_some(),
        "invite has no supported endpoint"
    );
    Ok(StaticContact {
        node_id: Some(announcement.body.node_id),
        quic_addr,
        tls_tcp_addr,
        label: String::new(),
    })
}
