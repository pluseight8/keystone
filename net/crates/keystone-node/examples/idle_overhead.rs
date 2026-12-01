//! Compare client profiles in separate Linux network namespaces with only loopback up.
//! Each invocation starts one idle direct client/exit QUIC path. No application sockets
//! are opened at the exit. Read loopback TX once for both directions combined.
//! Use the same public fixture identities and listening endpoints in both namespaces.
//! Build with `cargo build --manifest-path net/Cargo.toml -p keystone-node --example idle_overhead`.
//! Run once for each profile via `unshare -Urn sh -c 'ip link set lo up && exec "$@"' sh
//! net/target/debug/examples/idle_overhead normal` (or `economy`).
use std::fs;
use std::time::{Duration, Instant};

use anyhow::{ensure, Context, Result};
use clap::Parser;
use keystone_node::{KeystoneNode, NodeConfig, NodeConnectionState, NodeSnapshot};
use keystone_policy::{ResourceProfile, SocketClass};
use keystone_proto::identity::NodeIdentity;
use keystone_proto::wire::{ExitPolicySummary, RoleFlags, TransportKind};
use keystone_router::RouteRequirement;
use serde_json::json;

#[derive(Parser)]
struct Args {
    #[arg(value_parser = ["normal", "economy"])]
    profile: String,
    #[arg(long, default_value_t = 70, value_parser = clap::value_parser!(u64).range(1..=86400))]
    seconds: u64,
}

fn loopback_tx() -> Result<(u64, u64)> {
    let proc = fs::read_to_string("/proc/net/dev")?;
    let (_, data) = proc
        .lines()
        .filter_map(|line| line.split_once(':'))
        .find(|(name, _)| name.trim() == "lo")
        .context("missing loopback interface")?;
    let fields = data.split_whitespace().collect::<Vec<_>>();
    ensure!(fields.len() == 16, "unexpected /proc/net/dev format");
    Ok((fields[8].parse()?, fields[9].parse()?))
}

fn check_path(state: &NodeSnapshot, profile: ResourceProfile, target: &str) -> Result<()> {
    ensure!(
        state.active_profile == profile && state.neighbors.len() == 1,
        "profile or topology changed"
    );
    ensure!(
        matches!(&state.connection_state, NodeConnectionState::Connected {
        active_exit: Some(id), transport: TransportKind::QuicDatagram, path_hops: 1,
    } if id == target),
        "direct authenticated exit is unavailable"
    );
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args = Args::parse();
    let profile = if args.profile == "economy" {
        ResourceProfile::Economy
    } else {
        ResourceProfile::Normal
    };
    loopback_tx()?;
    let mut exit_config = NodeConfig::test_participant("idle-exit");
    exit_config.bind_quic = "127.0.0.1:41401".parse()?;
    exit_config.bind_tls_tcp = "127.0.0.1:41402".parse()?;
    exit_config.policy.roles = RoleFlags::EXIT_NODE;
    exit_config.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_config.exit_testbed_allowlist = vec!["127.0.0.1:9".parse()?];
    let exit = KeystoneNode::start(NodeIdentity::from_seed([0x86; 32])?, exit_config).await?;
    let mut client_config = NodeConfig::test_participant("idle-client");
    client_config.bind_quic = "127.0.0.1:41403".parse()?;
    client_config.bind_tls_tcp = "127.0.0.1:41404".parse()?;
    client_config.policy.preferred_profile = profile;
    let client = KeystoneNode::start(NodeIdentity::from_seed([0x87; 32])?, client_config).await?;
    let target = exit.node_id();
    client
        .connect_neighbor(Some(target), exit.quic_endpoint(), None, SocketClass::Own)
        .await?;
    let request = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    client.prepare_exit(target, &request).await?;
    tokio::time::sleep(Duration::from_secs(1)).await;
    let before = client.snapshot().await;
    let (bytes_before, packets_before) = loopback_tx()?;
    let start = Instant::now();
    check_path(&before, profile, &target.to_hex())?;
    tokio::time::sleep(Duration::from_secs(args.seconds)).await;
    let after = client.snapshot().await;
    let (bytes_after, packets_after) = loopback_tx()?;
    let elapsed = start.elapsed();
    check_path(&after, profile, &target.to_hex())?;
    let a = before.accounting;
    let b = after.accounting;
    ensure!(
        a.day_index == b.day_index,
        "measurement crossed UTC midnight"
    );
    ensure!(
        b.daily_own_app.total() == a.daily_own_app.total()
            && b.daily_transit.total() == a.daily_transit.total(),
        "unexpected data traffic"
    );
    println!(
        "{}",
        json!({
            "profile": args.profile, "window_seconds": elapsed.as_secs_f64(), "transport": "QUIC/IPv4",
            "client_knp_overhead_rx_bytes": b.daily_overhead.rx_bytes - a.daily_overhead.rx_bytes,
            "client_knp_overhead_tx_bytes": b.daily_overhead.tx_bytes - a.daily_overhead.tx_bytes,
            "loopback_tx_bytes_both_directions": bytes_after - bytes_before,
            "loopback_tx_packets_both_directions": packets_after - packets_before,
        })
    );
    client.shutdown().await;
    exit.shutdown().await;
    Ok(())
}
