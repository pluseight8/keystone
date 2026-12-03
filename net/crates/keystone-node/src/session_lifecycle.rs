//! Ownership and retirement of established endpoint sessions.

use super::{E2eSession, HashMap, KeystoneNode, NodeId, MAX_SESSIONS};
use anyhow::{bail, ensure, Result};
use keystone_proto::session::SessionContinuity;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio::time::{sleep_until, Instant};

/// Half-open handshakes have separate, short-lived admission budgets. Neither
/// map allocates an entry until the endpoint has demonstrated key possession.
pub(super) struct Sessions {
    live: HashMap<NodeId, PeerSession>,
    floors: HashMap<NodeId, SessionContinuity>,
    reserved: std::collections::HashSet<NodeId>,
}

struct PeerSession {
    keys: E2eSession,
    return_hop: Option<NodeId>,
    idle_until: Instant,
    uncertain_until: Option<Instant>,
}

impl PeerSession {
    fn deadline(&self) -> Instant {
        self.uncertain_until
            .map_or(self.idle_until, |at| at.min(self.idle_until))
    }
}

pub(super) const AMBIGUITY_LIMIT: Duration = Duration::from_secs(3);
const IDLE_LIMIT: Duration = Duration::from_secs(15 * 60);
const MAX_FLOORS: usize = 4096;

impl Sessions {
    pub(super) fn new(reserved: impl IntoIterator<Item = NodeId>) -> Self {
        Self {
            live: HashMap::new(),
            floors: HashMap::new(),
            reserved: reserved.into_iter().collect(),
        }
    }

    /// Retirement must never turn a committed peer back into a first contact.
    /// This ID also lets a pending proof detect intervening installations.
    pub(super) fn baseline(&self, peer: &NodeId) -> Option<[u8; 16]> {
        self.floors.get(peer).map(|floor| floor.session_id)
    }

    fn has_room<T>(&self, table: &HashMap<NodeId, T>, peer: &NodeId, limit: usize) -> bool {
        if table.contains_key(peer) || table.len() + self.reserved.len() < limit {
            return true;
        }
        if table.len() >= limit {
            return false;
        }
        self.reserved.contains(peer)
            || table.len()
                + self
                    .reserved
                    .iter()
                    .filter(|id| !table.contains_key(id))
                    .count()
                < limit
    }

    pub(super) fn admit(&mut self, peer: &NodeId) -> Result<()> {
        ensure!(
            self.has_room(&self.floors, peer, MAX_FLOORS),
            "endpoint security floor capacity reached"
        );
        if !self.has_room(&self.live, peer, MAX_SESSIONS) {
            // Check deadlines here too if the timer is waiting on this lock.
            let now = Instant::now();
            self.live.retain(|_, entry| now < entry.deadline());
            ensure!(
                self.has_room(&self.live, peer, MAX_SESSIONS),
                "live endpoint session capacity reached"
            );
        }
        Ok(())
    }

    pub(super) fn check_replacement(&self, candidate: &E2eSession) -> Result<()> {
        if let Some(floor) = self.floors.get(&candidate.remote_id) {
            floor.check_replacement(candidate)?;
        }
        Ok(())
    }

    pub(super) fn mark_uncertain(&mut self, peer: &NodeId) {
        if let Some(entry) = self.live.get_mut(peer) {
            entry
                .uncertain_until
                .get_or_insert_with(|| Instant::now() + AMBIGUITY_LIMIT);
        }
    }

    fn entry(&self, peer: &NodeId) -> Option<&PeerSession> {
        self.live
            .get(peer)
            .filter(|e| Instant::now() < e.deadline())
    }

    pub(super) fn get(&self, peer: &NodeId) -> Option<&E2eSession> {
        self.entry(peer).map(|e| &e.keys)
    }

    pub(super) fn get_mut(&mut self, peer: &NodeId) -> Option<&mut E2eSession> {
        self.live
            .get_mut(peer)
            .filter(|e| Instant::now() < e.deadline())
            .map(|e| &mut e.keys)
    }

    pub(super) fn contains_key(&self, peer: &NodeId) -> bool {
        self.get(peer).is_some()
    }

    pub(super) fn permits_stream(&self, peer: &NodeId) -> bool {
        self.entry(peer)
            .is_some_and(|e| e.uncertain_until.is_none())
    }

    pub(super) fn return_hop(&self, peer: &NodeId) -> Option<NodeId> {
        self.entry(peer)?.return_hop
    }

    /// The caller still holds the session lock after authenticating a record.
    /// An unanswered probe or a rejected record cannot renew this deadline.
    pub(super) fn received(&mut self, peer: &NodeId, ingress: NodeId) {
        let entry = self.live.get_mut(peer).expect("authenticated session");
        entry.return_hop = Some(ingress);
        entry.idle_until = Instant::now() + IDLE_LIMIT;
    }

    pub(super) fn sent_application(&mut self, peer: &NodeId) {
        let entry = self.live.get_mut(peer).expect("sealed session");
        entry.idle_until = Instant::now() + IDLE_LIMIT;
    }

    fn insert(&mut self, session: E2eSession) {
        self.floors.insert(session.remote_id, session.continuity());
        self.live.insert(
            session.remote_id,
            PeerSession {
                keys: session,
                return_hop: None,
                idle_until: Instant::now() + IDLE_LIMIT,
                uncertain_until: None,
            },
        );
    }

    fn reap(&mut self, now: Instant) -> Option<Instant> {
        let mut next: Option<Instant> = None;
        self.live.retain(|_, entry| {
            let mut at = entry.deadline();
            if at <= now {
                return false;
            }
            if let Some(epoch) = entry.keys.reap_previous_epoch(now.into_std()) {
                at = at.min(epoch.into());
            }
            next = Some(next.map_or(at, |current| current.min(at)));
            true
        });
        next
    }

    pub(super) fn clear(&mut self) {
        self.live.clear();
        self.floors.clear();
    }
}

#[cfg(test)]
impl std::ops::Index<&NodeId> for Sessions {
    type Output = E2eSession;

    fn index(&self, peer: &NodeId) -> &Self::Output {
        self.get(peer).expect("fixture expected an active session")
    }
}

impl KeystoneNode {
    pub(super) fn install_session(
        &self,
        sessions: &mut Sessions,
        mut session: E2eSession,
    ) -> Result<()> {
        if self.inner.shutdown.load(Ordering::Acquire) {
            bail!("node shut down");
        }
        let peer = session.remote_id;
        sessions.admit(&peer)?;
        sessions.check_replacement(&session)?;
        let wake = self.inner.key_retirement.clone();
        session.set_retirement_wakeup(Arc::new(move || wake.notify_one()));
        sessions.insert(session);
        self.inner.key_retirement.notify_one();
        Ok(())
    }

    pub(super) async fn reap_session_keys(&self) {
        let wake = &self.inner.key_retirement;
        loop {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            let now = Instant::now();
            let next = sessions
                .reap(now)
                .into_iter()
                .chain(self.inner.initiations.reap(now))
                .min();
            drop(sessions);
            if let Some(deadline) = next {
                tokio::select! {
                    _ = sleep_until(deadline) => {},
                    _ = wake.notified() => {},
                }
            } else {
                // notify_one retains a permit even when a rotation lands between
                // scanning the table and entering this wait.
                wake.notified().await;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::node::NodeConfig;
    use keystone_proto::identity::NodeIdentity;
    use keystone_proto::session::{respond_e2e_handshake, E2eHandshakeInitiator};
    use keystone_proto::Capabilities;

    fn authenticated_pair(
        local: &NodeIdentity,
        peer: &NodeIdentity,
        caps: Capabilities,
    ) -> (E2eSession, E2eSession) {
        use keystone_proto::session::E2eInnerMessage;

        let (offer, init) = E2eHandshakeInitiator::start(local, peer.node_id(), caps).unwrap();
        let (mut remote, reply) = respond_e2e_handshake(peer, caps, &init).unwrap();
        let mut candidate = offer.finish(&reply).unwrap();
        let request = E2eInnerMessage::ProbeReq {
            probe_id: 7,
            sent_ms: 3,
            pad_bytes: 0,
        };
        let response = E2eInnerMessage::ProbeResp {
            probe_id: 7,
            echo_sent_ms: 3,
        };
        assert_eq!(
            remote.open(&candidate.seal(&request).unwrap()).unwrap(),
            request
        );
        assert_eq!(
            candidate.open(&remote.seal(&response).unwrap()).unwrap(),
            response
        );
        (candidate, remote)
    }

    #[tokio::test(start_paused = true)]
    async fn identity_churn_exercises_both_budgets_without_forgetting_a_committed_floor() {
        let first = NodeIdentity::generate().unwrap();
        let pinned = NodeIdentity::generate().unwrap();
        let mut cfg = NodeConfig::test_participant("churn");
        cfg.discovery_pins.push(pinned.node_id());
        let node = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
            .await
            .unwrap();
        let strong = Capabilities::new(Capabilities::E2E_PROBE | Capabilities::KEY_ROTATION);
        let make = |id: &NodeIdentity| authenticated_pair(&node.inner.identity, id, strong).0;

        let mut sessions = node.inner.e2e_sessions.lock().await;
        let original = make(&first);
        let baseline = Some(original.session_id);
        node.install_session(&mut sessions, original).unwrap();
        // Hold the table lock across clock advances so admission itself must
        // reclaim expired keys even when the reaper cannot run.
        for i in 1..MAX_FLOORS - 1 {
            let peer = NodeIdentity::generate().unwrap();
            if i % (MAX_SESSIONS - 1) == 0 {
                assert_eq!(sessions.live.len(), MAX_SESSIONS - 1);
                assert!(sessions.admit(&peer.node_id()).is_err());
                sessions.admit(&pinned.node_id()).unwrap();
                tokio::time::advance(IDLE_LIMIT).await;
                assert!(sessions.get(&first.node_id()).is_none());
            }
            node.install_session(&mut sessions, make(&peer)).unwrap();
            assert!(sessions.live.len() < MAX_SESSIONS);
        }
        let unseen = NodeIdentity::generate().unwrap();
        assert!(sessions.admit(&unseen.node_id()).is_err());
        node.install_session(&mut sessions, make(&pinned)).unwrap();
        assert_eq!(sessions.floors.len(), MAX_FLOORS);
        assert!(sessions.admit(&unseen.node_id()).is_err());
        assert_eq!(sessions.baseline(&first.node_id()), baseline);
        let weak = Capabilities::new(Capabilities::E2E_PROBE);
        let (lower, _) = authenticated_pair(&node.inner.identity, &first, weak);
        assert!(node.install_session(&mut sessions, lower).is_err());
        node.install_session(&mut sessions, make(&first)).unwrap();
        assert_ne!(sessions.baseline(&first.node_id()), baseline);
        drop(sessions);
        node.shutdown().await;
    }

    #[tokio::test(start_paused = true)]
    async fn only_authenticated_records_renew_idle_keys_and_their_reverse_route() {
        use crate::route_discovery::SearchLink;
        use keystone_proto::session::E2eInnerMessage;

        let peer = NodeIdentity::generate().unwrap();
        let id = peer.node_id();
        let via = SearchLink {
            peer: id,
            generation: 1,
        };
        let node = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("idle-proof"),
        )
        .await
        .unwrap();
        let caps = Capabilities::new(Capabilities::E2E_PROBE | Capabilities::KEY_ROTATION);
        let (candidate, mut sender) = authenticated_pair(&node.inner.identity, &peer, caps);
        let sid = candidate.session_id;
        node.install_session(&mut *node.inner.e2e_sessions.lock().await, candidate)
            .unwrap();
        tokio::task::yield_now().await;
        let echo = E2eInnerMessage::ProbeResp {
            probe_id: 8,
            echo_sent_ms: 4,
        };
        let sent = sender.seal(&echo).unwrap().encode().unwrap();
        tokio::time::advance(IDLE_LIMIT - Duration::from_secs(1)).await;
        node.handle_e2e_delivery(via, id, sid, sent.clone())
            .await
            .unwrap();
        tokio::time::advance(IDLE_LIMIT - Duration::from_secs(1)).await;
        assert_eq!(
            node.inner.e2e_sessions.lock().await.return_hop(&id),
            Some(id)
        );
        assert!(node.handle_e2e_delivery(via, id, sid, sent).await.is_err());
        tokio::time::advance(Duration::from_secs(1)).await;
        tokio::task::yield_now().await;
        let after = sender.seal(&echo).unwrap().encode().unwrap();
        assert!(node.handle_e2e_delivery(via, id, sid, after).await.is_err());
        let sessions = node.inner.e2e_sessions.lock().await;
        assert!(!sessions.live.contains_key(&id));
        assert_eq!(sessions.return_hop(&id), None);
        assert_eq!(sessions.baseline(&id), Some(sid));
        drop(sessions);
        node.shutdown().await;
    }

    #[tokio::test(start_paused = true)]
    async fn delayed_first_contact_proof_cannot_revive_after_another_session_retires() {
        use crate::route_discovery::SearchLink;
        use keystone_proto::session::E2eInnerMessage;

        let node = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("delayed-proof"),
        )
        .await
        .unwrap();
        let peer = NodeIdentity::generate().unwrap();
        let id = peer.node_id();
        let caps = Capabilities::new(Capabilities::E2E_PROBE | Capabilities::KEY_ROTATION);
        let (stale, mut other) = authenticated_pair(&node.inner.identity, &peer, caps);
        let stale_id = stale.session_id;
        let gate = &node.inner.responder_admission;
        gate.reserve((id, stale_id), id)
            .unwrap()
            .install(stale, None, None)
            .unwrap()
            .sent();
        let (committed, _) = authenticated_pair(&node.inner.identity, &peer, caps);
        let baseline = Some(committed.session_id);
        {
            let mut sessions = node.inner.e2e_sessions.lock().await;
            node.install_session(&mut sessions, committed).unwrap();
            sessions.mark_uncertain(&id);
        }
        tokio::task::yield_now().await;
        tokio::time::advance(AMBIGUITY_LIMIT).await;
        tokio::task::yield_now().await;
        assert!(!node.inner.e2e_sessions.lock().await.live.contains_key(&id));
        assert_eq!(gate.proof_count(), 1);
        let bytes = other
            .seal(&E2eInnerMessage::ProbeReq {
                probe_id: 9,
                sent_ms: 5,
                pad_bytes: 0,
            })
            .unwrap()
            .encode()
            .unwrap();
        let via = SearchLink {
            peer: id,
            generation: 1,
        };
        assert!(node
            .handle_e2e_delivery(via, id, stale_id, bytes)
            .await
            .is_err());
        assert_eq!(gate.proof_count(), 0);
        let sessions = node.inner.e2e_sessions.lock().await;
        assert_eq!(sessions.baseline(&id), baseline);
        assert!(!sessions.contains_key(&id));
        drop(sessions);
        node.shutdown().await;
    }

    #[tokio::test(start_paused = true)]
    async fn uncertainty_is_nonrenewable_and_retirement_preserves_the_security_floor() {
        let identity = NodeIdentity::generate().unwrap();
        let other = NodeIdentity::generate().unwrap();
        let peer = other.node_id();
        let make = |caps| {
            let (offer, init) = E2eHandshakeInitiator::start(&identity, peer, caps).unwrap();
            let (_, resp) = respond_e2e_handshake(&other, caps, &init).unwrap();
            offer.finish(&resp).unwrap()
        };
        let strong = Capabilities::new(Capabilities::KEY_ROTATION);
        let old = make(strong);
        let id = old.session_id;
        let weak = make(Capabilities::new(0));
        let fresh = make(strong);
        let (held_offer, init) = E2eHandshakeInitiator::start(&identity, peer, strong).unwrap();
        let node = KeystoneNode::start(identity, NodeConfig::test_participant("deadline"))
            .await
            .unwrap();
        {
            let mut sessions = node.inner.e2e_sessions.lock().await;
            node.install_session(&mut sessions, old).unwrap();
            sessions.mark_uncertain(&peer);
            assert!(!sessions.permits_stream(&peer));
        }
        let (_held_attempt, mut rx) = node
            .inner
            .initiations
            .begin(peer, init.session_id, held_offer)
            .unwrap();
        node.inner.key_retirement.notify_one();
        tokio::task::yield_now().await;
        tokio::time::advance(Duration::from_secs(2)).await;
        node.inner.e2e_sessions.lock().await.mark_uncertain(&peer);
        tokio::time::advance(Duration::from_secs(1)).await;
        tokio::task::yield_now().await;
        {
            let mut sessions = node.inner.e2e_sessions.lock().await;
            assert_eq!(sessions.baseline(&peer), Some(id));
            assert!(!sessions.live.contains_key(&peer));
            assert!(sessions.get_mut(&peer).is_none());
            assert!(node.install_session(&mut sessions, weak).is_err());
            node.install_session(&mut sessions, fresh).unwrap();
            assert!(sessions.permits_stream(&peer));
        }
        tokio::time::advance(Duration::from_secs(4)).await;
        tokio::task::yield_now().await;
        assert!(matches!(
            rx.try_recv(),
            Err(tokio::sync::oneshot::error::TryRecvError::Closed)
        ));
        assert!(node.inner.e2e_sessions.lock().await.contains_key(&peer));
        node.shutdown().await;
    }

    #[tokio::test(start_paused = true)]
    async fn timer_retires_idle_key_and_shutdown_releases_active_session() {
        let identity = NodeIdentity::generate().unwrap();
        let other = NodeIdentity::generate().unwrap();
        let caps = Capabilities::new(Capabilities::KEY_ROTATION);
        let (handshake, init) =
            E2eHandshakeInitiator::start(&identity, other.node_id(), caps).unwrap();
        let (_, resp) = respond_e2e_handshake(&other, caps, &init).unwrap();
        let session = handshake.finish(&resp).unwrap();
        let node = KeystoneNode::start(identity, NodeConfig::test_participant("idle"))
            .await
            .unwrap();
        {
            let mut table = node.inner.e2e_sessions.lock().await;
            node.install_session(&mut table, session).unwrap();
            let active = table.get_mut(&other.node_id()).unwrap();
            active.rotate_keys().unwrap();
            assert!(active
                .reap_previous_epoch(std::time::Instant::now())
                .is_some());
        }
        tokio::task::yield_now().await;
        tokio::time::advance(Duration::from_secs(121)).await;
        tokio::task::yield_now().await;
        // Real time has not advanced 120 s. Only the scheduled owner can have
        // removed this allocation, and no new record has been sent or received.
        assert!(node
            .inner
            .e2e_sessions
            .lock()
            .await
            .get_mut(&other.node_id())
            .unwrap()
            .reap_previous_epoch(std::time::Instant::now())
            .is_none());
        node.shutdown().await;
        let sessions = node.inner.e2e_sessions.lock().await;
        assert!(sessions.live.is_empty());
        assert!(sessions.floors.is_empty());
    }
}
