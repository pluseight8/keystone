use super::*;

async fn fixture_delivery(
    relay: &KeystoneNode,
    source: NodeId,
    target: NodeId,
    session_id: [u8; 16],
    envelope: &E2eEnvelope,
) {
    // All identities and the two ends of this authenticated hop are created by
    // this fixture. A fresh outer ID exercises the endpoint's replay window.
    let link = relay.inner.neighbors.lock().await[&target].link.clone();
    let frame = WireFrame::RelayPacket {
        packet_id: random_packet_id().unwrap(),
        src: source,
        dst: target,
        hop_limit: 1,
        next_hops: Vec::new(),
        session_id,
        traffic_class: TrafficClass::Interactive,
        ciphertext: envelope.encode().unwrap(),
    };
    link.send_frame(&frame, false).await.unwrap();
}

async fn peer_payload(node: &KeystoneNode, sender: NodeId, expected: &[u8]) {
    let (source, channel, data) =
        tokio::time::timeout(Duration::from_secs(3), node.recv_peer_data())
            .await
            .expect("fixture delivery timed out")
            .expect("fixture inbox closed");
    assert_eq!((source, channel, data.as_slice()), (sender, 7, expected));
}

async fn seal_peer(node: &KeystoneNode, target: NodeId, data: &[u8]) -> ([u8; 16], E2eEnvelope) {
    let mut sessions = node.inner.e2e_sessions.lock().await;
    let session = sessions.get_mut(&target).unwrap();
    let envelope = session
        .seal(&E2eInnerMessage::PeerData {
            channel_id: 7,
            data: data.to_vec(),
        })
        .unwrap();
    (session.session_id, envelope)
}

#[tokio::test]
async fn authenticated_relay_preserves_only_valid_endpoint_records() {
    let client = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("client"),
    )
    .await
    .unwrap();
    let mut dest_config = NodeConfig::test_participant("target");
    dest_config.policy.allowed_own_device_peers = vec![client.node_id().to_hex()];
    let dest = KeystoneNode::start(NodeIdentity::generate().unwrap(), dest_config)
        .await
        .unwrap();
    let mut relay_config = NodeConfig::test_participant("fixture relay");
    relay_config.policy.roles = RoleFlags::RELAY_NODE;
    let relay = KeystoneNode::start(NodeIdentity::generate().unwrap(), relay_config)
        .await
        .unwrap();

    let (src, dst, hop) = (client.node_id(), dest.node_id(), relay.node_id());
    relay
        .connect_neighbor(Some(dst), None, Some(dest.tls_tcp_addr()), SocketClass::Own)
        .await
        .unwrap();
    client
        .connect_neighbor(
            Some(hop),
            None,
            Some(relay.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let path = PathCandidate::relayed(vec![hop], dst, TransportKind::TlsTcp);
    client.establish_e2e_session(dst, &path).await.unwrap();

    let (session_id, delayed) = seal_peer(&client, dst, b"delayed").await;
    let (_, newer) = seal_peer(&client, dst, b"newer").await;
    let mut changed = delayed.clone();
    let E2eEnvelope::Data { ciphertext, .. } = &mut changed else {
        unreachable!()
    };
    ciphertext[0] ^= 0x80;

    fixture_delivery(&relay, src, dst, session_id, &newer).await;
    fixture_delivery(&relay, src, dst, session_id, &changed).await;
    fixture_delivery(&relay, hop, dst, session_id, &delayed).await;
    fixture_delivery(&relay, src, dst, session_id, &newer).await;
    tokio::time::sleep(Duration::from_millis(15)).await;
    fixture_delivery(&relay, src, dst, session_id, &delayed).await;
    let (_, marker) = seal_peer(&client, dst, b"marker").await;
    fixture_delivery(&relay, src, dst, session_id, &marker).await;

    // Ordered TLS delivery on the fixture hop makes this marker a barrier. The
    // two intact packets count once each and the late record remains in window.
    for expected in [b"newer".as_slice(), b"delayed", b"marker"] {
        peer_payload(&dest, src, expected).await;
    }
    assert!(matches!(
        dest.peer_inbox_rx.lock().await.try_recv(),
        Err(mpsc::error::TryRecvError::Empty)
    ));

    let offer = Capabilities::new(Capabilities::PARTICIPANT | Capabilities::E2E_PROBE);
    let (_, signed_init) =
        E2eHandshakeInitiator::start(&client.inner.identity, dst, offer).unwrap();
    let mut redirected = signed_init.clone();
    redirected.target_id = hop;
    let mut stripped = signed_init.clone();
    stripped.capabilities = Capabilities::new(Capabilities::PARTICIPANT);
    let mut obsolete = signed_init.clone();
    obsolete.version.major -= 1;
    for changed in [redirected, stripped, obsolete] {
        fixture_delivery(
            &relay,
            src,
            dst,
            changed.session_id,
            &E2eEnvelope::HandshakeInit(changed),
        )
        .await;
    }
    let (_, next) = seal_peer(&client, dst, b"after invalid offers").await;
    fixture_delivery(&relay, src, dst, session_id, &next).await;
    peer_payload(&dest, src, b"after invalid offers").await;
    assert!(dest.inner.pending_responders.lock().await.is_empty());

    // A genuine signed flight without authenticated follow-up is insufficient
    // to change an existing connection. An ordinary new handshake can replace it.
    fixture_delivery(
        &relay,
        src,
        dst,
        signed_init.session_id,
        &E2eEnvelope::HandshakeInit(signed_init.clone()),
    )
    .await;
    let (_, still_live) = seal_peer(&client, dst, b"active before confirmation").await;
    fixture_delivery(&relay, src, dst, session_id, &still_live).await;
    peer_payload(&dest, src, b"active before confirmation").await;
    assert_eq!(
        dest.inner.e2e_sessions.lock().await[&src].session_id,
        session_id
    );
    assert!(dest
        .inner
        .pending_responders
        .lock()
        .await
        .contains_key(&(src, signed_init.session_id)));

    client.establish_e2e_session(dst, &path).await.unwrap();
    let (replacement_id, marker) = seal_peer(&client, dst, b"new session").await;
    assert_ne!(replacement_id, session_id);
    fixture_delivery(&relay, src, dst, session_id, &still_live).await;
    fixture_delivery(&relay, src, dst, replacement_id, &marker).await;
    peer_payload(&dest, src, b"new session").await;
    assert_eq!(
        dest.inner.e2e_sessions.lock().await[&src].session_id,
        replacement_id
    );
    assert!(dest.inner.pending_responders.lock().await.is_empty());

    client.shutdown().await;
    relay.shutdown().await;
    dest.shutdown().await;
}
