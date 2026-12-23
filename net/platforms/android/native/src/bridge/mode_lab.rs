// SPDX-License-Identifier: Apache-2.0 OR MIT
//! Driven by session_lab.py in a private Linux network namespace.

use super::*;
use keystone_proto::wire::{ExitPolicySummary, RoleFlags};
use std::io::{BufRead, BufReader, Write};
use std::os::fd::AsFd;
use std::os::unix::net::UnixStream;

fn command(reader: &mut BufReader<UnixStream>) -> Result<String> {
    let mut line = String::new();
    reader.read_line(&mut line)?;
    ensure!(line.ends_with('\n'), "session harness closed");
    line.pop();
    Ok(line)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
#[ignore = "requires session_lab.py with an application and exit TUN"]
async fn kernel_transfer() -> Result<()> {
    let role = std::env::var("KNP_TEST_ROLE")?;
    ensure!(matches!(role.as_str(), "client" | "exit"));
    let client = role == "client";
    let load = std::env::var_os("KNP_TEST_BULK").is_some_and(|flag| flag == "1");
    let v6 = match std::env::var("KNP_TEST_FAMILY")?.as_str() {
        "4" => false,
        "6" => true,
        _ => anyhow::bail!("unknown test family"),
    };
    let mut channel = UnixStream::connect(std::env::var("KNP_TEST_CONTROL")?)?;
    channel.set_read_timeout(Some(Duration::from_secs(if load { 300 } else { 80 })))?;
    let mut reader = BufReader::new(channel.try_clone()?);
    let identity = NodeIdentity::generate()?;
    writeln!(channel, "{role} {}", identity.node_id().to_hex())?;
    let peer = NodeId::from_hex(&command(&mut reader)?)?;
    let assigned = vec!["10.77.0.2".parse()?, "fd42:77::2".parse()?];
    let mut mode = SessionMode::Normal;
    let (mut cfg, (link, packets)) = if client {
        (
            participant_config(mode),
            IpLink::internet_client(peer, assigned)?,
        )
    } else {
        let mut cfg = NodeConfig::test_participant("private exit");
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary {
            allowed_ports: if load { vec![443, 15000] } else { vec![15000] },
            ..Default::default()
        });
        cfg.exit_testbed_allowlist = if load {
            vec![
                "11.77.0.10:15000".parse()?,
                "[2001:4860:fe::10]:15000".parse()?,
                "11.77.0.10:443".parse()?,
                "[2001:4860:fe::10]:443".parse()?,
            ]
        } else {
            vec![
                "198.51.100.10:15000".parse()?,
                "[2001:db8:20::2]:15000".parse()?,
            ]
        };
        (cfg, IpLink::internet_gateway(peer, assigned)?)
    };
    cfg.ip_link = Some(link);
    if v6 {
        cfg.bind_tls_tcp = "[::1]:0".parse()?;
        cfg.bind_quic = "[::1]:0".parse()?;
    }
    ensure!(cfg.bind_tls_tcp.ip().is_loopback() && cfg.bind_quic.ip().is_loopback());
    let node = KeystoneNode::start(identity, cfg).await?;
    let descriptor = File::from(std::io::stdin().as_fd().try_clone_to_owned()?);
    let pump = tokio::spawn(drive_linux_tun(node.clone(), descriptor, packets));
    if client {
        let target: SocketAddr = command(&mut reader)?.parse()?;
        ensure!(target.ip().is_loopback() && target.is_ipv6() == v6);
        node.set_underlay_state(UnderlayState::default()).await;
        let socket = if v6 {
            TcpSocket::new_v6()?
        } else {
            TcpSocket::new_v4()?
        };
        let stream = socket.connect(target).await?;
        node.connect_neighbor_tls_stream(peer, stream, target, SocketClass::Own)
            .await?;
        node.prepare_ip_exit().await?;
        ensure!(node.ip_exit_active().await);
        writeln!(channel, "ready")?;
        // The test dials only once. A disconnect cannot heal by replacing the
        // original link between checks.
        loop {
            let line = command(&mut reader)?;
            if line == "stop" {
                break;
            }
            let update: PolicyUpdate = serde_json::from_str(&line)?;
            let interval = apply_session_policy(&node, &mut mode, update).await;
            let snapshot = node.snapshot().await;
            ensure!(node.has_neighbor(peer).await && node.ip_exit_active().await);
            ensure!(!snapshot.assist_allowed && !snapshot.exit_allowed);
            let active = active_mode(snapshot.active_profile, snapshot.low_latency_mode);
            writeln!(channel, "{active} {interval}")?;
        }
    } else {
        writeln!(channel, "{}", node.tls_tcp_addr())?;
        // Bound every wait even in multi-hour tests. The controller must
        // check in after each exchange and the original client must remain.
        loop {
            match command(&mut reader)?.as_str() {
                "stop" => break,
                "connected" => {
                    ensure!(node.has_neighbor(peer).await, "test client disconnected");
                    writeln!(channel, "connected")?;
                }
                _ => anyhow::bail!("unexpected exit control command"),
            }
        }
    }
    ensure!(
        !pump.is_finished(),
        "TUN stopped before the end of the session"
    );
    pump.abort();
    let _ = pump.await;
    node.shutdown().await;
    writeln!(channel, "stopped")?;
    Ok(())
}
