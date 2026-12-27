//! Private two-observer interoperability test. Use nat_pair_lab.py only.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::SocketClass;
use keystone_proto::{
    identity::{NodeId, NodeIdentity},
    wire::TransportKind,
};
use keystone_router::PathCandidate;
use std::{
    io::{self, Write},
    net::SocketAddr,
    time::Duration,
};
use tokio::time::{sleep, timeout};

async fn connect(node: &KeystoneNode, id: NodeId, addr: SocketAddr) -> Result<()> {
    for _ in 0..6 {
        if node.has_neighbor(id).await
            || node
                .connect_neighbor(Some(id), Some(addr), None, SocketClass::Own)
                .await
                .is_ok()
        {
            return Ok(());
        }
        sleep(Duration::from_millis(100)).await;
    }
    anyhow::bail!("no QUIC link")
}

async fn run() -> Result<()> {
    ensure!(
        std::env::var("KNP_PARENT_NET")?
            != std::fs::read_link("/proc/self/ns/net")?.to_string_lossy()
    );
    let index: usize = std::env::args().nth(1).context("index")?.parse()?;
    let bind = [
        "10.91.0.2:45718",
        "10.92.0.2:45718",
        "192.0.2.11:45718",
        "192.0.2.12:45718",
    ];
    ensure!(index < 4);
    let identity = NodeIdentity::generate()?;
    println!("{}", identity.node_id().to_hex());
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    let ids = line
        .split_whitespace()
        .map(NodeId::from_hex)
        .collect::<Result<Vec<_>, _>>()?;
    ensure!(ids.len() == 4 && ids[index] == identity.node_id());
    let mut cfg = NodeConfig::test_participant("nat pair");
    cfg.bind_quic = bind[index].parse()?;
    cfg.policy.allowed_own_device_peers = ids
        .iter()
        .filter(|id| **id != ids[index])
        .map(|id| id.to_hex())
        .collect();
    let node = KeystoneNode::start(identity, cfg).await?;
    println!("ready");
    io::stdout().flush()?;
    line.clear();
    io::stdin().read_line(&mut line)?;
    ensure!(line.trim() == "start");
    if index >= 2 {
        let mut ready = [false; 2];
        while !ready.iter().all(|v| *v) {
            let (who, ch, data) = node.recv_peer_data().await.context("inbox")?;
            ensure!(ch == 1 && data == b"observe-v1");
            ready[ids[..2]
                .iter()
                .position(|v| *v == who)
                .context("unknown sender")?] = true;
        }
        for i in 0..2 {
            let addr = node
                .observed_quic_peer(ids[1 - i])
                .await
                .context("no observed UDP address")?;
            node.send_peer_data(ids[i], 2, addr.to_string().as_bytes())
                .await?;
        }
        for _ in 0..2 {
            let (_, ch, data) = node.recv_peer_data().await.context("ack")?;
            ensure!(ch == 3 && data == b"done");
        }
    } else {
        for j in 2..4 {
            connect(&node, ids[j], bind[j].parse()?).await?;
            let path = PathCandidate::direct(ids[j], TransportKind::QuicDatagram);
            node.establish_e2e_session(ids[j], &path).await?;
            node.send_peer_data(ids[j], 1, b"observe-v1").await?;
        }
        let mut reports = [None; 2];
        for _ in 0..2 {
            let (who, ch, data) = node.recv_peer_data().await.context("observation")?;
            let slot = ids[2..]
                .iter()
                .position(|v| *v == who)
                .context("not an observer")?;
            ensure!(ch == 2 && reports[slot].is_none() && data.len() <= 32);
            reports[slot] = Some(std::str::from_utf8(&data)?.parse::<SocketAddr>()?);
        }
        let addr = reports[0].context("missing observation")?;
        ensure!(
            reports[1] == Some(addr)
                && addr.port() >= 1024
                && addr.ip().to_string() == ["192.0.2.2", "192.0.2.1"][index]
        );
        if index == 1 {
            sleep(Duration::from_millis(100)).await;
        }
        let peer = ids[1 - index];
        connect(&node, peer, addr).await?;
        sleep(Duration::from_millis(500)).await;
        let path = PathCandidate::direct(peer, TransportKind::QuicDatagram);
        if index == 0 {
            node.establish_e2e_session(peer, &path).await?;
            node.send_peer_data(peer, 4, b"test").await?;
        }
        let (sender, ch, data) = node.recv_peer_data().await.context("direct message")?;
        ensure!(sender == peer && ch == 4 && data == b"test");
        if index == 1 {
            node.send_peer_data(peer, 4, b"test").await?;
        }
        for id in &ids[2..] {
            node.send_peer_data(*id, 3, b"done").await?;
        }
    }
    sleep(Duration::from_millis(500)).await;
    node.shutdown().await;
    Ok(())
}
#[tokio::main(worker_threads = 2)]
async fn main() -> Result<()> {
    timeout(Duration::from_secs(30), run()).await?
}
