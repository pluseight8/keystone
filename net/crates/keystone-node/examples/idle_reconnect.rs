//! Real-clock regression for the 15 minute endpoint idle deadline.
//! Run in an isolated loopback namespace. No persistent identities or exits.
use std::time::{Duration, Instant};

use anyhow::{ensure, Result};
use keystone_node::{
    ip_link::{IpLink, IpPair},
    KeystoneNode, NodeConfig,
};
use keystone_policy::SocketClass;
use keystone_proto::{
    identity::{NodeId, NodeIdentity},
    wire::TransportKind,
};
use keystone_router::PathCandidate;
use serde_json::{json, Value};
use tokio::time::{sleep, timeout};

async fn participant(
    own: NodeIdentity,
    remote: NodeId,
    local_ip: &str,
    remote_ip: &str,
) -> Result<KeystoneNode> {
    let mut config = NodeConfig::test_participant("idle peer");
    config.ip_link = Some(
        IpLink::new(
            remote,
            vec![IpPair {
                local: local_ip.parse()?,
                remote: remote_ip.parse()?,
            }],
        )?
        .0,
    );
    KeystoneNode::start(own, config).await
}

async fn open(a: &KeystoneNode, b: &KeystoneNode, kind: TransportKind) -> Result<()> {
    let (quic, tls) = match kind {
        TransportKind::QuicDatagram => (b.quic_endpoint(), None),
        TransportKind::TlsTcp => (None, Some(b.tls_tcp_addr())),
    };
    let dial = a
        .connect_neighbor(Some(b.node_id()), quic, tls, SocketClass::Own)
        .await?;
    ensure!(dial == (b.node_id(), kind));
    let forward = PathCandidate::direct(b.node_id(), kind);
    let back = PathCandidate::direct(a.node_id(), kind);
    a.establish_e2e_session(b.node_id(), &forward).await?;
    a.probe_path(b.node_id(), &forward).await?;
    b.probe_path(a.node_id(), &back).await?;
    ensure!(a.has_ip_session(b.node_id()).await && b.has_ip_session(a.node_id()).await);
    Ok(())
}

async fn trial(kind: TransportKind) -> Result<Value> {
    let first = NodeIdentity::generate()?;
    let second = NodeIdentity::generate()?;
    let a = participant(first, second.node_id(), "192.0.2.1", "192.0.2.2").await?;
    let b = participant(second, a.node_id(), "192.0.2.2", "192.0.2.1").await?;
    timeout(Duration::from_secs(15), open(&a, &b, kind)).await??;
    let start = Instant::now();
    a.disconnect_neighbor(b.node_id()).await;
    b.disconnect_neighbor(a.node_id()).await;
    ensure!(!a.has_neighbor(b.node_id()).await && !b.has_neighbor(a.node_id()).await);
    ensure!(a.has_ip_session(b.node_id()).await && b.has_ip_session(a.node_id()).await);
    eprintln!("{kind:?} detached after authenticated probes in both directions");
    sleep(Duration::from_secs(890)).await;
    ensure!(a.has_ip_session(b.node_id()).await && b.has_ip_session(a.node_id()).await);
    let before = start.elapsed().as_millis();
    sleep(Duration::from_secs(12)).await;
    ensure!(!a.has_ip_session(b.node_id()).await && !b.has_ip_session(a.node_id()).await);
    ensure!(!a.has_neighbor(b.node_id()).await && !b.has_neighbor(a.node_id()).await);
    let after = start.elapsed().as_millis();
    let restart = Instant::now();
    timeout(Duration::from_secs(15), open(&a, &b, kind)).await??;
    let elapsed = restart.elapsed().as_micros();
    a.shutdown().await;
    b.shutdown().await;
    Ok(json!({
        "transport": kind,
        "both_sessions_present_ms": before,
        "both_sessions_absent_ms": after,
        "reconnect_and_bidirectional_probes_us": elapsed,
    }))
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let (tls, quic) = tokio::try_join!(
        trial(TransportKind::TlsTcp),
        trial(TransportKind::QuicDatagram)
    )?;
    println!("{}", json!([tls, quic]));
    Ok(())
}
