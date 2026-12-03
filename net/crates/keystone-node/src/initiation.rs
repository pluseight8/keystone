//! An outbound session is private to its negotiation until a matching encrypted
//! round trip returns. A cancelled caller owns and drops its whole reservation.

use std::{
    collections::{HashMap, VecDeque},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use anyhow::{anyhow, bail, ensure, Result};
use keystone_proto::{
    identity::NodeId,
    session::{E2eEnvelope, E2eHandshakeInitiator, E2eHandshakeResp, E2eInnerMessage, E2eSession},
};
use tokio::sync::oneshot;
use tokio::time::Instant as Deadline;

pub(crate) const PROOF_BUDGET: Duration = Duration::from_millis(2400);
const INITIATION_LIFETIME: Duration = Duration::from_secs(6);

type SessionId = [u8; 16];

enum Phase {
    Offer {
        initiator: E2eHandshakeInitiator,
        tx: oneshot::Sender<()>,
        checks: VecDeque<(Instant, NodeId)>,
    },
    Proof {
        candidate: E2eSession,
        probe: u64,
        sent_ms: u64,
        expires: Deadline,
        tx: oneshot::Sender<()>,
    },
    PreparingProof(E2eSession),
    Confirmed(E2eSession, NodeId),
    Taken,
}

struct Slot {
    id: SessionId,
    expires: Deadline,
    phase: Mutex<Phase>,
}

#[derive(Default)]
pub(crate) struct Initiations(Mutex<HashMap<NodeId, Arc<Slot>>>);

pub(crate) struct Attempt {
    book: Arc<Initiations>,
    peer: NodeId,
    id: SessionId,
}

impl Initiations {
    pub(crate) fn begin(
        self: &Arc<Self>,
        peer: NodeId,
        id: SessionId,
        offer: E2eHandshakeInitiator,
    ) -> Result<(Attempt, oneshot::Receiver<()>)> {
        let mut table = self.0.lock().unwrap();
        ensure!(
            table.len() < 128 && !table.contains_key(&peer),
            "an endpoint handshake is already pending or capacity is exhausted"
        );
        let (tx, rx) = oneshot::channel();
        table.insert(
            peer,
            Arc::new(Slot {
                id,
                expires: Deadline::now() + INITIATION_LIFETIME,
                phase: Mutex::new(Phase::Offer {
                    initiator: offer,
                    tx,
                    checks: VecDeque::new(),
                }),
            }),
        );
        Ok((
            Attempt {
                book: self.clone(),
                peer,
                id,
            },
            rx,
        ))
    }

    /// Called only after checking the peer's signed offer. For overlapping
    /// attempts the smaller endpoint ID is the initiator at both ends.
    pub(crate) fn accept_inbound(&self, local: NodeId, peer: NodeId) -> Result<()> {
        let mut table = self.0.lock().unwrap();
        if table.contains_key(&peer) {
            ensure!(
                peer < local,
                "simultaneous handshake: local initiator has priority"
            );
            table.remove(&peer);
        }
        Ok(())
    }

    fn slot(&self, peer: NodeId, id: SessionId) -> Option<Arc<Slot>> {
        self.0
            .lock()
            .unwrap()
            .get(&peer)
            .filter(|s| s.id == id && Deadline::now() < s.expires)
            .cloned()
    }

    pub(crate) fn response(
        &self,
        peer: NodeId,
        ingress: NodeId,
        resp: &E2eHandshakeResp,
    ) -> Result<()> {
        let Some(slot) = self.slot(peer, resp.session_id) else {
            return Ok(());
        };
        let Ok(mut phase) = slot.phase.try_lock() else {
            return Ok(());
        };
        let Phase::Offer {
            initiator, checks, ..
        } = &mut *phase
        else {
            return Ok(());
        };
        ensure!(
            resp.signature.len() == 64,
            "invalid response signature length"
        );
        let now = Instant::now();
        while checks
            .front()
            .is_some_and(|(t, _)| now.duration_since(*t) >= Duration::from_secs(1))
        {
            checks.pop_front();
        }
        ensure!(
            checks.len() < 16 && checks.iter().filter(|(_, peer)| *peer == ingress).count() < 8,
            "response verification budget exhausted"
        );
        checks.push_back((now, ingress));
        // A bad signature cannot displace the genuine signed response.
        let candidate = initiator.try_finish(resp)?;
        let Phase::Offer { tx, .. } =
            std::mem::replace(&mut *phase, Phase::PreparingProof(candidate))
        else {
            unreachable!()
        };
        let _ = tx.send(());
        Ok(())
    }

    pub(crate) fn confirmation(
        &self,
        peer: NodeId,
        id: SessionId,
        ingress: NodeId,
        env: &E2eEnvelope,
    ) -> Result<bool> {
        let Some(slot) = self.slot(peer, id) else {
            return Ok(false);
        };
        let mut phase = slot
            .phase
            .try_lock()
            .map_err(|_| anyhow!("provisional session busy"))?;
        let Phase::Proof {
            candidate,
            probe,
            sent_ms,
            expires,
            ..
        } = &mut *phase
        else {
            bail!("unexpected provisional session record");
        };
        ensure!(Deadline::now() < *expires, "confirmation expired");
        ensure!(
            matches!(env, E2eEnvelope::Data { ciphertext, .. } if ciphertext.len() <= 64),
            "oversize session confirmation"
        );
        match candidate.open(env)? {
            E2eInnerMessage::ProbeResp {
                probe_id,
                echo_sent_ms,
            } if probe_id == *probe && echo_sent_ms == *sent_ms => {}
            _ => bail!("expected the provisional session confirmation"),
        }
        let Phase::Proof { candidate, tx, .. } = std::mem::replace(&mut *phase, Phase::Taken)
        else {
            unreachable!()
        };
        *phase = Phase::Confirmed(candidate, ingress);
        let _ = tx.send(());
        Ok(true)
    }

    pub(crate) fn reap(&self, now: Deadline) -> Option<Deadline> {
        let mut table = self.0.lock().unwrap();
        table.retain(|_, slot| now < slot.expires);
        table.values().map(|slot| slot.expires).min()
    }

    pub(crate) fn clear(&self) {
        self.0.lock().unwrap().clear();
    }
}

impl Attempt {
    pub(crate) fn arm(
        &self,
        probe: u64,
        sent_ms: u64,
        check: impl FnOnce(&E2eSession) -> Result<()>,
    ) -> Result<oneshot::Receiver<()>> {
        let slot = self
            .book
            .slot(self.peer, self.id)
            .ok_or_else(|| anyhow!("superseded handshake"))?;
        let mut phase = slot.phase.lock().unwrap();
        let Phase::PreparingProof(candidate) = &*phase else {
            bail!("incorrect provisional phase");
        };
        ensure!(
            candidate.remote_id == self.peer && candidate.session_id == self.id,
            "provisional endpoint mismatch"
        );
        check(candidate)?;
        let Phase::PreparingProof(candidate) = std::mem::replace(&mut *phase, Phase::Taken) else {
            unreachable!()
        };
        let (tx, rx) = oneshot::channel();
        *phase = Phase::Proof {
            candidate,
            probe,
            sent_ms,
            expires: Deadline::now() + PROOF_BUDGET,
            tx,
        };
        Ok(rx)
    }

    /// Re-encrypting this control operation consumes a new counter. A delayed
    /// valid echo may win the lock before the next transmission is prepared.
    pub(crate) fn proof_request(&self) -> Result<Option<Vec<u8>>> {
        let slot = self
            .book
            .slot(self.peer, self.id)
            .ok_or_else(|| anyhow!("superseded handshake"))?;
        let mut phase = slot.phase.lock().unwrap();
        match &mut *phase {
            Phase::Proof {
                candidate,
                probe,
                sent_ms,
                expires,
                ..
            } if Deadline::now() < *expires => Ok(Some(
                candidate
                    .seal(&E2eInnerMessage::ProbeReq {
                        probe_id: *probe,
                        sent_ms: *sent_ms,
                        pad_bytes: 0,
                    })?
                    .encode()?,
            )),
            Phase::Confirmed(..) => Ok(None),
            _ => bail!("incorrect provisional phase"),
        }
    }

    pub(crate) fn finish(&self) -> Result<(E2eSession, NodeId)> {
        let mut table = self.book.0.lock().unwrap();
        let slot = table
            .get(&self.peer)
            .filter(|s| s.id == self.id && Deadline::now() < s.expires)
            .ok_or_else(|| anyhow!("handshake superseded before promotion"))?;
        let mut phase = slot.phase.lock().unwrap();
        ensure!(
            matches!(&*phase, Phase::Confirmed(..)),
            "handshake proof missing"
        );
        let Phase::Confirmed(candidate, ingress) = std::mem::replace(&mut *phase, Phase::Taken)
        else {
            unreachable!()
        };
        drop(phase);
        table.remove(&self.peer);
        Ok((candidate, ingress))
    }
}

impl Drop for Attempt {
    fn drop(&mut self) {
        let mut table = self.book.0.lock().unwrap();
        if table.get(&self.peer).is_some_and(|slot| slot.id == self.id) {
            table.remove(&self.peer);
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Use {
    Stream,
    Replacement,
}

#[derive(Default)]
pub(crate) struct SessionUses(Mutex<HashMap<NodeId, (Use, usize)>>);

pub(crate) struct UseGuard {
    uses: Arc<SessionUses>,
    peer: NodeId,
}

impl SessionUses {
    // All compatible concurrent users can enter. Nothing waits or queues behind
    // an open stream. Each caller already has a bounded admission/flow slot.
    pub(crate) fn take(self: &Arc<Self>, peer: NodeId, kind: Use) -> Result<UseGuard> {
        let mut table = self.0.lock().unwrap();
        let (active, count) = table.entry(peer).or_insert((kind, 0));
        ensure!(
            *active == kind,
            "active TCP stream and session replacement cannot overlap"
        );
        *count += 1;
        Ok(UseGuard {
            uses: self.clone(),
            peer,
        })
    }
}

impl Drop for UseGuard {
    fn drop(&mut self) {
        let mut table = self.uses.0.lock().unwrap();
        let (_, count) = table.get_mut(&self.peer).expect("live session use");
        *count -= 1;
        if *count == 0 {
            table.remove(&self.peer);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_proto::identity::NodeIdentity;
    use keystone_proto::session::respond_e2e_handshake;
    use keystone_proto::Capabilities;

    #[tokio::test(start_paused = true)]
    async fn ready_unpolled_notifications_cannot_keep_provisional_keys_alive() {
        let local = NodeIdentity::generate().unwrap();
        let remote = NodeIdentity::generate().unwrap();
        let peer = remote.node_id();
        let caps = Capabilities::new(Capabilities::E2E_PROBE);
        let book = Arc::new(Initiations::default());
        for confirmed in [false, true] {
            let (offer, init) = E2eHandshakeInitiator::start(&local, peer, caps).unwrap();
            let (mut other, response) = respond_e2e_handshake(&remote, caps, &init).unwrap();
            let (attempt, mut signed) = book.begin(peer, init.session_id, offer).unwrap();
            book.response(peer, peer, &response).unwrap();
            // The marker follows the candidate's actual lifetime through each phase.
            let marker = Arc::new(());
            let weak = Arc::downgrade(&marker);
            {
                let slot = book.slot(peer, init.session_id).unwrap();
                let mut phase = slot.phase.lock().unwrap();
                let Phase::PreparingProof(candidate) = &mut *phase else {
                    panic!("missing candidate")
                };
                candidate.set_retirement_wakeup(Arc::new(move || {
                    let _ = &marker;
                }));
            }
            let mut proof = if confirmed {
                let ready = attempt.arm(12, 34, |_| Ok(())).unwrap();
                let echo = other
                    .seal(&E2eInnerMessage::ProbeResp {
                        probe_id: 12,
                        echo_sent_ms: 34,
                    })
                    .unwrap();
                assert!(book
                    .confirmation(peer, init.session_id, peer, &echo)
                    .unwrap());
                Some(ready)
            } else {
                None
            };
            assert!(weak.upgrade().is_some());
            tokio::time::advance(INITIATION_LIFETIME).await;
            assert!(book.reap(Deadline::now()).is_none());
            assert!(weak.upgrade().is_none());
            // These receivers were left ready and unpolled through expiry.
            assert_eq!(signed.try_recv(), Ok(()));
            if let Some(ready) = &mut proof {
                assert_eq!(ready.try_recv(), Ok(()));
            }
            assert!(attempt.finish().is_err());
        }
    }
}
