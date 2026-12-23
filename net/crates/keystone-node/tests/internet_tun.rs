//! Exercise the real protocol with bounded in-memory TUN queues on loopback.
use std::net::IpAddr;
use std::sync::atomic::Ordering;
use std::time::Duration;

use keystone_node::{ip_link::IpLink, KeystoneNode, NodeConfig, NodeConnectionState};
use keystone_policy::{SocketClass, UnderlayState};
use keystone_proto::{identity::NodeIdentity, wire::ExitPolicySummary, wire::RoleFlags};
use tokio::sync::mpsc;

const CLIENT_IPS: [&str; 2] = ["10.77.0.2", "fd42:77::2"];
const SERVICE_IPS: [&str; 2] = ["198.51.100.10", "2001:db8:20::2"];

fn udp(src: &str, dst: &str, source_port: u16, dest_port: u16) -> Vec<u8> {
    let source = src.parse::<IpAddr>().unwrap();
    let destination = dst.parse::<IpAddr>().unwrap();
    let mut packet = match (source, destination) {
        (IpAddr::V4(a), IpAddr::V4(b)) => {
            let mut p = vec![0; 20];
            p[0] = 0x45;
            p[3] = 28;
            p[9] = 17;
            p[12..16].copy_from_slice(&a.octets());
            p[16..20].copy_from_slice(&b.octets());
            p
        }
        (IpAddr::V6(a), IpAddr::V6(b)) => {
            let mut p = vec![0; 40];
            p[0] = 0x60;
            p[5] = 8;
            p[6] = 17;
            p[8..24].copy_from_slice(&a.octets());
            p[24..40].copy_from_slice(&b.octets());
            p
        }
        _ => panic!("test packet uses different IP families"),
    };
    packet.extend_from_slice(&source_port.to_be_bytes());
    packet.extend_from_slice(&dest_port.to_be_bytes());
    packet.extend_from_slice(&[0, 8, 0, 0]);
    packet
}

async fn link(a: &KeystoneNode, b: &KeystoneNode) {
    a.connect_neighbor(
        Some(b.node_id()),
        None,
        Some(b.tls_tcp_addr()),
        SocketClass::Own,
    )
    .await
    .unwrap();
}

async fn await_packet(queue: &mut mpsc::Receiver<Vec<u8>>) -> Vec<u8> {
    tokio::time::timeout(Duration::from_secs(3), queue.recv())
        .await
        .expect("packet timed out")
        .expect("TUN queue stopped")
}

async fn wait_until(mut condition: impl AsyncFnMut() -> bool) {
    tokio::time::timeout(Duration::from_secs(12), async {
        while !condition().await {
            tokio::time::sleep(Duration::from_millis(40)).await;
        }
    })
    .await
    .expect("route condition not reached");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn internet_profiles_enforce_dual_stack_round_trip_and_recover_to_pinned_exit() {
    let addresses = CLIENT_IPS
        .iter()
        .map(|addr| addr.parse().unwrap())
        .collect::<Vec<_>>();
    let client_id = NodeIdentity::generate().unwrap();
    let exit_seed = [34; 32];
    let exit_id = NodeIdentity::from_seed(exit_seed).unwrap().node_id();
    let (client_link, mut client_events) =
        IpLink::internet_client(exit_id, addresses.clone()).unwrap();

    let mut client_cfg = NodeConfig::test_participant("internet client");
    client_cfg.ip_link = Some(client_link);
    let client = KeystoneNode::start(client_id, client_cfg).await.unwrap();

    let make_exit_config = || {
        let (exit_link, exit_events) =
            IpLink::internet_gateway(client.node_id(), addresses.clone()).unwrap();
        let mut cfg = NodeConfig::test_participant("pinned Internet exit");
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary {
            allowed_ports: vec![53, 443],
            ..Default::default()
        });
        cfg.exit_testbed_allowlist = vec![
            "198.51.100.10:443".parse().unwrap(),
            "[2001:db8:20::2]:53".parse().unwrap(),
        ];
        cfg.ip_link = Some(exit_link);
        (cfg, exit_events)
    };
    let (exit_cfg, mut exit_events) = make_exit_config();
    let exit = KeystoneNode::start(NodeIdentity::from_seed(exit_seed).unwrap(), exit_cfg)
        .await
        .unwrap();

    let relay = async |name| {
        let mut cfg = NodeConfig::test_participant(name);
        cfg.policy.roles = RoleFlags::RELAY_NODE;
        KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
            .await
            .unwrap()
    };
    let relay1 = relay("first relay").await;
    let relay2 = relay("backup relay").await;
    relay2
        .faults()
        .added_latency_ms
        .store(20, Ordering::Relaxed);
    for relay in [&relay1, &relay2] {
        link(&exit, relay).await;
        link(&client, relay).await;
    }

    assert!(!client.ip_exit_active().await);
    let decision = client.prepare_ip_exit().await.unwrap();
    assert_eq!(decision.primary.first_hop(), Some(relay1.node_id()));
    assert_eq!(decision.backups.len(), 1);
    assert!(client.ip_exit_active().await);

    assert!(exit
        .send_ip_packet(udp(SERVICE_IPS[0], CLIENT_IPS[0], 443, 43120))
        .await
        .is_err());
    assert!(client
        .send_ip_packet(udp("10.77.0.3", SERVICE_IPS[0], 43120, 443))
        .await
        .is_err());
    client
        .send_ip_packet(udp(CLIENT_IPS[0], SERVICE_IPS[0], 43120, 8080))
        .await
        .unwrap();
    assert!(
        tokio::time::timeout(Duration::from_millis(100), exit_events.recv())
            .await
            .is_err()
    );

    for (i, port) in [443, 53].into_iter().enumerate() {
        let req = udp(CLIENT_IPS[i], SERVICE_IPS[i], 43120, port);
        client.send_ip_packet(req.clone()).await.unwrap();
        assert_eq!(await_packet(&mut exit_events).await, req);
        let reply = udp(SERVICE_IPS[i], CLIENT_IPS[i], port, 43120);
        exit.send_ip_packet(reply.clone()).await.unwrap();
        assert_eq!(await_packet(&mut client_events).await, reply);
    }

    // Replacement does not transfer authorization for either IP version's old
    // UDP return tuple. Each new user request independently admits its reply.
    client
        .establish_e2e_session(exit_id, &decision.primary)
        .await
        .unwrap();
    for (i, port) in [443, 53].into_iter().enumerate() {
        let reply = udp(SERVICE_IPS[i], CLIENT_IPS[i], port, 43120);
        assert!(exit.send_ip_packet(reply.clone()).await.is_err());
        let req = udp(CLIENT_IPS[i], SERVICE_IPS[i], 43120, port);
        client.send_ip_packet(req.clone()).await.unwrap();
        assert_eq!(await_packet(&mut exit_events).await, req);
        exit.send_ip_packet(reply.clone()).await.unwrap();
        assert_eq!(await_packet(&mut client_events).await, reply);
    }

    // Revoking underlay permission drops the already admitted tuple and any later request.
    exit.set_underlay_state(UnderlayState::cellular_metered())
        .await;
    assert!(exit
        .send_ip_packet(udp(SERVICE_IPS[0], CLIENT_IPS[0], 443, 43120))
        .await
        .is_err());
    exit.set_underlay_state(UnderlayState::default()).await;
    for relay in [&relay1, &relay2] {
        if !exit.has_neighbor(relay.node_id()).await {
            link(&exit, relay).await;
        }
    }
    assert!(exit
        .send_ip_packet(udp(SERVICE_IPS[0], CLIENT_IPS[0], 443, 43120))
        .await
        .is_err());

    let backup_id = relay2.node_id().to_hex();
    relay1.shutdown().await;
    wait_until(async || {
        // The old two-hop route can still be connected just before its link is
        // retired. Readiness is the authenticated selection of the backup.
        let snapshot = client.snapshot().await;
        matches!(
            snapshot.connection_state,
            NodeConnectionState::Connected { path_hops: 2, .. }
        ) && snapshot.active_exit_first_hop.as_deref() == Some(backup_id.as_str())
    })
    .await;
    let req = udp(CLIENT_IPS[0], SERVICE_IPS[0], 43121, 443);
    client.send_ip_packet(req.clone()).await.unwrap();
    assert_eq!(await_packet(&mut exit_events).await, req);

    // Keep the remaining relay up while the selected exit loses its runtime session state.
    exit.shutdown().await;
    wait_until(async || !client.ip_exit_active().await).await;
    assert!(client.send_ip_packet(req.clone()).await.is_err());
    let (restarted_cfg, mut restarted_events) = make_exit_config();
    let restarted = KeystoneNode::start(NodeIdentity::from_seed(exit_seed).unwrap(), restarted_cfg)
        .await
        .unwrap();
    link(&restarted, &relay2).await;
    wait_until(async || client.ip_exit_active().await).await;
    assert_eq!(restarted.node_id(), exit_id);
    assert!(restarted
        .send_ip_packet(udp(SERVICE_IPS[0], CLIENT_IPS[0], 443, 43121))
        .await
        .is_err());
    client.send_ip_packet(req.clone()).await.unwrap();
    assert_eq!(await_packet(&mut restarted_events).await, req);

    client.shutdown().await;
    relay2.shutdown().await;
    restarted.shutdown().await;
}

async fn direct_exit() -> (
    KeystoneNode,
    KeystoneNode,
    mpsc::Receiver<Vec<u8>>,
    mpsc::Receiver<Vec<u8>>,
) {
    let client_ip = CLIENT_IPS[0];
    let service_ip = SERVICE_IPS[0];
    let client_id = NodeIdentity::generate().unwrap();
    let exit_id = NodeIdentity::generate().unwrap();
    let addresses = vec![client_ip.parse().unwrap()];
    let (client_link, client_events) =
        IpLink::internet_client(exit_id.node_id(), addresses.clone()).unwrap();
    let (exit_link, exit_events) =
        IpLink::internet_gateway(client_id.node_id(), addresses).unwrap();
    let mut client_cfg = NodeConfig::test_participant("IP client");
    client_cfg.ip_link = Some(client_link);
    let mut exit_cfg = NodeConfig::test_participant("four-flow exit");
    exit_cfg.ip_link = Some(exit_link);
    exit_cfg.policy.roles = RoleFlags::EXIT_NODE;
    exit_cfg.policy.exit_policy = Some(ExitPolicySummary {
        max_concurrent_flows: 4,
        allowed_ports: vec![53, 443],
        ..Default::default()
    });
    exit_cfg.exit_testbed_allowlist = [53, 443]
        .map(|port| format!("{service_ip}:{port}").parse().unwrap())
        .into();
    let client = KeystoneNode::start(client_id, client_cfg).await.unwrap();
    let exit = KeystoneNode::start(exit_id, exit_cfg).await.unwrap();
    link(&client, &exit).await;
    client.prepare_ip_exit().await.unwrap();

    (client, exit, client_events, exit_events)
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn blocked_tun_write_does_not_stall_outbound_packets() {
    use keystone_node::ip_link::drive_linux_tun;
    use std::{io::ErrorKind, os::fd::OwnedFd, os::unix::net::UnixDatagram};
    use tokio::time::timeout;

    let (client, exit, mut received, mut requests) = direct_exit().await;
    let first = udp(CLIENT_IPS[0], SERVICE_IPS[0], 43120, 443);
    client.send_ip_packet(first.clone()).await.unwrap();
    assert_eq!(await_packet(&mut requests).await, first);
    let reply = udp(SERVICE_IPS[0], CLIENT_IPS[0], 443, 43120);
    exit.send_ip_packet(reply.clone()).await.unwrap();

    // A connected datagram pair preserves packet boundaries. Fill just the
    // kernel-bound direction before presenting the authenticated reply.
    let (tun, app) = UnixDatagram::pair().unwrap();
    tun.set_nonblocking(true).unwrap();
    let filler = [0u8; 28];
    let mut queued = 0;
    loop {
        match tun.send(&filler) {
            Ok(_) => queued += 1,
            Err(e) if e.kind() == ErrorKind::WouldBlock => break,
            Err(e) => panic!("{e}"),
        }
    }
    app.set_nonblocking(true).unwrap();
    let app = tokio::net::UnixDatagram::from_std(app).unwrap();
    let (tx, rx) = mpsc::channel(1);
    tx.send(await_packet(&mut received).await).await.unwrap();
    let pump = tokio::spawn(drive_linux_tun(
        client.clone(),
        OwnedFd::from(tun).into(),
        rx,
    ));
    // Capacity returns when the pump takes the reply, before the blocked write.
    let limit = Duration::from_secs(3);
    drop(timeout(limit, tx.reserve()).await.unwrap().unwrap());
    let next = udp(CLIENT_IPS[0], SERVICE_IPS[0], 43121, 443);
    app.send(&next).await.unwrap();
    assert_eq!(await_packet(&mut requests).await, next);

    let mut buf = [0; 64];
    timeout(limit, async {
        for _ in 0..queued {
            let n = app.recv(&mut buf).await.unwrap();
            assert_eq!(&buf[..n], filler);
        }
        let n = app.recv(&mut buf).await.unwrap();
        assert_eq!(&buf[..n], reply);
    })
    .await
    .expect("pending reply did not drain");
    drop(tx);
    timeout(limit, pump).await.unwrap().unwrap().unwrap();
    client.shutdown().await;
    exit.shutdown().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn internet_exit_reuses_one_answered_dns_slot_for_a_new_udp_flow() {
    let client_ip = CLIENT_IPS[0];
    let service_ip = SERVICE_IPS[0];
    let dns = |port: u16, reply: bool| {
        let mut packet = if reply {
            udp(service_ip, client_ip, 53, port)
        } else {
            udp(client_ip, service_ip, port, 53)
        };
        // Query the A record for "test." using the local port as transaction ID.
        packet.extend_from_slice(&port.to_be_bytes());
        let flags = if reply { 0x81 } else { 1 };
        packet.extend_from_slice(&[flags, 0, 0, 1, 0, u8::from(reply), 0, 0, 0, 0]);
        packet.extend_from_slice(b"\x04test\x00\x00\x01\x00\x01");
        if reply {
            packet.extend_from_slice(&[0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192, 0, 2, 1]);
        }
        let len = packet.len() as u16;
        packet[2..4].copy_from_slice(&len.to_be_bytes());
        packet[24..26].copy_from_slice(&(len - 20).to_be_bytes());
        packet
    };

    let (client, exit, mut client_events, mut exit_events) = direct_exit().await;

    let pending = 43001;
    let answered = [43002, 43003];
    let live = udp(client_ip, service_ip, 43004, 443);
    let next = udp(client_ip, service_ip, 43005, 443);
    for request in [
        dns(pending, false),
        live.clone(),
        dns(answered[0], false),
        dns(answered[1], false),
    ] {
        client.send_ip_packet(request.clone()).await.unwrap();
        assert_eq!(await_packet(&mut exit_events).await, request);
    }
    for port in answered {
        let reply = dns(port, true);
        exit.send_ip_packet(reply.clone()).await.unwrap();
        assert_eq!(await_packet(&mut client_events).await, reply);
    }

    // Both requests share the ordered TLS link. Receiving the active flow first
    // confirms the fifth tuple was refused while the answers were still fresh.
    client.send_ip_packet(next.clone()).await.unwrap();
    client.send_ip_packet(live.clone()).await.unwrap();
    assert_eq!(await_packet(&mut exit_events).await, live);

    tokio::time::sleep(Duration::from_secs(5)).await;
    client.send_ip_packet(next.clone()).await.unwrap();
    assert_eq!(await_packet(&mut exit_events).await, next);

    // A coarse clock may give both answers the same timestamp. Exactly one
    // old mapping must be gone and the other must still deliver its reply.
    let mut retired = 0;
    for port in answered {
        let reply = dns(port, true);
        if exit.send_ip_packet(reply.clone()).await.is_err() {
            retired += 1;
        } else {
            assert_eq!(await_packet(&mut client_events).await, reply);
        }
    }
    assert_eq!(retired, 1);
    for reply in [
        dns(pending, true),
        udp(service_ip, client_ip, 443, 43004),
        udp(service_ip, client_ip, 443, 43005),
    ] {
        exit.send_ip_packet(reply.clone()).await.unwrap();
        assert_eq!(await_packet(&mut client_events).await, reply);
    }
    client.shutdown().await;
    exit.shutdown().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn healthy_static_contact_redials_promptly_after_same_endpoint_restarts() {
    use keystone_node::StaticContact;

    let seed = [31; 32];
    let cfg = NodeConfig::test_participant("stable pinned endpoint");
    let previous = KeystoneNode::start(NodeIdentity::from_seed(seed).unwrap(), cfg.clone())
        .await
        .unwrap();
    let peer = previous.node_id();
    let endpoint = previous.tls_tcp_addr();

    let mut client_cfg = NodeConfig::test_participant("static contact client");
    client_cfg.static_contacts = vec![StaticContact {
        node_id: Some(peer),
        quic_addr: None,
        tls_tcp_addr: Some(endpoint),
        label: String::new(),
    }];
    let client = KeystoneNode::start(NodeIdentity::generate().unwrap(), client_cfg)
        .await
        .unwrap();
    wait_until(async || client.has_neighbor(peer).await).await;

    // The historical periodic loop would poll at 2s and 6s, then sleep until
    // 14s even though the neighbor remained healthy. Lose it during that sleep.
    tokio::time::sleep(Duration::from_secs(8)).await;
    assert!(client.has_neighbor(peer).await);
    previous.shutdown().await;
    let mut cfg = cfg;
    cfg.bind_tls_tcp = endpoint;
    let peer_node = KeystoneNode::start(NodeIdentity::from_seed(seed).unwrap(), cfg)
        .await
        .unwrap();
    let path =
        keystone_router::PathCandidate::direct(peer, keystone_proto::wire::TransportKind::TlsTcp);
    tokio::time::timeout(Duration::from_millis(3800), async {
        loop {
            if client.has_neighbor(peer).await && peer_node.has_neighbor(client.node_id()).await {
                client.establish_e2e_session(peer, &path).await.unwrap();
                client.probe_path(peer, &path).await.unwrap();
                break;
            }
            tokio::time::sleep(Duration::from_millis(30)).await;
        }
    })
    .await
    .expect("static bootstrap waited for healthy polling backoff");
    client.shutdown().await;
    peer_node.shutdown().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn simultaneous_local_dials_keep_one_mutually_authenticated_path() {
    let a = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("a"),
    )
    .await
    .unwrap();
    let b = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("b"),
    )
    .await
    .unwrap();
    let (a_dial, b_dial) = tokio::join!(
        a.connect_neighbor(
            Some(b.node_id()),
            None,
            Some(b.tls_tcp_addr()),
            SocketClass::Own
        ),
        b.connect_neighbor(
            Some(a.node_id()),
            None,
            Some(a.tls_tcp_addr()),
            SocketClass::Own
        ),
    );
    // Both peers keep the lower ID's outbound link. Its dial waits for local
    // registration, while the receiver can still be registering after Hello.
    let (sender, receiver, dial) = if a.node_id() < b.node_id() {
        (&a, &b, a_dial)
    } else {
        (&b, &a, b_dial)
    };
    let tls = keystone_proto::wire::TransportKind::TlsTcp;
    assert_eq!(dial.unwrap(), (receiver.node_id(), tls));
    let path = keystone_router::PathCandidate::direct(receiver.node_id(), tls);
    sender
        .establish_e2e_session(receiver.node_id(), &path)
        .await
        .unwrap();
    sender.probe_path(receiver.node_id(), &path).await.unwrap();
    let back = keystone_router::PathCandidate::direct(sender.node_id(), tls);
    receiver.probe_path(sender.node_id(), &back).await.unwrap();
    a.shutdown().await;
    b.shutdown().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn economy_client_wakes_for_fresh_exit_announcement_on_same_relay() {
    use keystone_node::StaticContact;

    let client_identity = NodeIdentity::generate().unwrap();
    let client_id = client_identity.node_id();
    let exit_seed = [93; 32];
    let exit_id = NodeIdentity::from_seed(exit_seed).unwrap().node_id();
    let assigned = vec![CLIENT_IPS[0].parse().unwrap()];
    let (client_link, _) = IpLink::internet_client(exit_id, assigned.clone()).unwrap();
    let gateway = |bind| {
        let (link, feed) = IpLink::internet_gateway(client_id, assigned.clone()).unwrap();
        let mut cfg = NodeConfig::test_participant("stable pinned gateway");
        cfg.bind_tls_tcp = bind;
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary::default());
        cfg.ip_link = Some(link);
        cfg.exit_testbed_allowlist = vec!["198.51.100.10:443".parse().unwrap()];
        (cfg, feed)
    };
    let (cfg, mut exit_events) = gateway("127.0.0.1:0".parse().unwrap());
    let exit = KeystoneNode::start(NodeIdentity::from_seed(exit_seed).unwrap(), cfg)
        .await
        .unwrap();
    let exit_endpoint = exit.tls_tcp_addr();
    let contact = |peer: &KeystoneNode| StaticContact {
        node_id: Some(peer.node_id()),
        quic_addr: None,
        tls_tcp_addr: Some(peer.tls_tcp_addr()),
        label: String::new(),
    };
    let mut relay_cfg = NodeConfig::test_participant("surviving relay");
    relay_cfg.policy.roles = RoleFlags::RELAY_NODE;
    relay_cfg.static_contacts = vec![contact(&exit)];
    let relay = KeystoneNode::start(NodeIdentity::generate().unwrap(), relay_cfg)
        .await
        .unwrap();
    let mut client_cfg = NodeConfig::test_participant("economy IP client");
    client_cfg.initial_underlay = UnderlayState::unknown();
    client_cfg.ip_link = Some(client_link);
    client_cfg.static_contacts = vec![contact(&relay)];
    let client = KeystoneNode::start(client_identity, client_cfg)
        .await
        .unwrap();
    wait_until(async || client.ip_exit_active().await).await;

    let req = udp(CLIENT_IPS[0], SERVICE_IPS[0], 43121, 443);
    client.send_ip_packet(req.clone()).await.unwrap();
    assert_eq!(await_packet(&mut exit_events).await, req);
    exit.shutdown().await;
    let (cfg, mut restarted_events) = gateway(exit_endpoint);
    let restored = KeystoneNode::start(NodeIdentity::from_seed(exit_seed).unwrap(), cfg)
        .await
        .unwrap();
    assert_eq!(restored.tls_tcp_addr(), exit_endpoint);
    assert_eq!(restored.node_id(), exit_id);

    // Observer can receive only after actual fresh AEAD confirmation, irrespective of
    // the still-cached status during the first probe loss. The tuple keeps the same pin.
    tokio::time::timeout(Duration::from_secs(12), async {
        loop {
            let _ = client.send_ip_packet(req.clone()).await;
            if let Ok(Some(packet)) =
                tokio::time::timeout(Duration::from_millis(150), restarted_events.recv()).await
            {
                assert_eq!(packet, req);
                break;
            }
        }
    })
    .await
    .expect("Economy held a restarted exit until the idle probe interval");
    assert_eq!(
        client.snapshot().await.active_exit_first_hop,
        Some(relay.node_id().to_hex())
    );
    client.shutdown().await;
    relay.shutdown().await;
    restored.shutdown().await;
}
