use std::collections::HashMap;
use std::time::{Duration, Instant};

use keystone_proto::identity::NodeId;
use keystone_router::PathCandidate;

pub(crate) const MAX_DISCOVERY_PINS: usize = 32;
pub(crate) const AUTOMATIC_RELAYS: u8 = 2;
pub(crate) const MAX_BRANCHES: usize = 2;
pub(crate) const SEARCH_WINDOW: Duration = Duration::from_millis(450);
const MAX_TRANSIT_SEARCHES: usize = 32;
const MAX_REVERSE_HINTS: usize = 64;
const REVERSE_PROOF_WINDOW: Duration = Duration::from_secs(12);
const PROVEN_REVERSE_IDLE: Duration = Duration::from_secs(300);

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct SearchLink {
    pub peer: NodeId,
    pub generation: u64,
}

pub(crate) struct OriginSearch {
    pub target: NodeId,
    pub expires: Instant,
    pub relays: u8,
    pub links: Vec<SearchLink>,
    pub answers: Vec<PathCandidate>,
}

pub(crate) type Query = (NodeId, [u8; 16]);

pub(crate) struct TransitSearch {
    pub target: NodeId,
    pub prefix: Vec<NodeId>,
    pub upstream: SearchLink,
    pub downstream: SearchLink,
}

struct TransitSlot {
    upstream: SearchLink,
    expires: Instant,
    forwarding: Option<TransitSearch>,
}

struct ReverseHint {
    next_hops: Vec<NodeId>,
    generation: u64,
    expires: Instant,
    confirmed: bool,
}

/// Route metadata only. None of these entries grants permission or proves reachability.
#[derive(Default)]
pub(crate) struct DiscoveryState {
    transit: HashMap<Query, TransitSlot>,
    reverse: HashMap<(NodeId, NodeId), ReverseHint>,
    next_branch: usize,
}

impl DiscoveryState {
    pub fn rotate_branches<T>(&mut self, links: &mut [T]) {
        if links.len() > MAX_BRANCHES {
            links.rotate_left(self.next_branch % links.len());
            self.next_branch = self.next_branch.wrapping_add(MAX_BRANCHES);
        }
    }

    pub fn admit(&mut self, query: Query, upstream: SearchLink, now: Instant) -> bool {
        self.transit.retain(|_, slot| slot.expires > now);
        if self.transit.len() >= MAX_TRANSIT_SEARCHES
            || self.transit.contains_key(&query)
            || self
                .transit
                .values()
                .filter(|slot| slot.upstream.peer == upstream.peer)
                .take(2)
                .count()
                == 2
        {
            return false;
        }
        self.transit.insert(
            query,
            TransitSlot {
                upstream,
                expires: now + SEARCH_WINDOW,
                forwarding: None,
            },
        );
        true
    }

    pub fn forward(&mut self, query: Query, forwarding: TransitSearch) {
        if let Some(slot) = self.transit.get_mut(&query) {
            slot.forwarding = Some(forwarding);
        }
    }

    pub fn reply(
        &mut self,
        query: Query,
        target: NodeId,
        incoming: SearchLink,
        path: &[NodeId],
        now: Instant,
    ) -> Option<SearchLink> {
        let slot = self
            .transit
            .get_mut(&query)
            .filter(|slot| slot.expires > now)?;
        let forwarded = slot.forwarding.as_ref()?;
        if forwarded.target != target
            || forwarded.downstream != incoming
            || !path.starts_with(&forwarded.prefix)
            || path.get(forwarded.prefix.len()) != Some(&incoming.peer)
        {
            return None;
        }
        let previous = forwarded.upstream;
        slot.forwarding = None;
        Some(previous)
    }

    pub fn remember_reverse(
        &mut self,
        origin: NodeId,
        via: SearchLink,
        visited: &[NodeId],
        now: Instant,
    ) {
        self.reverse.retain(|_, slot| slot.expires > now);
        let key = (origin, via.peer);
        let next_hops: Vec<_> = visited.iter().rev().skip(1).copied().collect();
        if let Some(current) = self.reverse.get(&key) {
            if current.generation == via.generation && current.next_hops == next_hops {
                return;
            }
        } else if self.reverse.len() >= MAX_REVERSE_HINTS {
            return;
        }
        self.reverse.insert(
            key,
            ReverseHint {
                next_hops,
                generation: via.generation,
                expires: now + REVERSE_PROOF_WINDOW,
                confirmed: false,
            },
        );
    }

    pub fn refresh_reverse(&mut self, origin: NodeId, via: SearchLink, now: Instant) {
        if let Some(slot) = self.reverse.get_mut(&(origin, via.peer)) {
            if slot.generation == via.generation && slot.expires > now {
                slot.expires = now + PROVEN_REVERSE_IDLE;
                slot.confirmed = true;
            }
        }
    }

    pub fn reverse(
        &self,
        origin: NodeId,
        via: SearchLink,
        now: Instant,
        require_proof: bool,
    ) -> Option<Vec<NodeId>> {
        self.reverse
            .get(&(origin, via.peer))
            .filter(|slot| {
                slot.expires > now
                    && slot.generation == via.generation
                    && (!require_proof || slot.confirmed)
            })
            .map(|slot| slot.next_hops.clone())
    }
}

/// The legacy request is `(visited=[origin], hops=1)`. A controlled request starts
/// with `AUTOMATIC_RELAYS` and carries one unchanged total depth at every step.
pub(crate) fn controlled_depth(visited: &[NodeId], hop_limit: u8) -> bool {
    !visited.is_empty()
        && visited.len() + usize::from(hop_limit) == usize::from(AUTOMATIC_RELAYS) + 1
}

#[cfg(test)]
mod model;

#[cfg(test)]
mod tests {
    use super::*;

    fn link(number: u8) -> SearchLink {
        SearchLink {
            peer: NodeId([number; 32]),
            generation: 1,
        }
    }

    #[test]
    fn query_reply_and_reverse_hint_require_current_generations_and_expire() {
        let mut state = DiscoveryState::default();
        let now = Instant::now();
        let (upstream, relay, downstream, target) = (link(1), link(2), link(3), link(4).peer);
        let query = (upstream.peer, [7; 16]);
        let path = [upstream.peer, relay.peer, downstream.peer, target];
        assert!(state.admit(query, upstream, now));
        assert!(!state.admit(query, upstream, now));
        state.forward(
            query,
            TransitSearch {
                target,
                prefix: path[..2].to_vec(),
                upstream,
                downstream,
            },
        );
        let replacement = SearchLink {
            generation: 2,
            ..downstream
        };
        assert!(state
            .reply(query, target, replacement, &path, now)
            .is_none());
        assert!(state
            .reply(query, target, downstream, &path, now + SEARCH_WINDOW)
            .is_none());
        assert!(state.reply(query, target, downstream, &path, now) == Some(upstream));
        assert!(state.reply(query, target, downstream, &path, now).is_none());

        state.remember_reverse(upstream.peer, downstream, &path[..3], now);
        assert_eq!(
            state.reverse(upstream.peer, downstream, now, false),
            Some(vec![relay.peer, upstream.peer])
        );
        assert!(state
            .reverse(upstream.peer, replacement, now, false)
            .is_none());
        assert!(state
            .reverse(upstream.peer, downstream, now, true)
            .is_none());
        assert!(state
            .reverse(upstream.peer, downstream, now + REVERSE_PROOF_WINDOW, false)
            .is_none());
        let validated = now + Duration::from_secs(1);
        state.refresh_reverse(upstream.peer, downstream, validated);
        assert!(state
            .reverse(upstream.peer, downstream, now + REVERSE_PROOF_WINDOW, true)
            .is_some());
        assert!(state
            .reverse(
                upstream.peer,
                downstream,
                validated + PROVEN_REVERSE_IDLE,
                true
            )
            .is_none());
    }

    #[test]
    fn search_limits_are_per_ingress_and_global() {
        let mut state = DiscoveryState::default();
        let now = Instant::now();
        let first = link(1);
        for nonce in 0..2 {
            assert!(state.admit((first.peer, [nonce; 16]), first, now));
        }
        assert!(!state.admit((first.peer, [2; 16]), first, now));
        let replacement = SearchLink {
            generation: 2,
            ..first
        };
        assert!(!state.admit((first.peer, [3; 16]), replacement, now));
        for i in 2..MAX_TRANSIT_SEARCHES {
            let incoming = link(i as u8);
            assert!(state.admit((incoming.peer, [0; 16]), incoming, now));
        }
        let extra = link(90);
        assert!(!state.admit((extra.peer, [0; 16]), extra, now));
        assert!(state.admit((extra.peer, [0; 16]), extra, now + SEARCH_WINDOW));
        let mut selected = Vec::new();
        for _ in 0..3 {
            let mut candidates = [0, 1, 2, 3, 4, 5];
            state.rotate_branches(&mut candidates);
            selected.extend(candidates[..MAX_BRANCHES].iter().copied());
        }
        assert_eq!(selected, [0, 1, 2, 3, 4, 5]);
    }
}
