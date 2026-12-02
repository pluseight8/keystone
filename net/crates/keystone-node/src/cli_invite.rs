//! Transfer a short-lived signed reachability record using an operator-chosen channel.
use std::fs::File;
use std::io::{Read, Write};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use keystone_node::invitation::{endpoints, verify_invitation, MAX_INVITATION_BYTES};
use keystone_node::StaticContact;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::NodeAnnouncement;

pub fn load(value: &str) -> Result<StaticContact> {
    let (pin, path) = value
        .split_once('@')
        .context("expected FULL_NODE_ID@FILE")?;
    let pin = NodeId::from_hex(pin)?;
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MAX_INVITATION_BYTES as u64 + 1)
        .read_to_end(&mut bytes)?;
    verify_invitation(
        &bytes,
        pin,
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs(),
    )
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

pub fn issue(identity: &NodeIdentity, endpoint: std::net::SocketAddr, path: &Path) -> Result<()> {
    use keystone_proto::wire::{NodeAnnouncementBody, RoleFlags, TransportEndpoint, TransportKind};
    use keystone_proto::{Capabilities, ProtocolVersion};
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    let body = NodeAnnouncementBody {
        version: ProtocolVersion::CURRENT,
        node_id: identity.node_id(),
        public_key: identity.public_key(),
        seq_no: 0,
        issued_at_secs: now,
        expires_at_secs: now + 300,
        capabilities: Capabilities::new(Capabilities::PARTICIPANT | Capabilities::TLS_TCP),
        roles: RoleFlags::PARTICIPANT_ONLY,
        transports: vec![TransportEndpoint {
            kind: TransportKind::TlsTcp,
            addr: endpoint.to_string(),
            mtu: 1280,
        }],
        exit_policy: None,
        advertised_capacity_hint_kbps: None,
    };
    save(path, &NodeAnnouncement::sign(identity, body)?)
}
