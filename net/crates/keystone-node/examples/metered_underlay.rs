//! Controlled, loopback-only outer traffic measurement. Run with metered_underlay_lab.py.
use std::io::{self, Write};
use std::net::SocketAddr;
use std::time::{Duration, Instant};

use anyhow::{ensure, Context, Result};
use keystone_node::{ExitTcpStreamHandle, KeystoneNode, NodeConfig, NodeSnapshot};
use keystone_policy::accounting::DirectionCounters;
use keystone_policy::{SocketClass, UnderlayState};
use keystone_proto::{identity::NodeIdentity, wire::ExitPolicySummary, wire::RoleFlags};
use keystone_router::RouteRequirement;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

async fn fixture() -> Result<SocketAddr> {
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let addr = listener.local_addr()?;
    tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            tokio::spawn(async move {
                let mut chunk = [0; 512];
                while stream.read_exact(&mut chunk).await.is_ok() {
                    if stream.write_all(&chunk).await.is_err() {
                        break;
                    }
                }
            });
        }
    });
    Ok(addr)
}

async fn node(name: &str, roles: RoleFlags, target: Option<SocketAddr>) -> Result<KeystoneNode> {
    let mut cfg = NodeConfig::test_participant(name);
    cfg.policy.roles = roles;
    if let Some(target) = target {
        cfg.policy.exit_policy = Some(ExitPolicySummary::default());
        cfg.exit_testbed_allowlist = vec![target];
    }
    KeystoneNode::start(NodeIdentity::generate()?, cfg).await
}

async fn dial(a: &KeystoneNode, b: &KeystoneNode) -> Result<()> {
    a.connect_neighbor(
        Some(b.node_id()),
        None,
        Some(b.tls_tcp_addr()),
        SocketClass::Own,
    )
    .await?;
    Ok(())
}

async fn open(
    a: &KeystoneNode,
    b: &KeystoneNode,
    service: SocketAddr,
) -> Result<ExitTcpStreamHandle> {
    a.prepare_exit(
        b.node_id(),
        &RouteRequirement {
            require_exit: true,
            require_tcp: true,
            ..Default::default()
        },
    )
    .await?;
    a.open_exit_tcp(b.node_id(), &service.ip().to_string(), service.port())
        .await
}

async fn exchange(stream: &mut ExitTcpStreamHandle, marker: u8, span: Duration) -> Result<u64> {
    let request = [marker; 512];
    let begin = Instant::now();
    let mut verified = 0;
    while begin.elapsed() < span {
        stream.write(&request).await?;
        let mut bytes = Vec::new();
        while bytes.len() < request.len() {
            bytes.extend_from_slice(&stream.read().await?.context("closed before echo")?);
        }
        ensure!(bytes == request, "unexpected fixture echo");
        verified += (request.len() * 2) as u64;
        tokio::time::sleep(Duration::from_millis(6)).await;
    }
    Ok(verified)
}

fn report(event: Value) -> Result<()> {
    println!("{event}");
    io::stdout().flush()?;
    Ok(())
}

async fn start_phase(name: &str) -> Result<()> {
    report(json!({"event": "start", "phase": name}))?;
    tokio::task::spawn_blocking(|| {
        let mut line = String::new();
        ensure!(io::stdin().read_line(&mut line)? > 0, "observer stopped");
        Ok::<_, anyhow::Error>(())
    })
    .await??;
    Ok(())
}

fn direction_delta(after: DirectionCounters, before: DirectionCounters) -> Value {
    json!({
        "rx": after.rx_bytes - before.rx_bytes,
        "tx": after.tx_bytes - before.tx_bytes,
    })
}

async fn finish_phase(
    relay: &KeystoneNode,
    own: u64,
    transit: u64,
    before: &NodeSnapshot,
) -> Result<()> {
    // Let final link acknowledgements enter the observer's socket before marking the window closed.
    tokio::time::sleep(Duration::from_millis(120)).await;
    let snapshot = relay.snapshot().await;
    let prior = &before.accounting;
    let usage = &snapshot.accounting;
    let (a, b) = (&usage.daily_service, &prior.daily_service);
    report(json!({
        "event": "end",
        "own_application_bytes": own,
        "foreign_application_bytes": transit,
        "relay_frames": snapshot.relay_packets_forwarded - before.relay_packets_forwarded,
        "profile": snapshot.active_profile,
        "metered_transit_bytes": usage.metered_transit_bytes,
        "knp": {
            "own": direction_delta(usage.daily_own_app, prior.daily_own_app),
            "transit": direction_delta(usage.daily_transit, prior.daily_transit),
            "control": direction_delta(usage.daily_overhead, prior.daily_overhead),
            "route_probes": direction_delta(usage.daily_path_maintenance, prior.daily_path_maintenance),
            "announcements": direction_delta(a.announcements, b.announcements),
            "session_setup": direction_delta(a.session_setup, b.session_setup),
            "backup_probes": direction_delta(a.backup_probes, b.backup_probes),
            "passive_handshakes_started": a.inbound_handshakes_started - b.inbound_handshakes_started,
            "refused_before_handshake": a.inbound_refused_before_handshake - b.inbound_refused_before_handshake,
            "failed_after_admission": a.inbound_failed_after_admission - b.inbound_failed_after_admission,
            "dial_groups_started": a.dial_groups_started - b.dial_groups_started,
            "bootstrap_retries": a.bootstrap_retries - b.bootstrap_retries,
            "control_tx_reserved": a.economy_control_tx_reserved_bytes - b.economy_control_tx_reserved_bytes,
        },
    }))
}

async fn denied_phase(
    mobile: &KeystoneNode,
    foreign: &KeystoneNode,
    foreign_exit: &KeystoneNode,
    own: &mut ExitTcpStreamHandle,
    transit: &mut ExitTcpStreamHandle,
    underlay: UnderlayState,
    phase: &str,
) -> Result<()> {
    mobile.set_underlay_state(underlay).await;
    ensure!(
        !mobile.has_neighbor(foreign.node_id()).await
            && !mobile.has_neighbor(foreign_exit.node_id()).await,
        "foreign socket generations remained installed after cost change"
    );
    tokio::time::sleep(Duration::from_millis(150)).await;
    let before = mobile.snapshot().await;
    start_phase(phase).await?;
    let (own_bytes, denied) = tokio::join!(exchange(own, 33, Duration::from_secs(2)), async {
        // Keep the original application flow while initiating four fresh TCP attempts.
        for _ in 0..4 {
            ensure!(
                transit.write(&[34; 512]).await.is_err(),
                "foreign data write accepted on old path"
            );
            ensure!(
                dial(foreign, mobile).await.is_err(),
                "unsolicited TLS neighbor accepted"
            );
            tokio::time::sleep(Duration::from_millis(80)).await;
        }
        let quic = mobile
            .quic_endpoint()
            .context("fixture needs a QUIC listener")?;
        ensure!(
            foreign
                .connect_neighbor(Some(mobile.node_id()), Some(quic), None, SocketClass::Own)
                .await
                .is_err(),
            "unsolicited QUIC neighbor accepted"
        );
        Ok::<_, anyhow::Error>(())
    });
    denied?;
    finish_phase(mobile, own_bytes?, 0, &before).await
}

#[tokio::main(flavor = "multi_thread", worker_threads = 2)]
async fn main() -> Result<()> {
    let own_service = fixture().await?;
    let foreign_service = fixture().await?;
    let mobile = node("managed relay", RoleFlags::RELAY_NODE, None).await?;
    let own_exit = node("own exit", RoleFlags::EXIT_NODE, Some(own_service)).await?;
    let foreign_exit = node("foreign exit", RoleFlags::EXIT_NODE, Some(foreign_service)).await?;
    let foreign = node("foreign user", RoleFlags::PARTICIPANT_ONLY, None).await?;
    report(
        json!({"event": "ports", "own": own_exit.tls_tcp_addr().port(),
        "foreign_egress": foreign_exit.tls_tcp_addr().port(),
        "foreign_access": mobile.tls_tcp_addr().port(), "foreign_udp": mobile.quic_endpoint().context("missing QUIC listener")?.port()}),
    )?;
    dial(&mobile, &own_exit).await?;
    dial(&foreign, &mobile).await?;
    dial(&mobile, &foreign_exit).await?;
    let mut own = open(&mobile, &own_exit, own_service).await?;
    let mut transit = open(&foreign, &foreign_exit, foreign_service).await?;
    let span = Duration::from_secs(2);

    let before = mobile.snapshot().await;
    start_phase("wifi_before").await?;
    let (own_bytes, foreign_bytes) = tokio::try_join!(
        exchange(&mut own, 31, span),
        exchange(&mut transit, 32, span)
    )?;
    finish_phase(&mobile, own_bytes, foreign_bytes, &before).await?;

    denied_phase(
        &mobile,
        &foreign,
        &foreign_exit,
        &mut own,
        &mut transit,
        UnderlayState::cellular_metered(),
        "cellular",
    )
    .await?;
    ensure!(
        mobile.has_neighbor(own_exit.node_id()).await,
        "own neighbor closed"
    );

    mobile.set_underlay_state(UnderlayState::default()).await;
    dial(&foreign, &mobile).await?;
    dial(&mobile, &foreign_exit).await?;
    let mut recovered = open(&foreign, &foreign_exit, foreign_service).await?;
    let before = mobile.snapshot().await;
    start_phase("wifi_after").await?;
    let (own_bytes, foreign_bytes) = tokio::try_join!(
        exchange(&mut own, 35, span),
        exchange(&mut recovered, 36, span)
    )?;
    finish_phase(&mobile, own_bytes, foreign_bytes, &before).await?;

    denied_phase(
        &mobile,
        &foreign,
        &foreign_exit,
        &mut own,
        &mut recovered,
        UnderlayState {
            metered: true,
            ..UnderlayState::default()
        },
        "metered_wifi",
    )
    .await?;

    for n in [foreign, mobile, own_exit, foreign_exit] {
        n.shutdown().await;
    }
    Ok(())
}
