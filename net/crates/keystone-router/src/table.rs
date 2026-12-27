//! 6-stage Keystone Routing Engine:
//! 1. Authentication & protocol compatibility (hard constraint)
//! 2. Policy, roles, exit policy & resource bounds (hard constraint)
//! 3. Reachability check (direct + bounded relay candidates)
//! 4. End-to-end measured quality (p50/p95/p99, jitter, loss — never advertised claims)
//! 5. Hysteresis & improvement-threshold stability
//! 6. Prepared backup maintenance & fast failover
//!
//! Also tracks per-flow exit bindings so relay switches keep E2E flows alive while
//! exit switches honestly report/reset active TCP flows.

use std::collections::{HashMap, HashSet, VecDeque};

use keystone_proto::identity::NodeId;
use keystone_proto::wire::{ExitPolicySummary, NodeAnnouncement, TransportKind};
use keystone_proto::{Capabilities, ProtoError, MAX_CLOCK_SKEW_SECS, MAX_PATH_HOPS};
use serde::{Deserialize, Serialize};

use crate::metrics::PathMetrics;

const MAX_KNOWN_ANNOUNCEMENTS: usize = 256;
const MAX_SEEN_IDS: usize = 4_096;
const MAX_HISTORY_EVENTS: usize = 128;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RouterConfig {
    pub max_neighbors: usize,
    pub max_hops: usize,
    /// Minimum relative improvement required to switch off a healthy primary (e.g. 0.15 = 15%).
    pub hysteresis_improvement_ratio: f64,
    /// Minimum absolute score delta (ms-equivalent) to switch off a healthy primary.
    pub hysteresis_min_delta_ms: f64,
    /// Cooldown between voluntary optimization switches (does NOT block failover).
    pub switch_cooldown_ms: u64,
    /// Consecutive failures that trigger immediate failover to a prepared backup.
    pub failover_consecutive_failures: u32,
    /// Maximum age of a measurement before its confidence decays.
    pub measurement_stale_ms: u64,
    pub low_latency_mode: bool,
}

impl Default for RouterConfig {
    fn default() -> Self {
        Self {
            max_neighbors: 32,
            max_hops: MAX_PATH_HOPS,
            hysteresis_improvement_ratio: 0.15,
            hysteresis_min_delta_ms: 15.0,
            switch_cooldown_ms: 15_000,
            failover_consecutive_failures: 2,
            measurement_stale_ms: 90_000,
            low_latency_mode: false,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum PathKind {
    Direct,
    Relayed,
}

/// Candidate route to a destination `NodeId` (either direct or via 1..=MAX_PATH_HOPS relays).
#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct PathCandidate {
    pub target: NodeId,
    /// Ordered hops from local node to `target` (for Direct: `[target]`; for Relayed: `[relay1, ..., target]`).
    pub hops: Vec<NodeId>,
    pub transport: TransportKind,
    pub kind: PathKind,
}

impl PathCandidate {
    pub fn direct(target: NodeId, transport: TransportKind) -> Self {
        Self {
            target,
            hops: vec![target],
            transport,
            kind: PathKind::Direct,
        }
    }

    pub fn relayed(relays: Vec<NodeId>, target: NodeId, transport: TransportKind) -> Self {
        let mut hops = relays;
        hops.push(target);
        Self {
            target,
            hops,
            transport,
            kind: PathKind::Relayed,
        }
    }

    pub fn extra_hops(&self) -> usize {
        self.hops.len().saturating_sub(1)
    }

    pub fn first_hop(&self) -> Option<NodeId> {
        self.hops.first().copied()
    }

    pub fn has_loop(&self, local_id: NodeId) -> bool {
        if self.hops.contains(&local_id) {
            return true;
        }
        let mut seen = HashSet::new();
        for h in &self.hops {
            if !seen.insert(*h) {
                return true;
            }
        }
        false
    }
}

#[derive(Debug, Clone, Default)]
pub struct RouteRequirement {
    pub require_exit: bool,
    pub require_tcp: bool,
    pub require_udp: bool,
    pub require_dns: bool,
    pub require_ipv6: bool,
    pub require_nat64: bool,
    pub target_port: Option<u16>,
    pub allow_udp_transport: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RouteEvent {
    pub timestamp_ms: u64,
    pub target: NodeId,
    pub event_kind: String,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FlowChangeAction {
    /// Same exit, possibly new intermediate relay or underlay — E2E session & TCP continue seamlessly!
    KeepFlowsAlive,
    /// Exit changed — active TCP flows MUST be cleanly reset (never pretend TCP survives exit IP change).
    ResetActiveTcpFlows { old_exit: NodeId, new_exit: NodeId },
}

#[derive(Debug, Clone)]
pub struct PathDecision {
    pub primary: PathCandidate,
    pub backups: Vec<PathCandidate>,
    pub switched: bool,
    pub switch_reason: Option<String>,
    pub flow_action: FlowChangeAction,
}

struct TargetSelection {
    primary: PathCandidate,
    last_switch_ms: u64,
}

/// Core bounded routing engine.
pub struct RoutingEngine {
    local_id: NodeId,
    cfg: RouterConfig,
    announcements: HashMap<NodeId, NodeAnnouncement>,
    direct_neighbors: HashSet<NodeId>,
    candidates: HashMap<NodeId, Vec<PathCandidate>>,
    metrics: HashMap<PathCandidate, PathMetrics>,
    active_primary: HashMap<NodeId, TargetSelection>,
    active_exit: Option<NodeId>,
    seen_ids_order: VecDeque<[u8; 16]>,
    seen_ids_set: HashSet<[u8; 16]>,
    history: VecDeque<RouteEvent>,
}

impl RoutingEngine {
    pub fn new(local_id: NodeId, cfg: RouterConfig) -> Self {
        Self {
            local_id,
            cfg,
            announcements: HashMap::new(),
            direct_neighbors: HashSet::new(),
            candidates: HashMap::new(),
            metrics: HashMap::new(),
            active_primary: HashMap::new(),
            active_exit: None,
            seen_ids_order: VecDeque::with_capacity(MAX_SEEN_IDS),
            seen_ids_set: HashSet::with_capacity(MAX_SEEN_IDS),
            history: VecDeque::with_capacity(MAX_HISTORY_EVENTS),
        }
    }

    pub fn set_low_latency_mode(&mut self, enabled: bool) {
        self.cfg.low_latency_mode = enabled;
    }

    pub fn mark_seen_query(&mut self, id: [u8; 16]) -> bool {
        if self.seen_ids_set.contains(&id) {
            return false;
        }
        if self.seen_ids_order.len() >= MAX_SEEN_IDS {
            if let Some(old) = self.seen_ids_order.pop_front() {
                self.seen_ids_set.remove(&old);
            }
        }
        self.seen_ids_order.push_back(id);
        self.seen_ids_set.insert(id);
        true
    }

    pub fn register_neighbor(&mut self, peer: NodeId) -> bool {
        if peer == self.local_id {
            return false;
        }
        if !self.direct_neighbors.contains(&peer)
            && self.direct_neighbors.len() >= self.cfg.max_neighbors.min(32)
        {
            return false;
        }
        self.direct_neighbors.insert(peer);
        true
    }

    pub fn remove_neighbor(&mut self, peer: NodeId) {
        self.direct_neighbors.remove(&peer);
        self.candidates.retain(|_, paths| {
            paths.retain(|candidate| candidate.first_hop() != Some(peer));
            !paths.is_empty()
        });
        self.active_primary
            .retain(|_, chosen| chosen.primary.first_hop() != Some(peer));
        self.metrics
            .retain(|candidate, _| candidate.first_hop() != Some(peer));
    }

    pub fn neighbors(&self) -> Vec<NodeId> {
        self.direct_neighbors.iter().copied().collect()
    }

    /// Stage 1 ingestion: verify Ed25519 signature, compatibility, expiry, and monotonic `seq_no`.
    /// Rejects forged, stale, expired, or incompatible announcements.
    pub fn ingest_announcement(
        &mut self,
        ann: NodeAnnouncement,
        now_secs: u64,
    ) -> Result<bool, ProtoError> {
        ann.verify(now_secs)?;
        let node_id = ann.body.node_id;
        if let Some(existing) = self.announcements.get(&node_id) {
            // A reset sequence must describe a *new* interval. In particular an
            // older, longer-lived grant cannot replace an expired withdrawal.
            if ann.body.issued_at_secs < existing.body.issued_at_secs
                || (ann.body.seq_no <= existing.body.seq_no
                    && (now_secs < existing.body.expires_at_secs
                        || ann.body.issued_at_secs < existing.body.expires_at_secs))
            {
                return Err(ProtoError::StaleSequence {
                    got: ann.body.seq_no,
                    known: existing.body.seq_no,
                });
            }
        } else if self.announcements.len() >= MAX_KNOWN_ANNOUNCEMENTS {
            // Evict the soonest-expiring announcement to stay strictly bounded in memory.
            if let Some(evict_id) = self
                .announcements
                .iter()
                .min_by_key(|(_, a)| a.body.expires_at_secs)
                .map(|(k, _)| *k)
            {
                self.announcements.remove(&evict_id);
                self.candidates.remove(&evict_id);
                self.active_primary.remove(&evict_id);
                self.metrics
                    .retain(|candidate, _| candidate.target != evict_id);
            }
        }
        self.announcements.insert(node_id, ann);
        Ok(true)
    }

    pub fn get_announcement(&self, node_id: &NodeId) -> Option<&NodeAnnouncement> {
        self.announcements.get(node_id)
    }

    pub fn relay_current(&self, node_id: &NodeId, now_secs: u64) -> bool {
        self.announcements.get(node_id).is_some_and(|ann| {
            announcement_current(ann, now_secs)
                && ann.body.roles.relay
                && ann.body.capabilities.contains(Capabilities::RELAY)
        })
    }

    pub fn add_candidate(&mut self, candidate: PathCandidate) -> bool {
        if candidate.hops.is_empty()
            || candidate.hops.len() > self.cfg.max_hops.min(MAX_PATH_HOPS) + 1
            || candidate.has_loop(self.local_id)
        {
            return false;
        }
        if candidate.hops.last() != Some(&candidate.target)
            || (candidate.kind == PathKind::Direct) != (candidate.hops.len() == 1)
        {
            return false;
        }
        // Authenticate the target before retaining unsolicited path hints. A live direct
        // neighbor may be registered during the short interval before its announcement.
        if !self.announcements.contains_key(&candidate.target)
            && !self.direct_neighbors.contains(&candidate.target)
        {
            return false;
        }
        if !self.candidates.contains_key(&candidate.target)
            && self.candidates.len() >= MAX_KNOWN_ANNOUNCEMENTS + self.cfg.max_neighbors.min(32)
        {
            return false;
        }
        let entry = self.candidates.entry(candidate.target).or_default();
        if !entry.contains(&candidate) {
            if entry.len() >= 16 {
                if candidate.kind != PathKind::Direct {
                    return false;
                }
                let index = entry.iter().rposition(|c| c.kind == PathKind::Relayed);
                if let Some(index) = index {
                    self.metrics.remove(&entry.swap_remove(index));
                } else {
                    return false;
                }
            }
            entry.push(candidate);
        }
        true
    }

    pub fn record_e2e_rtt(
        &mut self,
        candidate: &PathCandidate,
        rtt_ms: f64,
        from_real_traffic: bool,
        now_ms: u64,
    ) {
        if rtt_ms.is_finite() && rtt_ms >= 0.0 && self.knows_candidate(candidate) {
            self.metrics
                .entry(candidate.clone())
                .or_default()
                .record_rtt(rtt_ms, from_real_traffic, now_ms);
        }
    }

    pub fn record_e2e_failure(&mut self, candidate: &PathCandidate, now_ms: u64) {
        if self.knows_candidate(candidate) {
            self.metrics
                .entry(candidate.clone())
                .or_default()
                .record_failure(now_ms);
        }
    }

    fn knows_candidate(&self, candidate: &PathCandidate) -> bool {
        self.candidates
            .get(&candidate.target)
            .is_some_and(|paths| paths.contains(candidate))
    }

    pub fn metrics_for(&self, candidate: &PathCandidate) -> Option<&PathMetrics> {
        self.metrics.get(candidate)
    }

    /// Policy-compatible candidates for end-to-end handshakes/probes, direct first.
    /// The caller sets its own request/time budget. These paths are unverified until
    /// an authenticated exchange succeeds.
    pub fn eligible_candidates(
        &self,
        target: NodeId,
        req: &RouteRequirement,
        now_secs: u64,
    ) -> Vec<PathCandidate> {
        if !self.target_authorized(target, req, now_secs) {
            return Vec::new();
        }
        let mut eligible: Vec<_> = self
            .candidates
            .get(&target)
            .into_iter()
            .flatten()
            .filter(|path| self.hops_authorized(path, req, now_secs))
            .cloned()
            .collect();
        eligible.sort_by_key(|path| path.extra_hops());
        eligible
    }

    fn target_authorized(&self, target: NodeId, req: &RouteRequirement, now_secs: u64) -> bool {
        self.announcements.get(&target).is_some_and(|ann| {
            announcement_current(ann, now_secs)
                && (!req.require_exit
                    || (ann.body.roles.exit
                        && (!req.require_tcp
                            || ann.body.capabilities.contains(Capabilities::EXIT_TCP))
                        && (!req.require_udp
                            || ann.body.capabilities.contains(Capabilities::EXIT_UDP))
                        && (!req.require_dns
                            || ann.body.capabilities.contains(Capabilities::EXIT_DNS))
                        && ann
                            .body
                            .exit_policy
                            .as_ref()
                            .is_some_and(|ep| exit_policy_matches(ep, req))))
        })
    }

    // Only retained candidates are passed here. add_candidate enforces their
    // immutable hop bound, endpoint placement and absence of routing loops.
    fn hops_authorized(&self, path: &PathCandidate, req: &RouteRequirement, now_secs: u64) -> bool {
        (path.transport != TransportKind::QuicDatagram || req.allow_udp_transport)
            && path
                .first_hop()
                .is_some_and(|first| self.direct_neighbors.contains(&first))
            && path.hops[..path.extra_hops()]
                .iter()
                .all(|id| self.relay_current(id, now_secs))
    }

    fn measurement_current(&self, path: &PathCandidate, now_ms: u64) -> bool {
        self.metrics.get(path).is_some_and(|m| {
            m.ewma_rtt_ms().is_some()
                && m.consecutive_failures() < self.cfg.failover_consecutive_failures.max(1)
                && now_ms.saturating_sub(m.last_success_ms()) <= self.cfg.measurement_stale_ms
        })
    }

    /// Check a previously selected path at local admission, without rescoring
    /// alternatives or re-verifying the signatures already checked at ingestion.
    pub fn path_authorized(
        &self,
        path: &PathCandidate,
        req: &RouteRequirement,
        now_secs: u64,
        now_ms: u64,
    ) -> bool {
        self.measurement_current(path, now_ms)
            && self.knows_candidate(path)
            && self.target_authorized(path.target, req, now_secs)
            && self.hops_authorized(path, req, now_secs)
    }

    /// Reuse only fresh, independently measured branches allowed by this search policy.
    /// The caller must challenge both paths again before suppressing route discovery.
    pub fn recent_path_pair(
        &self,
        eligible: &[PathCandidate],
        sorted_pins: &[NodeId],
        now_ms: u64,
    ) -> Option<[PathCandidate; 2]> {
        let max_age = self.cfg.measurement_stale_ms.min(10_000);
        let mut proven = eligible.iter().filter(|path| {
            path.hops
                .iter()
                .take(path.extra_hops())
                .all(|hop| sorted_pins.binary_search(hop).is_ok())
                && self.metrics.get(*path).is_some_and(|metrics| {
                    metrics.ewma_rtt_ms().is_some()
                        && metrics.consecutive_failures() == 0
                        && now_ms
                            .checked_sub(metrics.last_success_ms())
                            .is_some_and(|age| age <= max_age)
                })
        });
        let primary = proven.next()?;
        let backup = proven.find(|path| path.first_hop() != primary.first_hop())?;
        Some([primary.clone(), backup.clone()])
    }

    /// Execute the 6-stage route selection for `target`.
    pub fn select_path(
        &mut self,
        target: NodeId,
        req: &RouteRequirement,
        now_secs: u64,
        now_ms: u64,
    ) -> Option<PathDecision> {
        let mut eligible = self.eligible_candidates(target, req, now_secs);
        eligible.retain(|c| self.measurement_current(c, now_ms));
        // Probes and authenticated handshakes may visit unmeasured candidates.
        // Application traffic must use a recently verified end-to-end path.
        let score_of = |c: &PathCandidate| {
            self.metrics[c]
                .quality_score(self.cfg.low_latency_mode, c.extra_hops())
                .unwrap()
        };
        // Scores are finite and nonnegative, so their unsigned bits preserve order.
        // Cache scores to avoid sorting RTT samples on each comparison.
        eligible.sort_by_cached_key(|path| score_of(path).to_bits());
        let best = eligible.first()?.clone();
        let best_score = score_of(&best);

        // Stage 5 & 6: Hysteresis on healthy primary, immediate failover on confirmed failure.
        let mut switched = false;
        let mut switch_reason = None;
        let chosen_primary = if let Some(prev) = self.active_primary.get(&target) {
            let prev_still_eligible = eligible.contains(&prev.primary);
            if !prev_still_eligible {
                switched = true;
                switch_reason = Some("previous primary no longer eligible/reachable".into());
                best.clone()
            } else if best != prev.primary {
                let prev_score = score_of(&prev.primary);
                let delta = prev_score - best_score;
                let ratio = if prev_score > 0.0 {
                    delta / prev_score
                } else {
                    0.0
                };
                let cooldown_passed =
                    now_ms.saturating_sub(prev.last_switch_ms) >= self.cfg.switch_cooldown_ms;
                if cooldown_passed
                    && delta >= self.cfg.hysteresis_min_delta_ms
                    && ratio >= self.cfg.hysteresis_improvement_ratio
                {
                    switched = true;
                    switch_reason = Some(format!(
                        "sustained quality improvement ({prev_score:.1} -> {best_score:.1})"
                    ));
                    best.clone()
                } else {
                    prev.primary.clone()
                }
            } else {
                prev.primary.clone()
            }
        } else {
            switched = true;
            switch_reason = Some("initial path selection".into());
            best.clone()
        };

        if switched {
            self.active_primary.insert(
                target,
                TargetSelection {
                    primary: chosen_primary.clone(),
                    last_switch_ms: now_ms,
                },
            );
            self.push_history(RouteEvent {
                timestamp_ms: now_secs.saturating_mul(1000),
                target,
                event_kind: "PATH_SWITCH".into(),
                detail: switch_reason.clone().unwrap_or_default(),
            });
        }

        // Track exit continuity separately from relay continuity!
        let flow_action = if req.require_exit {
            match self.active_exit {
                Some(old_exit) if old_exit != target => {
                    self.active_exit = Some(target);
                    self.push_history(RouteEvent {
                        timestamp_ms: now_secs.saturating_mul(1000),
                        target,
                        event_kind: "EXIT_SWITCH".into(),
                        detail: format!(
                            "exit changed {old_exit} -> {target}; resetting active TCP flows"
                        ),
                    });
                    FlowChangeAction::ResetActiveTcpFlows {
                        old_exit,
                        new_exit: target,
                    }
                }
                _ => {
                    self.active_exit = Some(target);
                    FlowChangeAction::KeepFlowsAlive
                }
            }
        } else {
            FlowChangeAction::KeepFlowsAlive
        };

        // Prefer the fastest independent first hop. Keep a shared branch
        // available when only downstream failures can be routed around.
        let backups = eligible
            .into_iter()
            .filter(|path| *path != chosen_primary)
            .min_by_key(|path| path.first_hop() == chosen_primary.first_hop())
            .into_iter()
            .collect();

        Some(PathDecision {
            primary: chosen_primary,
            backups,
            switched,
            switch_reason,
            flow_action,
        })
    }

    pub fn history(&self) -> Vec<RouteEvent> {
        self.history.iter().cloned().collect()
    }

    fn push_history(&mut self, ev: RouteEvent) {
        if self.history.len() >= MAX_HISTORY_EVENTS {
            self.history.pop_front();
        }
        self.history.push_back(ev);
    }
}

// Signatures and fixed structural bounds are checked once on ingestion.
fn announcement_current(ann: &NodeAnnouncement, now: u64) -> bool {
    now < ann.body.expires_at_secs
        && ann.body.issued_at_secs <= now.saturating_add(MAX_CLOCK_SKEW_SECS)
}

fn exit_policy_matches(ep: &ExitPolicySummary, req: &RouteRequirement) -> bool {
    if req.require_tcp && !ep.allow_tcp {
        return false;
    }
    if req.require_udp && !ep.allow_udp {
        return false;
    }
    if req.require_dns && !ep.allow_dns {
        return false;
    }
    if req.require_ipv6 && !ep.allow_ipv6 {
        return false;
    }
    if req.require_nat64 && !ep.allow_nat64 {
        return false;
    }
    if let Some(port) = req.target_port {
        if !ep.allows_port(port) {
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_proto::identity::NodeIdentity;
    use keystone_proto::wire::{NodeAnnouncementBody, RoleFlags, TransportEndpoint};
    use keystone_proto::{ProtocolVersion, DEFAULT_SAFE_MTU};

    fn make_ann(
        id: &NodeIdentity,
        seq: u64,
        roles: RoleFlags,
        exit_policy: Option<ExitPolicySummary>,
        fake_hint_kbps: Option<u32>,
    ) -> NodeAnnouncement {
        let mut caps =
            Capabilities::PARTICIPANT | Capabilities::QUIC_DATAGRAM | Capabilities::TLS_TCP;
        if roles.relay {
            caps |= Capabilities::RELAY;
        }
        if roles.exit {
            caps |= Capabilities::EXIT_TCP | Capabilities::EXIT_UDP | Capabilities::EXIT_DNS;
        }
        NodeAnnouncement::sign(
            id,
            NodeAnnouncementBody {
                version: ProtocolVersion::CURRENT,
                node_id: id.node_id(),
                public_key: id.public_key(),
                seq_no: seq,
                issued_at_secs: 1000,
                expires_at_secs: 1500,
                capabilities: Capabilities::new(caps),
                roles,
                transports: vec![TransportEndpoint {
                    kind: TransportKind::QuicDatagram,
                    addr: "127.0.0.1:4433".into(),
                    mtu: DEFAULT_SAFE_MTU,
                }],
                exit_policy,
                advertised_capacity_hint_kbps: fake_hint_kbps,
            },
        )
        .unwrap()
    }

    #[test]
    fn shorter_withdrawal_cannot_be_replaced_by_an_overlapping_grant() {
        let peer = NodeIdentity::generate().unwrap();
        let local = NodeIdentity::generate().unwrap();
        let mut router = RoutingEngine::new(local.node_id(), RouterConfig::default());
        let grant = make_ann(&peer, 1, RoleFlags::RELAY_NODE, None, None);
        let mut withdrawal = make_ann(&peer, 2, RoleFlags::PARTICIPANT_ONLY, None, None).body;
        withdrawal.expires_at_secs = 1100;
        router.ingest_announcement(grant.clone(), 1000).unwrap();
        router
            .ingest_announcement(NodeAnnouncement::sign(&peer, withdrawal).unwrap(), 1050)
            .unwrap();
        assert!(router.ingest_announcement(grant.clone(), 1101).is_err());
        assert!(!router.relay_current(&peer.node_id(), 1101));
        let mut renewed = grant.body;
        renewed.issued_at_secs = 1101;
        router
            .ingest_announcement(NodeAnnouncement::sign(&peer, renewed).unwrap(), 1101)
            .unwrap();
        assert!(router.relay_current(&peer.node_id(), 1101));
    }

    #[test]
    fn router_ignores_false_advertised_metrics_uses_hysteresis_and_fails_over_fast() {
        let client = NodeIdentity::from_seed([1; 32]).unwrap();
        let relay1 = NodeIdentity::from_seed([2; 32]).unwrap();
        let relay2 = NodeIdentity::from_seed([3; 32]).unwrap();
        let exit = NodeIdentity::from_seed([4; 32]).unwrap();

        let mut router = RoutingEngine::new(client.node_id(), RouterConfig::default());
        router.register_neighbor(relay1.node_id());
        router.register_neighbor(relay2.node_id());

        // Relay1 falsely advertises huge capacity, Relay2 advertises nothing.
        router
            .ingest_announcement(
                make_ann(&relay1, 1, RoleFlags::RELAY_NODE, None, Some(10_000_000)),
                1100,
            )
            .unwrap();
        router
            .ingest_announcement(
                make_ann(&relay2, 1, RoleFlags::RELAY_NODE, None, None),
                1100,
            )
            .unwrap();
        router
            .ingest_announcement(
                make_ann(
                    &exit,
                    1,
                    RoleFlags::EXIT_NODE,
                    Some(ExitPolicySummary::default()),
                    None,
                ),
                1100,
            )
            .unwrap();

        let p1 = PathCandidate::relayed(
            vec![relay1.node_id()],
            exit.node_id(),
            TransportKind::QuicDatagram,
        );
        let p2 = PathCandidate::relayed(
            vec![relay2.node_id()],
            exit.node_id(),
            TransportKind::QuicDatagram,
        );
        router.add_candidate(p1.clone());
        router.add_candidate(p2.clone());

        // Measure real E2E RTT: p1 = 50ms, p2 = 60ms
        router.record_e2e_rtt(&p1, 50.0, true, 10_000);
        router.record_e2e_rtt(&p2, 60.0, true, 10_000);

        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            allow_udp_transport: true,
            ..Default::default()
        };

        let d1 = router
            .select_path(exit.node_id(), &req, 1100, 10_000)
            .unwrap();
        assert_eq!(d1.primary, p1);
        assert_eq!(d1.backups, vec![p2.clone()]);

        // A faster alternate through the same first neighbor cannot survive its loss.
        let shared = PathCandidate::relayed(
            vec![relay1.node_id(), relay2.node_id()],
            exit.node_id(),
            TransportKind::QuicDatagram,
        );
        router.add_candidate(shared.clone());
        router.record_e2e_rtt(&shared, 51.0, true, 10_001);
        let diverse = router
            .select_path(exit.node_id(), &req, 1100, 10_001)
            .unwrap();
        assert_eq!(diverse.primary, p1);
        assert_eq!(diverse.backups, vec![p2.clone()]);
        router.record_e2e_failure(&shared, 10_002);
        router.record_e2e_failure(&shared, 10_003);

        // Small improvement on p2 (48ms vs 50ms) does NOT flap due to hysteresis!
        router.record_e2e_rtt(&p2, 48.0, true, 30_000);
        let d2 = router
            .select_path(exit.node_id(), &req, 1100, 30_000)
            .unwrap();
        assert_eq!(d2.primary, p1);
        assert!(!d2.switched);

        // Confirmed failure on p1 -> IMMEDIATE fast failover to p2 even inside cooldown!
        router.record_e2e_failure(&p1, 31_000);
        router.record_e2e_failure(&p1, 31_100);
        let d3 = router
            .select_path(exit.node_id(), &req, 1100, 31_200)
            .unwrap();
        assert_eq!(d3.primary, p2);
        assert!(d3.switched);
        // Same exit -> TCP flows stay alive!
        assert_eq!(d3.flow_action, FlowChangeAction::KeepFlowsAlive);
    }

    #[test]
    fn changing_latency_preference_rescores_measured_paths_without_bypassing_cooldown() {
        let client = NodeIdentity::from_seed([1; 32]).unwrap();
        let relay = NodeIdentity::from_seed([2; 32]).unwrap();
        let exit = NodeIdentity::from_seed([3; 32]).unwrap();
        let target = exit.node_id();
        let mut router = RoutingEngine::new(client.node_id(), RouterConfig::default());
        for ann in [
            make_ann(&relay, 1, RoleFlags::RELAY_NODE, None, None),
            make_ann(
                &exit,
                1,
                RoleFlags::EXIT_NODE,
                Some(ExitPolicySummary::default()),
                None,
            ),
        ] {
            router.ingest_announcement(ann, 1100).unwrap();
        }
        assert!(router.register_neighbor(target));
        assert!(router.register_neighbor(relay.node_id()));
        let direct = PathCandidate::direct(target, TransportKind::TlsTcp);
        let stable = PathCandidate::relayed(vec![relay.node_id()], target, TransportKind::TlsTcp);
        assert!(router.add_candidate(direct.clone()));
        assert!(router.add_candidate(stable.clone()));

        // Same measurements throughout: direct has a lower median but a
        // higher p95. The alternate path leads to the very same exit.
        for i in 0..20 {
            let rtt = if i < 2 { 190.0 } else { 10.0 };
            router.record_e2e_rtt(&direct, rtt, true, i * 100);
            router.record_e2e_rtt(&stable, 100.0, true, i * 100);
        }
        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            ..Default::default()
        };
        let pick = |engine: &mut RoutingEngine, ms| {
            engine
                .select_path(target, &req, 1100 + ms / 1000, ms)
                .unwrap()
        };
        assert_eq!(pick(&mut router, 2_000).primary, direct);
        router.set_low_latency_mode(true);
        let held = pick(&mut router, 16_999);
        assert_eq!(held.primary, direct);
        assert!(!held.switched);
        let selected = pick(&mut router, 17_000);
        assert!(selected.switched);
        assert_eq!(selected.primary, stable);
        assert_eq!(selected.backups, vec![direct.clone()]);
        assert_eq!(selected.flow_action, FlowChangeAction::KeepFlowsAlive);

        router.set_low_latency_mode(false);
        let restored = pick(&mut router, 32_000);
        assert!(restored.switched);
        assert_eq!(restored.primary, direct);
        assert_eq!(restored.flow_action, FlowChangeAction::KeepFlowsAlive);
    }

    #[test]
    fn only_known_paths_can_accrue_state_and_failed_or_stale_paths_stop() {
        let local = NodeIdentity::from_seed([1; 32]).unwrap();
        let other = NodeIdentity::from_seed([2; 32]).unwrap();
        let path = PathCandidate::direct(other.node_id(), TransportKind::QuicDatagram);
        let mut router = RoutingEngine::new(local.node_id(), RouterConfig::default());
        let req = RouteRequirement {
            allow_udp_transport: true,
            ..Default::default()
        };
        assert!(!router.add_candidate(path.clone()));
        router.record_e2e_rtt(&path, 8.0, false, 1);
        assert!(router.metrics_for(&path).is_none());
        assert!(router.register_neighbor(other.node_id()));
        router
            .ingest_announcement(
                make_ann(&other, 1, RoleFlags::PARTICIPANT_ONLY, None, None),
                1100,
            )
            .unwrap();
        assert!(router.add_candidate(path.clone()));
        assert_eq!(
            router.eligible_candidates(other.node_id(), &req, 1100),
            std::slice::from_ref(&path)
        );
        assert!(router.select_path(other.node_id(), &req, 1100, 1).is_none());
        router.record_e2e_rtt(&path, 8.0, false, 2);
        assert!(router.select_path(other.node_id(), &req, 1100, 2).is_some());
        assert!(router
            .select_path(other.node_id(), &req, 1100, 100_000)
            .is_none());
        router.record_e2e_failure(&path, 3);
        router.record_e2e_failure(&path, 4);
        assert!(router.select_path(other.node_id(), &req, 1100, 5).is_none());
        router.record_e2e_rtt(&path, 9.0, false, 6);
        assert!(router.select_path(other.node_id(), &req, 1100, 7).is_some());
        router.remove_neighbor(other.node_id());
        router.register_neighbor(other.node_id());
        assert!(router.metrics_for(&path).is_none());
        assert!(router
            .eligible_candidates(other.node_id(), &req, 1100)
            .is_empty());
        assert!(router.add_candidate(path.clone()));
        assert!(router.select_path(other.node_id(), &req, 1100, 8).is_none());
    }

    #[test]
    fn selected_path_rechecks_intermediate_authority_without_reselection() {
        let local = NodeIdentity::generate().unwrap().node_id();
        let first = NodeIdentity::generate().unwrap();
        let middle = NodeIdentity::generate().unwrap();
        let exit = NodeIdentity::generate().unwrap();
        let mut router = RoutingEngine::new(local, RouterConfig::default());
        let path = PathCandidate::relayed(
            vec![first.node_id(), middle.node_id()],
            exit.node_id(),
            TransportKind::TlsTcp,
        );
        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            target_port: Some(443),
            ..Default::default()
        };
        router.register_neighbor(first.node_id());
        for relay in [&first, &middle] {
            router
                .ingest_announcement(make_ann(relay, 1, RoleFlags::RELAY_NODE, None, None), 1100)
                .unwrap();
        }
        let exit_ann = |seq, denied_ports| {
            make_ann(
                &exit,
                seq,
                RoleFlags::EXIT_NODE,
                Some(ExitPolicySummary {
                    denied_ports,
                    ..Default::default()
                }),
                None,
            )
        };
        router
            .ingest_announcement(exit_ann(1, vec![]), 1100)
            .unwrap();
        assert!(router.add_candidate(path.clone()));
        router.record_e2e_rtt(&path, 12.0, true, 7000);
        assert!(router.path_authorized(&path, &req, 1100, 7000));
        assert!(!router.path_authorized(&path, &req, 1500, 7001));
        assert!(!router.path_authorized(&path, &req, 1100, 120_000));
        router
            .ingest_announcement(
                make_ann(&middle, 2, RoleFlags::PARTICIPANT_ONLY, None, None),
                1101,
            )
            .unwrap();
        assert!(!router.path_authorized(&path, &req, 1101, 7001));
        router
            .ingest_announcement(
                make_ann(&middle, 3, RoleFlags::RELAY_NODE, None, None),
                1102,
            )
            .unwrap();
        assert!(router.path_authorized(&path, &req, 1102, 7002));
        router
            .ingest_announcement(exit_ann(2, vec![443]), 1103)
            .unwrap();
        assert!(!router.path_authorized(&path, &req, 1103, 7003));
    }

    #[test]
    fn switching_exit_honestly_signals_tcp_reset() {
        let client = NodeIdentity::from_seed([1; 32]).unwrap();
        let exit1 = NodeIdentity::from_seed([2; 32]).unwrap();
        let exit2 = NodeIdentity::from_seed([3; 32]).unwrap();

        let mut router = RoutingEngine::new(client.node_id(), RouterConfig::default());
        router.register_neighbor(exit1.node_id());
        router.register_neighbor(exit2.node_id());
        router
            .ingest_announcement(
                make_ann(
                    &exit1,
                    1,
                    RoleFlags::EXIT_NODE,
                    Some(ExitPolicySummary::default()),
                    None,
                ),
                1100,
            )
            .unwrap();
        router
            .ingest_announcement(
                make_ann(
                    &exit2,
                    1,
                    RoleFlags::EXIT_NODE,
                    Some(ExitPolicySummary::default()),
                    None,
                ),
                1100,
            )
            .unwrap();
        router.add_candidate(PathCandidate::direct(
            exit1.node_id(),
            TransportKind::QuicDatagram,
        ));
        router.add_candidate(PathCandidate::direct(
            exit2.node_id(),
            TransportKind::QuicDatagram,
        ));

        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            allow_udp_transport: true,
            ..Default::default()
        };
        assert!(router
            .select_path(exit1.node_id(), &req, 1100, 1000)
            .is_none());
        for exit in [&exit1, &exit2] {
            let path = PathCandidate::direct(exit.node_id(), TransportKind::QuicDatagram);
            router.record_e2e_rtt(&path, 4.0, false, 1000);
        }
        let d1 = router
            .select_path(exit1.node_id(), &req, 1100, 1000)
            .unwrap();
        assert_eq!(d1.flow_action, FlowChangeAction::KeepFlowsAlive);

        let d2 = router
            .select_path(exit2.node_id(), &req, 1100, 2000)
            .unwrap();
        assert_eq!(
            d2.flow_action,
            FlowChangeAction::ResetActiveTcpFlows {
                old_exit: exit1.node_id(),
                new_exit: exit2.node_id(),
            }
        );
    }
}
