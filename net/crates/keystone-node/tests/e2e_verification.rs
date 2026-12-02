//! End-to-End Verification, Fault-Injection, Resource-Policy, and Structured Fuzzing Suite
//! for Keystone Network Protocol (KNP v1).
//!
//! Runs completely inside an isolated local testbed on loopback (`127.0.0.1` / `[::1]`)
//! without modifying any host machine routing tables or firewall rules.

use std::net::SocketAddr;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use keystone_node::tun::parse_ip_header;
use keystone_node::{start_control_server, KeystoneNode, NodeConfig};
use keystone_policy::{AssistPauseReason, ResourceProfile, SocketClass, UnderlayState};
use keystone_proto::identity::NodeIdentity;
use keystone_proto::session::E2eEnvelope;
use keystone_proto::wire::{
    ExitPolicySummary, NodeAnnouncement, RoleFlags, TransportKind, WireFrame,
};
use keystone_router::{FlowChangeAction, PathCandidate, RouteRequirement};
use keystone_transport::cert::extract_and_verify_ed25519_cert;
use tempfile::tempdir;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream, UdpSocket};

async fn spawn_tcp_echo(bind: &str) -> (SocketAddr, Arc<AtomicUsize>) {
    let listener = TcpListener::bind(bind).await.unwrap();
    let addr = listener.local_addr().unwrap();
    let hits = Arc::new(AtomicUsize::new(0));
    let hits_c = hits.clone();
    tokio::spawn(async move {
        loop {
            let Ok((mut s, _)) = listener.accept().await else {
                break;
            };
            hits_c.fetch_add(1, Ordering::Relaxed);
            tokio::spawn(async move {
                let mut buf = [0u8; 4096];
                while let Ok(n) = s.read(&mut buf).await {
                    if n == 0 {
                        break;
                    }
                    let mut out = b"SVC:".to_vec();
                    out.extend_from_slice(&buf[..n]);
                    if s.write_all(&out).await.is_err() {
                        break;
                    }
                }
            });
        }
    });
    (addr, hits)
}

async fn spawn_udp_echo(bind: &str) -> SocketAddr {
    let sock = UdpSocket::bind(bind).await.unwrap();
    let addr = sock.local_addr().unwrap();
    tokio::spawn(async move {
        let mut buf = [0u8; 4096];
        while let Ok((n, peer)) = sock.recv_from(&mut buf).await {
            let mut resp = b"UDP-OK:".to_vec();
            resp.extend_from_slice(&buf[..n]);
            let _ = sock.send_to(&resp, peer).await;
        }
    });
    addr
}

async fn spawn_mock_dns(bind: &str) -> SocketAddr {
    let sock = UdpSocket::bind(bind).await.unwrap();
    let addr = sock.local_addr().unwrap();
    tokio::spawn(async move {
        let mut buf = [0u8; 1024];
        while let Ok((n, peer)) = sock.recv_from(&mut buf).await {
            if n >= 12 {
                // Flip QR bit to make a valid DNS response header echoing query ID
                let mut resp = buf[..n].to_vec();
                resp[2] |= 0x80;
                resp[3] |= 0x80;
                let _ = sock.send_to(&resp, peer).await;
            }
        }
    });
    addr
}

#[tokio::test]
async fn controlled_discovery_measures_two_relays_and_recovers_from_remote_partition() {
    let (service, opened) = spawn_tcp_echo("127.0.0.1:0").await;
    let identities: Vec<_> = (1..=7)
        .map(|seed| NodeIdentity::from_seed([seed; 32]).unwrap())
        .collect();
    let pins: Vec<_> = identities
        .iter()
        .take(6)
        .map(NodeIdentity::node_id)
        .collect();
    let mut nodes = Vec::new();
    for (index, identity) in identities.into_iter().enumerate() {
        let mut cfg = NodeConfig::test_participant(format!("controlled-{index}"));
        cfg.router.failover_consecutive_failures = 1;
        if index < 6 {
            cfg.discovery_pins = pins
                .iter()
                .copied()
                .filter(|pin| *pin != identity.node_id())
                .collect();
        }
        match index {
            0 => cfg.policy.allowed_own_device_peers = vec![pins[5].to_hex()],
            1..=4 | 6 => cfg.policy.roles = RoleFlags::RELAY_NODE,
            5 => {
                cfg.policy.allowed_own_device_peers = vec![pins[0].to_hex()];
                cfg.policy.roles = RoleFlags::EXIT_NODE;
                cfg.policy.exit_policy = Some(ExitPolicySummary::default());
                cfg.exit_testbed_allowlist = vec![service];
            }
            _ => {}
        }
        nodes.push(KeystoneNode::start(identity, cfg).await.unwrap());
    }
    let peers = &nodes;
    let connect = |src: usize, dst: usize| async move {
        peers[src]
            .connect_neighbor(
                Some(peers[dst].node_id()),
                None,
                Some(peers[dst].tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
    };
    // Both branches end at the same pin. Connect the origin to its anchors last,
    // after their earlier announcements have already traversed the other links.
    for (from, to) in [(2, 5), (4, 5), (1, 2), (3, 4), (0, 1), (0, 3), (0, 6)] {
        connect(from, to).await;
    }
    let client = &nodes[0];
    let exit = nodes[5].node_id();
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        ..Default::default()
    };
    let peer = client.prepare_peer(exit).await.unwrap();
    assert_eq!(peer.extra_hops(), 2);
    // A prepared peer session and a signed exit claim still confer no exit selection.
    assert!(client
        .open_exit_tcp(exit, &service.ip().to_string(), service.port())
        .await
        .is_err());
    client
        .send_peer_data(exit, 7, b"peer request")
        .await
        .unwrap();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), nodes[5].recv_peer_data())
            .await
            .unwrap()
            .unwrap(),
        (client.node_id(), 7, b"peer request".to_vec())
    );
    nodes[5]
        .send_peer_data(client.node_id(), 7, b"peer reply")
        .await
        .unwrap();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), client.recv_peer_data())
            .await
            .unwrap()
            .unwrap(),
        (exit, 7, b"peer reply".to_vec())
    );
    let maintenance = || async {
        client
            .snapshot()
            .await
            .accounting
            .daily_path_maintenance
            .total()
    };
    let before = maintenance().await;
    client.prepare_exit(exit, &req).await.unwrap();
    let cold_bytes = maintenance().await - before;
    let before = maintenance().await;
    let initial = client.prepare_exit(exit, &req).await.unwrap();
    let warm_bytes = maintenance().await - before;
    eprintln!("origin path maintenance, cold {cold_bytes} bytes, warm {warm_bytes} bytes");
    assert!(warm_bytes < cold_bytes);
    assert_eq!(initial.primary.extra_hops(), 2);
    let [backup] = initial.backups.as_slice() else {
        panic!("expected one measured backup")
    };
    assert_eq!(backup.extra_hops(), 2);
    assert_ne!(initial.primary.first_hop(), backup.first_hop());
    assert!(!client.has_neighbor(exit).await);
    assert_eq!(
        nodes[6]
            .snapshot()
            .await
            .accounting
            .daily_path_maintenance
            .total(),
        0
    );

    let mut stream = client
        .open_exit_tcp(exit, &service.ip().to_string(), service.port())
        .await
        .unwrap();
    stream.write(b"original").await.unwrap();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), stream.read())
            .await
            .unwrap()
            .unwrap()
            .unwrap(),
        b"SVC:original"
    );

    let primary_leaf = nodes
        .iter()
        .position(|node| node.node_id() == initial.primary.hops[1])
        .unwrap();
    let backup_leaf = nodes
        .iter()
        .position(|node| node.node_id() == backup.hops[1])
        .unwrap();
    nodes[primary_leaf].disconnect_neighbor(exit).await;
    let replacement = client.prepare_exit(exit, &req).await.unwrap();
    assert_eq!(&replacement.primary, backup);
    assert_eq!(replacement.flow_action, FlowChangeAction::KeepFlowsAlive);
    stream.write(b"relay switch").await.unwrap();
    assert_eq!(
        tokio::time::timeout(Duration::from_secs(2), stream.read())
            .await
            .unwrap()
            .unwrap()
            .unwrap(),
        b"SVC:relay switch"
    );
    assert_eq!(opened.load(Ordering::Relaxed), 1);

    nodes[backup_leaf].disconnect_neighbor(exit).await;
    assert!(client.prepare_exit(exit, &req).await.is_err());
    assert!(client
        .open_exit_tcp(exit, &service.ip().to_string(), service.port())
        .await
        .is_err());
    assert_eq!(opened.load(Ordering::Relaxed), 1);

    connect(primary_leaf, 5).await;
    let restored = client.prepare_exit(exit, &req).await.unwrap();
    assert_eq!(restored.primary, initial.primary);
    for node in &nodes {
        node.shutdown().await;
    }
}

#[tokio::test]
async fn e2e_multi_hop_tcp_udp_dns_ipv6_and_blind_relay_proof() {
    let (tcp_v4_addr, tcp_hits) = spawn_tcp_echo("127.0.0.1:0").await;
    let udp_v4_addr = spawn_udp_echo("127.0.0.1:0").await;
    let dns_addr = spawn_mock_dns("127.0.0.1:0").await;
    let tcp_v6_res = TcpListener::bind("[::1]:0").await;
    let tcp_v6_addr = match tcp_v6_res {
        Ok(l) => {
            let a = l.local_addr().unwrap();
            tokio::spawn(async move {
                loop {
                    let Ok((mut s, _)) = l.accept().await else {
                        break;
                    };
                    tokio::spawn(async move {
                        let mut b = [0u8; 1024];
                        if let Ok(n) = s.read(&mut b).await {
                            let _ = s.write_all(&[b"V6:", &b[..n]].concat()).await;
                        }
                    });
                }
            });
            Some(a)
        }
        Err(_) => None, // Host without IPv6 loopback
    };

    let mut allowlist = vec![tcp_v4_addr, udp_v4_addr, dns_addr];
    if let Some(a6) = tcp_v6_addr {
        allowlist.push(a6);
    }

    let mut exit_cfg = NodeConfig::test_participant("exit-1");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = allowlist;
    exit_cfg.exit_dns_upstream = Some(dns_addr);
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE1; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let mut r1_cfg = NodeConfig::test_participant("relay-1");
    r1_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay1 = KeystoneNode::start(NodeIdentity::from_seed([0xA1; 32]).unwrap(), r1_cfg)
        .await
        .unwrap();

    let client = KeystoneNode::start(
        NodeIdentity::from_seed([0xC1; 32]).unwrap(),
        NodeConfig::test_participant("client-1"),
    )
    .await
    .unwrap();

    // Topology: Client <-> Relay-1 <-> Exit (NO direct Client <-> Exit link!)
    let (_, exit_transport) = relay1
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let (_, client_transport) = client
        .connect_neighbor(
            Some(relay1.node_id()),
            relay1.quic_endpoint(),
            Some(relay1.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();

    client
        .ingest_announcement(relay1.build_signed_announcement().await.unwrap())
        .await
        .unwrap();
    client
        .ingest_announcement(exit_node.build_signed_announcement().await.unwrap())
        .await
        .unwrap();

    let path1 = PathCandidate::relayed(
        vec![relay1.node_id()],
        exit_node.node_id(),
        client_transport,
    );
    client.add_path_candidate(path1.clone()).await;
    client
        .establish_e2e_session(exit_node.node_id(), &path1)
        .await
        .unwrap();
    let rtt = client
        .probe_path(exit_node.node_id(), &path1)
        .await
        .unwrap();
    assert!(rtt >= 0.0 && rtt < 500.0);

    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        require_udp: true,
        require_dns: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    client
        .select_and_activate_exit(exit_node.node_id(), &req)
        .await
        .unwrap();

    // 1. TCP over multi-hop E2E tunnel
    let secret_msg = b"SUPER-SECRET-PAYLOAD-98765";
    let mut stream = client
        .open_exit_tcp(
            exit_node.node_id(),
            &tcp_v4_addr.ip().to_string(),
            tcp_v4_addr.port(),
        )
        .await
        .unwrap();
    let reverse = PathCandidate::relayed(vec![relay1.node_id()], client.node_id(), exit_transport);
    for (node, peer, path) in [
        (&client, exit_node.node_id(), &path1),
        (&exit_node, client.node_id(), &reverse),
    ] {
        let refusal = node.establish_e2e_session(peer, path).await.unwrap_err();
        assert!(refusal.to_string().contains("active TCP stream"));
    }
    stream.write(secret_msg).await.unwrap();
    let resp = stream.read().await.unwrap().unwrap();
    assert_eq!(resp, b"SVC:SUPER-SECRET-PAYLOAD-98765");
    stream.close().await.unwrap();
    assert_eq!(tcp_hits.load(Ordering::Relaxed), 1);

    // 2. UDP datagram over multi-hop E2E tunnel
    let udp_reply = client
        .send_exit_udp(
            exit_node.node_id(),
            &udp_v4_addr.ip().to_string(),
            udp_v4_addr.port(),
            b"ping-udp",
        )
        .await
        .unwrap();
    assert_eq!(udp_reply, b"UDP-OK:ping-udp");

    // 3. DNS query over multi-hop E2E tunnel (no local ISP DNS leak)
    let fake_dns_query = vec![
        0x12, 0x34, 0x01, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x07, b'e', b'x',
        b'a', b'm', b'p', b'l', b'e', 0x00, 0x00, 0x01, 0x00, 0x01,
    ];
    let dns_resp = client
        .send_exit_dns(exit_node.node_id(), &fake_dns_query)
        .await
        .unwrap();
    assert_eq!(&dns_resp[..2], &[0x12, 0x34]);
    assert_ne!(dns_resp[2] & 0x80, 0, "QR response bit must be set");

    // 4. IPv6 target through Exit (if host supports ::1)
    if let Some(a6) = tcp_v6_addr {
        let mut s6 = client
            .open_exit_tcp(exit_node.node_id(), &a6.ip().to_string(), a6.port())
            .await
            .unwrap();
        s6.write(b"hello-v6").await.unwrap();
        let r6 = s6.read().await.unwrap().unwrap();
        assert_eq!(r6, b"V6:hello-v6");
        s6.close().await.unwrap();
    }

    // 5. Blind-relay proof: Relay-1 forwarded packets AND never saw plaintext secret!
    let r1_snap = relay1.snapshot().await;
    assert!(
        r1_snap.relay_packets_forwarded >= 6,
        "relay1 must have forwarded packets"
    );
    let secret_hex = hex::encode(secret_msg);
    let samples = relay1.relay_audit_samples().await;
    assert!(!samples.is_empty());
    for s in &samples {
        assert!(
            !s.ciphertext_preview_hex.contains(&secret_hex[..16]),
            "relay must NEVER observe plaintext"
        );
    }

    client.shutdown().await;
    relay1.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn e2e_failover_on_relay_death_and_sabotaging_relay() {
    let (svc_addr, service_hits) = spawn_tcp_echo("127.0.0.1:0").await;

    let mut exit_cfg = NodeConfig::test_participant("exit");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = vec![svc_addr];
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE2; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let mut r1_cfg = NodeConfig::test_participant("relay-1");
    r1_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay1 = KeystoneNode::start(NodeIdentity::from_seed([0xA3; 32]).unwrap(), r1_cfg)
        .await
        .unwrap();

    let mut r2_cfg = NodeConfig::test_participant("relay-2");
    r2_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay2 = KeystoneNode::start(NodeIdentity::from_seed([0xA4; 32]).unwrap(), r2_cfg)
        .await
        .unwrap();
    relay2
        .faults()
        .added_latency_ms
        .store(20, Ordering::Relaxed);

    let mut client_cfg = NodeConfig::test_participant("client");
    client_cfg.router.switch_cooldown_ms = 0; // allow immediate optimization test
    let client = KeystoneNode::start(NodeIdentity::from_seed([0xC2; 32]).unwrap(), client_cfg)
        .await
        .unwrap();

    for r in [&relay1, &relay2] {
        r.connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
        client
            .connect_neighbor(
                Some(r.node_id()),
                r.quic_endpoint(),
                Some(r.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
    }
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    let d1 = client
        .prepare_exit(exit_node.node_id(), &req)
        .await
        .unwrap();
    assert_eq!(
        d1.primary.first_hop(),
        Some(relay1.node_id()),
        "lower-RTT relay should be primary"
    );

    relay1.faults().blackout.store(true, Ordering::Relaxed);
    // Only the node's background supervisor probes and re-selects while the application waits.
    tokio::time::timeout(Duration::from_secs(12), async {
        loop {
            let recent = client.snapshot().await.route_history;
            if recent
                .iter()
                .filter(|e| e.event_kind == "PATH_SWITCH")
                .count()
                >= 2
            {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("automatic failover to verified standby");
    assert!(d1
        .backups
        .iter()
        .any(|p| p.first_hop() == Some(relay2.node_id())));

    // Same E2E session works seamlessly over relay-2!
    let mut s = client
        .open_exit_tcp(
            exit_node.node_id(),
            &svc_addr.ip().to_string(),
            svc_addr.port(),
        )
        .await
        .unwrap();
    s.write(b"survived-relay-sabotage").await.unwrap();
    assert_eq!(
        s.read().await.unwrap().unwrap(),
        b"SVC:survived-relay-sabotage"
    );
    s.close().await.unwrap();

    // Now kill relay-2 as well -> total partition must fail closed (never leak direct!)
    relay2.shutdown().await;
    tokio::time::sleep(Duration::from_millis(50)).await;
    assert!(
        client
            .open_exit_tcp(
                exit_node.node_id(),
                &svc_addr.ip().to_string(),
                svc_addr.port()
            )
            .await
            .is_err(),
        "total network partition must fail closed without leaking direct"
    );

    assert_eq!(service_hits.load(Ordering::Relaxed), 1);
    client.shutdown().await;
    relay1.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn e2e_udp_blocked_automatic_tls_tcp_fallback() {
    let (svc_addr, _) = spawn_tcp_echo("127.0.0.1:0").await;

    let mut exit_cfg = NodeConfig::test_participant("exit-tls");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = vec![svc_addr];
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE3; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let mut r1_cfg = NodeConfig::test_participant("relay-tls");
    r1_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay1 = KeystoneNode::start(NodeIdentity::from_seed([0xA5; 32]).unwrap(), r1_cfg)
        .await
        .unwrap();

    let client = KeystoneNode::start(
        NodeIdentity::from_seed([0xC3; 32]).unwrap(),
        NodeConfig::test_participant("client-tls"),
    )
    .await
    .unwrap();
    // Simulate ISP blocking all UDP/QUIC packets on client!
    client.faults().block_udp.store(true, Ordering::Relaxed);

    relay1
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();

    let (_, chosen_transport) = client
        .connect_neighbor(
            Some(relay1.node_id()),
            relay1.quic_endpoint(),
            Some(relay1.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    assert_eq!(
        chosen_transport,
        TransportKind::TlsTcp,
        "UDP block must trigger encrypted TLS 1.3 over TCP fallback"
    );

    client
        .ingest_announcement(relay1.build_signed_announcement().await.unwrap())
        .await
        .unwrap();
    client
        .ingest_announcement(exit_node.build_signed_announcement().await.unwrap())
        .await
        .unwrap();

    let path = PathCandidate::relayed(
        vec![relay1.node_id()],
        exit_node.node_id(),
        TransportKind::TlsTcp,
    );
    client.add_path_candidate(path.clone()).await;
    client
        .establish_e2e_session(exit_node.node_id(), &path)
        .await
        .unwrap();
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: false,
        ..Default::default()
    };
    client
        .select_and_activate_exit(exit_node.node_id(), &req)
        .await
        .unwrap();

    let mut s = client
        .open_exit_tcp(
            exit_node.node_id(),
            &svc_addr.ip().to_string(),
            svc_addr.port(),
        )
        .await
        .unwrap();
    s.write(b"over-tls-tcp-fallback").await.unwrap();
    assert_eq!(
        s.read().await.unwrap().unwrap(),
        b"SVC:over-tls-tcp-fallback"
    );
    s.close().await.unwrap();

    client.shutdown().await;
    relay1.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn e2e_wifi_to_cellular_to_wifi_and_metered_transit_firewall() {
    let (svc_addr, _) = spawn_tcp_echo("127.0.0.1:0").await;

    let mut exit_cfg = NodeConfig::test_participant("exit-m");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = vec![svc_addr];
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE4; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let mut r_cfg = NodeConfig::test_participant("mobile-relay");
    let client_identity = NodeIdentity::from_seed([0xC4; 32]).unwrap();
    r_cfg
        .policy
        .allowed_own_device_peers
        .push(client_identity.node_id().to_hex());
    r_cfg.policy.roles = RoleFlags::RELAY_NODE;
    r_cfg.policy.preferred_profile = ResourceProfile::MaxAssist;
    r_cfg.policy.daily_transit_quota_bytes = None;
    r_cfg.policy.monthly_transit_quota_bytes = None;
    let relay = KeystoneNode::start(NodeIdentity::from_seed([0xA6; 32]).unwrap(), r_cfg)
        .await
        .unwrap();

    let client = KeystoneNode::start(client_identity, NodeConfig::test_participant("client-m"))
        .await
        .unwrap();

    relay
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Transit,
        )
        .await
        .unwrap();
    let (_, client_transport) = client
        .connect_neighbor(
            Some(relay.node_id()),
            relay.quic_endpoint(),
            Some(relay.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();

    client
        .ingest_announcement(relay.build_signed_announcement().await.unwrap())
        .await
        .unwrap();
    client
        .ingest_announcement(exit_node.build_signed_announcement().await.unwrap())
        .await
        .unwrap();

    let path = PathCandidate::relayed(vec![relay.node_id()], exit_node.node_id(), client_transport);
    client.add_path_candidate(path.clone()).await;
    client
        .establish_e2e_session(exit_node.node_id(), &path)
        .await
        .unwrap();
    assert!(client.probe_path(exit_node.node_id(), &path).await.is_ok());

    // Transition 1: Wi-Fi -> Cellular (metered)!
    relay
        .set_underlay_state(UnderlayState::cellular_metered())
        .await;
    let snap_cell = relay.snapshot().await;
    assert_eq!(snap_cell.active_profile, ResourceProfile::Economy);
    assert!(!snap_cell.assist_allowed);
    assert_eq!(
        snap_cell.assist_pause_reason,
        Some(AssistPauseReason::MeteredOrCellularLink)
    );
    assert_eq!(
        snap_cell.neighbors.len(),
        0,
        "all Transit sockets MUST be torn down on Wi-Fi -> Cellular transition"
    );
    // Attempting to send transit through relay now MUST fail and NEVER charge metered bytes!
    assert!(client.probe_path(exit_node.node_id(), &path).await.is_err());
    assert_eq!(relay.snapshot().await.accounting.metered_transit_bytes, 0);

    // Both endpoints can establish new own-device TLS links while the relay is on
    // cellular. Even with both links live, a forwarded session packet must be denied.
    relay
        .connect_neighbor(
            Some(exit_node.node_id()),
            None,
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    client
        .connect_neighbor(
            Some(relay.node_id()),
            None,
            Some(relay.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let replacement = PathCandidate::relayed(
        vec![relay.node_id()],
        exit_node.node_id(),
        TransportKind::TlsTcp,
    );
    let before = relay.snapshot().await;
    assert!(client
        .probe_path(exit_node.node_id(), &replacement)
        .await
        .is_err());
    let after = relay.snapshot().await;
    assert_eq!(after.neighbors.len(), 2);
    assert!(after.relay_packets_blocked_policy > before.relay_packets_blocked_policy);
    assert_eq!(
        after.relay_packets_forwarded,
        before.relay_packets_forwarded
    );
    assert_eq!(after.accounting.metered_transit_bytes, 0);

    // Transition 2: Cellular -> Metered Wi-Fi Hotspot (still forbidden!)
    relay
        .set_underlay_state(UnderlayState::metered_wifi_hotspot())
        .await;
    assert!(!relay.snapshot().await.assist_allowed);
    assert_eq!(
        relay.snapshot().await.assist_pause_reason,
        Some(AssistPauseReason::TetheredHotspot)
    );

    // Transition 3: Back to unmetered Wi-Fi -> assist resumes cleanly!
    relay.set_underlay_state(UnderlayState::default()).await;
    assert!(relay.snapshot().await.assist_allowed);

    client.shutdown().await;
    relay.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn e2e_quota_exhaustion_persists_across_restart() {
    let dir = tempdir().unwrap();
    let ledger_path = dir.path().join("relay-ledger.json");

    let mut exit_cfg = NodeConfig::test_participant("exit-q");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE5; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let make_relay_cfg = || {
        let mut cfg = NodeConfig::test_participant("relay-q");
        cfg.policy.roles = RoleFlags::RELAY_NODE;
        cfg.policy.daily_transit_quota_bytes = Some(1); // One inbound frame exhausts the quota before a send can be admitted.
        cfg.ledger_path = Some(ledger_path.clone());
        cfg
    };

    let relay = KeystoneNode::start(
        NodeIdentity::from_seed([0xA7; 32]).unwrap(),
        make_relay_cfg(),
    )
    .await
    .unwrap();
    let client = KeystoneNode::start(
        NodeIdentity::from_seed([0xC5; 32]).unwrap(),
        NodeConfig::test_participant("client-q"),
    )
    .await
    .unwrap();

    relay
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let (_, client_transport) = client
        .connect_neighbor(
            Some(relay.node_id()),
            relay.quic_endpoint(),
            Some(relay.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let path = PathCandidate::relayed(vec![relay.node_id()], exit_node.node_id(), client_transport);
    client.add_path_candidate(path.clone()).await;
    // The handshake reaches the relay, but its outbound reservation exceeds the limit.
    let _ = client
        .establish_e2e_session(exit_node.node_id(), &path)
        .await;
    let _ = client.probe_path(exit_node.node_id(), &path).await;

    let snap_before = relay.snapshot().await;
    assert!(!snap_before.assist_allowed);
    assert_eq!(
        snap_before.assist_pause_reason,
        Some(AssistPauseReason::DailyQuotaReached)
    );
    relay.shutdown().await;

    // Restart relay from disk -> quota limit MUST still be enforced!
    let restarted = KeystoneNode::start(
        NodeIdentity::from_seed([0xA7; 32]).unwrap(),
        make_relay_cfg(),
    )
    .await
    .unwrap();
    let snap_after = restarted.snapshot().await;
    assert!(!snap_after.assist_allowed);
    assert_eq!(
        snap_after.assist_pause_reason,
        Some(AssistPauseReason::DailyQuotaReached)
    );
    assert_eq!(snap_before.relay_packets_forwarded, 0);
    assert_eq!(snap_before.accounting.daily_transit.tx_bytes, 0);
    assert!(snap_before.accounting.daily_transit.rx_bytes > 1);
    assert_eq!(
        snap_after.accounting.daily_transit,
        snap_before.accounting.daily_transit
    );

    client.shutdown().await;
    restarted.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn e2e_honest_exit_switch_resets_tcp_and_egress_guard_blocks_lan() {
    let (svc_addr, _) = spawn_tcp_echo("127.0.0.1:0").await;

    let make_exit = |seed: u8, name: &str| {
        let mut cfg = NodeConfig::test_participant(name);
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary::default());
        cfg.exit_testbed_allowlist = vec![svc_addr];
        (NodeIdentity::from_seed([seed; 32]).unwrap(), cfg)
    };
    let (e1_id, e1_cfg) = make_exit(0xE6, "exit-1");
    let (e2_id, e2_cfg) = make_exit(0xE7, "exit-2");
    let exit1 = KeystoneNode::start(e1_id, e1_cfg).await.unwrap();
    let exit2 = KeystoneNode::start(e2_id, e2_cfg).await.unwrap();

    let client = KeystoneNode::start(
        NodeIdentity::from_seed([0xC6; 32]).unwrap(),
        NodeConfig::test_participant("client-exit-sw"),
    )
    .await
    .unwrap();

    for e in [&exit1, &exit2] {
        let (_, client_transport) = client
            .connect_neighbor(
                Some(e.node_id()),
                e.quic_endpoint(),
                Some(e.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
        client
            .ingest_announcement(e.build_signed_announcement().await.unwrap())
            .await
            .unwrap();
        let p = PathCandidate::direct(e.node_id(), client_transport);
        client.add_path_candidate(p.clone()).await;
        client.establish_e2e_session(e.node_id(), &p).await.unwrap();
    }

    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    client
        .select_and_activate_exit(exit1.node_id(), &req)
        .await
        .unwrap();

    // Verify EgressGuard denies private/LAN/loopback/metadata/NAT64-private targets!
    for (host, port) in [
        ("127.0.0.1", 22),
        ("192.168.1.1", 80),
        ("169.254.169.254", 80),
        ("::1", 443),
        ("64:ff9b::127.0.0.1", 80),
    ] {
        assert!(
            client
                .open_exit_tcp(exit1.node_id(), host, port)
                .await
                .is_err(),
            "exit must isolate private destination {host}:{port}"
        );
    }
    assert!(exit1.snapshot().await.exit_flows_denied_egress >= 5);

    // Verify PeerData ACL: unauthorized client cannot access exit1's local home service
    assert!(client
        .send_peer_data(exit1.node_id(), 1, b"unauthorized-probe")
        .await
        .is_ok());
    tokio::time::sleep(Duration::from_millis(30)).await;
    // exit1's peer inbox must remain empty because client is NOT in allowed_own_device_peers!
    assert!(
        tokio::time::timeout(Duration::from_millis(40), exit1.recv_peer_data())
            .await
            .is_err()
    );

    // Open active TCP stream on Exit-1, then switch to Exit-2 -> honest reset!
    let mut s1 = client
        .open_exit_tcp(exit1.node_id(), &svc_addr.ip().to_string(), svc_addr.port())
        .await
        .unwrap();
    let d2 = client
        .select_and_activate_exit(exit2.node_id(), &req)
        .await
        .unwrap();
    assert!(matches!(
        d2.flow_action,
        FlowChangeAction::ResetActiveTcpFlows { .. }
    ));
    // Old flow MUST report an honest error rather than pretending TCP survived exit change
    assert!(s1.read().await.is_err());

    // New flow on Exit-2 works cleanly!
    let mut s2 = client
        .open_exit_tcp(exit2.node_id(), &svc_addr.ip().to_string(), svc_addr.port())
        .await
        .unwrap();
    s2.write(b"fresh-flow-on-exit2").await.unwrap();
    assert_eq!(
        s2.read().await.unwrap().unwrap(),
        b"SVC:fresh-flow-on-exit2"
    );
    s2.close().await.unwrap();

    client.shutdown().await;
    exit1.shutdown().await;
    exit2.shutdown().await;
}

#[tokio::test]
async fn e2e_control_api_auth_and_latency_under_load_measurement() {
    let (svc_addr, _) = spawn_tcp_echo("127.0.0.1:0").await;

    let mut exit_cfg = NodeConfig::test_participant("exit-perf");
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_cfg.exit_testbed_allowlist = vec![svc_addr];
    let exit_node = KeystoneNode::start(NodeIdentity::from_seed([0xE8; 32]).unwrap(), exit_cfg)
        .await
        .unwrap();

    let mut r_cfg = NodeConfig::test_participant("relay-perf");
    r_cfg.policy.roles = RoleFlags::RELAY_NODE;
    let relay = KeystoneNode::start(NodeIdentity::from_seed([0xA8; 32]).unwrap(), r_cfg)
        .await
        .unwrap();

    let client = KeystoneNode::start(
        NodeIdentity::from_seed([0xC8; 32]).unwrap(),
        NodeConfig::test_participant("client-perf"),
    )
    .await
    .unwrap();

    relay
        .connect_neighbor(
            Some(exit_node.node_id()),
            exit_node.quic_endpoint(),
            Some(exit_node.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let (_, client_transport) = client
        .connect_neighbor(
            Some(relay.node_id()),
            relay.quic_endpoint(),
            Some(relay.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    client
        .ingest_announcement(relay.build_signed_announcement().await.unwrap())
        .await
        .unwrap();
    client
        .ingest_announcement(exit_node.build_signed_announcement().await.unwrap())
        .await
        .unwrap();

    let path = PathCandidate::relayed(vec![relay.node_id()], exit_node.node_id(), client_transport);
    client.add_path_candidate(path.clone()).await;
    client
        .establish_e2e_session(exit_node.node_id(), &path)
        .await
        .unwrap();
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: true,
        ..Default::default()
    };
    client
        .select_and_activate_exit(exit_node.node_id(), &req)
        .await
        .unwrap();

    // Launch concurrent bulk stream while measuring 25 interactive E2E probes!
    let client_bulk = client.clone();
    let exit_id = exit_node.node_id();
    let bulk_task = tokio::spawn(async move {
        let mut s = client_bulk
            .open_exit_tcp(exit_id, &svc_addr.ip().to_string(), svc_addr.port())
            .await
            .unwrap();
        let chunk = vec![0x5Au8; 4096];
        for _ in 0..20 {
            s.write(&chunk).await.unwrap();
            let _ = s.read().await.unwrap();
        }
        s.close().await.unwrap();
    });

    let started = Instant::now();
    let mut probe_ok = 0usize;
    let mut probe_lost = 0usize;
    for _ in 0..25 {
        match client.probe_path(exit_node.node_id(), &path).await {
            Ok(_) => probe_ok += 1,
            Err(_) => probe_lost += 1,
        }
    }
    bulk_task.await.unwrap();
    let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;

    let snap = client.snapshot().await;
    let rtt = snap.active_exit_rtt.expect("must have percentile stats");
    println!(
        "ISOLATED_LOOPBACK_LOAD_BENCH: ok={}/25 lost={} samples={} min={:.2}ms p50={:.2}ms p95={:.2}ms p99={:.2}ms jitter={:.2}ms total_elapsed={:.1}ms",
        probe_ok, probe_lost, rtt.count, rtt.min_ms, rtt.p50_ms, rtt.p95_ms, rtt.p99_ms, rtt.jitter_ms, elapsed_ms
    );
    assert!(
        probe_ok >= 20,
        "expected >=20/25 interactive probes to succeed under load (got {probe_ok})"
    );

    // Verify local control server rejects unauthenticated request and serves authenticated snapshot
    let ctrl = start_control_server(client.clone(), 0).await.unwrap();
    let mut unauth = TcpStream::connect(ctrl.addr).await.unwrap();
    unauth
        .write_all(
            format!(
                "GET /api/status HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n",
                ctrl.addr
            )
            .as_bytes(),
        )
        .await
        .unwrap();
    let mut unauth_resp = String::new();
    unauth.read_to_string(&mut unauth_resp).await.unwrap();
    assert!(
        unauth_resp.starts_with("HTTP/1.1 401"),
        "control API must reject unauthenticated requests: {unauth_resp}"
    );

    let mut auth = TcpStream::connect(ctrl.addr).await.unwrap();
    let req_str = format!(
        "GET /api/status HTTP/1.1\r\nHost: {}\r\nAuthorization: Bearer {}\r\nConnection: close\r\n\r\n",
        ctrl.addr, ctrl.bearer_token
    );
    auth.write_all(req_str.as_bytes()).await.unwrap();
    let mut auth_resp = String::new();
    auth.read_to_string(&mut auth_resp).await.unwrap();
    assert!(auth_resp.starts_with("HTTP/1.1 200"));
    assert!(auth_resp.contains("E2E ChaCha20-Poly1305"));

    ctrl.shutdown();
    client.shutdown().await;
    relay.shutdown().await;
    exit_node.shutdown().await;
}

#[tokio::test]
async fn replacing_first_hop_invalidates_old_path_and_preserves_transport_policy() {
    let (service, hits) = spawn_tcp_echo("127.0.0.1:0").await;
    let mut cfg = NodeConfig::test_participant("exit");
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    cfg.exit_testbed_allowlist = vec![service];
    let exit = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    let mut cfg = NodeConfig::test_participant("client");
    cfg.initial_underlay = UnderlayState::unknown(); // No background probe in this short test.
    let client = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    let peer = exit.node_id();
    let destination = service.ip().to_string();
    let tls = PathCandidate::direct(peer, TransportKind::TlsTcp);
    let quic = PathCandidate::direct(peer, TransportKind::QuicDatagram);
    let tls_only = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        allow_udp_transport: false,
        ..Default::default()
    };

    client
        .connect_neighbor(
            Some(peer),
            None,
            Some(exit.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    assert_eq!(
        client.prepare_exit(peer, &tls_only).await.unwrap().primary,
        tls
    );
    client
        .connect_neighbor(
            Some(peer),
            None,
            Some(exit.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    assert!(client
        .open_exit_tcp(peer, &destination, service.port())
        .await
        .is_err());
    assert!(client
        .select_and_activate_exit(peer, &tls_only)
        .await
        .is_err());
    assert!(!client.add_path_candidate(quic.clone()).await);
    assert!(client.probe_path(peer, &quic).await.is_err());
    client.probe_path(peer, &tls).await.unwrap();
    assert_eq!(
        client
            .select_and_activate_exit(peer, &tls_only)
            .await
            .unwrap()
            .primary,
        tls
    );

    if let Some(udp) = exit.quic_endpoint() {
        let (_, chosen) = client
            .connect_neighbor(Some(peer), Some(udp), None, SocketClass::Own)
            .await
            .unwrap();
        assert_eq!(chosen, TransportKind::QuicDatagram);
        assert!(client
            .open_exit_tcp(peer, &destination, service.port())
            .await
            .is_err());
        assert!(!client.add_path_candidate(tls.clone()).await);
        assert!(client.probe_path(peer, &tls).await.is_err());
        client.probe_path(peer, &quic).await.unwrap();
        assert!(client
            .select_and_activate_exit(peer, &tls_only)
            .await
            .is_err());
        let approved = RouteRequirement {
            allow_udp_transport: true,
            ..tls_only
        };
        assert_eq!(
            client
                .select_and_activate_exit(peer, &approved)
                .await
                .unwrap()
                .primary,
            quic
        );
    }
    assert_eq!(hits.load(Ordering::Relaxed), 0);
    let mut stream = client
        .open_exit_tcp(peer, &destination, service.port())
        .await
        .unwrap();
    stream.write(b"validated replacement").await.unwrap();
    assert_eq!(
        stream.read().await.unwrap().unwrap(),
        b"SVC:validated replacement"
    );
    assert_eq!(hits.load(Ordering::Relaxed), 1);
    stream.close().await.unwrap();
    client.shutdown().await;
    exit.shutdown().await;
}

#[tokio::test]
async fn background_recovery_preserves_a_failed_stricter_exit_selection() {
    let (service, hits) = spawn_tcp_echo("127.0.0.1:0").await;
    let mut cfg = NodeConfig::test_participant("exit-without-nat64");
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    cfg.policy.exit_policy = Some(ExitPolicySummary {
        allow_nat64: false,
        ..Default::default()
    });
    cfg.exit_testbed_allowlist = vec![service];
    let exit = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    let client = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("client"),
    )
    .await
    .unwrap();
    let peer = exit.node_id();
    client
        .connect_neighbor(
            Some(peer),
            None,
            Some(exit.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let basic = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        ..Default::default()
    };
    client.prepare_exit(peer, &basic).await.unwrap();
    let stricter = RouteRequirement {
        require_nat64: true,
        ..basic.clone()
    };
    assert!(client
        .select_and_activate_exit(peer, &stricter)
        .await
        .is_err());
    // Let the real Normal-profile two-second monitor run with its previously measured route.
    tokio::time::sleep(Duration::from_millis(2500)).await;
    assert!(client
        .open_exit_tcp(peer, &service.ip().to_string(), service.port())
        .await
        .is_err());
    assert_eq!(hits.load(Ordering::Relaxed), 0);
    client.select_and_activate_exit(peer, &basic).await.unwrap();
    let mut stream = client
        .open_exit_tcp(peer, &service.ip().to_string(), service.port())
        .await
        .unwrap();
    stream.write(b"operator-approved").await.unwrap();
    assert_eq!(
        stream.read().await.unwrap().unwrap(),
        b"SVC:operator-approved"
    );
    stream.close().await.unwrap();
    client.shutdown().await;
    exit.shutdown().await;
}

#[tokio::test]
async fn concurrent_contacts_respect_cap_and_keep_existing_peer() {
    let mut config = NodeConfig::test_participant("two-neighbor-hub");
    config.router.max_neighbors = 2;
    let hub = KeystoneNode::start(NodeIdentity::generate().unwrap(), config)
        .await
        .unwrap();
    let anchor = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("anchor"),
    )
    .await
    .unwrap();
    let (_, transport) = anchor
        .connect_neighbor(
            Some(hub.node_id()),
            None,
            Some(hub.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let path = PathCandidate::direct(hub.node_id(), transport);
    anchor
        .establish_e2e_session(hub.node_id(), &path)
        .await
        .unwrap();

    let mut peers = Vec::new();
    for _ in 0..6 {
        peers.push(
            KeystoneNode::start(
                NodeIdentity::generate().unwrap(),
                NodeConfig::test_participant("contact"),
            )
            .await
            .unwrap(),
        );
    }
    let barrier = Arc::new(tokio::sync::Barrier::new(peers.len()));
    let mut attempts = tokio::task::JoinSet::new();
    for peer in &peers {
        let peer = peer.clone();
        let barrier = barrier.clone();
        let hub = hub.clone();
        attempts.spawn(async move {
            barrier.wait().await;
            let _ = peer
                .connect_neighbor(
                    Some(hub.node_id()),
                    None,
                    Some(hub.tls_tcp_addr()),
                    SocketClass::Own,
                )
                .await;
        });
    }
    tokio::time::timeout(Duration::from_secs(8), async {
        while let Some(done) = attempts.join_next().await {
            done.unwrap();
        }
        loop {
            let neighbors = hub.snapshot().await.neighbors;
            assert!(neighbors.len() <= 2);
            if neighbors.len() == 2 {
                assert!(neighbors.contains(&anchor.node_id().to_hex()));
                assert_eq!(
                    peers
                        .iter()
                        .filter(|p| neighbors.contains(&p.node_id().to_hex()))
                        .count(),
                    1
                );
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("admission completed");
    anchor
        .probe_path(hub.node_id(), &path)
        .await
        .expect("established session remains reachable at capacity");
    for peer in peers {
        peer.shutdown().await;
    }
    anchor.shutdown().await;
    hub.shutdown().await;
}

#[tokio::test]
async fn bootstrap_source_loss_and_restart_deliver_through_remaining_pinned_contact() {
    use keystone_node::node::StaticContact;
    use keystone_proto::identity::NodeId;

    async fn wait_for_neighbors(node: &KeystoneNode, count: usize) {
        tokio::time::timeout(Duration::from_secs(5), async {
            while node.snapshot().await.neighbors.len() != count {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("pinned neighbors connected");
    }

    async fn round_trip(client: &KeystoneNode, target: NodeId, service: SocketAddr, value: &[u8]) {
        let mut flow = client
            .open_exit_tcp(target, &service.ip().to_string(), service.port())
            .await
            .unwrap();
        flow.write(value).await.unwrap();
        let reply = tokio::time::timeout(Duration::from_secs(4), flow.read())
            .await
            .unwrap()
            .unwrap()
            .unwrap();
        assert_eq!(reply, [b"SVC:".as_slice(), value].concat());
        flow.close().await.unwrap();
    }

    let (service, hits) = spawn_tcp_echo("127.0.0.1:0").await;
    let mut exit_config = NodeConfig::test_participant("controlled-exit");
    exit_config.policy.roles = RoleFlags::EXIT_NODE;
    exit_config.policy.exit_policy = Some(ExitPolicySummary::default());
    exit_config.exit_testbed_allowlist = vec![service];
    let exit = KeystoneNode::start(NodeIdentity::generate().unwrap(), exit_config)
        .await
        .unwrap();

    let mut relay_config = NodeConfig::test_participant("bootstrap-relay");
    relay_config.policy.roles = RoleFlags::RELAY_NODE;
    let a = KeystoneNode::start(NodeIdentity::generate().unwrap(), relay_config.clone())
        .await
        .unwrap();
    let b = KeystoneNode::start(NodeIdentity::generate().unwrap(), relay_config)
        .await
        .unwrap();
    let mut config = NodeConfig::test_participant("bootstrap-client");
    for relay in [&a, &b] {
        relay
            .connect_neighbor(
                Some(exit.node_id()),
                None,
                Some(exit.tls_tcp_addr()),
                SocketClass::Transit,
            )
            .await
            .unwrap();
        config.static_contacts.push(StaticContact {
            node_id: Some(relay.node_id()),
            quic_addr: None,
            tls_tcp_addr: Some(relay.tls_tcp_addr()),
            label: "operator-provided".into(),
        });
    }
    b.faults().added_latency_ms.store(25, Ordering::Relaxed);
    let identity = NodeIdentity::generate().unwrap();
    let seed = identity.export_seed();
    let client = KeystoneNode::start(identity, config.clone()).await.unwrap();
    wait_for_neighbors(&client, 2).await;
    let req = RouteRequirement {
        require_exit: true,
        require_tcp: true,
        ..Default::default()
    };
    let initial = client.prepare_exit(exit.node_id(), &req).await.unwrap();
    assert_eq!(initial.primary.first_hop(), Some(a.node_id()));
    assert!(initial
        .backups
        .iter()
        .any(|p| p.first_hop() == Some(b.node_id())));
    round_trip(&client, exit.node_id(), service, b"before-source-loss").await;

    // Source A really shuts down. Let the supervisor activate the already connected standby.
    a.shutdown().await;
    tokio::time::timeout(Duration::from_secs(10), async {
        while client
            .snapshot()
            .await
            .route_history
            .iter()
            .filter(|e| e.event_kind == "PATH_SWITCH")
            .count()
            < 2
        {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("supervisor switched paths");
    let before = b.snapshot().await.relay_packets_forwarded;
    round_trip(&client, exit.node_id(), service, b"after-source-loss").await;
    assert!(b.snapshot().await.relay_packets_forwarded > before);
    client.shutdown().await;

    // Simulate a fresh runtime with only the locally supplied pin list and the same seed.
    // Discovery state and measurements are not copied from the original client.
    let restarted = KeystoneNode::start(NodeIdentity::from_seed(seed).unwrap(), config)
        .await
        .unwrap();
    assert_eq!(restarted.node_id(), client.node_id());
    wait_for_neighbors(&restarted, 1).await;
    let restored = restarted.prepare_exit(exit.node_id(), &req).await.unwrap();
    assert_eq!(restored.primary.first_hop(), Some(b.node_id()));
    round_trip(&restarted, exit.node_id(), service, b"fresh-runtime").await;
    assert_eq!(hits.load(Ordering::Relaxed), 3);
    restarted.shutdown().await;
    b.shutdown().await;
    exit.shutdown().await;
}

#[tokio::test]
async fn pinned_bootstrap_survives_an_unavailable_source_and_node_releases_ports() {
    use keystone_node::node::StaticContact;
    let seed = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("live-seed"),
    )
    .await
    .unwrap();
    let dead = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let absent = dead.local_addr().unwrap();
    drop(dead);
    let mut cfg = NodeConfig::test_participant("bootstrap-client");
    cfg.static_contacts = vec![
        StaticContact {
            node_id: Some(NodeIdentity::generate().unwrap().node_id()),
            quic_addr: None,
            tls_tcp_addr: Some(absent),
            label: "offline".into(),
        },
        StaticContact {
            node_id: Some(seed.node_id()),
            quic_addr: seed.quic_endpoint(),
            tls_tcp_addr: Some(seed.tls_tcp_addr()),
            label: "manual".into(),
        },
    ];
    let client = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), async {
        while !client
            .snapshot()
            .await
            .neighbors
            .contains(&seed.node_id().to_hex())
        {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap();
    let tcp = client.tls_tcp_addr();
    let udp = client.quic_endpoint();
    client.shutdown().await;
    let _tcp = TcpListener::bind(tcp).await.expect("TLS listener released");
    if let Some(udp) = udp {
        tokio::time::timeout(Duration::from_secs(2), async {
            loop {
                if UdpSocket::bind(udp).await.is_ok() {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("QUIC listener released");
    }
    seed.shutdown().await;
}

#[tokio::test]
async fn revoking_exit_ends_an_established_upstream() {
    let (service, _) = spawn_tcp_echo("127.0.0.1:0").await;
    let mut cfg = NodeConfig::test_participant("volunteer");
    cfg.policy.roles = RoleFlags::EXIT_NODE;
    cfg.policy.exit_policy = Some(ExitPolicySummary::default());
    cfg.exit_testbed_allowlist = vec![service];
    let exit = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    let client = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("client"),
    )
    .await
    .unwrap();
    client
        .connect_neighbor(
            Some(exit.node_id()),
            None,
            Some(exit.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    client
        .prepare_exit(
            exit.node_id(),
            &RouteRequirement {
                require_exit: true,
                require_tcp: true,
                ..Default::default()
            },
        )
        .await
        .unwrap();
    let mut flow = client
        .open_exit_tcp(exit.node_id(), &service.ip().to_string(), service.port())
        .await
        .unwrap();
    flow.write(b"before revocation").await.unwrap();
    assert_eq!(
        flow.read().await.unwrap().unwrap(),
        b"SVC:before revocation"
    );
    exit.update_policy(|p| p.roles.exit = false).await;
    assert!(tokio::time::timeout(Duration::from_secs(3), flow.read())
        .await
        .unwrap()
        .is_err());
    assert!(client
        .open_exit_tcp(exit.node_id(), &service.ip().to_string(), service.port())
        .await
        .is_err());
    client.shutdown().await;
    exit.shutdown().await;
}

#[test]
fn structured_fuzzing_parsers_wire_crypto_and_ip_headers() {
    // Deterministic Xorshift64* PRNG corpus of 10,000 malformed/mutated inputs across every parser.
    let mut state: u64 = 0x9E37_79B9_7F4A_7C15;
    let mut next_u64 = || {
        state ^= state >> 12;
        state ^= state << 25;
        state ^= state >> 27;
        state.wrapping_mul(0x2545_F491_4F6C_DD1D)
    };

    for iter in 0..10_000usize {
        let len = match iter % 10 {
            0 => 0,
            1 => 1,
            2 => (next_u64() % 64) as usize,
            3 => (next_u64() % 512) as usize,
            4 => 65_537, // oversized boundary
            _ => (next_u64() % 2048) as usize,
        };
        let mut buf = vec![0u8; len];
        for chunk in buf.chunks_mut(8) {
            let v = next_u64().to_le_bytes();
            let n = chunk.len();
            chunk.copy_from_slice(&v[..n]);
        }

        // 1. WireFrame::decode must NEVER panic and must reject oversized/garbage fail-closed.
        let wf = WireFrame::decode(&buf);
        if len > keystone_proto::MAX_WIRE_FRAME_BYTES || len == 0 {
            assert!(wf.is_err());
        }

        // 2. E2eEnvelope::decode must NEVER panic.
        let _ = E2eEnvelope::decode(&buf);

        // 3. NodeAnnouncement deserialization + verification must NEVER accept forged random bytes.
        if let Ok(ann) = postcard::from_bytes::<NodeAnnouncement>(&buf) {
            assert!(
                ann.verify(1_750_000_000).is_err(),
                "random bytes must never pass Ed25519 announcement verify"
            );
        }

        // 4. X.509 Ed25519 certificate DER parser must NEVER panic and NEVER accept garbage.
        let cert = rustls_pki_types::CertificateDer::from(buf.as_slice());
        assert!(extract_and_verify_ed25519_cert(&cert).is_err());

        // 5. L3 IPv4/IPv6 header parser must NEVER panic.
        let _ = parse_ip_header(&buf);
    }
}
