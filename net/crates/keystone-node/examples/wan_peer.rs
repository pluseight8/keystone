//! Bounded TLS/TCP trial for an owner-isolated, pre-enrolled network.
//! See docs/network-protocol/wan-stage-seven.md before enabling the relay.
#[path = "../src/cli_state.rs"]
mod cli_state;

use anyhow::{ensure, Result};
use clap::{Parser, Subcommand};
use keystone_node::{KeystoneNode, NodeConfig, StaticContact};
use keystone_policy::{LinkType, UnderlayState};
use keystone_proto::{identity::NodeId, wire::RoleFlags};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::json;
use std::{
    net::{IpAddr, SocketAddr},
    path::PathBuf,
    time::{Duration, Instant},
};

#[derive(Parser)]
struct Trial {
    state_dir: PathBuf,
    local_id: String,
    #[command(subcommand)]
    task: Task,
}

#[derive(Subcommand)]
enum Task {
    /// Accept fixed-size echo requests only from this trial's paired identity.
    Echo {
        peer: String,
        addr: SocketAddr,
        #[arg(long)]
        via: Option<String>,
    },
    /// Dial the peer or the explicitly selected relay.
    Send {
        peer: String,
        addr: SocketAddr,
        #[arg(long)]
        via: Option<String>,
        #[arg(long)]
        try_first: Option<SocketAddr>,
        #[arg(long, default_value = "30", value_parser = clap::value_parser!(u16).range(1..=120))]
        attempts: u16,
    },
    /// Consent only on a fixed, verified unmetered wired test link with external ACLs.
    IsolatedWiredRelay {
        #[arg(long, required = true)]
        confirm_isolated_unmetered: bool,
        a: String,
        b: String,
        addr: SocketAddr,
    },
}

fn private(addr: SocketAddr) -> Result<SocketAddr> {
    let allowed = match addr.ip() {
        IpAddr::V4(ip) => ip.is_loopback() || ip.is_private(),
        IpAddr::V6(ip) => ip.is_loopback() || ip.is_unique_local(),
    };
    ensure!(
        allowed && addr.port() >= 1024,
        "use a dedicated private address and high port"
    );
    Ok(addr)
}

fn dial(cfg: &mut NodeConfig, id: NodeId, addr: SocketAddr) -> Result<()> {
    cfg.static_contacts.push(StaticContact {
        node_id: Some(id),
        tls_tcp_addr: Some(private(addr)?),
        quic_addr: None,
        label: "trial".into(),
    });
    Ok(())
}

const CHANNEL: u32 = 7;
const SIZE: usize = 32;

async fn echo(node: &KeystoneNode, peer: NodeId) {
    let mut replies = 0;
    while let Some((src, channel, body)) = node.recv_peer_data().await {
        if src == peer && channel == CHANNEL && body.len() == SIZE && replies < 120 {
            replies += 1;
            if node.send_peer_data(src, channel, &body).await.is_err()
                && node.prepare_peer(peer).await.is_ok()
            {
                let _ = node.send_peer_data(src, channel, &body).await;
            }
        }
    }
}

async fn measure(
    node: &KeystoneNode,
    expected: &[NodeId],
    attempts: u16,
    start: Instant,
) -> Result<()> {
    let target = *expected.last().unwrap();
    let mut last = false;
    for index in 0..attempts {
        let mut nonce = [0; SIZE];
        SystemRandom::new()
            .fill(&mut nonce)
            .map_err(|_| anyhow::anyhow!("OS randomness unavailable"))?;
        let mut stage = "prepare";
        let check = async {
            if !last {
                let path = node.prepare_peer(target).await?;
                stage = "path";
                ensure!(
                    path.target == target && path.hops == expected,
                    "unexpected prepared path"
                );
            }
            stage = "send";
            let begin = Instant::now();
            node.send_peer_data(target, CHANNEL, &nonce).await?;
            stage = "echo";
            while let Some((src, channel, body)) = node.recv_peer_data().await {
                if src == target && channel == CHANNEL && body == nonce {
                    return Ok(begin.elapsed().as_micros() as u64);
                }
            }
            anyhow::bail!("response channel closed")
        };
        let rtt = tokio::time::timeout(Duration::from_secs(6), check)
            .await
            .ok()
            .and_then(Result::ok);
        last = rtt.is_some();
        println!(
            "{}",
            json!({"index": index, "completed_ms": start.elapsed().as_millis(),
            "echo_us": rtt, "verified": last, "phase": stage})
        );
        if index + 1 < attempts {
            tokio::time::sleep(Duration::from_secs(1)).await;
        }
    }
    ensure!(last, "final echo missing");
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let trial = Trial::parse();
    let identity = cli_state::identity(&trial.state_dir)?;
    ensure!(
        identity.node_id() == NodeId::from_hex(&trial.local_id)?,
        "wrong local identity"
    );
    let mut cfg = NodeConfig::test_participant("trial");
    cfg.initial_underlay = UnderlayState::unknown();
    let mut expected = Vec::new();
    match &trial.task {
        Task::IsolatedWiredRelay {
            a,
            b,
            addr,
            confirm_isolated_unmetered,
        } => {
            ensure!(
                *confirm_isolated_unmetered,
                "explicit relay consent required"
            );
            let a = NodeId::from_hex(a)?;
            let b = NodeId::from_hex(b)?;
            ensure!(a != b, "need two other peers");
            cfg.discovery_pins = vec![a, b];
            cfg.bind_tls_tcp = private(*addr)?;
            cfg.policy.roles = RoleFlags::RELAY_NODE;
            cfg.ledger_path = Some(trial.state_dir.join("usage.json"));
            cfg.policy.daily_transit_quota_bytes = Some(1024 * 1024);
            cfg.policy.transit_allowed_interfaces = vec!["dedicated-lab".into()];
            cfg.initial_underlay = UnderlayState {
                link_type: LinkType::Ethernet,
                interface_id: "dedicated-lab".into(),
                ..UnderlayState::default()
            };
        }
        Task::Echo { peer, addr, via }
        | Task::Send {
            peer, addr, via, ..
        } => {
            let peer = NodeId::from_hex(peer)?;
            if let Some(via) = via {
                let relay = NodeId::from_hex(via)?;
                ensure!(peer != relay, "relay must differ from target");
                expected.push(relay);
            }
            expected.push(peer);
            cfg.discovery_pins = expected.clone();
            cfg.policy.allowed_own_device_peers.push(peer.to_hex());
            if matches!(trial.task, Task::Echo { .. }) && via.is_none() {
                cfg.bind_tls_tcp = private(*addr)?;
            } else {
                if let Task::Send {
                    try_first: Some(first),
                    ..
                } = trial.task
                {
                    ensure!(
                        addr.is_ipv4() == first.is_ipv4() && *addr != first,
                        "need a distinct same-family first contact"
                    );
                    dial(&mut cfg, expected[0], first)?;
                }
                dial(&mut cfg, expected[0], *addr)?;
            }
        }
    }
    let start = Instant::now();
    let node = KeystoneNode::start(identity, cfg).await?;
    let month = node.snapshot().await.accounting.month_index;
    println!("{}", json!({"ready": true}));
    let sender = matches!(trial.task, Task::Send { .. });
    let task = async {
        match trial.task {
            Task::Send { attempts, .. } => measure(&node, &expected, attempts, start).await,
            Task::Echo { .. } => {
                echo(&node, *expected.last().unwrap()).await;
                Ok(())
            }
            Task::IsolatedWiredRelay { .. } => std::future::pending().await,
        }
    };
    let result = tokio::select! {
        result = task => result,
        stop = tokio::signal::ctrl_c() => {
            if sender { Err(anyhow::anyhow!("operator stop")) } else { stop.map_err(Into::into) }
        },
        _ = tokio::time::sleep(Duration::from_secs(180)) => Err(anyhow::anyhow!("trial deadline")),
    };
    node.shutdown().await;
    let counters = node.snapshot().await.accounting;
    ensure!(
        month == counters.month_index,
        "ledger rollover, repeat trial"
    );
    println!(
        "{}",
        json!({"overhead": counters.monthly_overhead, "transit": counters.monthly_transit,
        "own_app": counters.monthly_own_app,
        "failed_dials": counters.monthly_service.dial_groups_failed,
        "budget_denials": counters.monthly_service.budget_denials})
    );
    result
}

#[cfg(test)]
mod tests {
    use super::private;

    #[test]
    fn address_scope_and_port() {
        for addr in [
            "0.0.0.0:2000",
            "[::]:2000",
            "[::ffff:10.1.1.1]:2000",
            "192.0.2.1:2000",
            "[2001:db8::1]:2000",
            "127.0.0.1:80",
        ] {
            assert!(private(addr.parse().unwrap()).is_err());
        }
        for addr in ["10.1.1.2:2000", "[fd01::2]:2000", "[::1]:2000"] {
            assert!(private(addr.parse().unwrap()).is_ok());
        }
    }
}
