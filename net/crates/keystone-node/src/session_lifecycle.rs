//! Ownership and retirement of established endpoint sessions.

use super::{E2eSession, HashMap, KeystoneNode, NodeId, MAX_SESSIONS};
use anyhow::{bail, ensure, Result};
use keystone_proto::session::SessionContinuity;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio::time::{sleep_until, Instant};

/// A peer keeps its original table slot and security floor after an ambiguous
/// transition. Retirement drops all traffic keys and replay state for that ID.
struct PeerSession {
    continuity: SessionContinuity,
    keys: Option<E2eSession>,
    uncertain_until: Option<Instant>,
}

impl PeerSession {
    fn usable(&self) -> bool {
        self.uncertain_until.is_none_or(|at| Instant::now() < at)
    }
}

#[derive(Default)]
pub(super) struct Sessions(HashMap<NodeId, PeerSession>);

pub(super) const AMBIGUITY_LIMIT: Duration = Duration::from_secs(3);

impl Sessions {
    pub(super) fn baseline(&self, peer: &NodeId) -> Option<[u8; 16]> {
        self.0.get(peer).map(|entry| entry.continuity.session_id)
    }

    pub(super) fn can_admit(&self, peer: &NodeId) -> bool {
        self.0.contains_key(peer) || self.0.len() < MAX_SESSIONS
    }

    pub(super) fn check_replacement(&self, candidate: &E2eSession) -> Result<()> {
        if let Some(entry) = self.0.get(&candidate.remote_id) {
            entry.continuity.check_replacement(candidate)?;
        }
        Ok(())
    }

    pub(super) fn mark_uncertain(&mut self, peer: &NodeId) {
        if let Some(entry) = self.0.get_mut(peer).filter(|e| e.keys.is_some()) {
            entry
                .uncertain_until
                .get_or_insert_with(|| Instant::now() + AMBIGUITY_LIMIT);
        }
    }

    pub(super) fn get(&self, peer: &NodeId) -> Option<&E2eSession> {
        self.0.get(peer).filter(|e| e.usable())?.keys.as_ref()
    }

    pub(super) fn get_mut(&mut self, peer: &NodeId) -> Option<&mut E2eSession> {
        self.0.get_mut(peer).filter(|e| e.usable())?.keys.as_mut()
    }

    pub(super) fn contains_key(&self, peer: &NodeId) -> bool {
        self.get(peer).is_some()
    }

    pub(super) fn permits_stream(&self, peer: &NodeId) -> bool {
        self.0
            .get(peer)
            .is_some_and(|e| e.keys.is_some() && e.uncertain_until.is_none())
    }

    fn insert(&mut self, session: E2eSession) {
        self.0.insert(
            session.remote_id,
            PeerSession {
                continuity: session.continuity(),
                keys: Some(session),
                uncertain_until: None,
            },
        );
    }

    fn reap(&mut self, now: Instant) -> Option<Instant> {
        let mut next = None;
        for entry in self.0.values_mut() {
            if entry
                .uncertain_until
                .is_some_and(|deadline| deadline <= now)
            {
                entry.keys = None;
                entry.uncertain_until = None;
            }
            let epoch = entry
                .keys
                .as_mut()
                .and_then(|s| s.reap_previous_epoch(now.into_std()))
                .map(Instant::from_std);
            next = [next, entry.uncertain_until, epoch]
                .into_iter()
                .flatten()
                .min();
        }
        next
    }

    pub(super) fn clear(&mut self) {
        self.0.clear();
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
        ensure!(sessions.can_admit(&peer), "session capacity reached");
        sessions.check_replacement(&session)?;
        let wake = self.inner.key_retirement.clone();
        session.set_retirement_wakeup(Arc::new(move || wake.notify_one()));
        sessions.insert(session);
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
            assert!(sessions.0[&peer].keys.is_none());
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
        assert!(node.inner.e2e_sessions.lock().await.0.is_empty());
    }
}
