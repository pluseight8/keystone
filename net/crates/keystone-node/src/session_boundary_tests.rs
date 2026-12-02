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

    let offer = Capabilities::new(
        Capabilities::PARTICIPANT | Capabilities::E2E_PROBE | Capabilities::KEY_ROTATION,
    );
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
    assert_eq!(dest.inner.responder_admission.proof_count(), 0);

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
        .responder_admission
        .has_proof((src, signed_init.session_id)));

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
    assert_eq!(dest.inner.responder_admission.proof_count(), 0);

    client.shutdown().await;
    relay.shutdown().await;
    dest.shutdown().await;
}

#[tokio::test]
async fn separate_ingress_establishes_and_carries_data_with_responder_pressure() {
    let source = NodeIdentity::generate().unwrap();
    let mut cfg = NodeConfig::test_participant("destination");
    cfg.policy.allowed_own_device_peers = vec![source.node_id().to_hex()];
    let dest = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
        .await
        .unwrap();
    let client = KeystoneNode::start(source, NodeConfig::test_participant("client"))
        .await
        .unwrap();
    let src = client.node_id();
    let dst = dest.node_id();
    client
        .connect_neighbor(Some(dst), None, Some(dest.tls_tcp_addr()), SocketClass::Own)
        .await
        .unwrap();
    let path = PathCandidate::direct(dst, TransportKind::TlsTcp);

    // Drive only this fixture's local delivery method. An invalid signature
    // consumes a verification credit but cannot poison history or retain a proof.
    let noise = NodeIdentity::generate().unwrap();
    let (_, mut init) =
        E2eHandshakeInitiator::start(&noise, dst, Capabilities::new(Capabilities::PARTICIPANT))
            .unwrap();
    init.signature[0] ^= 1;
    let key = (noise.node_id(), init.session_id);
    let bytes = E2eEnvelope::HandshakeInit(init).encode().unwrap();
    let noisy = SearchLink {
        peer: noise.node_id(),
        generation: 1,
    };
    for _ in 0..3 {
        assert!(dest
            .handle_e2e_delivery(noisy, key.0, key.1, bytes.clone())
            .await
            .is_err());
    }
    assert_eq!(dest.inner.responder_admission.proof_count(), 0);
    // Model two expensive jobs on this same ingress, then offer a bounded
    // set of duplicate claims while another real TLS neighbor opens its session.
    let gate = &dest.inner.responder_admission;
    let held_a = gate.reserve(key, noisy.peer).unwrap();
    let held_b = gate.reserve((key.0, [0; 16]), noisy.peer).unwrap();
    for _ in 0..64 {
        assert!(dest
            .handle_e2e_delivery(noisy, key.0, key.1, bytes.clone())
            .await
            .is_err());
    }
    client.establish_e2e_session(dst, &path).await.unwrap();
    client
        .send_peer_data(dst, 7, b"isolated ingress")
        .await
        .unwrap();
    peer_payload(&dest, src, b"isolated ingress").await;
    drop((held_a, held_b));
    client.shutdown().await;
    dest.shutdown().await;
}

#[tokio::test]
async fn provisional_keys_require_the_exact_return_and_late_proof_cannot_replace_the_active_session(
) {
    let identity = NodeIdentity::generate().unwrap();
    let remote = NodeIdentity::generate().unwrap();
    let caps = Capabilities::new(Capabilities::PARTICIPANT | Capabilities::E2E_PROBE);
    let (active, old_offer) =
        E2eHandshakeInitiator::start(&identity, remote.node_id(), caps).unwrap();
    let (_, signed) = respond_e2e_handshake(&remote, caps, &old_offer).unwrap();
    let old = active.finish(&signed).unwrap();
    let original = old.session_id;
    let (next, offer) = E2eHandshakeInitiator::start(&identity, remote.node_id(), caps).unwrap();
    let (mut other, signed) = respond_e2e_handshake(&remote, caps, &offer).unwrap();
    let node = KeystoneNode::start(identity, NodeConfig::test_participant("proof"))
        .await
        .unwrap();
    let peer = remote.node_id();
    node.install_session(&mut *node.inner.e2e_sessions.lock().await, old)
        .unwrap();
    let (attempt, result) = node
        .inner
        .initiations
        .begin(peer, offer.session_id, next)
        .unwrap();
    let via = SearchLink {
        peer,
        generation: 1,
    };
    node.handle_e2e_delivery(
        via,
        peer,
        offer.session_id,
        E2eEnvelope::HandshakeResp(signed).encode().unwrap(),
    )
    .await
    .unwrap();
    assert_eq!(
        node.inner.e2e_sessions.lock().await[&peer].session_id,
        original
    );
    let candidate = result.await.unwrap();
    let waiting = attempt.arm(candidate, 42, 18).unwrap();
    for message in [
        E2eInnerMessage::PeerData {
            channel_id: 7,
            data: b"premature".to_vec(),
        },
        E2eInnerMessage::ProbeResp {
            probe_id: 42,
            echo_sent_ms: 17,
        },
        E2eInnerMessage::ProbeResp {
            probe_id: 41,
            echo_sent_ms: 18,
        },
    ] {
        let bytes = other.seal(&message).unwrap().encode().unwrap();
        assert!(node
            .handle_e2e_delivery(via, peer, offer.session_id, bytes)
            .await
            .is_err());
    }
    assert!(matches!(
        node.peer_inbox_rx.lock().await.try_recv(),
        Err(mpsc::error::TryRecvError::Empty)
    ));
    drop(attempt);
    assert!(waiting.await.is_err());
    let late = other
        .seal(&E2eInnerMessage::ProbeResp {
            probe_id: 42,
            echo_sent_ms: 18,
        })
        .unwrap()
        .encode()
        .unwrap();
    assert!(node
        .handle_e2e_delivery(via, peer, offer.session_id, late)
        .await
        .is_err());
    assert_eq!(
        node.inner.e2e_sessions.lock().await[&peer].session_id,
        original
    );
    node.shutdown().await;
}

#[tokio::test]
async fn simultaneous_crossed_handshakes_converge_on_the_lower_initiator() {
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
    let (lower, higher) = if a.node_id() < b.node_id() {
        (&a, &b)
    } else {
        (&b, &a)
    };
    lower
        .connect_neighbor(
            Some(higher.node_id()),
            None,
            Some(higher.tls_tcp_addr()),
            SocketClass::Own,
        )
        .await
        .unwrap();
    let to_higher = PathCandidate::direct(higher.node_id(), TransportKind::TlsTcp);
    let to_lower = PathCandidate::direct(lower.node_id(), TransportKind::TlsTcp);
    lower
        .establish_e2e_session(higher.node_id(), &to_higher)
        .await
        .unwrap();
    let old = lower.inner.e2e_sessions.lock().await[&higher.node_id()].session_id;
    lower.faults().added_latency_ms.store(20, Ordering::Relaxed);
    higher
        .faults()
        .added_latency_ms
        .store(20, Ordering::Relaxed);
    // Both endpoints start before either signed offer can arrive.
    let (first, second) = tokio::join!(
        lower.establish_e2e_session(higher.node_id(), &to_higher),
        higher.establish_e2e_session(lower.node_id(), &to_lower)
    );
    first.unwrap();
    assert!(second.is_err());
    let current = lower.inner.e2e_sessions.lock().await[&higher.node_id()].session_id;
    assert_ne!(old, current);
    assert_eq!(
        higher.inner.e2e_sessions.lock().await[&lower.node_id()].session_id,
        current
    );
    lower
        .probe_path(higher.node_id(), &to_higher)
        .await
        .unwrap();
    higher.probe_path(lower.node_id(), &to_lower).await.unwrap();
    a.shutdown().await;
    b.shutdown().await;
}

async fn connected_endpoints() -> (KeystoneNode, KeystoneNode, PathCandidate) {
    let a = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        NodeConfig::test_participant("initiator"),
    )
    .await
    .unwrap();
    let mut cfg = NodeConfig::test_participant("responder");
    cfg.policy.allowed_own_device_peers = vec![a.node_id().to_hex()];
    let b = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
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
    let path = PathCandidate::direct(b.node_id(), TransportKind::TlsTcp);
    a.establish_e2e_session(b.node_id(), &path).await.unwrap();
    (a, b, path)
}

#[tokio::test]
async fn a_lost_proof_or_final_echo_recovers_inside_the_same_attempt() {
    let (a, b, path) = connected_endpoints().await;
    for drop_on in [&a, &b] {
        let original = a.inner.e2e_sessions.lock().await[&b.node_id()].session_id;
        // First signed flight passes, the second frame on this side is lost.
        drop_on.faults().drop_every_n.store(2, Ordering::Relaxed);
        a.establish_e2e_session(b.node_id(), &path).await.unwrap();
        drop_on.faults().drop_every_n.store(0, Ordering::Relaxed);
        let fresh = a.inner.e2e_sessions.lock().await[&b.node_id()].session_id;
        assert_ne!(original, fresh);
        assert_eq!(
            b.inner.e2e_sessions.lock().await[&a.node_id()].session_id,
            fresh
        );
        a.send_peer_data(b.node_id(), 7, b"single application write")
            .await
            .unwrap();
        peer_payload(&b, a.node_id(), b"single application write").await;
        assert!(b.peer_inbox_rx.lock().await.try_recv().is_err());
    }
    a.shutdown().await;
    b.shutdown().await;
}

async fn lose_all_final_echoes(cancel: bool) {
    let (a, b, path) = connected_endpoints().await;
    let original = a.inner.e2e_sessions.lock().await[&b.node_id()].session_id;
    b.faults().drop_every_n.store(2, Ordering::Relaxed);
    let dst = b.node_id();
    let worker = tokio::spawn({
        let a = a.clone();
        let path = path.clone();
        async move { a.establish_e2e_session(dst, &path).await }
    });
    tokio::time::timeout(Duration::from_secs(2), async {
        while b.inner.e2e_sessions.lock().await[&a.node_id()].session_id == original {
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    })
    .await
    .unwrap();
    // The first echo is lost by construction. Drop later echoes too, or
    // cancel the caller after proving receipt at the responder.
    b.faults().blackout.store(true, Ordering::Relaxed);
    if cancel {
        worker.abort();
        assert!(worker.await.unwrap_err().is_cancelled());
    } else {
        assert!(worker
            .await
            .unwrap()
            .unwrap_err()
            .to_string()
            .contains("confirmation timed out"));
    }
    tokio::time::timeout(Duration::from_secs(4), async {
        while a.inner.e2e_sessions.lock().await.contains_key(&dst) {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap();
    assert_eq!(
        a.inner.e2e_sessions.lock().await.baseline(&dst),
        Some(original)
    );
    assert!(a.probe_path(dst, &path).await.is_err());
    assert!(a.send_peer_data(dst, 7, b"expired session").await.is_err());

    b.faults().drop_every_n.store(0, Ordering::Relaxed);
    b.faults().blackout.store(false, Ordering::Relaxed);
    if cancel {
        // This peer still owns the fresh session. Its normal preparation API
        // can recover when the other side has already retired its baseline.
        b.prepare_peer(a.node_id()).await.unwrap();
    } else {
        a.prepare_peer(dst).await.unwrap();
    }
    a.probe_path(dst, &path).await.unwrap();
    a.send_peer_data(dst, 7, b"application resumed")
        .await
        .unwrap();
    peer_payload(&b, a.node_id(), b"application resumed").await;
    assert!(b.peer_inbox_rx.lock().await.try_recv().is_err());
    a.shutdown().await;
    b.shutdown().await;
}

#[tokio::test]
async fn permanently_lost_echoes_retire_uncertain_keys_and_a_fresh_handshake_recovers() {
    lose_all_final_echoes(false).await;
}

#[tokio::test]
async fn cancellation_after_responder_promotion_still_retires_uncertain_keys() {
    lose_all_final_echoes(true).await;
}
