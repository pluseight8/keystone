//! Private two-observer interoperability test. Use nat_pair_lab.py only.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::SocketClass;
use keystone_proto::{
    identity::{NodeId, NodeIdentity},
    wire::{RoleFlags, TransportKind},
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
    ensure!(ids.len() == if index >= 2 { 4 } else { 2 });
    let observers = &ids[ids.len() - 2..];
    ensure!(observers[0] != observers[1]);
    let mut cfg = NodeConfig::test_participant("nat pair");
    cfg.bind_quic = bind[index].parse()?;
    cfg.initial_underlay.interface_id = "private-nat-lab".into();
    if index >= 2 {
        ensure!(ids[index] == identity.node_id());
        cfg.policy.roles = RoleFlags::RELAY_NODE;
        cfg.policy.transit_allowed_interfaces = vec!["private-nat-lab".into()];
    }
    cfg.policy.allowed_own_device_peers = ids
        .iter()
        .filter(|id| **id != identity.node_id())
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
            let own = node
                .observed_quic_peer(ids[i])
                .await
                .context("missing return address")?;
            node.send_peer_data(
                ids[i],
                2,
                format!("{} {addr} {own}", ids[1 - i].to_hex()).as_bytes(),
            )
            .await?;
        }
        for _ in 0..2 {
            let (_, ch, data) = node.recv_peer_data().await.context("ack")?;
            ensure!(ch == 3 && data == b"done");
        }
    } else {
        for (j, &observer) in observers.iter().enumerate() {
            connect(&node, observer, bind[j + 2].parse()?).await?;
            let path = PathCandidate::direct(observer, TransportKind::QuicDatagram);
            node.establish_e2e_session(observer, &path).await?;
            node.send_peer_data(observer, 1, b"observe-v1").await?;
        }
        let mut reports = [None; 2];
        for _ in 0..2 {
            let (who, ch, data) = node.recv_peer_data().await.context("observation")?;
            let slot = observers
                .iter()
                .position(|v| *v == who)
                .context("not an observer")?;
            ensure!(ch == 2 && reports[slot].is_none() && data.len() <= 128);
            let (id, addr) = std::str::from_utf8(&data)?
                .split_once(' ')
                .context("invalid report")?;
            let (remote, local) = addr.split_once(' ').context("incomplete report")?;
            reports[slot] = Some((
                NodeId::from_hex(id)?,
                remote.parse::<SocketAddr>()?,
                local.parse::<SocketAddr>()?,
            ));
        }
        let (peer, addr, own) = reports[0].context("missing observation")?;
        let (other, second, other_own) = reports[1].context("missing second observation")?;
        ensure!(peer == other && !observers.contains(&peer) && peer != node.node_id());
        // Disposable test identities only. Never grant device permissions
        // to an arbitrary discovered peer in a production client.
        node.update_policy(|p| p.allowed_own_device_peers.push(peer.to_hex()))
            .await;
        // Both participants must reach the same decision on asymmetric networks.
        let mut direct = addr == second && own == other_own;
        if direct {
            ensure!(
                addr.port() >= 1024 && addr.ip().to_string() == ["192.0.2.2", "192.0.2.1"][index]
            );
            if index == 1 {
                sleep(Duration::from_millis(100)).await;
            }
            // A stable mapping alone cannot prove peer traffic is allowed.
            // Bound the attempt before using the already authenticated relays.
            direct = matches!(
                timeout(Duration::from_secs(2), connect(&node, peer, addr)).await,
                Ok(Ok(()))
            );
        }
        sleep(Duration::from_millis(500)).await;
        if index == 0 {
            if direct {
                node.establish_e2e_session(
                    peer,
                    &PathCandidate::direct(peer, TransportKind::QuicDatagram),
                )
                .await?;
            } else {
                let path = node.prepare_peer(peer).await?;
                ensure!(path.hops.len() == 2 && observers.contains(&path.hops[0]));
            }
            node.send_peer_data(peer, 4, b"test").await?;
        }
        let (sender, ch, data) = node.recv_peer_data().await.context("peer message")?;
        ensure!(sender == peer && ch == 4 && data == b"test");
        if index == 1 && !direct {
            let path = node.prepare_peer(peer).await?;
            ensure!(path.hops.len() == 2 && observers.contains(&path.hops[0]));
        }
        if index == 1 {
            node.send_peer_data(peer, 4, b"test").await?;
        }
        ensure!(node.has_neighbor(peer).await == direct);
        println!("{}", if direct { "direct" } else { "relay" });
        for id in observers {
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
