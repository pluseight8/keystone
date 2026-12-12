//! Five explicitly paired test devices on loopback. No Nearby discovery or exit.
use anyhow::{ensure, Context, Result};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::SocketClass;
use keystone_proto::{
    identity::NodeIdentity,
    wire::{RoleFlags, TrafficClass, TransportKind},
};
use keystone_router::PathCandidate;
use std::{collections::BTreeSet, time::Duration};
use tokio::time::timeout;

const N: usize = 5;
const MESSAGE_BYTES: usize = 256;
const NETWORK: &str = "ring-fixture";

async fn check_ring(nodes: &[KeystoneNode], transit: bool) -> Result<()> {
    for (i, node) in nodes.iter().enumerate() {
        let state = node.snapshot().await;
        ensure!(
            state.assist_allowed == transit && !state.exit_allowed && state.exit_flows_opened == 0
        );
        ensure!(state.neighbors.len() == 2);
        for j in [(i + 1) % N, (i + N - 1) % N] {
            ensure!(node.has_neighbor(nodes[j].node_id()).await);
        }
    }
    Ok(())
}

async fn exchange(
    nodes: &[KeystoneNode],
    a: usize,
    b: usize,
    delivered: &mut BTreeSet<(usize, usize)>,
) -> Result<()> {
    for (src, dst) in [(a, b), (b, a)] {
        let channel = (src * N + dst) as u32;
        let payload: [u8; MESSAGE_BYTES] =
            std::array::from_fn(|i| (i as u8).wrapping_add(channel as u8));
        let peer = &nodes[dst];
        nodes[src]
            .send_peer_data(peer.node_id(), channel, &payload)
            .await?;
        let (sender, received, body) = timeout(Duration::from_secs(2), peer.recv_peer_data())
            .await?
            .context("closed peer inbox")?;
        ensure!(sender == nodes[src].node_id() && received == channel && body == payload);
        ensure!(src != dst && delivered.insert((src, dst)));
    }
    Ok(())
}

async fn exercise() -> Result<()> {
    let identities = (0..N)
        .map(|_| NodeIdentity::generate())
        .collect::<Result<Vec<_>, _>>()?;
    let pins: Vec<_> = identities.iter().map(NodeIdentity::node_id).collect();
    let mut nodes = Vec::new();
    for identity in identities {
        let mut cfg = NodeConfig::test_participant("peer ring");
        cfg.router.max_neighbors = 2;
        cfg.router.max_hops = 1;
        cfg.initial_underlay.interface_id = NETWORK.into();
        cfg.policy.roles = RoleFlags::RELAY_NODE;
        cfg.policy.transit_allowed_interfaces.clear();
        // Only these disposable devices may deliver PeerData. This grants no transit.
        cfg.policy.allowed_own_device_peers = pins
            .iter()
            .filter(|id| **id != identity.node_id())
            .map(|id| id.to_hex())
            .collect();
        nodes.push(KeystoneNode::start(identity, cfg).await?);
    }
    for i in 0..N {
        let next = &nodes[(i + 1) % N];
        nodes[i]
            .connect_neighbor(
                Some(next.node_id()),
                None,
                Some(next.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await?;
        while !next.has_neighbor(nodes[i].node_id()).await {
            tokio::task::yield_now().await;
        }
    }
    check_ring(&nodes, false).await?;
    ensure!(nodes[0].prepare_peer(pins[2]).await.is_err());
    let mut delivered = BTreeSet::new();
    for i in 0..N {
        let j = (i + 1) % N;
        let direct = PathCandidate::direct(pins[j], TransportKind::TlsTcp);
        nodes[i].establish_e2e_session(pins[j], &direct).await?;
        exchange(&nodes, i, j, &mut delivered).await?;
    }

    let direct = delivered.len();
    ensure!(direct == 2 * N);
    for node in &nodes {
        ensure!(node.snapshot().await.relay_packets_forwarded == 0);
        node.update_policy(|p| p.transit_allowed_interfaces = vec![NETWORK.into()])
            .await;
    }
    check_ring(&nodes, true).await?;
    // In a five-cycle each nonadjacent pair has exactly one common neighbor.
    for i in 0..N {
        let j = (i + 2) % N;
        let relay = &nodes[(i + 1) % N];
        for (src, dst) in [(i, j), (j, i)] {
            let path = nodes[src].prepare_peer(pins[dst]).await?;
            ensure!(
                path == PathCandidate::relayed(
                    vec![relay.node_id()],
                    pins[dst],
                    TransportKind::TlsTcp
                )
            );
        }
        let before = relay.snapshot().await;
        exchange(&nodes, i, j, &mut delivered).await?;
        let after = relay.snapshot().await;
        ensure!(after.relay_packets_forwarded >= before.relay_packets_forwarded + 2);
        ensure!(after.accounting.daily_transit.tx_bytes > 0);
        let messages = relay
            .relay_audit_samples()
            .await
            .into_iter()
            .filter(|s| s.traffic_class == TrafficClass::Interactive)
            .count();
        ensure!(messages == 2);
    }
    check_ring(&nodes, true).await?;
    ensure!(delivered.len() == N * (N - 1));
    for node in nodes {
        node.shutdown().await;
    }
    println!(
        "Verified {direct} direct and {} relayed directions, {} payload bytes.",
        delivered.len() - direct,
        delivered.len() * MESSAGE_BYTES
    );
    Ok(())
}

#[tokio::test]
async fn five_pinned_peers_deliver_all_twenty_directions_with_explicit_transit() -> Result<()> {
    timeout(Duration::from_secs(25), exercise()).await?
}
