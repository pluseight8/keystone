//! Transfer a short-lived signed reachability record using an operator-chosen channel.
use std::fs::File;
use std::io::{Read, Write};
use std::net::SocketAddr;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{ensure, Context, Result};
use keystone_node::StaticContact;
use keystone_proto::identity::NodeId;
use keystone_proto::wire::{NodeAnnouncement, TransportKind};

const MAX_JSON: u64 = 32 * 1024;

fn endpoints(announcement: &NodeAnnouncement) -> Result<StaticContact> {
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

pub fn load(value: &str) -> Result<StaticContact> {
    let (pin, path) = value
        .split_once('@')
        .context("expected FULL_NODE_ID@FILE")?;
    let pin = NodeId::from_hex(pin)?;
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MAX_JSON + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= MAX_JSON, "invite too large");
    let announcement: NodeAnnouncement = serde_json::from_slice(&bytes)?;
    ensure!(announcement.body.node_id == pin, "invite pin mismatch");
    announcement.verify(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())?;
    endpoints(&announcement)
}

pub fn save(path: &Path, announcement: &NodeAnnouncement) -> Result<()> {
    endpoints(announcement)?;
    let dir = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer(&mut tmp, announcement)?;
    tmp.write_all(b"\n")?;
    tmp.as_file().sync_all()?;
    tmp.persist_noclobber(path)
        .context("writing a new invite file")?;
    Ok(())
}
