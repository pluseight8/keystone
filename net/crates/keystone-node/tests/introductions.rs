use std::time::Duration;

use keystone_node::{KeystoneNode, NodeConfig, StaticContact};
use keystone_policy::SocketClass;
use keystone_proto::{identity::NodeIdentity, wire::TransportKind};
use keystone_router::PathCandidate;

fn contact(node: &KeystoneNode) -> StaticContact {
    StaticContact {
        node_id: Some(node.node_id()),
        tls_tcp_addr: Some(node.tls_tcp_addr()),
        quic_addr: None,
        label: String::new(),
    }
}

async fn wait_link(node: &KeystoneNode, other: &KeystoneNode) {
    tokio::time::timeout(Duration::from_secs(5), async {
        while !node.has_neighbor(other.node_id()).await {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap();
}

async fn confirm_direct_payload(client: &KeystoneNode, remote: &KeystoneNode, marker: &[u8]) {
    let path = tokio::time::timeout(Duration::from_secs(8), async {
        loop {
            if let Ok(path) = client.prepare_peer(remote.node_id()).await {
                break path;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap();
    assert_eq!(path.hops, vec![remote.node_id()]);
    assert_eq!(path.transport, TransportKind::TlsTcp);
    client
        .send_peer_data(remote.node_id(), 5, marker)
        .await
        .unwrap();
    let (sender, _, payload) =
        tokio::time::timeout(Duration::from_secs(2), remote.recv_peer_data())
            .await
            .unwrap()
            .unwrap();
    assert_eq!(sender, client.node_id());
    assert_eq!(payload, marker);
    assert!(client.snapshot().await.active_exit_first_hop.is_none());
}

#[tokio::test]
async fn separate_bootstraps_introduce_a_scoped_direct_neighbor() {
    let a = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("introducer A"),
    )
    .await
    .unwrap();
    let b = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("introducer B"),
    )
    .await
    .unwrap();
    a.connect_neighbor(
        Some(b.node_id()),
        None,
        Some(b.tls_tcp_addr()),
        SocketClass::Own,
    )
    .await
    .unwrap();

    let local = NodeIdentity::generate().unwrap();
    let mut remote_cfg = NodeConfig::test_participant("peer");
    // Its initial configuration knows B. The local participant knows only A.
    remote_cfg.static_contacts.push(contact(&b));
    remote_cfg
        .policy
        .allowed_own_device_peers
        .push(local.node_id().to_hex());
    remote_cfg.bind_tls_tcp = "127.0.0.1:0".parse().unwrap();
    let remote = KeystoneNode::start(NodeIdentity::generate().unwrap(), remote_cfg)
        .await
        .unwrap();
    let mut local_cfg = NodeConfig::test_participant("client");
    local_cfg.static_contacts.push(contact(&a));
    local_cfg.introductions.push(
        format!(
            "direct,{},{},127.0.0.0/28,{}",
            a.node_id().to_hex(),
            remote.node_id().to_hex(),
            remote.tls_tcp_addr().port()
        )
        .parse()
        .unwrap(),
    );
    let restart_identity = NodeIdentity::from_seed(local.export_seed()).unwrap();
    let client = KeystoneNode::start(local, local_cfg.clone()).await.unwrap();
    wait_link(&client, &a).await;
    wait_link(&remote, &b).await;
    remote.broadcast_announcement().await.unwrap();

    assert!(!client.has_neighbor(remote.node_id()).await);
    confirm_direct_payload(&client, &remote, b"independent bootstrap").await;
    let indirect =
        PathCandidate::relayed(vec![remote.node_id()], a.node_id(), TransportKind::TlsTcp);
    assert!(!client.add_path_candidate(indirect.clone()).await);
    assert!(client
        .establish_e2e_session(a.node_id(), &indirect)
        .await
        .is_err());
    client.shutdown().await;

    // Restart with the saved operator configuration and the same identity.
    // Fresh gossip restores the live hint and application delivery.
    let restarted = KeystoneNode::start(restart_identity, local_cfg)
        .await
        .unwrap();
    wait_link(&restarted, &a).await;
    assert!(!restarted.has_neighbor(remote.node_id()).await);
    remote.broadcast_announcement().await.unwrap();
    confirm_direct_payload(&restarted, &remote, b"after restart").await;
    restarted.shutdown().await;
    remote.shutdown().await;
    b.shutdown().await;
    a.shutdown().await;
}
