//! Ownership and retirement of established endpoint sessions.

use super::{E2eSession, HashMap, KeystoneNode, NodeId, MAX_SESSIONS};
use anyhow::{bail, Result};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use tokio::time::{sleep_until, Instant};

impl KeystoneNode {
    pub(super) fn install_session(
        &self,
        sessions: &mut HashMap<NodeId, E2eSession>,
        mut session: E2eSession,
    ) -> Result<()> {
        if self.inner.shutdown.load(Ordering::Acquire) {
            bail!("node shut down");
        }
        let peer = session.remote_id;
        if let Some(active) = sessions.get(&peer) {
            active.check_replacement(&session)?;
        } else if sessions.len() >= MAX_SESSIONS {
            bail!("session capacity reached");
        }
        let wake = self.inner.key_retirement.clone();
        session.set_retirement_wakeup(Arc::new(move || wake.notify_one()));
        sessions.insert(peer, session);
        Ok(())
    }

    pub(super) async fn reap_session_keys(&self) {
        let wake = &self.inner.key_retirement;
        loop {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            let now = Instant::now().into_std();
            let next = sessions
                .values_mut()
                .filter_map(|s| s.reap_previous_epoch(now))
                .min();
            drop(sessions);
            if let Some(deadline) = next {
                tokio::select! {
                    _ = sleep_until(deadline.into()) => {},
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
    use std::time::Duration;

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
        assert!(node.inner.e2e_sessions.lock().await.is_empty());
    }
}
