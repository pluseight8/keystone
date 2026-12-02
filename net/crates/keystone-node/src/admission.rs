//! Admission for incoming endpoint handshakes. The ingress is authenticated by
//! the neighbor transport. The claimed endpoint becomes authenticated only after verification.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Result};
use keystone_proto::identity::NodeId;
use keystone_proto::session::{E2eEnvelope, E2eInnerMessage, E2eSession};
use tokio::sync::Notify;

pub(crate) type FlightKey = (NodeId, [u8; 16]);
const MAX_CRYPTO: usize = 4;
const MAX_INGRESS_CRYPTO: usize = 2;
const MAX_UNCONFIRMED: usize = 128;
const MAX_INGRESS_UNCONFIRMED: usize = 16;
const MAX_ENDPOINT_UNCONFIRMED: usize = 2;
const MAX_STARTS: usize = 32;
const MAX_INGRESS_STARTS: usize = 8;
const WINDOW: Duration = Duration::from_secs(1);
const PROOF_TIMEOUT: Duration = Duration::from_secs(12);
const MAX_SEEN: usize = 4096;

struct Proof {
    baseline: Option<[u8; 16]>,
    _replacement: Option<crate::initiation::UseGuard>,
    session: E2eSession,
    ingress: NodeId,
    serial: u64,
    deadline: Instant,
}

#[derive(Default)]
struct State {
    closed: bool,
    serial: u64,
    working: HashMap<FlightKey, NodeId>,
    proofs: HashMap<FlightKey, Proof>,
    starts: VecDeque<(Instant, NodeId)>,
    seen: HashSet<FlightKey>,
    seen_order: VecDeque<FlightKey>,
}

#[derive(Default)]
pub(crate) struct ResponderAdmission {
    state: Mutex<State>,
    new_deadline: Notify,
}

pub(crate) struct Flight {
    gate: Arc<ResponderAdmission>,
    key: FlightKey,
    ingress: NodeId,
    serial: u64,
    working: bool,
}

pub(crate) struct PendingReply {
    gate: Arc<ResponderAdmission>,
    key: FlightKey,
    serial: u64,
    sent: bool,
}

impl ResponderAdmission {
    pub(crate) fn reserve(self: &Arc<Self>, key: FlightKey, ingress: NodeId) -> Result<Flight> {
        self.reserve_at(key, ingress, Instant::now)
    }

    fn reserve_at(
        self: &Arc<Self>,
        key: FlightKey,
        ingress: NodeId,
        clock: impl FnOnce() -> Instant,
    ) -> Result<Flight> {
        let mut s = self.state.lock().unwrap();
        let now = clock();
        if s.closed
            || s.seen.contains(&key)
            || s.working.contains_key(&key)
            || s.proofs.contains_key(&key)
        {
            bail!("closed or duplicate handshake");
        }
        if s.working.len() >= MAX_CRYPTO
            || s.working.values().filter(|v| **v == ingress).count() >= MAX_INGRESS_CRYPTO
        {
            bail!("handshake workers busy");
        }
        while s
            .starts
            .front()
            .is_some_and(|(start, _)| now.saturating_duration_since(*start) >= WINDOW)
        {
            s.starts.pop_front();
        }
        if s.starts.len() >= MAX_STARTS
            || s.starts.iter().filter(|(_, peer)| *peer == ingress).count() >= MAX_INGRESS_STARTS
        {
            bail!("handshake start budget reached");
        }
        s.proofs.retain(|_, proof| proof.deadline > now);
        if s.working.len() + s.proofs.len() >= MAX_UNCONFIRMED
            || s.working
                .keys()
                .chain(s.proofs.keys())
                .filter(|k| k.0 == key.0)
                .count()
                >= MAX_ENDPOINT_UNCONFIRMED
            || s.working.values().filter(|v| **v == ingress).count()
                + s.proofs.values().filter(|p| p.ingress == ingress).count()
                >= MAX_INGRESS_UNCONFIRMED
        {
            bail!("handshake proof capacity reached");
        }
        s.serial = s
            .serial
            .checked_add(1)
            .ok_or_else(|| anyhow!("handshake sequence exhausted"))?;
        let serial = s.serial;
        s.starts.push_back((now, ingress));
        s.working.insert(key, ingress);
        Ok(Flight {
            gate: self.clone(),
            key,
            ingress,
            serial,
            working: true,
        })
    }

    pub(crate) fn confirm(
        &self,
        key: FlightKey,
        active_baseline: Option<[u8; 16]>,
        env: &E2eEnvelope,
    ) -> Result<(E2eSession, E2eInnerMessage)> {
        let mut s = self.state.lock().unwrap();
        let now = Instant::now();
        if s.proofs
            .get(&key)
            .is_some_and(|proof| proof.deadline <= now)
        {
            s.proofs.remove(&key);
        }
        let proof = s
            .proofs
            .get_mut(&key)
            .ok_or_else(|| anyhow!("data session mismatch"))?;
        if proof.baseline != active_baseline {
            s.proofs.remove(&key);
            bail!("original session changed before responder proof");
        }
        let msg = proof.session.open(env)?;
        let confirmed = s.proofs.remove(&key).expect("confirmed proof held");
        s.proofs
            .retain(|(peer, _), other| *peer != key.0 || other.serial > confirmed.serial);
        Ok((confirmed.session, msg))
    }

    pub(crate) fn has_peer_proof(&self, peer: NodeId) -> bool {
        self.state
            .lock()
            .unwrap()
            .proofs
            .iter()
            .any(|(key, proof)| key.0 == peer && proof.deadline > Instant::now())
    }

    pub(crate) fn forget_peer_proofs(&self, peer: NodeId) {
        self.state
            .lock()
            .unwrap()
            .proofs
            .retain(|(candidate, _), _| *candidate != peer);
    }

    pub(crate) fn close(&self) {
        let mut s = self.state.lock().unwrap();
        s.closed = true;
        s.proofs.clear();
        // Non-interruptible crypto jobs retain their slot until their guards drop.
        self.new_deadline.notify_one();
    }

    /// The first proof after an empty period arms the deadline worker. Idle nodes
    /// sleep indefinitely and expiry never requires a packet from the endpoint.
    pub(crate) async fn expire_proofs(&self) {
        loop {
            let deadline = {
                let mut s = self.state.lock().unwrap();
                if s.closed {
                    return;
                }
                let now = Instant::now();
                s.proofs.retain(|_, proof| proof.deadline > now);
                s.proofs.values().map(|proof| proof.deadline).min()
            };
            match deadline {
                Some(at) => tokio::select! {
                    _ = tokio::time::sleep_until(at.into()) => {},
                    _ = self.new_deadline.notified() => {},
                },
                None => self.new_deadline.notified().await,
            }
        }
    }

    #[cfg(test)]
    pub(crate) fn has_proof(&self, key: FlightKey) -> bool {
        self.state.lock().unwrap().proofs.contains_key(&key)
    }

    #[cfg(test)]
    pub(crate) fn proof_count(&self) -> usize {
        self.state.lock().unwrap().proofs.len()
    }
}

impl Flight {
    pub(crate) fn install(
        mut self,
        session: E2eSession,
        baseline: Option<[u8; 16]>,
        replacement: Option<crate::initiation::UseGuard>,
    ) -> Result<PendingReply> {
        let mut s = self.gate.state.lock().unwrap();
        if s.closed || s.working.remove(&self.key).is_none() {
            bail!("handshake no longer reserved");
        }
        self.working = false;
        // Conversion reuses exactly the provisional capacity already charged to
        // this endpoint and ingress. Only successfully authenticated flights enter history.
        if s.seen_order.len() == MAX_SEEN {
            let oldest = s.seen_order.pop_front().unwrap();
            s.seen.remove(&oldest);
        }
        s.seen.insert(self.key);
        s.seen_order.push_back(self.key);
        let was_empty = s.proofs.is_empty();
        s.proofs.insert(
            self.key,
            Proof {
                baseline,
                _replacement: replacement,
                session,
                ingress: self.ingress,
                serial: self.serial,
                deadline: Instant::now() + PROOF_TIMEOUT,
            },
        );
        if was_empty {
            self.gate.new_deadline.notify_one();
        }
        Ok(PendingReply {
            gate: self.gate.clone(),
            key: self.key,
            serial: self.serial,
            sent: false,
        })
    }
}

impl Drop for Flight {
    fn drop(&mut self) {
        if self.working {
            self.gate.state.lock().unwrap().working.remove(&self.key);
        }
    }
}

impl PendingReply {
    pub(crate) fn sent(mut self) {
        self.sent = true;
    }
}

impl Drop for PendingReply {
    fn drop(&mut self) {
        if !self.sent {
            let mut s = self.gate.state.lock().unwrap();
            if s.proofs
                .get(&self.key)
                .is_some_and(|p| p.serial == self.serial)
            {
                s.proofs.remove(&self.key);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_proto::identity::NodeIdentity;
    use keystone_proto::session::{respond_e2e_handshake, E2eHandshakeInitiator};
    use keystone_proto::Capabilities;

    fn id(n: u16) -> NodeId {
        let mut bytes = [0; 32];
        bytes[..2].copy_from_slice(&n.to_le_bytes());
        NodeId(bytes)
    }

    fn key(n: u16) -> FlightKey {
        (id(n), [0; 16])
    }

    #[test]
    fn concurrency_and_rolling_budget_are_independent_of_claimed_identity_count() {
        let gate = Arc::new(ResponderAdmission::default());
        let start = Instant::now();
        let ingress = id(80);
        let reserve = |n, peer| gate.reserve_at(key(n), peer, || start);
        let one = reserve(1, ingress).unwrap();
        assert!(reserve(1, id(81)).is_err());
        let two = reserve(2, ingress).unwrap();
        for n in 3..=1026 {
            assert!(reserve(n, ingress).is_err());
        }
        let three = reserve(3, id(81)).unwrap();
        let four = reserve(4, id(82)).unwrap();
        assert!(reserve(5, id(83)).is_err());
        drop((one, two, three, four));
        for n in 0..6 {
            drop(reserve(n, ingress).unwrap());
        }
        assert!(reserve(7, ingress).is_err());
        for n in 0..22 {
            drop(reserve(n, id(100 + n)).unwrap());
        }
        assert!(reserve(2000, id(3000)).is_err());
        assert_eq!(gate.state.lock().unwrap().starts.len(), 32);
        assert!(gate
            .reserve_at(key(2000), ingress, || start + WINDOW)
            .is_ok());
    }

    fn proof() -> (FlightKey, E2eSession) {
        let a = NodeIdentity::generate().unwrap();
        let b = NodeIdentity::generate().unwrap();
        let caps = Capabilities::new(Capabilities::PARTICIPANT);
        let (_, init) = E2eHandshakeInitiator::start(&a, b.node_id(), caps).unwrap();
        let (responder, _) = respond_e2e_handshake(&b, caps, &init).unwrap();
        ((a.node_id(), init.session_id), responder)
    }

    #[test]
    fn second_valid_proof_cannot_replace_the_session_selected_by_the_first_proof() {
        let client = NodeIdentity::generate().unwrap();
        let server = NodeIdentity::generate().unwrap();
        let caps = Capabilities::new(Capabilities::PARTICIPANT | Capabilities::E2E_PROBE);
        let gate = Arc::new(ResponderAdmission::default());
        let make = |probe_id| {
            let (offer, init) =
                E2eHandshakeInitiator::start(&client, server.node_id(), caps).unwrap();
            let (response, signed) = respond_e2e_handshake(&server, caps, &init).unwrap();
            let mut candidate = offer.finish(&signed).unwrap();
            let key = (client.node_id(), init.session_id);
            gate.reserve(key, client.node_id())
                .unwrap()
                .install(response, None, None)
                .unwrap()
                .sent();
            let packet = candidate
                .seal(&E2eInnerMessage::ProbeReq {
                    probe_id,
                    sent_ms: 0,
                    pad_bytes: 0,
                })
                .unwrap();
            (key, packet)
        };
        let (first, proof1) = make(1);
        let (second, proof2) = make(2);
        let (winner, _) = gate.confirm(first, None, &proof1).unwrap();
        assert_eq!(winner.session_id, first.1);
        assert!(gate
            .confirm(second, Some(winner.session_id), &proof2)
            .is_err());
        assert_eq!(gate.proof_count(), 0);
    }

    #[test]
    fn provisional_capacity_remains_charged_until_proof_or_cleanup() {
        let gate = Arc::new(ResponderAdmission::default());
        let start = Instant::now();
        // Keep 128 distinct locally generated proofs. Eight ingresses each
        // supply two batches within the proof lifetime.
        for n in 0..128 {
            let (proof_key, session) = proof();
            let ingress = id(n % 8);
            let permit = gate
                .reserve_at(proof_key, ingress, || start + WINDOW * u32::from(n / 32))
                .unwrap();
            permit.install(session, None, None).unwrap().sent();
            if n == 120 {
                assert!(gate
                    .reserve_at(key(700), ingress, || start + WINDOW * 3)
                    .is_err());
            }
        }
        let probe = key(701);
        assert!(gate
            .reserve_at(probe, id(77), || start + WINDOW * 5)
            .is_err());
        assert_eq!(gate.proof_count(), MAX_UNCONFIRMED);
        gate.close();
        assert_eq!(gate.proof_count(), 0);
        assert!(gate.reserve(probe, id(77)).is_err());
    }

    #[tokio::test]
    async fn cancellation_replay_and_idle_expiry_release_only_their_own_slots() {
        let gate = Arc::new(ResponderAdmission::default());
        let ingress = id(3);
        let (key, session) = proof();
        let same_endpoint = (key.0, [0; 16]);
        let original = gate.reserve(key, ingress).unwrap();
        let second = gate.reserve(same_endpoint, id(4)).unwrap();
        assert!(gate.reserve((key.0, [1; 16]), id(5)).is_err());
        drop(second);
        let reply = original.install(session, None, None).unwrap();
        assert!(gate.has_proof(key));
        drop(reply); // cancelled/failing response transmission
        assert!(!gate.has_proof(key));
        assert!(gate.reserve(key, id(4)).is_err()); // authenticated replay

        let (key, session) = proof();
        gate.reserve(key, ingress)
            .unwrap()
            .install(session, None, None)
            .unwrap()
            .sent();
        gate.state
            .lock()
            .unwrap()
            .proofs
            .get_mut(&key)
            .unwrap()
            .deadline = Instant::now() + Duration::from_millis(20);
        let janitor = tokio::spawn({
            let gate = gate.clone();
            async move { gate.expire_proofs().await }
        });
        tokio::time::timeout(Duration::from_secs(2), async {
            while gate.has_proof(key) {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        gate.close();
        janitor.await.unwrap();
    }
}
