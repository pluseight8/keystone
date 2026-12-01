//! Run via net/platforms/linux/netns_lab.py, which supplies the two TUN descriptors.
//! The kernel application, gateway, service and underlay each get a separate network namespace.
#[cfg(target_os = "linux")]
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    use std::fs::File;
    use std::os::fd::AsFd;
    use std::time::Duration;

    use keystone_node::{
        ip_link::{drive_linux_tun, IpLink, IpPair},
        KeystoneNode, NodeConfig,
    };
    use keystone_policy::{SocketClass, UnderlayState};
    use keystone_proto::{
        identity::NodeIdentity,
        wire::{ExitPolicySummary, RoleFlags, TransportKind},
    };
    use keystone_router::PathCandidate;

    let args: Vec<_> = std::env::args().skip(1).collect();
    let lifetime = args
        .iter()
        .find_map(|s| s.strip_prefix("--lifetime="))
        .unwrap_or("120")
        .parse::<u64>()?;
    let direct = args.iter().any(|a| a == "--direct");
    let tls = args.iter().any(|a| a == "--tls");
    let nat64 = args.iter().any(|a| a == "--nat64");
    let v6_service = if nat64 {
        "2001:db8:64::c633:6402"
    } else {
        "2001:db8:2::2"
    };
    let v6 = args.iter().any(|a| a == "--v6-underlay");
    let config = |name| -> anyhow::Result<NodeConfig> {
        let mut cfg = NodeConfig::test_participant(name);
        if v6 {
            cfg.bind_quic = "[::1]:0".parse()?;
            cfg.bind_tls_tcp = "[::1]:0".parse()?;
        }
        Ok(cfg)
    };
    let client_id = NodeIdentity::generate()?;
    let gateway_id = NodeIdentity::generate()?;
    let make_binding = |peer, reverse| {
        let pairs = [("192.0.2.1", "198.51.100.2"), ("2001:db8:1::1", v6_service)]
            .into_iter()
            .map(|(a, b)| {
                let (local, remote) = if reverse { (b, a) } else { (a, b) };
                Ok(IpPair {
                    local: local.parse()?,
                    remote: remote.parse()?,
                })
            })
            .collect::<anyhow::Result<Vec<_>>>()?;
        IpLink::new(peer, pairs)
    };
    let (client_link, client_rx) = make_binding(gateway_id.node_id(), false)?;
    let (gateway_link, gateway_rx) = make_binding(client_id.node_id(), true)?;
    let mut client_cfg = config("app")?;
    client_cfg.ip_link = Some(client_link);
    let mut gateway_cfg = config("assigned-service-gateway")?;
    gateway_cfg.policy.roles = RoleFlags::EXIT_NODE;
    gateway_cfg.policy.exit_policy = Some(ExitPolicySummary {
        allowed_ports: vec![53, 8080],
        ..ExitPolicySummary::default()
    });
    gateway_cfg.ip_link = Some(gateway_link.as_exit_gateway());
    for ip in ["198.51.100.2", v6_service] {
        for port in [53, 8080] {
            gateway_cfg
                .exit_testbed_allowlist
                .push(std::net::SocketAddr::new(ip.parse()?, port));
        }
    }
    let mut relay_cfg = config("relay")?;
    relay_cfg.policy.roles = RoleFlags::RELAY_NODE;
    relay_cfg.initial_underlay = UnderlayState::default();
    let relay = KeystoneNode::start(NodeIdentity::generate()?, relay_cfg).await?;
    let client = KeystoneNode::start(client_id, client_cfg).await?;
    let gateway = KeystoneNode::start(gateway_id, gateway_cfg).await?;
    let next = if direct { &gateway } else { &relay };
    let (_, transport) = client
        .connect_neighbor(
            Some(next.node_id()),
            (!tls).then_some(next.quic_addr()),
            Some(next.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await?;
    let expected = if tls {
        TransportKind::TlsTcp
    } else {
        TransportKind::QuicDatagram
    };
    anyhow::ensure!(
        transport == expected,
        "client used {transport:?}, expected {expected:?}"
    );
    let (outbound, inbound) = if direct {
        (
            PathCandidate::direct(gateway.node_id(), transport),
            PathCandidate::direct(client.node_id(), transport),
        )
    } else {
        let (_, back_transport) = gateway
            .connect_neighbor(
                Some(relay.node_id()),
                (!tls).then_some(relay.quic_addr()),
                Some(relay.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await?;
        anyhow::ensure!(
            back_transport == expected,
            "gateway used {back_transport:?}, expected {expected:?}"
        );
        (
            PathCandidate::relayed(vec![relay.node_id()], gateway.node_id(), transport),
            PathCandidate::relayed(vec![relay.node_id()], client.node_id(), back_transport),
        )
    };
    for (a, b, path) in [
        (&client, &gateway, &outbound),
        (&gateway, &client, &inbound),
    ] {
        if !direct {
            a.ingest_announcement(relay.build_signed_announcement().await?)
                .await?;
        }
        a.ingest_announcement(b.build_signed_announcement().await?)
            .await?;
        a.add_path_candidate(path.clone()).await;
    }
    client
        .establish_e2e_session(gateway.node_id(), &outbound)
        .await?;
    client.probe_path(gateway.node_id(), &outbound).await?;
    gateway.probe_path(client.node_id(), &inbound).await?;

    let cfd = File::from(std::io::stdin().as_fd().try_clone_to_owned()?);
    let gfd = File::from(std::io::stdout().as_fd().try_clone_to_owned()?);
    eprintln!("TUN READY");
    let worker = async {
        tokio::try_join!(
            drive_linux_tun(client.clone(), cfd, client_rx),
            drive_linux_tun(gateway.clone(), gfd, gateway_rx)
        )?;
        anyhow::Ok(())
    };
    tokio::select! {
        result = worker => result?,
        _ = tokio::time::sleep(Duration::from_secs(lifetime)) => anyhow::bail!("lab lifetime exceeded"),
        result = tokio::signal::ctrl_c() => result?,
    }
    let count = relay.snapshot().await.relay_packets_forwarded;
    eprintln!("forwarded frames including setup: {count}");
    client.shutdown().await;
    gateway.shutdown().await;
    relay.shutdown().await;
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("The netns testbed requires Linux");
}
