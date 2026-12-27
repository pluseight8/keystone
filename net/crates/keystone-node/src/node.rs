//! Core runnable `KeystoneNode` implementing participant, blind relay, and voluntary exit.

use std::collections::HashMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::admission::ResponderAdmission;
use crate::initiation::{Initiations, SessionUses, Use, UseGuard};
use crate::introductions::{IntroductionBook, IntroductionRule};
use crate::ip_link::IpLink;
use anyhow::{anyhow, bail, Context, Result};
use keystone_policy::{
    validate_settings, AccountingSnapshot, AssistPauseReason, EffectivePolicy, EgressDecision,
    EgressGuard, EgressProtocol, NetworkPolicyConfig, ResourceProfile, ServiceAdmission,
    ServiceBudget, ServiceEvent, SettingConflict, SocketClass, TrafficBucket, TrafficLedger,
    UnderlayState,
};
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::session::{
    respond_e2e_handshake, E2eEnvelope, E2eHandshakeInitiator, E2eInnerMessage, E2eSession,
};
use keystone_proto::wire::{
    ExitPolicySummary, NeighborHello, NodeAnnouncement, NodeAnnouncementBody, PeerContact,
    RoleFlags, TrafficClass, TransportEndpoint, TransportKind, WireFrame,
};
use keystone_proto::{Capabilities, ProtocolVersion, DEFAULT_SAFE_MTU, MAX_PATH_HOPS};
use keystone_router::{
    FairScheduler, FlowChangeAction, PathCandidate, PathDecision, PercentileStats, QueueClass,
    QueuedItem, RouteEvent, RouteRequirement, RouterConfig, RoutingEngine, SchedulerConfig,
    SchedulerStats,
};
use keystone_transport::{
    FaultProfile, NeighborDialer, NeighborLink, QuicListener, TlsTcpListener, TransportError,
};
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpStream, UdpSocket};
use tokio::sync::{mpsc, oneshot, Mutex};

use crate::clock::{Clock, ClockStatus};
use crate::exit_observation::{
    positive_reply, ExitConnectivity, ExitObservation, ProtectionScope, SelectedPath,
};
use crate::route_discovery::{
    controlled_depth, DiscoveryState, OriginSearch, SearchLink, TransitSearch, AUTOMATIC_RELAYS,
    MAX_BRANCHES, MAX_DISCOVERY_PINS, SEARCH_WINDOW,
};

#[path = "session_lifecycle.rs"]
mod session_lifecycle;

#[path = "nearby.rs"]
pub mod nearby;

/// Known contact / bootstrap entry (supports manual peer addition + multiple independent sources).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StaticContact {
    pub node_id: Option<NodeId>,
    pub quic_addr: Option<SocketAddr>,
    pub tls_tcp_addr: Option<SocketAddr>,
    pub label: String,
}

#[derive(Debug, Clone)]
pub struct NodeConfig {
    pub name: String,
    pub bind_quic: SocketAddr,
    pub bind_tls_tcp: SocketAddr,
    pub policy: NetworkPolicyConfig,
    pub initial_underlay: UnderlayState,
    pub router: RouterConfig,
    pub scheduler: SchedulerConfig,
    pub ledger_path: Option<PathBuf>,
    pub static_contacts: Vec<StaticContact>,
    /// Operator pins allowed to participate in bounded multi-relay discovery. Dialing,
    /// forwarding permission, and trust in the selected endpoint are separate.
    pub discovery_pins: Vec<NodeId>,
    pub introductions: Vec<IntroductionRule>,
    pub ip_link: Option<IpLink>,
    pub protection_scope: ProtectionScope,
    /// Explicit isolated testbed allowlist for Exit mode (empty in production).
    pub exit_testbed_allowlist: Vec<SocketAddr>,
    pub exit_denied_prefixes: Vec<ipnet::IpNet>,
    /// Optional DNS upstream for Exit DNS queries (default `127.0.0.1:0` disabled unless set).
    pub exit_dns_upstream: Option<SocketAddr>,
}

impl NodeConfig {
    pub fn test_participant(name: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            bind_quic: "127.0.0.1:0".parse().unwrap(),
            bind_tls_tcp: "127.0.0.1:0".parse().unwrap(),
            policy: NetworkPolicyConfig::default(),
            initial_underlay: UnderlayState::default(),
            router: RouterConfig::default(),
            scheduler: SchedulerConfig::default(),
            ledger_path: None,
            static_contacts: Vec::new(),
            discovery_pins: Vec::new(),
            introductions: Vec::new(),
            ip_link: None,
            protection_scope: ProtectionScope::Unverified,
            exit_testbed_allowlist: Vec::new(),
            exit_denied_prefixes: Vec::new(),
            exit_dns_upstream: None,
        }
    }
}

/// High-level UI-facing connection state (Section 12).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state")]
pub enum NodeConnectionState {
    Connected {
        active_exit: Option<String>,
        transport: TransportKind,
        path_hops: usize,
    },
    Reconnecting {
        reason: String,
    },
    ProtectedTrafficStopped {
        reason: String,
    },
    PartialNetwork {
        reachable_peers: usize,
        detail: String,
    },
}

/// Diagnostic sample of a relayed packet proving intermediate relays ONLY observe ciphertext.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayAuditSample {
    pub src: String,
    pub dst: String,
    pub ciphertext_len: usize,
    pub ciphertext_preview_hex: String,
    pub traffic_class: TrafficClass,
}

/// Serializable node snapshot for CLI, local control API, and embedded UI dashboard.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeSnapshot {
    pub name: String,
    pub node_id: String,
    pub roles: RoleFlags,
    pub quic_addr: Option<String>,
    pub tls_tcp_addr: String,
    pub connection_state: NodeConnectionState,
    #[serde(default)]
    pub clock_status: ClockStatus,
    pub protection_mode: String,
    #[serde(default)]
    pub protection_scope: ProtectionScope,
    #[serde(default)]
    pub exit_connectivity: ExitConnectivity,
    pub active_profile: ResourceProfile,
    pub preferred_profile: ResourceProfile,
    pub low_latency_mode: bool,
    pub underlay: UnderlayState,
    pub assist_allowed: bool,
    pub assist_pause_reason: Option<AssistPauseReason>,
    pub exit_allowed: bool,
    pub neighbors: Vec<String>,
    pub active_exit_rtt: Option<PercentileStats>,
    pub active_exit_first_hop: Option<String>,
    pub rtt_measurement_target: Option<String>,
    pub accounting: AccountingSnapshot,
    pub scheduler: SchedulerStats,
    pub route_history: Vec<RouteEvent>,
    pub setting_conflicts: Vec<SettingConflict>,
    pub relay_packets_forwarded: u64,
    pub relay_packets_blocked_policy: u64,
    pub exit_flows_opened: u64,
    pub exit_flows_denied_egress: u64,
}

struct NeighborEntry {
    link_id: u64,
    outbound: bool,
    used_by_ip_exit: bool,
    _retire: oneshot::Sender<()>,
    link: NeighborLink,
    socket_class: SocketClass,
}

struct ActiveExitFlow {
    tx_to_upstream: Option<mpsc::Sender<Vec<u8>>>,
    next_rx: u64,
    _stop: oneshot::Sender<()>,
}

struct ClientTcpFlow {
    tx: mpsc::Sender<Result<Vec<u8>, String>>,
    next_rx: u64,
}

// Pause the ordered neighbor reader after the last free slot was used.
// No extra payload is held, no mutex is held, and the permit is returned
// immediately. A later record still has to pass every normal admission check.
// Bound head-of-line delay for the other streams sharing this neighbor.
async fn allow_tcp_drain<T>(sender: mpsc::Sender<T>) {
    let _ = tokio::time::timeout(Duration::from_millis(50), sender.reserve()).await;
}

// Distinct namespaces when both participants act as exits for one another.
fn owns_flow(owner: NodeId, peer: NodeId, flow_id: u64) -> bool {
    flow_id & 1 == u64::from(owner > peer)
}

const MAX_SESSIONS: usize = 256;
const MAX_PENDING: usize = 128;
type PeerRequest = (NodeId, u64);

#[derive(Debug, thiserror::Error)]
#[error("Economy control transmit budget exhausted")]
struct ServiceCreditExhausted;

struct PendingProbe {
    sent_at: Instant,
    bucket: TrafficBucket,
    tx: oneshot::Sender<f64>,
}

struct RelayWork {
    frame: WireFrame,
    next_hop: NodeId,
    destination_link: u64,
    source_link: u64,
    prefer_datagram: bool,
}

struct TransitBudget {
    last: Instant,
    credit: Option<u128>,
}

impl TransitBudget {
    fn new() -> Self {
        Self {
            last: Instant::now(),
            credit: None,
        }
    }

    // One second of burst credit. Keep fractional bytes as byte-nanoseconds.
    fn admit(&mut self, now: Instant, rate: u64, bytes: usize) -> bool {
        let ceiling = u128::from(rate) * 1_000_000_000;
        let refill = now
            .duration_since(self.last)
            .as_nanos()
            .saturating_mul(rate.into());
        let credit = self
            .credit
            .unwrap_or(ceiling)
            .saturating_add(refill)
            .min(ceiling);
        self.last = now;
        let cost = bytes as u128 * 1_000_000_000;
        self.credit = Some(if credit >= cost {
            credit - cost
        } else {
            credit
        });
        credit >= cost
    }
}

struct NodeInner {
    dialer: NeighborDialer,
    nearby: std::sync::OnceLock<nearby::Admission>,
    persistent_usage: bool,
    ip_link: Option<IpLink>,
    name: String,
    identity: Arc<NodeIdentity>,
    policy: Mutex<NetworkPolicyConfig>,
    underlay: Mutex<UnderlayState>,
    ledger: Mutex<TrafficLedger>,
    clock: Clock,
    router: Mutex<RoutingEngine>,
    scheduler: Mutex<FairScheduler<RelayWork>>,
    transit_gate: Mutex<TransitBudget>,
    service_budget: Mutex<ServiceBudget>,
    dial_slots: Arc<tokio::sync::Semaphore>,
    passive_revision: tokio::sync::watch::Sender<u64>,
    exit_testbed_allowlist: Vec<SocketAddr>,
    exit_denied_prefixes: Vec<ipnet::IpNet>,
    egress_guard: Mutex<Option<EgressGuard>>,
    exit_dns_upstream: Option<SocketAddr>,
    neighbors: Mutex<HashMap<NodeId, NeighborEntry>>,
    e2e_sessions: Mutex<session_lifecycle::Sessions>,
    key_retirement: Arc<tokio::sync::Notify>,
    initiations: Arc<Initiations>,
    session_uses: Arc<SessionUses>,
    served_streams: Arc<SessionUses>,
    responder_admission: Arc<ResponderAdmission>,
    pending_probes: Mutex<HashMap<PeerRequest, PendingProbe>>,
    pending_tcp_opens: Mutex<HashMap<PeerRequest, oneshot::Sender<Result<(), String>>>>,
    client_tcp_flows: Mutex<HashMap<PeerRequest, ClientTcpFlow>>,
    client_udp_waiters: Mutex<HashMap<PeerRequest, oneshot::Sender<Vec<u8>>>>,
    client_dns_waiters: Mutex<HashMap<PeerRequest, oneshot::Sender<Result<Vec<u8>, String>>>>,
    client_peer_inbox: Mutex<mpsc::Sender<(NodeId, u32, Vec<u8>)>>,
    exit_tcp_flows: Mutex<HashMap<(NodeId, [u8; 16], u64), ActiveExitFlow>>,
    active_exit: Mutex<Option<(NodeId, Arc<PathCandidate>, u64)>>,
    exit_observation: Mutex<ExitObservation>,
    protection_scope: ProtectionScope,
    connection_state: Mutex<NodeConnectionState>,
    faults: Arc<FaultProfile>,
    quic_addr: Option<SocketAddr>,
    tls_tcp_addr: SocketAddr,
    announce_seq: AtomicU64,
    next_flow_id: AtomicU64,
    next_probe_id: AtomicU64,
    next_link_id: AtomicU64,
    listener_tasks: Mutex<Vec<tokio::task::JoinHandle<()>>>,
    pending_searches: Mutex<HashMap<[u8; 16], OriginSearch>>,
    discovery_pins: Vec<NodeId>,
    introductions: IntroductionBook,
    discovery_state: Mutex<DiscoveryState>,
    path_watch: Mutex<Option<(NodeId, RouteRequirement, Vec<PathCandidate>)>>,
    selection_gate: Mutex<()>,
    ip_prepare_gate: Mutex<()>,
    ip_maintenance_wakeup: tokio::sync::Notify,
    exit_slots: Arc<tokio::sync::Semaphore>,
    exit_revision: tokio::sync::watch::Sender<u64>,
    relay_forwarded: AtomicU64,
    relay_blocked_policy: AtomicU64,
    exit_flows_opened: AtomicU64,
    exit_flows_denied: AtomicU64,
    /// Optional audit buffer recording relayed ciphertexts (bounded to 64 items) for E2E verification.
    relay_audit_samples: Mutex<Vec<RelayAuditSample>>,
    shutdown: AtomicBool,
    static_contacts: Mutex<Vec<StaticContact>>,
    neighbor_revision: tokio::sync::watch::Sender<u64>,
}

/// Client handle for an E2E encrypted TCP stream through a voluntary Exit node.
pub struct ExitTcpStreamHandle {
    _session_use: UseGuard,
    pub flow_id: u64,
    pub exit_id: NodeId,
    node: KeystoneNode,
    rx: mpsc::Receiver<Result<Vec<u8>, String>>,
    seq: u64,
}

impl ExitTcpStreamHandle {
    pub async fn write(&mut self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        if !self
            .node
            .inner
            .client_tcp_flows
            .lock()
            .await
            .contains_key(&(self.exit_id, self.flow_id))
        {
            bail!("exit TCP flow is no longer active");
        }
        let seq = self.seq;
        let next = seq
            .checked_add(1)
            .ok_or_else(|| anyhow!("flow sequence exhausted"))?;
        // Reserve before awaiting: cancellation may leave the send outcome unknown.
        self.seq = next;
        let result = self
            .node
            .send_e2e_message(
                self.exit_id,
                E2eInnerMessage::ExitTcpData {
                    flow_id: self.flow_id,
                    seq,
                    data: data.to_vec(),
                },
                TrafficClass::Interactive,
            )
            .await;
        if result.is_err() {
            self.node
                .inner
                .client_tcp_flows
                .lock()
                .await
                .remove(&(self.exit_id, self.flow_id));
        }
        result
    }

    pub async fn read(&mut self) -> Result<Option<Vec<u8>>> {
        let result = tokio::time::timeout(Duration::from_secs(125), self.rx.recv()).await;
        if result.is_err() {
            self.node
                .inner
                .client_tcp_flows
                .lock()
                .await
                .remove(&(self.exit_id, self.flow_id));
            bail!("exit TCP read timed out, outcome unknown");
        }
        match result? {
            Some(Ok(bytes)) => {
                if bytes.is_empty() {
                    Ok(None)
                } else {
                    Ok(Some(bytes))
                }
            }
            Some(Err(reason)) => bail!("exit TCP flow reset: {reason}"),
            None => bail!("exit TCP flow is no longer active"),
        }
    }

    pub async fn close(self) -> Result<()> {
        let outcome = self
            .node
            .send_e2e_message(
                self.exit_id,
                E2eInnerMessage::ExitTcpFinish {
                    flow_id: self.flow_id,
                    next_seq: self.seq,
                },
                TrafficClass::Control,
            )
            .await;
        self.node
            .inner
            .client_tcp_flows
            .lock()
            .await
            .remove(&(self.exit_id, self.flow_id));
        outcome
    }
}

#[derive(Clone)]
pub struct KeystoneNode {
    inner: Arc<NodeInner>,
    peer_inbox_rx: Arc<Mutex<mpsc::Receiver<(NodeId, u32, Vec<u8>)>>>,
}

impl KeystoneNode {
    pub async fn start(identity: NodeIdentity, cfg: NodeConfig) -> Result<Self> {
        Self::start_with_dialer(identity, cfg, NeighborDialer::System, None).await
    }

    /// Only outbound pinned participants and application-scoped Internet clients
    /// may use a supervisor-selected VPN. Never adopt a replacement device.
    #[cfg(target_os = "linux")]
    pub async fn start_on_vpn(
        identity: NodeIdentity,
        cfg: NodeConfig,
        interface: keystone_transport::VpnInterface,
    ) -> Result<Self> {
        if cfg.policy.roles != RoleFlags::PARTICIPANT_ONLY
            || cfg.static_contacts.is_empty()
            || !cfg.bind_quic.ip().is_loopback()
            || !cfg.bind_tls_tcp.ip().is_loopback()
            || cfg.ip_link.as_ref().is_some_and(|link| {
                link.gateway || !link.is_internet()
                    || !matches!(&cfg.protection_scope, ProtectionScope::LinuxApplication { command } if !command.trim().is_empty())
            })
        {
            bail!("VPN binding requires a pinned participant or an application-scoped client");
        }
        interface.check().context("bind selected VPN interface")?;
        Self::start_with_dialer(identity, cfg, NeighborDialer::Vpn(interface), None).await
    }

    async fn start_with_dialer(
        identity: NodeIdentity,
        mut cfg: NodeConfig,
        dialer: NeighborDialer,
        nearby_listener: Option<tokio::net::TcpListener>,
    ) -> Result<Self> {
        if cfg.exit_denied_prefixes.len() > 64 {
            bail!("at most 64 local exit exclusions");
        }
        if cfg
            .ip_link
            .as_ref()
            .is_some_and(|link| link.is_internet() && link.gateway)
        {
            if !cfg.policy.roles.exit {
                bail!("the IP gateway needs explicit exit permission");
            }
            if cfg.ledger_path.is_none() && cfg.exit_testbed_allowlist.is_empty() {
                bail!("the Internet IP gateway needs a persistent traffic ledger");
            }
        }
        if cfg.policy.roles.exit && cfg.policy.exit_policy.is_none() {
            bail!("exit requires an explicit policy");
        }
        cfg.router.low_latency_mode = cfg.policy.low_latency_mode;
        if cfg.static_contacts.len() > 32
            || cfg
                .static_contacts
                .iter()
                .any(|c| c.node_id.is_none() || (c.quic_addr.is_none() && c.tls_tcp_addr.is_none()))
        {
            bail!(
                "provide at most 32 contacts, each with a pinned NodeId and at least one endpoint"
            );
        }
        cfg.discovery_pins.sort_unstable();
        cfg.discovery_pins.dedup();
        if cfg.discovery_pins.len() > MAX_DISCOVERY_PINS
            || cfg.discovery_pins.contains(&identity.node_id())
        {
            bail!(
                "provide at most {MAX_DISCOVERY_PINS} distinct discovery pins other than this node"
            );
        }
        let introductions = IntroductionBook::new(identity.node_id(), cfg.introductions)?;
        let identity = Arc::new(identity);
        let faults = FaultProfile::none();

        let quic_listener = match QuicListener::bind(&identity, cfg.bind_quic, faults.clone()) {
            Ok(listener) => Some(listener),
            Err(keystone_transport::TransportError::Io(error))
                if error.kind() == std::io::ErrorKind::Unsupported
                    || (cfg!(windows) && error.raw_os_error() == Some(10045)) =>
            {
                None
            }
            Err(error) => return Err(error).context("bind QUIC neighbor transport"),
        };
        let tls_listener = match nearby_listener {
            Some(listener) => TlsTcpListener::from_listener(&identity, listener, faults.clone()),
            None => TlsTcpListener::bind(&identity, cfg.bind_tls_tcp, faults.clone()).await,
        }
        .context("bind TLS neighbor transport")?;
        // Preserve the VPN dialer and the loopback-only client isolation boundary.
        let dialer = match (&dialer, &quic_listener) {
            (NeighborDialer::System, Some(listener))
                if !listener.local_addr().ip().is_loopback() =>
            {
                listener.peer_dialer()
            }
            _ => dialer,
        };
        let quic_addr = quic_listener.as_ref().map(QuicListener::local_addr);
        let tls_tcp_addr = tls_listener.local_addr();

        let now = now_secs();
        let ledger = match &cfg.ledger_path {
            Some(p) => TrafficLedger::open(p, now)?,
            None => TrafficLedger::in_memory(now),
        };

        let egress_guard = if cfg.policy.roles.exit {
            let ep = cfg
                .policy
                .exit_policy
                .clone()
                .unwrap_or_else(ExitPolicySummary::default);
            Some(
                EgressGuard::new(ep)
                    .with_denied_prefixes(cfg.exit_denied_prefixes.clone())
                    .with_testbed_allowlist(cfg.exit_testbed_allowlist.clone()),
            )
        } else {
            None
        };

        let eff = cfg.policy.evaluate(
            &cfg.initial_underlay,
            ledger.daily_transit_total(),
            ledger.monthly_transit_total(),
        );
        let mut scheduler_config = cfg.scheduler.clone();
        scheduler_config.max_transit_queue_bytes = scheduler_config
            .max_transit_queue_bytes
            .min(cfg.policy.max_transit_queue_bytes);
        let scheduler = FairScheduler::new(scheduler_config, eff.transit.allowed);

        let (peer_tx, peer_rx) = mpsc::channel(128);
        let initial_state = if cfg.policy.strict_kill_switch {
            NodeConnectionState::ProtectedTrafficStopped {
                reason: "awaiting authenticated peer path".into(),
            }
        } else {
            NodeConnectionState::Reconnecting {
                reason: "initializing".into(),
            }
        };

        let sessions = session_lifecycle::Sessions::new(
            cfg.static_contacts
                .iter()
                .filter_map(|c| c.node_id)
                .chain(cfg.discovery_pins.iter().copied())
                .chain(cfg.ip_link.iter().map(|link| link.peer)),
        );
        let inner = Arc::new(NodeInner {
            dialer,
            nearby: std::sync::OnceLock::new(),
            persistent_usage: cfg.ledger_path.is_some(),
            ip_link: cfg.ip_link,
            name: cfg.name,
            identity: identity.clone(),
            policy: Mutex::new(cfg.policy),
            underlay: Mutex::new(cfg.initial_underlay),
            clock: Clock::new(ledger.snapshot().latest_utc_secs),
            ledger: Mutex::new(ledger),
            router: Mutex::new(RoutingEngine::new(identity.node_id(), cfg.router)),
            scheduler: Mutex::new(scheduler),
            transit_gate: Mutex::new(TransitBudget::new()),
            service_budget: Mutex::new(ServiceBudget::default()),
            dial_slots: Arc::new(tokio::sync::Semaphore::new(4)),
            passive_revision: tokio::sync::watch::channel(0).0,
            exit_testbed_allowlist: cfg.exit_testbed_allowlist,
            exit_denied_prefixes: cfg.exit_denied_prefixes,
            egress_guard: Mutex::new(egress_guard),
            exit_dns_upstream: cfg.exit_dns_upstream,
            neighbors: Mutex::new(HashMap::new()),
            e2e_sessions: Mutex::new(sessions),
            key_retirement: Arc::new(tokio::sync::Notify::new()),
            initiations: Arc::new(Initiations::default()),
            session_uses: Arc::new(SessionUses::default()),
            served_streams: Arc::new(SessionUses::default()),
            responder_admission: Arc::new(ResponderAdmission::default()),
            pending_probes: Mutex::new(HashMap::new()),
            pending_tcp_opens: Mutex::new(HashMap::new()),
            client_tcp_flows: Mutex::new(HashMap::new()),
            client_udp_waiters: Mutex::new(HashMap::new()),
            client_dns_waiters: Mutex::new(HashMap::new()),
            client_peer_inbox: Mutex::new(peer_tx),
            exit_tcp_flows: Mutex::new(HashMap::new()),
            active_exit: Mutex::new(None),
            exit_observation: Mutex::new(ExitObservation::default()),
            protection_scope: cfg.protection_scope,
            connection_state: Mutex::new(initial_state),
            faults,
            quic_addr,
            tls_tcp_addr,
            // Reserve 16 low bits for announcements made in the same millisecond.
            announce_seq: AtomicU64::new(now_ms().saturating_mul(65_536)),
            next_flow_id: AtomicU64::new(1),
            next_probe_id: AtomicU64::new(1),
            next_link_id: AtomicU64::new(1),
            listener_tasks: Mutex::new(Vec::new()),
            path_watch: Mutex::new(None),
            pending_searches: Mutex::new(HashMap::new()),
            discovery_pins: cfg.discovery_pins,
            introductions,
            discovery_state: Mutex::new(DiscoveryState::default()),
            selection_gate: Mutex::new(()),
            ip_prepare_gate: Mutex::new(()),
            ip_maintenance_wakeup: tokio::sync::Notify::new(),
            exit_slots: Arc::new(tokio::sync::Semaphore::new(MAX_PENDING)),
            exit_revision: tokio::sync::watch::channel(0).0,
            relay_forwarded: AtomicU64::new(0),
            relay_blocked_policy: AtomicU64::new(0),
            exit_flows_opened: AtomicU64::new(0),
            exit_flows_denied: AtomicU64::new(0),
            relay_audit_samples: Mutex::new(Vec::new()),
            shutdown: AtomicBool::new(false),
            static_contacts: Mutex::new(cfg.static_contacts),
            neighbor_revision: tokio::sync::watch::channel(0).0,
        });

        let node = Self {
            inner: inner.clone(),
            peer_inbox_rx: Arc::new(Mutex::new(peer_rx)),
        };

        // Self-ingest own announcement so neighbors/PEX can always fetch it.
        // Keep local diagnostics available if the persisted UTC floor is ahead.
        if node.inner.clock.utc().is_ok() {
            let self_ann = node.build_signed_announcement().await?;
            node.inner
                .router
                .lock()
                .await
                .ingest_announcement(self_ann, node.inner.clock.utc()?)?;
        }

        let node_q = node.clone();
        let quic_task = tokio::spawn(async move {
            let Some(listener) = quic_listener else {
                return;
            };
            let mut revision = node_q.inner.passive_revision.subscribe();
            while !node_q.inner.shutdown.load(Ordering::Acquire) {
                let accepting =
                    listener.accept_if(SocketClass::Transit, |remote| node_q.admit_passive(remote));
                tokio::select! {
                    biased;
                    _ = revision.changed() => continue,
                    result = accepting => node_q.finish_passive(result.map(NeighborLink::Quic)).await,
                }
            }
            listener.close();
        });

        let node_t = node.clone();
        let tls_task = tokio::spawn(async move {
            let mut revision = node_t.inner.passive_revision.subscribe();
            while !node_t.inner.shutdown.load(Ordering::Acquire) {
                let accepting = tls_listener
                    .accept_if(SocketClass::Transit, |remote| node_t.admit_passive(remote));
                tokio::select! {
                    biased;
                    _ = revision.changed() => continue,
                    result = accepting => node_t.finish_passive(result.map(NeighborLink::TlsTcp)).await,
                }
            }
        });

        let key_owner = node.clone();
        let key_expiry = tokio::spawn(async move { key_owner.reap_session_keys().await });
        let clock_change = Arc::new(tokio::sync::Notify::new());
        let observer = clock_change.clone();
        let maintenance_node = node.clone();
        let maintenance =
            tokio::spawn(async move { maintenance_node.monitor_paths(observer).await });
        let publisher = node.clone();
        let refresh = tokio::spawn(async move {
            // Keep the periodic fallback even if an early announcement cannot be sent.
            let period = Duration::from_secs(120);
            let mut scheduled =
                tokio::time::interval_at(tokio::time::Instant::now() + period, period);
            scheduled.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
            loop {
                tokio::select! {
                    _ = scheduled.tick() => {},
                    _ = clock_change.notified() => {},
                }
                if publisher.should_publish_periodically().await
                    && !publisher.inner.neighbors.lock().await.is_empty()
                {
                    let _ = publisher.broadcast_announcement().await;
                }
            }
        });
        let admission = node.inner.responder_admission.clone();
        let proof_expiry = tokio::spawn(async move { admission.expire_proofs().await });
        let contacts_node = node.clone();
        let bootstrap = tokio::spawn(async move { contacts_node.maintain_static_contacts().await });
        node.inner.listener_tasks.lock().await.extend([
            quic_task,
            tls_task,
            key_expiry,
            maintenance,
            refresh,
            bootstrap,
            proof_expiry,
        ]);
        Ok(node)
    }

    async fn maintain_static_contacts(&self) {
        let mut contacts = HashMap::<NodeId, Vec<StaticContact>>::new();
        for contact in self.inner.static_contacts.lock().await.clone() {
            if let Some(id) = contact.node_id {
                contacts.entry(id).or_default().push(contact);
            }
        }
        let dials = Arc::new(tokio::sync::Semaphore::new(4));
        let mut tasks = tokio::task::JoinSet::new();
        for (id, entries) in contacts {
            let node = self.clone();
            let dials = dials.clone();
            tasks.spawn(async move { node.maintain_static_contact(id, &entries, &dials).await });
        }
        while tasks.join_next().await.is_some() {}
    }

    async fn maintain_static_contact(
        &self,
        id: NodeId,
        contacts: &[StaticContact],
        dials: &tokio::sync::Semaphore,
    ) {
        let mut revisions = self.inner.neighbor_revision.subscribe();
        let mut delay = Duration::from_secs(2);
        let mut retry = false;
        loop {
            if self.has_neighbor(id).await {
                // A healthy long-lived link costs no bootstrap polling. A current
                // reader's retirement wakes the task, with fresh retry state.
                delay = Duration::from_secs(2);
                retry = false;
                if revisions.changed().await.is_err() {
                    return;
                }
                continue;
            }

            if retry {
                self.record_service(ServiceEvent::BootstrapRetry).await;
            }
            for contact in contacts {
                let Ok(_slot) = dials.acquire().await else {
                    return;
                };
                if self.has_neighbor(id).await {
                    break;
                }
                let connect = self.connect_neighbor(
                    Some(id),
                    contact.quic_addr,
                    contact.tls_tcp_addr,
                    SocketClass::Own,
                );
                if matches!(
                    tokio::time::timeout(Duration::from_secs(5), connect).await,
                    Ok(Ok(_))
                ) {
                    break;
                }
            }

            if self.has_neighbor(id).await {
                continue;
            }
            retry = true;
            tokio::time::sleep(delay).await;
            delay = (delay * 2).min(Duration::from_secs(120));
        }
    }

    fn announce_neighbor_change(&self) {
        self.inner
            .neighbor_revision
            .send_modify(|rev| *rev = rev.wrapping_add(1));
        if self.internet_client().is_some() {
            self.inner.ip_maintenance_wakeup.notify_one();
        }
    }

    pub fn has_persistent_usage(&self) -> bool {
        self.inner.persistent_usage
    }

    pub fn node_id(&self) -> NodeId {
        self.inner.identity.node_id()
    }

    /// Legacy accessor for loopback fixtures. Port zero denotes an unavailable UDP endpoint.
    pub fn quic_addr(&self) -> SocketAddr {
        self.quic_endpoint()
            .unwrap_or_else(|| SocketAddr::new(self.tls_tcp_addr().ip(), 0))
    }

    pub fn quic_endpoint(&self) -> Option<SocketAddr> {
        self.inner.quic_addr
    }

    pub fn tls_tcp_addr(&self) -> SocketAddr {
        self.inner.tls_tcp_addr
    }

    pub fn faults(&self) -> Arc<FaultProfile> {
        self.inner.faults.clone()
    }

    pub async fn shutdown(&self) {
        self.inner.shutdown.store(true, Ordering::Release);
        self.inner.responder_admission.close();
        self.inner
            .exit_revision
            .send_modify(|epoch| *epoch = epoch.wrapping_add(1));
        let tasks = std::mem::take(&mut *self.inner.listener_tasks.lock().await);
        for task in tasks {
            task.abort();
            let _ = task.await;
        }
        self.inner.exit_tcp_flows.lock().await.clear();
        self.inner.client_tcp_flows.lock().await.clear();
        let mut neighbors = self.inner.neighbors.lock().await;
        for (_, entry) in neighbors.drain() {
            entry.link.close("node_shutdown");
        }
        drop(neighbors);
        self.inner.e2e_sessions.lock().await.clear();
        self.inner.initiations.clear();
        let _dispatch = self.inner.transit_gate.lock().await;
        let mut ledger = self.inner.ledger.lock().await;
        ledger.roll_window(self.inner.clock.accounting_time());
        let _ = ledger.close();
    }

    pub async fn effective_policy(&self) -> EffectivePolicy {
        let policy = self.inner.policy.lock().await.clone();
        let underlay = self.inner.underlay.lock().await.clone();
        let mut ledger = self.inner.ledger.lock().await;
        let wall = self.inner.clock.utc();
        if let Ok(now) = wall {
            ledger.roll_window(now);
        }
        let mut effective = policy.evaluate(
            &underlay,
            ledger.daily_transit_total(),
            ledger.monthly_transit_total(),
        );
        if wall.is_err() {
            effective.transit.allowed = false;
            effective.transit.pause_reason = Some(AssistPauseReason::ClockRollback);
            effective.exit_allowed = false;
        }
        effective
    }

    /// Update OS-reported underlay state (e.g. Wi-Fi -> Cellular, metered Wi-Fi, hotspot,
    /// battery/charging, thermal). Immediately enforces the transit migration firewall!
    pub async fn set_underlay_state(&self, new_state: UnderlayState) {
        let dispatch = self.inner.transit_gate.lock().await;
        let before = self.effective_policy().await;
        if let Some(guard) = self.inner.egress_guard.lock().await.as_mut() {
            guard.refresh_interfaces();
        }
        let changed = {
            let mut current = self.inner.underlay.lock().await;
            let changed = current.is_cost_sensitive() != new_state.is_cost_sensitive()
                || current.interface_id != new_state.interface_id
                || current.link_type != new_state.link_type;
            *current = new_state;
            changed
        };
        if changed {
            self.passive_policy_changed();
        }
        self.apply_assistance_policy().await;
        let after = self.effective_policy().await;
        let assistance_changed = (before.exit_allowed, before.transit.allowed)
            != (after.exit_allowed, after.transit.allowed);
        // A device limit can change the active schedule and passive
        // admission even for participants whose roles never allow transit.
        if !changed && (assistance_changed || before.active_profile != after.active_profile) {
            self.passive_policy_changed();
        }
        drop(dispatch);
        if assistance_changed {
            let _ = self.broadcast_announcement().await;
        }
    }

    fn passive_policy_changed(&self) {
        self.inner
            .passive_revision
            .send_modify(|rev| *rev = rev.wrapping_add(1));
    }

    // Caller holds transit_gate. The transport queue belongs to the neighbor link,
    // so closing links that carried foreign frames also discards buffered writes.
    async fn apply_assistance_policy(&self) {
        let eff = self.effective_policy().await;
        let limit = self.inner.policy.lock().await.max_transit_queue_bytes;
        {
            let mut sched = self.inner.scheduler.lock().await;
            sched.set_transit_limit(limit);
            sched.set_transit_enabled(eff.transit.allowed);
        }
        if !eff.exit_allowed {
            if let Some(link) = self.inner.ip_link.as_ref().filter(|link| link.gateway) {
                link.clear_flows();
            }
            self.inner
                .exit_revision
                .send_modify(|epoch| *epoch = epoch.wrapping_add(1));
            self.inner.exit_tcp_flows.lock().await.clear();
        }
        let restrict_passive = eff.active_profile == ResourceProfile::Economy
            && !eff.transit.allowed
            && !eff.exit_allowed;
        let private_pins = if restrict_passive {
            self.private_inbound_pins().await
        } else {
            Vec::new()
        };
        if eff.transit.tear_down_existing_transit || !eff.exit_allowed || restrict_passive {
            let mut neighbors = self.inner.neighbors.lock().await;
            let mut router = self.inner.router.lock().await;
            let previous = neighbors.len();
            neighbors.retain(|id, entry| {
                if (eff.transit.tear_down_existing_transit
                    && entry.socket_class == SocketClass::Transit)
                    || (!eff.exit_allowed && entry.used_by_ip_exit)
                    || (restrict_passive && !entry.outbound && !private_pins.contains(id))
                {
                    entry.link.close("assistance_policy_teardown");
                    router.remove_neighbor(*id);
                    return false;
                }
                true
            });
            if neighbors.len() != previous {
                self.announce_neighbor_change();
            }
        }
    }

    pub async fn update_policy(&self, mut update_fn: impl FnMut(&mut NetworkPolicyConfig)) {
        let _dispatch = self.inner.transit_gate.lock().await;
        {
            let mut policy = self.inner.policy.lock().await;
            let previous_exit_policy = policy.exit_policy.clone();
            update_fn(&mut policy);
            if self.inner.dialer.is_bound() {
                policy.roles = RoleFlags::PARTICIPANT_ONLY;
            }
            self.inner
                .router
                .lock()
                .await
                .set_low_latency_mode(policy.low_latency_mode);
            if previous_exit_policy != policy.exit_policy {
                if let Some(link) = self.inner.ip_link.as_ref().filter(|link| link.gateway) {
                    link.clear_flows();
                }
                self.inner
                    .exit_revision
                    .send_modify(|epoch| *epoch = epoch.wrapping_add(1));
                self.inner.exit_tcp_flows.lock().await.clear();
            }
            *self.inner.egress_guard.lock().await = policy
                .exit_policy
                .clone()
                .filter(|_| policy.roles.exit)
                .map(|ep| {
                    EgressGuard::new(ep)
                        .with_denied_prefixes(self.inner.exit_denied_prefixes.clone())
                        .with_testbed_allowlist(self.inner.exit_testbed_allowlist.clone())
                });
        }
        self.passive_policy_changed();
        self.apply_assistance_policy().await;
        drop(_dispatch);
        let _ = self.broadcast_announcement().await;
    }

    fn advertised_capabilities(
        &self,
        policy: &NetworkPolicyConfig,
        eff: &EffectivePolicy,
        peer: Option<NodeId>,
    ) -> Capabilities {
        let mut cap_bits = Capabilities::PARTICIPANT
            | Capabilities::EXIT_FLOW_V2
            | Capabilities::TLS_TCP
            | Capabilities::IPV6
            | Capabilities::NAT64
            | Capabilities::KEY_ROTATION
            | Capabilities::E2E_PROBE;
        if self.quic_endpoint().is_some() {
            cap_bits |= Capabilities::QUIC_DATAGRAM;
        }
        if let Some(link) = self.inner.ip_link.as_ref() {
            if peer.is_none_or(|id| id == link.peer) && (!link.gateway || eff.exit_allowed) {
                cap_bits |= link.capability();
            }
        }
        if policy.roles.relay && eff.transit.allowed {
            cap_bits |= Capabilities::RELAY;
        }
        if policy.roles.exit && eff.exit_allowed {
            if let Some(ep) = &policy.exit_policy {
                if ep.allow_tcp {
                    cap_bits |= Capabilities::EXIT_TCP;
                }
                if ep.allow_udp {
                    cap_bits |= Capabilities::EXIT_UDP;
                }
                if ep.allow_dns && self.inner.exit_dns_upstream.is_some() {
                    cap_bits |= Capabilities::EXIT_DNS;
                }
            }
        }

        Capabilities::new(cap_bits)
    }

    pub async fn build_signed_announcement(&self) -> Result<NodeAnnouncement> {
        let policy = self.inner.policy.lock().await.clone();
        let eff = self.effective_policy().await;
        let now = self.inner.clock.utc()?;
        let seq = self.inner.announce_seq.fetch_add(1, Ordering::Relaxed);

        let capabilities = self.advertised_capabilities(&policy, &eff, None);
        let roles = RoleFlags {
            participant: true,
            relay: policy.roles.relay && eff.transit.allowed,
            exit: policy.roles.exit && eff.exit_allowed,
        };

        let mut transports = Vec::new();
        if let Some(addr) = self.quic_endpoint() {
            transports.push(TransportEndpoint {
                kind: TransportKind::QuicDatagram,
                addr: addr.to_string(),
                mtu: DEFAULT_SAFE_MTU,
            });
        }
        transports.push(TransportEndpoint {
            kind: TransportKind::TlsTcp,
            addr: self.tls_tcp_addr().to_string(),
            mtu: DEFAULT_SAFE_MTU,
        });
        let body = NodeAnnouncementBody {
            version: ProtocolVersion::CURRENT,
            node_id: self.node_id(),
            public_key: self.inner.identity.public_key(),
            seq_no: seq,
            issued_at_secs: now,
            expires_at_secs: now + 300,
            capabilities,
            roles,
            transports,
            exit_policy: if roles.exit { policy.exit_policy } else { None },
            advertised_capacity_hint_kbps: None,
        };
        Ok(NodeAnnouncement::sign(&self.inner.identity, body)?)
    }

    async fn admit_passive(&self, remote: SocketAddr) -> bool {
        if self.inner.dialer.is_bound() {
            return false;
        }
        let effective = self.effective_policy().await;
        if effective.active_profile == ResourceProfile::Economy {
            let has_private_peers = self.personal_inbound_pin().is_some()
                || !self
                    .inner
                    .policy
                    .lock()
                    .await
                    .allowed_own_device_peers
                    .is_empty();
            let nearby = self
                .inner
                .nearby
                .get()
                .is_some_and(|set| set.permits(remote, None));
            let known_address = self.inner.static_contacts.lock().await.iter().any(|entry| {
                [entry.quic_addr, entry.tls_tcp_addr]
                    .into_iter()
                    .flatten()
                    .any(|addr| addr.ip() == remote.ip())
            });
            if !effective.transit.allowed
                && !effective.exit_allowed
                && !has_private_peers
                && !known_address
                && !nearby
            {
                self.record_service(ServiceEvent::PassiveRefused).await;
                return false;
            }
            if !self
                .take_service_credit(ServiceAdmission::PassiveHandshake, 1)
                .await
            {
                self.record_service(ServiceEvent::PassiveRefused).await;
                return false;
            }
        }
        self.record_service(ServiceEvent::PassiveHandshakeStarted)
            .await;
        true
    }

    fn personal_inbound_pin(&self) -> Option<NodeId> {
        self.inner
            .ip_link
            .as_ref()
            .filter(|link| !link.gateway && !link.is_internet())
            .map(|link| link.peer)
    }

    async fn private_inbound_pins(&self) -> Vec<NodeId> {
        let pins = self
            .inner
            .policy
            .lock()
            .await
            .allowed_own_device_peers
            .iter()
            .filter_map(|id| NodeId::from_hex(id).ok())
            .collect::<Vec<_>>();
        let contacts = self.inner.static_contacts.lock().await;
        pins.into_iter()
            .chain(self.personal_inbound_pin())
            .chain(contacts.iter().filter_map(|entry| entry.node_id))
            .collect()
    }

    async fn passive_peer_is_own(&self, peer: NodeId) -> bool {
        self.private_inbound_pins().await.contains(&peer)
    }

    async fn finish_passive(&self, transport: keystone_transport::Result<NeighborLink>) {
        match transport {
            Ok(link) => {
                let accepting = self.accept_neighbor_link(link.clone());
                let mut revision = self.inner.passive_revision.subscribe();
                let result = tokio::select! {
                    biased;
                    _ = revision.changed() => Err(anyhow!("passive policy changed")),
                    result = accepting => result,
                };
                if result.is_err() {
                    link.close("passive_admission_failed");
                    self.record_service(ServiceEvent::PassiveFailed).await;
                }
            }
            Err(TransportError::PolicyRejected) => {}
            Err(TransportError::Io(_)) => tokio::time::sleep(Duration::from_millis(20)).await,
            Err(_) => self.record_service(ServiceEvent::PassiveFailed).await,
        }
    }

    async fn begin_neighbor_dial(
        &self,
        class: SocketClass,
    ) -> Result<tokio::sync::OwnedSemaphorePermit> {
        let effective = self.effective_policy().await;
        if class == SocketClass::Transit && !effective.transit.allowed {
            bail!("transit is not permitted");
        }
        let Ok(slot) = self.inner.dial_slots.clone().try_acquire_owned() else {
            self.record_service(ServiceEvent::BudgetDenied).await;
            bail!("node neighbor establishment concurrency exhausted");
        };
        if effective.active_profile == ResourceProfile::Economy
            && !self.take_service_credit(ServiceAdmission::Dial, 1).await
        {
            bail!("Economy transport establishment budget exhausted");
        }
        self.record_service(ServiceEvent::DialStarted).await;
        Ok(slot)
    }

    /// Connect to a neighbor using QUIC DATAGRAM primary with automatic TLS/TCP fallback.
    pub async fn connect_neighbor(
        &self,
        expected_peer: Option<NodeId>,
        quic_addr: Option<SocketAddr>,
        tls_tcp_addr: Option<SocketAddr>,
        socket_class: SocketClass,
    ) -> Result<(NodeId, TransportKind)> {
        if self.inner.dialer.is_bound()
            && (expected_peer.is_none() || socket_class != SocketClass::Own)
        {
            bail!("VPN binding requires a pinned participant connection");
        }
        let mut policy = self.inner.passive_revision.subscribe();
        let _slot = self.begin_neighbor_dial(socket_class).await?;
        let connecting = async {
            let link = self
                .inner
                .dialer
                .dial(
                    &self.inner.identity,
                    expected_peer,
                    (
                        quic_addr.filter(|addr| self.quic_endpoint().is_some() && addr.port() != 0),
                        tls_tcp_addr,
                    ),
                    socket_class,
                    self.inner.faults.clone(),
                    Duration::from_millis(800),
                )
                .await?;
            self.finish_outbound(link, socket_class).await
        };
        let result = tokio::select! {
            biased;
            _ = policy.changed(), if socket_class == SocketClass::Transit => Err(anyhow!("transit policy changed")),
            result = connecting => result,
        };
        if result.is_err() {
            self.record_service(ServiceEvent::DialFailed).await;
        }
        result
    }

    /// Authenticate a TCP socket that the OS adapter has connected on a selected underlay.
    pub async fn connect_neighbor_tls_stream(
        &self,
        expected: NodeId,
        stream: TcpStream,
        remote: SocketAddr,
        socket_class: SocketClass,
    ) -> Result<(NodeId, TransportKind)> {
        if self.inner.dialer.is_bound() {
            bail!("VPN binding requires the node to open the socket");
        }
        let mut policy = self.inner.passive_revision.subscribe();
        let _slot = self.begin_neighbor_dial(socket_class).await?;
        let connecting = async {
            let link = keystone_transport::tls_tcp::TlsTcpLink::from_connected_stream(
                &self.inner.identity,
                Some(expected),
                stream,
                remote,
                socket_class,
                self.inner.faults.clone(),
            )
            .await?;
            self.finish_outbound(NeighborLink::TlsTcp(link), socket_class)
                .await
        };
        let result = tokio::select! {
            biased;
            _ = policy.changed(), if socket_class == SocketClass::Transit => Err(anyhow!("transit policy changed")),
            result = connecting => result,
        };
        if result.is_err() {
            self.record_service(ServiceEvent::DialFailed).await;
        }
        result
    }

    async fn finish_outbound(
        &self,
        link: NeighborLink,
        class: SocketClass,
    ) -> Result<(NodeId, TransportKind)> {
        let result = self.register_outbound_link(link.clone(), class).await;
        if result.is_err() {
            link.close("outbound_admission_failed");
        }
        result
    }

    async fn register_outbound_link(
        &self,
        link: NeighborLink,
        socket_class: SocketClass,
    ) -> Result<(NodeId, TransportKind)> {
        let peer_id = link.peer_id();
        let kind = link.kind();

        // Exchange authenticated NeighborHello (strictly ordered before any data/gossip frames)
        let hello = self.make_hello(socket_class == SocketClass::Transit)?;
        self.send_service(
            &link,
            &WireFrame::Hello(hello),
            false,
            TrafficBucket::SessionSetup,
            ServiceAdmission::Essential,
        )
        .await?;

        let (peer_frame, recv_bytes) =
            tokio::time::timeout(Duration::from_secs(3), link.recv_frame()).await??;
        self.record_bytes(TrafficBucket::SessionSetup, recv_bytes as u64, 0)
            .await;
        match peer_frame {
            WireFrame::Hello(peer_hello) => {
                if peer_hello.node_id != peer_id {
                    link.close("hello_identity_mismatch");
                    bail!("peer NeighborHello node_id does not match TLS cert identity");
                }
                self.check_hello_time(&peer_hello, true)?;
            }
            _ => {
                link.close("expected_hello");
                bail!("peer did not reply with NeighborHello");
            }
        }

        self.register_link(peer_id, link.clone(), socket_class, true)
            .await?;

        let _ = self
            .announce_on_link(&link, ServiceAdmission::Essential)
            .await;
        Ok((peer_id, kind))
    }

    async fn accept_neighbor_link(&self, link: NeighborLink) -> Result<()> {
        let peer_id = link.peer_id();
        let (first_frame, bytes) =
            tokio::time::timeout(Duration::from_secs(3), link.recv_frame()).await??;
        self.record_bytes(TrafficBucket::SessionSetup, bytes as u64, 0)
            .await;

        let hello = match first_frame {
            WireFrame::Hello(h) => h,
            _ => {
                link.close("expected_hello");
                bail!("peer did not send NeighborHello first");
            }
        };
        if hello.node_id != peer_id {
            link.close("hello_identity_mismatch");
            bail!("NeighborHello node_id does not match TLS cert identity");
        }
        let pinned = self.personal_inbound_pin() == Some(peer_id)
            || self
                .inner
                .static_contacts
                .lock()
                .await
                .iter()
                .any(|c| c.node_id == Some(peer_id));
        self.check_hello_time(&hello, pinned)?;

        let local_roles = self.inner.policy.lock().await.roles;
        let eff = self.effective_policy().await;
        let is_own_peer = self.passive_peer_is_own(peer_id).await;
        let nearby = self
            .inner
            .nearby
            .get()
            .is_some_and(|set| set.permits(link.remote_addr(), Some(peer_id)));
        if eff.active_profile == ResourceProfile::Economy
            && !is_own_peer
            && !nearby
            && !eff.transit.allowed
            && !eff.exit_allowed
        {
            bail!("unsolicited passive peer on a cost-sensitive network");
        }

        // Classify accepted link honestly:
        // - If this node is a pure Relay (not Exit, not own device), incoming links are Transit-class
        //   so they are immediately torn down on Wi-Fi -> Cellular / quota / thermal policy triggers!
        let socket_class = if is_own_peer {
            SocketClass::Own
        } else if local_roles.relay && !local_roles.exit {
            SocketClass::Transit
        } else if hello.transit_channel && !local_roles.exit {
            SocketClass::Transit
        } else {
            SocketClass::Own
        };

        if socket_class == SocketClass::Transit && !eff.transit.allowed {
            link.close("transit_disabled");
            bail!("transit neighbor rejected by local policy");
        }
        if local_roles.exit && !local_roles.relay && !is_own_peer && !eff.exit_allowed {
            link.close("exit_disabled");
            bail!("exit neighbor rejected because exit role is paused/disabled");
        }

        // Reply with our NeighborHello first, register link, then send signed Announcement
        let our_hello = self.make_hello(socket_class == SocketClass::Transit)?;
        self.send_service(
            &link,
            &WireFrame::Hello(our_hello),
            false,
            TrafficBucket::SessionSetup,
            ServiceAdmission::Background,
        )
        .await?;
        self.register_link(peer_id, link.clone(), socket_class, false)
            .await?;
        let _ = self
            .announce_on_link(&link, ServiceAdmission::Background)
            .await;
        Ok(())
    }

    async fn register_link(
        &self,
        peer_id: NodeId,
        link: NeighborLink,
        socket_class: SocketClass,
        outbound: bool,
    ) -> Result<()> {
        let _policy_guard = self.inner.transit_gate.lock().await;
        let effective = self.effective_policy().await;
        if self.inner.shutdown.load(Ordering::Acquire)
            || (socket_class == SocketClass::Transit && !effective.transit.allowed)
            || (!outbound
                && effective.active_profile == ResourceProfile::Economy
                && !effective.transit.allowed
                && !effective.exit_allowed
                && !self.passive_peer_is_own(peer_id).await
                && !self
                    .inner
                    .nearby
                    .get()
                    .is_some_and(|set| set.permits(link.remote_addr(), Some(peer_id))))
        {
            link.close("admission_disabled");
            bail!("neighbor admission disabled");
        }
        let link_id = self.inner.next_link_id.fetch_add(1, Ordering::Relaxed);
        let (retire, retired) = oneshot::channel();
        {
            let mut neighbors = self.inner.neighbors.lock().await;
            let mut router = self.inner.router.lock().await;
            if let Some(existing) = neighbors.get(&peer_id) {
                // Both peers keep the same physical link when they dial each other.
                let preferred_outbound = self.node_id() < peer_id;
                if existing.outbound != outbound && existing.outbound == preferred_outbound {
                    link.close("duplicate_neighbor_direction");
                    bail!("simultaneous dial: preferred neighbor link already installed");
                }
                router.remove_neighbor(peer_id);
            }
            if !router.register_neighbor(peer_id) {
                link.close("neighbor_limit");
                bail!("neighbor admission limit reached");
            }
            router.add_candidate(PathCandidate::direct(peer_id, link.kind()));
            if let Some(old) = neighbors.insert(
                peer_id,
                NeighborEntry {
                    link_id,
                    outbound,
                    used_by_ip_exit: false,
                    link: link.clone(),
                    socket_class,
                    _retire: retire,
                },
            ) {
                old.link.close("replaced_neighbor");
            }
        }
        self.announce_neighbor_change();

        let node = self.clone();
        tokio::spawn(async move {
            let receive = async {
                while !node.inner.shutdown.load(Ordering::Acquire) {
                    let Ok((frame, bytes)) = link.recv_frame().await else {
                        break;
                    };
                    let _ = node
                        .handle_neighbor_frame(peer_id, link_id, frame, bytes)
                        .await;
                }
            };
            tokio::select! {
                biased;
                _ = retired => {}
                _ = receive => {}
            }
            // Cleanup dead neighbor only if it's still the active link
            let mut map = node.inner.neighbors.lock().await;
            if map.get(&peer_id).is_some_and(|e| e.link_id == link_id) {
                map.remove(&peer_id);
                node.inner.router.lock().await.remove_neighbor(peer_id);
                node.announce_neighbor_change();
            }
        });
        Ok(())
    }

    fn check_hello_time(&self, hello: &NeighborHello, trusted: bool) -> Result<()> {
        let wall = self.inner.clock.utc()?;
        if let Err(error) = hello.verify(wall) {
            if trusted
                && matches!(error, keystone_proto::ProtoError::Expired)
                && hello.verify(hello.timestamp_secs).is_ok()
            {
                self.inner
                    .clock
                    .peer_hint(hello.node_id, ClockStatus::PeerTimeMismatch);
            }
            return Err(error.into());
        }
        self.inner.clock.clear_hint(hello.node_id);
        Ok(())
    }

    fn ingest_current(
        &self,
        router: &mut RoutingEngine,
        ann: NodeAnnouncement,
        wall: u64,
    ) -> Result<bool, keystone_proto::ProtoError> {
        let peer = ann.body.node_id;
        if self.internet_client().is_some_and(|(pin, _)| peer == pin)
            && ann.body.issued_at_secs > wall.saturating_add(keystone_proto::MAX_CLOCK_SKEW_SECS)
        {
            // Authenticate diagnostic evidence only. Never install an announcement
            // verified at peer time, or adjust the local clock from gossip.
            if ann.verify(ann.body.issued_at_secs).is_ok() {
                self.inner
                    .clock
                    .peer_hint(peer, ClockStatus::PeerTimeMismatch);
            }
            return Err(keystone_proto::ProtoError::Expired);
        }
        let result = router.ingest_announcement(ann, wall);
        if result.is_ok() {
            self.inner.clock.clear_hint(peer);
        }
        result
    }

    /// Manually ingest a signed announcement (e.g. from out-of-band contact or discovery).
    pub async fn ingest_announcement(&self, ann: NodeAnnouncement) -> Result<()> {
        let mut router = self.inner.router.lock().await;
        self.ingest_current(&mut router, ann, self.inner.clock.utc()?)?;
        Ok(())
    }

    /// Register a candidate path (direct or via 1..=MAX_PATH_HOPS relays).
    pub async fn add_path_candidate(&self, candidate: PathCandidate) -> bool {
        let live = self.inner.neighbors.lock().await;
        let Some(first) = candidate.first_hop().and_then(|id| live.get(&id)) else {
            return false;
        };
        if !self.relay_path_allowed(candidate.target, candidate.hops.iter().copied())
            || first.link.kind() != candidate.transport
        {
            return false;
        }
        self.inner.router.lock().await.add_candidate(candidate)
    }

    async fn path_link_id(&self, path: &PathCandidate) -> Option<u64> {
        let first = path.first_hop()?;
        self.inner
            .neighbors
            .lock()
            .await
            .get(&first)
            .filter(|e| e.link.kind() == path.transport)
            .map(|e| e.link_id)
    }

    async fn record_path_measurement(
        &self,
        path: &PathCandidate,
        expected_link: u64,
        rtt: Option<(f64, bool)>,
    ) -> Result<()> {
        let live = self.inner.neighbors.lock().await;
        if !path
            .first_hop()
            .and_then(|id| live.get(&id))
            .is_some_and(|e| e.link_id == expected_link && e.link.kind() == path.transport)
        {
            bail!("first hop changed during measurement");
        }
        let mut router = self.inner.router.lock().await;
        match rtt {
            Some((ms, data)) => {
                router.record_e2e_rtt(path, ms, data, self.inner.clock.measurement_ms())
            }
            None => router.record_e2e_failure(path, self.inner.clock.measurement_ms()),
        }
        Ok(())
    }

    async fn should_publish_periodically(&self) -> bool {
        let effective = self.effective_policy().await;
        effective.active_profile != ResourceProfile::Economy
            || effective.transit.allowed
            || effective.exit_allowed
            || !self.private_inbound_pins().await.is_empty()
    }

    async fn announce_on_link(&self, link: &NeighborLink, class: ServiceAdmission) -> Result<()> {
        self.send_service(
            link,
            &WireFrame::Announce {
                hop_limit: 2,
                announcement: self.build_signed_announcement().await?,
            },
            false,
            TrafficBucket::Announcement,
            class,
        )
        .await
    }

    /// Broadcast our announcement to all live neighbors.
    pub async fn broadcast_announcement(&self) -> Result<()> {
        let ann = self.build_signed_announcement().await?;
        self.inner
            .router
            .lock()
            .await
            .ingest_announcement(ann.clone(), self.inner.clock.utc()?)?;
        let frame = WireFrame::Announce {
            hop_limit: 2,
            announcement: ann,
        };
        let links: Vec<NeighborLink> = self
            .inner
            .neighbors
            .lock()
            .await
            .values()
            .map(|e| e.link.clone())
            .collect();
        for link in links {
            let _ = self
                .send_service(
                    &link,
                    &frame,
                    false,
                    TrafficBucket::Announcement,
                    ServiceAdmission::Background,
                )
                .await;
        }
        Ok(())
    }

    /// Establish an authenticated End-to-End session to `target` over `path`
    /// (verifies `target`'s Ed25519 `NodeId` inside the handshake; relays cannot MITM).
    pub async fn establish_e2e_session(&self, target: NodeId, path: &PathCandidate) -> Result<()> {
        self.establish_from_baseline(target, path, None).await
    }

    async fn establish_from_baseline(
        &self,
        target: NodeId,
        path: &PathCandidate,
        expected: Option<[u8; 16]>,
    ) -> Result<()> {
        let first_link = self
            .path_link_id(path)
            .await
            .ok_or_else(|| anyhow!("handshake first hop unavailable"))?;
        if path.target != target
            || path.has_loop(self.node_id())
            || path.hops.len() > MAX_PATH_HOPS + 1
        {
            bail!("invalid handshake route");
        }
        let caps = Capabilities::new(
            Capabilities::PARTICIPANT
                | Capabilities::EXIT_FLOW_V2
                | Capabilities::EXIT_TCP
                | Capabilities::EXIT_UDP
                | Capabilities::EXIT_DNS
                | Capabilities::KEY_ROTATION
                | Capabilities::E2E_PROBE
                | self.ip_capability_for(target).await,
        );
        let (initiator, init_msg) =
            E2eHandshakeInitiator::start(&self.inner.identity, target, caps)?;
        let session_id = init_msg.session_id;
        let env_bytes = E2eEnvelope::HandshakeInit(init_msg).encode()?;
        let (baseline, _replacement, attempt, response) = {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            if self.inner.shutdown.load(Ordering::Acquire) {
                bail!("node shut down");
            }
            let baseline = sessions.baseline(&target);
            if expected.is_some() && expected != baseline {
                bail!("session changed since path confirmation failed");
            }
            sessions.admit(&target)?;
            let replacement = if baseline.is_some() {
                Some((
                    self.inner.session_uses.take(target, Use::Replacement)?,
                    self.inner.served_streams.take(target, Use::Replacement)?,
                ))
            } else {
                None
            };
            if self.node_id() > target && self.inner.responder_admission.has_peer_proof(target) {
                bail!("peer's incoming handshake has priority");
            }
            let (attempt, response) = self
                .inner
                .initiations
                .begin(target, session_id, initiator)?;
            self.inner.key_retirement.notify_one();
            if self.node_id() < target {
                self.inner.responder_admission.forget_peer_proofs(target);
            }
            (baseline, replacement, attempt, response)
        };

        tokio::time::timeout(Duration::from_secs(3), async {
            self.send_relay_packet(
                target,
                path,
                session_id,
                TrafficClass::Control,
                env_bytes,
                TrafficBucket::SessionSetup,
                false,
                Some(first_link),
            )
            .await?;
            response.await.context("handshake superseded or cancelled")
        })
        .await
        .context("E2E handshake timed out")??;
        let probe_id = self.inner.next_probe_id.fetch_add(1, Ordering::Relaxed);
        let mut proof = {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            if sessions.baseline(&target) != baseline {
                bail!("active session changed");
            }
            sessions.admit(&target)?;
            let proof = attempt.arm(probe_id, now_ms(), |candidate| {
                sessions.check_replacement(candidate)
            })?;
            // Once a proof can leave, the peer may switch even if this caller
            // is cancelled. Only successful installation clears the deadline.
            if baseline.is_some() {
                sessions.mark_uncertain(&target);
                self.inner.key_retirement.notify_one();
            }
            proof
        };
        let started = Instant::now();
        let mut transmissions = 0;
        let confirmation = tokio::time::timeout(crate::initiation::PROOF_BUDGET, async {
            while transmissions < 3 {
                let Some(probe) = attempt.proof_request()? else {
                    break;
                };
                transmissions += 1;
                self.send_relay_packet(
                    target,
                    path,
                    session_id,
                    TrafficClass::Control,
                    probe,
                    TrafficBucket::PathMaintenance,
                    false,
                    Some(first_link),
                )
                .await?;
                if transmissions < 3 {
                    if let Ok(result) =
                        tokio::time::timeout(Duration::from_millis(800), &mut proof).await
                    {
                        return result.context("provisional handshake cancelled");
                    }
                }
            }
            proof.await.context("provisional handshake cancelled")
        })
        .await;
        match confirmation {
            Ok(result) => result?,
            Err(_) => {
                let _ = self.record_path_measurement(path, first_link, None).await;
                bail!("E2E confirmation timed out");
            }
        };
        if transmissions == 1 {
            self.record_path_measurement(
                path,
                first_link,
                Some((started.elapsed().as_secs_f64() * 1000.0, false)),
            )
            .await?;
        } else if self.path_link_id(path).await != Some(first_link) {
            // An echo after a retry is ambiguous as an RTT measurement.
            bail!("first hop changed during confirmation");
        }
        let mut sessions = self.inner.e2e_sessions.lock().await;
        if sessions.baseline(&target) != baseline {
            bail!("active session changed before confirmation");
        }
        let (candidate, ingress) = attempt.finish()?;
        self.install_session(&mut sessions, candidate)?;
        sessions.received(&target, ingress);
        self.inner.responder_admission.forget_peer_proofs(target);
        Ok(())
    }

    /// Send an authenticated E2E probe along a specific `path` and record real RTT in the router.
    pub async fn probe_path(&self, target: NodeId, path: &PathCandidate) -> Result<f64> {
        self.probe_candidate(target, path, false).await
    }

    async fn probe_candidate(
        &self,
        target: NodeId,
        path: &PathCandidate,
        backup: bool,
    ) -> Result<f64> {
        let bucket = if backup {
            TrafficBucket::BackupProbe
        } else {
            TrafficBucket::PathMaintenance
        };
        let first_link = self
            .path_link_id(path)
            .await
            .ok_or_else(|| anyhow!("probe first hop unavailable or transport changed"))?;
        let probe_id = self.inner.next_probe_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        let sent_ms = now_ms();
        let (session_id, env_bytes) = {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            let sess = sessions
                .get_mut(&target)
                .ok_or_else(|| anyhow!("no E2E session with {target}"))?;
            let env = sess.seal(&E2eInnerMessage::ProbeReq {
                probe_id,
                sent_ms,
                pad_bytes: 0,
            })?;
            (sess.session_id, env.encode()?)
        };

        {
            let mut pending = self.inner.pending_probes.lock().await;
            pending.retain(|_, p| !p.tx.is_closed());
            if pending.len() >= MAX_PENDING {
                bail!("probe capacity reached");
            }
            pending.insert(
                (target, probe_id),
                PendingProbe {
                    sent_at: Instant::now(),
                    bucket,
                    tx,
                },
            );
        }
        let send_res = self
            .send_relay_packet(
                target,
                path,
                session_id,
                TrafficClass::Control,
                env_bytes,
                bucket,
                true,
                Some(first_link),
            )
            .await;
        if let Err(e) = send_res {
            self.inner
                .pending_probes
                .lock()
                .await
                .remove(&(target, probe_id));
            if e.downcast_ref::<ServiceCreditExhausted>().is_none() {
                let _ = self.record_path_measurement(path, first_link, None).await;
            }
            return Err(e);
        }

        match tokio::time::timeout(Duration::from_millis(800), rx).await {
            Ok(Ok(rtt_ms)) => {
                self.record_path_measurement(path, first_link, Some((rtt_ms, false)))
                    .await?;
                Ok(rtt_ms)
            }
            _ => {
                self.inner
                    .pending_probes
                    .lock()
                    .await
                    .remove(&(target, probe_id));
                let _ = self.record_path_measurement(path, first_link, None).await;
                bail!("E2E probe timed out on path {path:?}");
            }
        }
    }

    /// Discover and activate the negotiated internet profile through authenticated initial neighbors.
    pub async fn prepare_ip_exit(&self) -> Result<PathDecision> {
        let _prepare = self.inner.ip_prepare_gate.lock().await;
        let (peer, addresses) = self
            .internet_client()
            .ok_or_else(|| anyhow!("Internet IP client disabled"))?;
        let req = RouteRequirement {
            require_exit: true,
            require_tcp: true,
            require_udp: true,
            require_ipv6: addresses.iter().any(|ip| ip.is_ipv6()),
            allow_udp_transport: !self.inner.faults.block_udp.load(Ordering::Relaxed),
            ..Default::default()
        };
        self.prepare_exit_paths(peer, &req, true).await
    }

    fn internet_client(&self) -> Option<(NodeId, &[std::net::IpAddr])> {
        let link = self.inner.ip_link.as_ref()?;
        Some((link.peer, link.internet_client_addresses()?))
    }

    /// Discover and authenticate an explicitly selected exit.
    pub async fn prepare_exit(&self, exit: NodeId, req: &RouteRequirement) -> Result<PathDecision> {
        self.prepare_exit_paths(exit, req, false).await
    }

    /// Prepare a session to a caller-supplied peer pin. Route discovery is separate from
    /// authorization to use an exit or any other service the peer advertises.
    pub async fn prepare_peer(&self, peer: NodeId) -> Result<PathCandidate> {
        let req = RouteRequirement {
            allow_udp_transport: !self.inner.faults.block_udp.load(Ordering::Relaxed),
            ..Default::default()
        };
        let paths = self.search_paths(peer, &req, false).await?;
        let original = self
            .inner
            .e2e_sessions
            .lock()
            .await
            .get(&peer)
            .map(|s| s.session_id);
        for path in &paths {
            let measured = if original.is_some() {
                self.probe_path(peer, path).await.is_ok()
            } else {
                self.establish_e2e_session(peer, path).await.is_ok()
            };
            if measured {
                return Ok(path.clone());
            }
        }
        // The other endpoint may already have retired our current keys.
        // One explicit preparation can make one fresh offer after all pinned
        // paths failed to prove the same active baseline.
        if let Some((id, path)) = original.zip(paths.first()) {
            if self
                .establish_from_baseline(peer, path, Some(id))
                .await
                .is_ok()
            {
                return Ok(path.clone());
            }
        }
        bail!("no authenticated path to the pinned peer")
    }

    async fn prepare_exit_paths(
        &self,
        exit: NodeId,
        req: &RouteRequirement,
        internet: bool,
    ) -> Result<PathDecision> {
        if !req.require_exit {
            bail!("exit role is required");
        }
        // A healthy primary and independent backup already cover the search objective.
        // Confirm both over this session. A stale interior hop immediately falls through
        // to normal discovery, even when its authenticated first hop is still alive.
        if !self.inner.discovery_pins.is_empty() {
            let has_session = if internet {
                self.has_ip_session(exit).await
            } else {
                self.inner.e2e_sessions.lock().await.contains_key(&exit)
            };
            if has_session {
                let eligible = self.search_eligible(exit, req, internet).await;
                let pair = self.inner.router.lock().await.recent_path_pair(
                    &eligible,
                    &self.inner.discovery_pins,
                    self.inner.clock.measurement_ms(),
                );
                if let Some([first, second]) = pair {
                    if self.probe_candidate(exit, &first, false).await.is_ok()
                        && self.probe_candidate(exit, &second, true).await.is_ok()
                    {
                        return self.select_and_activate_exit(exit, req).await;
                    }
                }
            }
        }
        let candidates = self.search_paths(exit, req, internet).await?;
        let original = self
            .inner
            .e2e_sessions
            .lock()
            .await
            .get(&exit)
            .map(|s| s.session_id);
        let mut reachable = false;
        for (index, candidate) in candidates.iter().enumerate() {
            let session_ok = if internet {
                self.has_ip_session(exit).await
            } else {
                self.inner.e2e_sessions.lock().await.contains_key(&exit)
            };
            if !session_ok && self.establish_e2e_session(exit, candidate).await.is_err() {
                continue;
            }
            reachable |= self
                .probe_candidate(exit, candidate, index > 0)
                .await
                .is_ok();
        }
        if let Some((id, first)) = original.zip(candidates.first()).filter(|_| !reachable) {
            // A restarted or uncertain endpoint can have retired our session.
            // Authenticate a fresh session to the same pinned ID before attempting any data.
            if self
                .establish_from_baseline(exit, first, Some(id))
                .await
                .is_ok()
            {
                let _ = self.probe_path(exit, first).await;
            }
        }
        self.select_and_activate_exit(exit, req).await
    }

    fn discovery_pinned(&self, id: NodeId) -> bool {
        self.inner.discovery_pins.binary_search(&id).is_ok()
    }

    async fn dial_introduction_for(&self, target: NodeId) {
        let book = &self.inner.introductions;
        if !book.enabled() {
            return;
        }
        let Ok(_slot) = book.dial.try_acquire() else {
            return;
        };
        let mut policy_change = self.inner.passive_revision.subscribe();
        let auxiliary = self.effective_policy().await.active_profile != ResourceProfile::Economy
            && !self.inner.underlay.lock().await.is_cost_sensitive();
        let live = self
            .inner
            .neighbors
            .lock()
            .await
            .keys()
            .copied()
            .collect::<Vec<_>>();
        let candidate = {
            let router = self.inner.router.lock().await;
            let Ok(wall) = self.inner.clock.utc() else {
                return;
            };
            book.next(
                target,
                &live,
                auxiliary,
                wall,
                Instant::now(),
                |id, signature| {
                    router
                        .get_announcement(&id)
                        .is_some_and(|ann| ann.signature.as_slice() == signature)
                },
            )
        };
        if let Some((peer, addr)) = candidate {
            let dial = self.connect_neighbor(Some(peer), None, Some(addr), SocketClass::Own);
            tokio::select! {
                biased;
                _ = policy_change.changed() => {},
                _ = tokio::time::timeout(Duration::from_secs(3), dial) => {},
            }
        }
    }

    fn relay_path_allowed(
        &self,
        destination: NodeId,
        mut path: impl Iterator<Item = NodeId>,
    ) -> bool {
        !self.inner.introductions.enabled()
            || path.all(|id| id == destination || self.inner.introductions.relay_allowed(id))
    }

    async fn search_paths(
        &self,
        target: NodeId,
        req: &RouteRequirement,
        internet: bool,
    ) -> Result<Vec<PathCandidate>> {
        if target == self.node_id() {
            bail!("cannot discover a route to this node");
        }
        self.dial_introduction_for(target).await;
        let opted_in = !self.inner.discovery_pins.is_empty();
        let mut neighbors = self
            .inner
            .neighbors
            .lock()
            .await
            .iter()
            .filter(|(id, entry)| {
                (**id == target || self.inner.introductions.relay_allowed(**id))
                    && (!opted_in || **id == target || self.discovery_pinned(**id))
                    && (req.allow_udp_transport || entry.link.kind() != TransportKind::QuicDatagram)
            })
            .map(|(&peer, entry)| {
                (
                    SearchLink {
                        peer,
                        generation: entry.link_id,
                    },
                    entry.link.clone(),
                )
            })
            .collect::<Vec<_>>();
        neighbors.sort_by_key(|(link, _)| (link.peer != target, link.peer));
        let mut fresh = if !neighbors.is_empty() {
            let legacy = neighbors.iter().take(4).cloned().collect();
            self.search_round(target, 1, vec![legacy]).await?
        } else {
            Vec::new()
        };
        let mut candidates = self.search_eligible(target, req, internet).await;
        if opted_in
            && candidates
                .iter()
                .filter(|path| fresh.contains(path))
                .take(2)
                .count()
                < 2
        {
            let router = self.inner.router.lock().await;
            neighbors.retain(|(link, _)| {
                link.peer != target
                    && router.relay_current(&link.peer, self.inner.clock.route_time())
            });
            drop(router);
            if !neighbors.is_empty() {
                self.inner
                    .discovery_state
                    .lock()
                    .await
                    .rotate_branches(&mut neighbors);
                // Separate branch IDs allow independent replies at a common destination.
                let branches = neighbors
                    .into_iter()
                    .take(MAX_BRANCHES)
                    .map(|branch| vec![branch])
                    .collect();
                fresh.extend(
                    self.search_round(target, AUTOMATIC_RELAYS, branches)
                        .await?,
                );
                candidates = self.search_eligible(target, req, internet).await;
            }
        }
        candidates.sort_by_key(|path| {
            (
                opted_in && !fresh.contains(path),
                path.extra_hops(),
                path.first_hop(),
            )
        });
        if candidates.len() > 2 {
            if opted_in {
                if let Some(other_branch) = candidates
                    .iter()
                    .position(|path| path.first_hop() != candidates[0].first_hop())
                {
                    candidates.swap(1, other_branch);
                }
            }
            candidates.truncate(2);
        }
        Ok(candidates)
    }

    async fn search_eligible(
        &self,
        target: NodeId,
        req: &RouteRequirement,
        internet: bool,
    ) -> Vec<PathCandidate> {
        let router = self.inner.router.lock().await;
        if internet
            && !router
                .get_announcement(&target)
                .is_some_and(|a| a.body.capabilities.contains(Capabilities::EXIT_IP_TUN))
        {
            return Vec::new();
        }
        router.eligible_candidates(target, req, self.inner.clock.route_time())
    }

    async fn search_round(
        &self,
        target: NodeId,
        relays: u8,
        branches: Vec<Vec<(SearchLink, NeighborLink)>>,
    ) -> Result<Vec<PathCandidate>> {
        let deadline = Instant::now() + SEARCH_WINDOW;
        let rng = SystemRandom::new();
        let mut requests = Vec::with_capacity(branches.len());
        {
            let mut searches = self.inner.pending_searches.lock().await;
            searches.retain(|_, search| search.expires > Instant::now());
            if searches.len() + branches.len() > 4 {
                bail!("concurrent route search limit reached");
            }
            for branch in branches {
                let mut query_id = [0; 16];
                rng.fill(&mut query_id).map_err(|_| anyhow!("rng failed"))?;
                searches.insert(
                    query_id,
                    OriginSearch {
                        target,
                        expires: deadline,
                        relays,
                        links: branch.iter().map(|(link, _)| *link).collect(),
                        answers: Vec::new(),
                    },
                );
                requests.push((query_id, branch));
            }
        }
        let mut sends = tokio::task::JoinSet::new();
        for (query_id, links) in &requests {
            let request = WireFrame::RouteFind {
                query_id: *query_id,
                origin: self.node_id(),
                target,
                hop_limit: relays,
                visited: vec![self.node_id()],
            };
            for (_, link) in links {
                let (node, link, request) = (self.clone(), link.clone(), request.clone());
                sends.spawn(async move {
                    let _ = node
                        .send_service(
                            &link,
                            &request,
                            false,
                            TrafficBucket::PathMaintenance,
                            ServiceAdmission::Essential,
                        )
                        .await;
                });
            }
        }
        tokio::time::sleep_until(deadline.into()).await;
        drop(sends);
        let mut searches = self.inner.pending_searches.lock().await;
        Ok(requests
            .into_iter()
            .filter_map(|(id, _)| searches.remove(&id))
            .flat_map(|search| search.answers)
            .collect())
    }

    /// Run 6-stage route selection for `target` (typically an Exit node), applying honest
    /// TCP flow resets if the exit itself changed, while keeping flows alive on relay failover!
    pub async fn select_and_activate_exit(
        &self,
        exit_id: NodeId,
        req: &RouteRequirement,
    ) -> Result<PathDecision> {
        let _select = self.inner.selection_gate.lock().await;
        // A failed selection still changes which paths the operator permits for recovery.
        {
            let mut watch = self.inner.path_watch.lock().await;
            match watch.as_mut() {
                Some((target, current, _)) if *target == exit_id => *current = req.clone(),
                _ => *watch = Some((exit_id, req.clone(), Vec::new())),
            }
        }
        self.activate_exit(exit_id, req).await
    }

    async fn activate_exit(&self, exit_id: NodeId, req: &RouteRequirement) -> Result<PathDecision> {
        let internet = self.internet_client();
        let authenticated = if let Some((peer, _)) = internet {
            peer == exit_id && self.has_ip_session(peer).await
        } else {
            self.inner.e2e_sessions.lock().await.contains_key(&exit_id)
        };
        let decision = if authenticated {
            let neighbors = self.inner.neighbors.lock().await;
            let mut router = self.inner.router.lock().await;
            self.internet_profile_matches(&router, exit_id)
                .then(|| {
                    router.select_path(
                        exit_id,
                        req,
                        self.inner.clock.route_time(),
                        self.inner.clock.measurement_ms(),
                    )
                })
                .flatten()
                .and_then(|d| {
                    let first = neighbors.get(&d.primary.first_hop()?)?;
                    (first.link.kind() == d.primary.transport).then_some((d, first.link_id))
                })
        } else {
            None
        };
        let Some((decision, first_link)) = decision else {
            *self.inner.connection_state.lock().await =
                NodeConnectionState::ProtectedTrafficStopped {
                    reason: "no verified route to selected exit".into(),
                };
            self.inner.active_exit.lock().await.take();
            bail!("no eligible authenticated path to exit {exit_id}");
        };
        if let FlowChangeAction::ResetActiveTcpFlows { old_exit, new_exit } = &decision.flow_action
        {
            let ended = {
                let mut flows = self.inner.client_tcp_flows.lock().await;
                let keys = flows
                    .keys()
                    .copied()
                    .filter(|(peer, _)| peer == old_exit)
                    .collect::<Vec<_>>();
                for key in &keys {
                    if let Some(flow) = flows.remove(key) {
                        let _ = flow
                            .tx
                            .try_send(Err(format!("exit switched from {old_exit} to {new_exit}")));
                    }
                }
                keys
            };
            for (_, flow_id) in ended {
                let _ = self
                    .send_e2e_message(
                        *old_exit,
                        E2eInnerMessage::ExitTcpClose {
                            flow_id,
                            reason: "client_closed".into(),
                        },
                        TrafficClass::Control,
                    )
                    .await;
            }
        }
        let mut candidates = vec![decision.primary.clone()];
        candidates.extend(decision.backups.iter().take(1).cloned());
        let mut watch = self.inner.path_watch.lock().await;
        if let Some((old_target, _, previous)) = &*watch {
            if *old_target == exit_id && candidates.len() < 2 {
                if let Some(backup) = previous.iter().find(|p| !candidates.contains(p)) {
                    candidates.push(backup.clone());
                }
            }
        }
        *watch = Some((exit_id, req.clone(), candidates));
        drop(watch);
        let session = self
            .inner
            .e2e_sessions
            .lock()
            .await
            .get(&exit_id)
            .map(|s| s.session_id);
        if let Some((session, first_hop)) = session.zip(decision.primary.first_hop()) {
            self.inner.exit_observation.lock().await.selected(
                SelectedPath {
                    exit: exit_id,
                    session,
                    first_hop,
                },
                now_ms(),
            );
        }
        *self.inner.active_exit.lock().await =
            Some((exit_id, Arc::new(decision.primary.clone()), first_link));
        *self.inner.connection_state.lock().await = NodeConnectionState::Connected {
            active_exit: Some(exit_id.to_hex()),
            transport: decision.primary.transport,
            path_hops: decision.primary.hops.len(),
        };
        Ok(decision)
    }

    async fn refresh_ip_path(&self) {
        let Some(link) = self.inner.ip_link.as_ref() else {
            return;
        };
        if !self
            .inner
            .e2e_sessions
            .lock()
            .await
            .contains_key(&link.peer)
        {
            return;
        }
        let req = RouteRequirement {
            allow_udp_transport: !self.inner.faults.block_udp.load(Ordering::Relaxed),
            ..Default::default()
        };
        let paths = {
            let router = self.inner.router.lock().await;
            let mut candidates =
                router.eligible_candidates(link.peer, &req, self.inner.clock.route_time());
            candidates.sort_by_key(|path| (path.extra_hops(), path.first_hop()));
            candidates.truncate(2);
            candidates.retain(|p| {
                router.metrics_for(p).is_none_or(|m| {
                    self.inner
                        .clock
                        .measurement_ms()
                        .saturating_sub(m.last_success_ms())
                        >= 45_000
                })
            });
            candidates
        };
        for (index, path) in paths.into_iter().enumerate() {
            let _ = self.probe_candidate(link.peer, &path, index > 0).await;
        }
    }

    async fn monitor_paths(&self, clock_change: Arc<tokio::sync::Notify>) {
        let mut clock_blocked = self.inner.clock.utc().is_err();
        let mut clock_sample = (SystemTime::now(), Instant::now());
        let mut last_early_refresh = None;
        let mut refresh_pending = false;
        let mut recovery_wakeup: Option<Instant> = None;
        let mut next_discovery = Instant::now();
        let mut retry_secs = 2;
        let mut check_started = Instant::now();
        let mut confirm_loss = false;
        let internet = self.internet_client().is_some();
        loop {
            let economy = self.effective_policy().await.active_profile == ResourceProfile::Economy;
            let cadence = Duration::from_secs(if economy && !confirm_loss { 30 } else { 2 });
            // An active attempt already scheduled its own bounded backoff. The
            // healthy Economy cadence must not postpone that retry another 30 s.
            let interval = recovery_wakeup.take().map_or(cadence, |deadline| {
                cadence.min(
                    deadline
                        .saturating_duration_since(Instant::now())
                        .max(Duration::from_secs(2)),
                )
            });
            tokio::select! {
                _ = tokio::time::sleep(interval) => {},
                _ = self.inner.ip_maintenance_wakeup.notified(), if internet => {
                    // A renewed signed exit announcement or a new first hop merits a
                    // fresh probe. Bursty changes still use at most one probe round/2s.
                    tokio::time::sleep_until((check_started + Duration::from_secs(2)).into()).await;
                    next_discovery = Instant::now();
                }
            }
            check_started = Instant::now();
            let current = (SystemTime::now(), check_started);
            // After suspend UTC can advance while the maintenance timer is frozen.
            // Wake the normal signing/policy path; cached signatures keep their expiry.
            let blocked = self.inner.clock.utc().is_err();
            if clock_blocked && !blocked {
                refresh_pending = true;
                next_discovery = Instant::now();
                retry_secs = 2;
            }
            clock_blocked = blocked;
            refresh_pending |= wall_clock_jumped_forward(clock_sample, current);
            if refresh_pending
                && last_early_refresh.is_none_or(|last| {
                    check_started.duration_since(last) >= Duration::from_secs(30)
                })
            {
                clock_change.notify_one();
                refresh_pending = false;
                last_early_refresh = Some(check_started);
            }
            clock_sample = current;
            confirm_loss = false;
            // Serialize probes and promotion with explicit changes to this exit's requirements.
            let selection = self.inner.selection_gate.lock().await;
            let watched = self.inner.path_watch.lock().await.clone();
            let Some((target, req, paths)) = watched else {
                drop(selection);
                if self.internet_client().is_some() {
                    recovery_wakeup = self
                        .recover_ip_exit(&mut next_discovery, &mut retry_secs)
                        .await;
                } else {
                    self.refresh_ip_path().await;
                }
                continue;
            };
            let mut primary_ok = false;
            for (index, mut path) in paths.into_iter().enumerate() {
                if index > 0 && primary_ok && economy {
                    break;
                }
                let Some(first) = path.first_hop() else {
                    continue;
                };
                let Some(kind) = self
                    .inner
                    .neighbors
                    .lock()
                    .await
                    .get(&first)
                    .map(|e| e.link.kind())
                else {
                    continue;
                };
                if kind == TransportKind::QuicDatagram && !req.allow_udp_transport {
                    continue;
                }
                path.transport = kind;
                if !self.add_path_candidate(path.clone()).await
                    || !self
                        .inner
                        .router
                        .lock()
                        .await
                        .eligible_candidates(target, &req, self.inner.clock.route_time())
                        .contains(&path)
                {
                    continue;
                }
                let ok = self.probe_candidate(target, &path, index > 0).await.is_ok();
                if index == 0 {
                    primary_ok = ok;
                }
            }
            let selected = self.activate_exit(target, &req).await.is_ok();
            drop(selection);
            if selected {
                next_discovery = Instant::now();
                retry_secs = 2;
                // Keep Economy's idle cadence, but confirm a failed authenticated
                // path promptly rather than making applications wait another 30s.
                confirm_loss = internet && !primary_ok;
            } else if internet {
                recovery_wakeup = self
                    .recover_ip_exit(&mut next_discovery, &mut retry_secs)
                    .await;
            }
        }
    }

    async fn recover_ip_exit(
        &self,
        next_discovery: &mut Instant,
        retry_secs: &mut u64,
    ) -> Option<Instant> {
        if self.inner.neighbors.lock().await.is_empty() {
            return None;
        }
        if Instant::now() < *next_discovery {
            return Some(*next_discovery);
        }
        let failed = self.prepare_ip_exit().await.is_err();
        *retry_secs = if failed { (*retry_secs * 2).min(60) } else { 2 };
        *next_discovery = Instant::now() + Duration::from_secs(*retry_secs);
        failed.then_some(*next_discovery)
    }

    /// Open a TCP stream through the currently selected Exit (never falls back to direct!).
    pub async fn open_exit_tcp(
        &self,
        exit_id: NodeId,
        target: &str,
        port: u16,
    ) -> Result<ExitTcpStreamHandle> {
        let session_use = {
            let sessions = self.inner.e2e_sessions.lock().await;
            if !sessions.permits_stream(&exit_id) {
                bail!("exit session unavailable or replacement pending");
            }
            self.inner.session_uses.take(exit_id, Use::Stream)?
        };
        let flow_id = self.new_exit_flow_id(exit_id)?;
        let (ack_tx, ack_rx) = oneshot::channel();
        let (data_tx, data_rx) = mpsc::channel(64);
        {
            let mut pending = self.inner.pending_tcp_opens.lock().await;
            pending.retain(|_, sender| !sender.is_closed());
            if pending.len() >= MAX_PENDING {
                bail!("client request capacity reached");
            }
            pending.insert((exit_id, flow_id), ack_tx);
        }
        {
            let mut pending = self.inner.client_tcp_flows.lock().await;
            pending.retain(|_, flow| !flow.tx.is_closed());
            if pending.len() >= MAX_PENDING {
                bail!("client request capacity reached");
            }
            pending.insert(
                (exit_id, flow_id),
                ClientTcpFlow {
                    tx: data_tx,
                    next_rx: 0,
                },
            );
        }

        let measured = self
            .inner
            .active_exit
            .lock()
            .await
            .clone()
            .filter(|(id, _, _)| *id == exit_id);
        let started = Instant::now();
        if let Err(e) = self
            .send_e2e_message(
                exit_id,
                E2eInnerMessage::ExitOpenTcp {
                    flow_id,
                    target: target.to_string(),
                    port,
                },
                TrafficClass::Interactive,
            )
            .await
        {
            self.inner
                .pending_tcp_opens
                .lock()
                .await
                .remove(&(exit_id, flow_id));
            self.inner
                .client_tcp_flows
                .lock()
                .await
                .remove(&(exit_id, flow_id));
            return Err(e);
        }

        match tokio::time::timeout(Duration::from_secs(3), ack_rx).await {
            Ok(Ok(Ok(()))) => {
                // Record real data-plane observation!
                if let Some((_, path, generation)) = measured {
                    let rtt = started.elapsed().as_secs_f64() * 1000.0;
                    let _ = self
                        .record_path_measurement(&path, generation, Some((rtt, true)))
                        .await;
                }
                Ok(ExitTcpStreamHandle {
                    _session_use: session_use,
                    flow_id,
                    exit_id,
                    node: self.clone(),
                    rx: data_rx,
                    seq: 0,
                })
            }
            Ok(Ok(Err(reason))) => {
                self.inner
                    .client_tcp_flows
                    .lock()
                    .await
                    .remove(&(exit_id, flow_id));
                bail!("exit rejected TCP open: {reason}");
            }
            _ => {
                self.inner
                    .pending_tcp_opens
                    .lock()
                    .await
                    .remove(&(exit_id, flow_id));
                self.inner
                    .client_tcp_flows
                    .lock()
                    .await
                    .remove(&(exit_id, flow_id));
                bail!("exit TCP open timed out");
            }
        }
    }

    /// Send a UDP datagram via Exit and wait for a single UDP reply datagram.
    pub async fn send_exit_udp(
        &self,
        exit_id: NodeId,
        target: &str,
        port: u16,
        payload: &[u8],
    ) -> Result<Vec<u8>> {
        let flow_id = self.new_exit_flow_id(exit_id)?;
        let (tx, rx) = oneshot::channel();
        {
            let mut pending = self.inner.client_udp_waiters.lock().await;
            pending.retain(|_, sender| !sender.is_closed());
            if pending.len() >= MAX_PENDING {
                bail!("client request capacity reached");
            }
            pending.insert((exit_id, flow_id), tx);
        }

        if let Err(e) = self
            .send_e2e_message(
                exit_id,
                E2eInnerMessage::ExitUdpDatagram {
                    flow_id,
                    target: target.to_string(),
                    port,
                    data: payload.to_vec(),
                },
                TrafficClass::Interactive,
            )
            .await
        {
            self.inner
                .client_udp_waiters
                .lock()
                .await
                .remove(&(exit_id, flow_id));
            return Err(e);
        }

        match tokio::time::timeout(Duration::from_secs(3), rx).await {
            Ok(Ok(reply)) => Ok(reply),
            _ => {
                self.inner
                    .client_udp_waiters
                    .lock()
                    .await
                    .remove(&(exit_id, flow_id));
                bail!("exit UDP datagram reply timed out");
            }
        }
    }

    fn new_exit_flow_id(&self, peer: NodeId) -> Result<u64> {
        let n = self
            .inner
            .next_flow_id
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |n| {
                (n <= u64::MAX / 2).then(|| n + 1)
            })
            .map_err(|_| anyhow!("exit flow IDs exhausted"))?;
        Ok((n << 1) | u64::from(self.node_id() > peer))
    }

    /// Send a wire DNS query through the Exit (never leaking DNS to local ISP).
    pub async fn send_exit_dns(&self, exit_id: NodeId, wire_query: &[u8]) -> Result<Vec<u8>> {
        let req_id = self.inner.next_flow_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        {
            let mut pending = self.inner.client_dns_waiters.lock().await;
            pending.retain(|_, sender| !sender.is_closed());
            if pending.len() >= MAX_PENDING {
                bail!("client request capacity reached");
            }
            pending.insert((exit_id, req_id), tx);
        }

        if let Err(e) = self
            .send_e2e_message(
                exit_id,
                E2eInnerMessage::ExitDnsQuery {
                    req_id,
                    wire_query: wire_query.to_vec(),
                },
                TrafficClass::Interactive,
            )
            .await
        {
            self.inner
                .client_dns_waiters
                .lock()
                .await
                .remove(&(exit_id, req_id));
            return Err(e);
        }

        match tokio::time::timeout(Duration::from_secs(3), rx).await {
            Ok(Ok(Ok(resp))) => Ok(resp),
            Ok(Ok(Err(e))) => bail!("exit DNS error: {e}"),
            _ => {
                self.inner
                    .client_dns_waiters
                    .lock()
                    .await
                    .remove(&(exit_id, req_id));
                bail!("exit DNS query timed out");
            }
        }
    }

    /// Send authenticated P2P `PeerData` (e.g. accessing user's own home node).
    pub async fn send_peer_data(
        &self,
        peer_id: NodeId,
        channel_id: u32,
        data: &[u8],
    ) -> Result<()> {
        self.send_e2e_message(
            peer_id,
            E2eInnerMessage::PeerData {
                channel_id,
                data: data.to_vec(),
            },
            TrafficClass::Interactive,
        )
        .await
    }

    pub async fn recv_peer_data(&self) -> Option<(NodeId, u32, Vec<u8>)> {
        self.peer_inbox_rx.lock().await.recv().await
    }

    async fn ip_capability_for(&self, peer: NodeId) -> u32 {
        match self.inner.ip_link.as_ref() {
            Some(link)
                if link.peer == peer
                    && (!link.gateway || self.effective_policy().await.exit_allowed) =>
            {
                link.capability()
            }
            _ => 0,
        }
    }

    pub async fn has_ip_session(&self, peer: NodeId) -> bool {
        let Some(link) = self.inner.ip_link.as_ref().filter(|link| link.peer == peer) else {
            return false;
        };
        self.current_ip_session(link).await.is_ok()
    }

    async fn current_ip_session(&self, link: &IpLink) -> Result<[u8; 16]> {
        self.inner
            .e2e_sessions
            .lock()
            .await
            .get(&link.peer)
            .filter(|session| {
                session.remote_id == link.peer
                    && session.negotiated_capabilities.contains(link.capability())
            })
            .map(|session| session.session_id)
            .ok_or_else(|| anyhow!("peer did not negotiate the configured IP profile"))
    }

    /// Recheck the record after asynchronous policy work and serialize its
    /// final (nonblocking) admission and delivery with a session change.
    async fn deliver_current_ip(
        &self,
        link: &IpLink,
        expected: [u8; 16],
        deliver: impl FnOnce() -> Result<()>,
    ) -> Result<()> {
        let sessions = self.inner.e2e_sessions.lock().await;
        if !sessions.get(&link.peer).is_some_and(|s| {
            s.session_id == expected && s.negotiated_capabilities.contains(link.capability())
        }) {
            bail!("stale IP session");
        }
        deliver()
    }

    /// Locally observed QUIC endpoint for an authenticated neighbor. Never
    /// substitute an advertised endpoint or a TCP source port.
    pub async fn observed_quic_peer(&self, peer: NodeId) -> Option<SocketAddr> {
        let neighbors = self.inner.neighbors.lock().await;
        let entry = neighbors.get(&peer)?;
        match &entry.link {
            NeighborLink::Quic(link) if entry.socket_class == SocketClass::Own => {
                Some(link.remote_addr())
            }
            _ => None,
        }
    }

    pub async fn has_neighbor(&self, peer: NodeId) -> bool {
        self.inner.neighbors.lock().await.contains_key(&peer)
    }

    /// Retire the existing underlay link before an OS adapter changes interfaces.
    pub async fn disconnect_neighbor(&self, peer: NodeId) {
        let mut neighbors = self.inner.neighbors.lock().await;
        if let Some(entry) = neighbors.remove(&peer) {
            entry.link.close("underlay detached");
            self.inner.router.lock().await.remove_neighbor(peer);
            self.announce_neighbor_change();
        }
        drop(neighbors);
        let mut active = self.inner.active_exit.lock().await;
        if active
            .as_ref()
            .is_some_and(|(_, p, _)| p.first_hop() == Some(peer))
        {
            active.take();
            *self.inner.connection_state.lock().await =
                NodeConnectionState::ProtectedTrafficStopped {
                    reason: "selected underlay disconnected".into(),
                };
        }
    }

    fn internet_profile_matches(&self, router: &RoutingEngine, exit_id: NodeId) -> bool {
        self.internet_client().is_none_or(|(_, addresses)| {
            router.get_announcement(&exit_id).is_some_and(|ann| {
                ann.body.capabilities.contains(Capabilities::EXIT_IP_TUN)
                    && ann.body.exit_policy.as_ref().is_some_and(|ep| {
                        ep.allow_tcp
                            && ep.allow_udp
                            && addresses.iter().all(|ip| {
                                if ip.is_ipv4() {
                                    ep.allow_ipv4
                                } else {
                                    ep.allow_ipv6
                                }
                            })
                    })
            })
        })
    }

    async fn authorized_exit(&self, target: NodeId) -> Option<(Arc<PathCandidate>, u64)> {
        let active = self.inner.active_exit.lock().await;
        let (exit, path, generation) = active.as_ref()?;
        let watch = self.inner.path_watch.lock().await;
        let (requested, req, _) = watch.as_ref()?;
        if *exit != target || *requested != target {
            return None;
        }
        // Keep the selected generation, operator requirements and verified
        // routing table coherent at the admission decision.
        let neighbors = self.inner.neighbors.lock().await;
        let hop = neighbors.get(&path.first_hop()?)?;
        if hop.link_id != *generation || hop.link.kind() != path.transport {
            return None;
        }
        let router = self.inner.router.lock().await;
        let wall = self.inner.clock.utc().ok()?;
        let exit_req = RouteRequirement {
            require_exit: true,
            ..req.clone()
        };
        (self.internet_profile_matches(&router, target)
            && router.path_authorized(path, &exit_req, wall, self.inner.clock.measurement_ms())
            && self.relay_path_allowed(target, path.hops.iter().copied()))
        .then(|| (Arc::clone(path), *generation))
    }

    pub async fn ip_exit_active(&self) -> bool {
        let Some((peer, _)) = self.internet_client() else {
            return false;
        };
        self.has_ip_session(peer).await && self.authorized_exit(peer).await.is_some()
    }

    /// Recheck role and the exact egress socket when an IP gateway is installed.
    pub(crate) async fn check_ip_policy(&self, packet: &[u8], incoming: bool) -> Result<()> {
        let link = self
            .inner
            .ip_link
            .as_ref()
            .ok_or_else(|| anyhow!("IP interface disabled"))?;
        if link.gateway {
            let (proto, socket) = link.service_socket(packet, incoming)?;
            let eff = self.effective_policy().await;
            let guards = self.inner.egress_guard.lock().await;
            if !eff.exit_allowed
                || !guards.as_ref().is_some_and(|guard| {
                    guard.check_target(proto, socket) == EgressDecision::Allowed
                        && (!link.is_internet() || socket.port() != 53 || guard.policy().allow_dns)
                })
            {
                bail!("IP gateway policy denied socket");
            }
        }
        Ok(())
    }

    #[cfg(any(target_os = "linux", target_os = "android"))]
    pub(crate) async fn write_ip_to_tun<T>(
        &self,
        packet: &[u8],
        write: impl FnOnce() -> T,
    ) -> Result<T> {
        let link = self
            .inner
            .ip_link
            .as_ref()
            .ok_or_else(|| anyhow!("IP interface disabled"))?;
        // Never hold the gate while waiting for kernel readiness. The write closure is nonblocking.
        let _gate = if link.gateway {
            Some(self.inner.transit_gate.lock().await)
        } else {
            None
        };
        self.check_ip_policy(packet, true).await?;
        if link.is_internet() {
            if !link.gateway && !self.ip_exit_active().await {
                bail!("protected path is unavailable");
            }
            let (_, flow) = link.inspect(packet, true)?;
            link.check_flow(flow, self.current_ip_session(link).await?)?;
        }
        Ok(write())
    }

    /// Send a kernel packet only to the peer explicitly assigned this interface.
    pub async fn send_ip_packet(&self, packet: Vec<u8>) -> Result<()> {
        let link = self
            .inner
            .ip_link
            .as_ref()
            .ok_or_else(|| anyhow!("IP interface disabled"))?;
        self.check_ip_policy(&packet, false).await?;
        let (ip_version, flow) = link.inspect(&packet, false)?;
        if link.is_internet() {
            if link.gateway {
                let mut gate = self.inner.transit_gate.lock().await;
                self.check_ip_policy(&packet, false).await?;
                let session_id = self.current_ip_session(link).await?;
                link.observe_reply(flow, session_id, &packet)?;
                self.reserve_exit_io(packet.len(), 0, &mut gate).await?;
                let via = self
                    .inner
                    .e2e_sessions
                    .lock()
                    .await
                    .return_hop(&link.peer)
                    .ok_or_else(|| anyhow!("no authenticated reverse path"))?;
                let ciphertext = self
                    .seal_return(
                        link.peer,
                        session_id,
                        &E2eInnerMessage::ExitIpReply { ip_version, packet },
                    )
                    .await?;
                // This generation can have a queued foreign reply when the OS changes cost.
                // Keep its stricter classification until it closes.
                if let Some(neighbor) = self.inner.neighbors.lock().await.get_mut(&via) {
                    neighbor.used_by_ip_exit = true;
                }
                return tokio::time::timeout(
                    Duration::from_millis(250),
                    self.send_return_packet(
                        via,
                        link.peer,
                        session_id,
                        TrafficClass::Interactive,
                        ciphertext,
                        true,
                        TrafficBucket::OwnApp,
                    ),
                )
                .await?;
            }
            return self
                .send_e2e_message(
                    link.peer,
                    E2eInnerMessage::ExitIpRequest { ip_version, packet },
                    TrafficClass::Interactive,
                )
                .await;
        }
        if link.gateway {
            self.admit_exit_io(packet.len(), 0).await?;
        }
        self.send_e2e_message(
            link.peer,
            E2eInnerMessage::IpPacket { ip_version, packet },
            TrafficClass::Interactive,
        )
        .await
    }

    /// Encrypt and transmit an `E2eInnerMessage` along the active path to `target`.
    pub async fn send_e2e_message(
        &self,
        target: NodeId,
        msg: E2eInnerMessage,
        traffic_class: TrafficClass,
    ) -> Result<()> {
        let selected;
        let other;
        let (path, expected_link) = match &msg {
            E2eInnerMessage::ExitOpenTcp { .. }
            | E2eInnerMessage::ExitTcpData { .. }
            | E2eInnerMessage::ExitTcpClose { .. }
            | E2eInnerMessage::ExitTcpFinish { .. }
            | E2eInnerMessage::ExitUdpDatagram { .. }
            | E2eInnerMessage::ExitDnsQuery { .. }
            | E2eInnerMessage::ExitIpRequest { .. } => {
                let (path, generation) = self
                    .authorized_exit(target)
                    .await
                    .ok_or_else(|| anyhow!("requested exit has no authorized active path"))?;
                selected = path;
                (selected.as_ref(), Some(generation))
            }
            _ => {
                let (path, generation) = self.resolve_path_for(target).await?;
                other = path;
                (&other, generation)
            }
        };
        let prefer_datagram = matches!(
            msg,
            E2eInnerMessage::ExitUdpDatagram { .. }
                | E2eInnerMessage::IpPacket { .. }
                | E2eInnerMessage::ExitIpRequest { .. }
                | E2eInnerMessage::ExitIpReply { .. }
                | E2eInnerMessage::ProbeReq { .. }
                | E2eInnerMessage::ProbeResp { .. }
        );
        let (session_id, env_bytes) = {
            let mut sessions = self.inner.e2e_sessions.lock().await;
            let sess = sessions
                .get_mut(&target)
                .ok_or_else(|| anyhow!("no E2E session established with {target}"))?;
            if let E2eInnerMessage::IpPacket { ip_version, packet } = &msg {
                let link = self
                    .inner
                    .ip_link
                    .as_ref()
                    .ok_or_else(|| anyhow!("IP interface disabled"))?;
                if !sess
                    .negotiated_capabilities
                    .contains(Capabilities::RAW_IP_TUN)
                    || link.is_internet()
                    || link.peer != target
                    || link.check(packet, false)? != *ip_version
                {
                    bail!("IP packet outside negotiated assignment");
                }
            }
            if let E2eInnerMessage::ExitIpRequest { ip_version, packet } = &msg {
                let link = self
                    .inner
                    .ip_link
                    .as_ref()
                    .filter(|link| link.internet_client_addresses().is_some())
                    .ok_or_else(|| anyhow!("Internet IP client disabled"))?;
                let (version, flow) = link.inspect(packet, false)?;
                if !sess
                    .negotiated_capabilities
                    .contains(Capabilities::EXIT_IP_TUN)
                    || link.peer != target
                    || version != *ip_version
                {
                    bail!("packet outside the negotiated Internet exit");
                }
                link.admit_request(flow, sess.session_id, usize::MAX, packet)?;
            } else if matches!(msg, E2eInnerMessage::ExitIpReply { .. }) {
                bail!("Internet exit replies must match an admitted request");
            }
            let record = (sess.session_id, sess.seal(&msg)?.encode()?);
            if local_message_bucket(&msg) == TrafficBucket::OwnApp {
                sessions.sent_application(&target);
            }
            record
        };

        let bucket = local_message_bucket(&msg);
        self.send_relay_packet(
            target,
            path,
            session_id,
            traffic_class,
            env_bytes,
            bucket,
            prefer_datagram,
            expected_link,
        )
        .await
    }

    async fn resolve_path_for(&self, target: NodeId) -> Result<(PathCandidate, Option<u64>)> {
        if let Some((active_target, path, generation)) = self.inner.active_exit.lock().await.clone()
        {
            if active_target == target {
                return Ok((path.as_ref().clone(), Some(generation)));
            }
        }
        // Check if target is a direct neighbor
        if let Some(entry) = self.inner.neighbors.lock().await.get(&target) {
            return Ok((
                PathCandidate::direct(target, entry.link.kind()),
                Some(entry.link_id),
            ));
        }
        // Otherwise ask router for any live path to target
        let req = RouteRequirement {
            allow_udp_transport: !self.inner.faults.block_udp.load(Ordering::Relaxed),
            ..Default::default()
        };
        if let Some(d) = self.inner.router.lock().await.select_path(
            target,
            &req,
            self.inner.clock.route_time(),
            self.inner.clock.measurement_ms(),
        ) {
            return Ok((d.primary, None));
        }
        if !self.inner.discovery_pins.is_empty() {
            let via = self.inner.e2e_sessions.lock().await.return_hop(&target);
            if let Some(via) = via {
                let neighbors = self.inner.neighbors.lock().await;
                if let Some(entry) = neighbors.get(&via) {
                    let link = SearchLink {
                        peer: via,
                        generation: entry.link_id,
                    };
                    if let Some(hops) = self.inner.discovery_state.lock().await.reverse(
                        target,
                        link,
                        Instant::now(),
                        true,
                    ) {
                        let relays = std::iter::once(via)
                            .chain(hops.into_iter().take_while(|peer| *peer != target))
                            .collect();
                        let path = PathCandidate::relayed(relays, target, entry.link.kind());
                        return Ok((path, Some(entry.link_id)));
                    }
                }
            }
        }
        // Fallback: if we have any live neighbor that knows how to forward, fail closed!
        bail!("no verified path to {target} (strict fail-closed, never leaking direct)")
    }

    #[allow(clippy::too_many_arguments)]
    async fn send_relay_packet(
        &self,
        dst: NodeId,
        path: &PathCandidate,
        session_id: [u8; 16],
        traffic_class: TrafficClass,
        ciphertext: Vec<u8>,
        bucket: TrafficBucket,
        prefer_datagram: bool,
        expected_link: Option<u64>,
    ) -> Result<()> {
        if !self.relay_path_allowed(dst, path.hops.iter().copied()) {
            bail!("introduced neighbor lacks relay permission");
        }
        let first_hop = path
            .first_hop()
            .ok_or_else(|| anyhow!("empty path to {dst}"))?;
        let remaining_hops = if path.hops.len() > 1 {
            path.hops[1..].to_vec()
        } else {
            Vec::new()
        };
        let packet_id = random_packet_id()?;
        let frame = WireFrame::RelayPacket {
            packet_id,
            src: self.node_id(),
            dst,
            hop_limit: (path.hops.len() as u8).min(MAX_PATH_HOPS as u8 + 1),
            next_hops: remaining_hops,
            session_id,
            traffic_class,
            ciphertext,
        };

        let link = self
            .inner
            .neighbors
            .lock()
            .await
            .get(&first_hop)
            .filter(|e| {
                e.link.kind() == path.transport && expected_link.is_none_or(|id| id == e.link_id)
            })
            .map(|e| e.link.clone())
            .ok_or_else(|| anyhow!("first hop {first_hop} not connected"))?;

        if bucket != TrafficBucket::OwnApp {
            let admission = if bucket == TrafficBucket::BackupProbe {
                ServiceAdmission::Background
            } else {
                ServiceAdmission::Essential
            };
            return self
                .send_service(&link, &frame, prefer_datagram, bucket, admission)
                .await;
        }
        let wire_len = link.send_frame(&frame, prefer_datagram).await?;
        self.record_bytes(bucket, 0, wire_len as u64).await;
        Ok(())
    }

    async fn handle_neighbor_frame(
        &self,
        from_neighbor: NodeId,
        source_link: u64,
        frame: WireFrame,
        wire_bytes: usize,
    ) -> Result<()> {
        if !self
            .inner
            .neighbors
            .lock()
            .await
            .get(&from_neighbor)
            .is_some_and(|e| e.link_id == source_link)
        {
            return Ok(());
        }
        match frame {
            WireFrame::Hello(hello) => {
                self.record_bytes(TrafficBucket::SessionSetup, wire_bytes as u64, 0)
                    .await;
                if hello.node_id != from_neighbor {
                    bail!("mismatched Hello sender");
                }
                self.check_hello_time(&hello, false)?;
            }
            WireFrame::Announce {
                hop_limit,
                announcement,
            } => {
                self.record_bytes(TrafficBucket::Announcement, wire_bytes as u64, 0)
                    .await;
                let inserted = {
                    let mut router = self.inner.router.lock().await;
                    let Ok(wall) = self.inner.clock.utc() else {
                        return Ok(());
                    };
                    let result = self.ingest_current(&mut router, announcement.clone(), wall);
                    let book = &self.inner.introductions;
                    if book.accepts_from(from_neighbor, announcement.body.node_id)
                        && router.get_announcement(&announcement.body.node_id)
                            == Some(&announcement)
                    {
                        book.observe(from_neighbor, &announcement, wall);
                    }
                    result
                };
                if inserted.is_ok()
                    && self
                        .internet_client()
                        .is_some_and(|(pin, _)| pin == announcement.body.node_id)
                {
                    self.inner.ip_maintenance_wakeup.notify_one();
                }
                if inserted.is_ok() && hop_limit > 0 {
                    // Bounded gossip to other neighbors (only if transit/gossip allowed)
                    let eff = self.effective_policy().await;
                    if eff.active_profile != ResourceProfile::Economy {
                        let fwd = WireFrame::Announce {
                            hop_limit: hop_limit - 1,
                            announcement,
                        };
                        let links: Vec<(NodeId, NeighborLink)> = self
                            .inner
                            .neighbors
                            .lock()
                            .await
                            .iter()
                            .filter(|(id, _)| **id != from_neighbor)
                            .map(|(id, e)| (*id, e.link.clone()))
                            .collect();
                        for (_, link) in links {
                            let _ = self
                                .send_service(
                                    &link,
                                    &fwd,
                                    false,
                                    TrafficBucket::Announcement,
                                    ServiceAdmission::Background,
                                )
                                .await;
                        }
                    }
                }
            }
            WireFrame::PeerExchangeReq { max_peers } => {
                self.record_bytes(TrafficBucket::Overhead, wire_bytes as u64, 0)
                    .await;
                if self.effective_policy().await.active_profile == ResourceProfile::Economy {
                    return Ok(());
                }
                let neighbor_ids = self.inner.router.lock().await.neighbors();
                let mut peers = Vec::new();
                {
                    let router = self.inner.router.lock().await;
                    for id in neighbor_ids.into_iter().take(max_peers as usize) {
                        if id == from_neighbor {
                            continue;
                        }
                        if let Some(ann) = router.get_announcement(&id) {
                            peers.push(PeerContact {
                                node_id: id,
                                roles: ann.body.roles,
                                endpoints: ann.body.transports.clone(),
                            });
                        }
                    }
                }
                if let Some(link) = self
                    .inner
                    .neighbors
                    .lock()
                    .await
                    .get(&from_neighbor)
                    .map(|e| e.link.clone())
                {
                    self.send_service(
                        &link,
                        &WireFrame::PeerExchangeResp { peers },
                        false,
                        TrafficBucket::Overhead,
                        ServiceAdmission::Background,
                    )
                    .await?;
                }
            }
            WireFrame::PeerExchangeResp { .. } => {
                self.record_bytes(TrafficBucket::Overhead, wire_bytes as u64, 0)
                    .await;
            }
            WireFrame::Keepalive { seq, timestamp_ms } => {
                self.record_bytes(TrafficBucket::Overhead, wire_bytes as u64, 0)
                    .await;
                if let Some(link) = self
                    .inner
                    .neighbors
                    .lock()
                    .await
                    .get(&from_neighbor)
                    .map(|e| e.link.clone())
                {
                    self.send_service(
                        &link,
                        &WireFrame::KeepaliveAck {
                            seq,
                            echo_timestamp_ms: timestamp_ms,
                        },
                        true,
                        TrafficBucket::Overhead,
                        ServiceAdmission::Background,
                    )
                    .await?;
                }
            }
            WireFrame::KeepaliveAck { .. } => {
                self.record_bytes(TrafficBucket::Overhead, wire_bytes as u64, 0)
                    .await;
            }
            WireFrame::RouteFind {
                query_id,
                origin,
                target,
                hop_limit,
                mut visited,
            } => {
                self.record_bytes(TrafficBucket::PathMaintenance, wire_bytes as u64, 0)
                    .await;
                if hop_limit != 1 || visited.as_slice() != [origin] || origin != from_neighbor {
                    return self
                        .controlled_route_find(
                            SearchLink {
                                peer: from_neighbor,
                                generation: source_link,
                            },
                            (origin, query_id),
                            target,
                            hop_limit,
                            visited,
                        )
                        .await;
                }
                // Dedup & loop prevention!
                if !self.inner.router.lock().await.mark_seen_query(query_id) {
                    return Ok(());
                }
                if visited.contains(&self.node_id()) {
                    return Ok(());
                }
                visited.push(self.node_id());

                // Check if target is us or one of our direct neighbors
                let is_self = target == self.node_id();
                let direct_has_target = self.effective_policy().await.transit.allowed
                    && self.inner.neighbors.lock().await.contains_key(&target);
                if is_self || direct_has_target {
                    let mut path = visited;
                    if !is_self {
                        path.push(target);
                    }
                    let target_ann = self
                        .inner
                        .router
                        .lock()
                        .await
                        .get_announcement(&target)
                        .cloned();
                    if let Some(link) = self
                        .inner
                        .neighbors
                        .lock()
                        .await
                        .get(&from_neighbor)
                        .map(|e| e.link.clone())
                    {
                        self.send_service(
                            &link,
                            &WireFrame::RouteFound {
                                query_id,
                                origin,
                                target,
                                path,
                                target_announcement: target_ann,
                            },
                            false,
                            TrafficBucket::PathMaintenance,
                            ServiceAdmission::Background,
                        )
                        .await?;
                    }
                }
            }
            WireFrame::RouteFound {
                query_id,
                origin,
                target,
                path,
                target_announcement,
            } => {
                self.record_bytes(TrafficBucket::PathMaintenance, wire_bytes as u64, 0)
                    .await;
                let incoming = SearchLink {
                    peer: from_neighbor,
                    generation: source_link,
                };
                if path.first() != Some(&origin)
                    || path.last() != Some(&target)
                    || !(2..=usize::from(AUTOMATIC_RELAYS) + 2).contains(&path.len())
                    || target_announcement
                        .as_ref()
                        .is_some_and(|ann| ann.body.node_id != target)
                {
                    return Ok(());
                }
                if origin != self.node_id() {
                    if self.discovery_pinned(origin)
                        && self.effective_policy().await.transit.allowed
                    {
                        let upstream = self.inner.discovery_state.lock().await.reply(
                            (origin, query_id),
                            target,
                            incoming,
                            &path,
                            Instant::now(),
                        );
                        if let Some(upstream) = upstream {
                            if path.len() == 4 && path[1] == self.node_id() {
                                // The origin may have joined after this adjacent relay
                                // advertised. Send its signed role with bounded scope.
                                let router = self.inner.router.lock().await;
                                let announcement = router
                                    .get_announcement(&from_neighbor)
                                    .filter(|_| {
                                        router.relay_current(
                                            &from_neighbor,
                                            self.inner.clock.route_time(),
                                        )
                                    })
                                    .cloned();
                                drop(router);
                                let Some(announcement) = announcement else {
                                    return Ok(());
                                };
                                self.send_route_control(
                                    upstream,
                                    &WireFrame::Announce {
                                        hop_limit: 0,
                                        announcement,
                                    },
                                )
                                .await?;
                            }
                            self.send_route_control(
                                upstream,
                                &WireFrame::RouteFound {
                                    query_id,
                                    origin,
                                    target,
                                    path,
                                    target_announcement,
                                },
                            )
                            .await?;
                        }
                    }
                    return Ok(());
                }
                let relays = {
                    let mut searches = self.inner.pending_searches.lock().await;
                    let Some(search) = searches.get_mut(&query_id).filter(|search| {
                        search.target == target
                            && search.expires > Instant::now()
                            && search.links.contains(&incoming)
                            && path.len() <= usize::from(search.relays) + 2
                            && path.get(1) == Some(&from_neighbor)
                    }) else {
                        return Ok(());
                    };
                    search.links.retain(|link| *link != incoming);
                    search.relays
                };
                if !self.relay_path_allowed(target, path.iter().skip(1).copied()) {
                    return Ok(());
                }
                if !self.inner.discovery_pins.is_empty()
                    && !path[1..path.len() - 1]
                        .iter()
                        .all(|id| self.discovery_pinned(*id))
                {
                    return Ok(());
                }
                let live = self.inner.neighbors.lock().await;
                let Some(entry) = live
                    .get(&from_neighbor)
                    .filter(|entry| entry.link_id == source_link)
                else {
                    return Ok(());
                };
                let mut router = self.inner.router.lock().await;
                if relays == AUTOMATIC_RELAYS
                    && (target_announcement.is_none()
                        || !path[1..path.len() - 1]
                            .iter()
                            .all(|peer| router.relay_current(peer, self.inner.clock.route_time())))
                {
                    return Ok(());
                }
                if let Some(ann) = target_announcement {
                    match self.ingest_current(&mut router, ann, self.inner.clock.utc()?) {
                        Ok(_) | Err(keystone_proto::ProtoError::StaleSequence { .. }) => {}
                        Err(_) => return Ok(()),
                    }
                }
                let candidate = if path.len() == 2 {
                    PathCandidate::direct(target, entry.link.kind())
                } else {
                    PathCandidate::relayed(
                        path[1..path.len() - 1].to_vec(),
                        target,
                        entry.link.kind(),
                    )
                };
                let accepted = router.add_candidate(candidate.clone());
                drop(router);
                drop(live);
                if accepted {
                    if let Some(search) =
                        self.inner.pending_searches.lock().await.get_mut(&query_id)
                    {
                        search.answers.push(candidate);
                    }
                }
            }
            WireFrame::RelayPacket {
                packet_id,
                src,
                dst,
                hop_limit,
                next_hops,
                session_id,
                traffic_class,
                ciphertext,
            } => {
                if (src != from_neighbor && !self.inner.introductions.relay_allowed(from_neighbor))
                    || !self.relay_path_allowed(dst, next_hops.iter().copied())
                {
                    self.record_bytes(TrafficBucket::Overhead, wire_bytes as u64, 0)
                        .await;
                    return Ok(());
                }
                if dst == self.node_id() {
                    // Destination reached: record as OwnApp / Overhead and decrypt E2E!
                    let delivered = self
                        .handle_e2e_delivery(
                            SearchLink {
                                peer: from_neighbor,
                                generation: source_link,
                            },
                            src,
                            session_id,
                            ciphertext,
                        )
                        .await;
                    let bucket = delivered
                        .as_ref()
                        .copied()
                        .unwrap_or(TrafficBucket::Overhead);
                    self.record_bytes(bucket, wire_bytes as u64, 0).await;
                    delivered?;
                } else {
                    // BLIND RELAY PATH: NEVER decrypt ciphertext; enforce strict transit policy!
                    self.forward_blind_relay(
                        from_neighbor,
                        source_link,
                        packet_id,
                        src,
                        dst,
                        hop_limit,
                        next_hops,
                        session_id,
                        traffic_class,
                        ciphertext,
                        wire_bytes,
                    )
                    .await?;
                }
            }
        }
        Ok(())
    }

    async fn send_route_control(&self, hop: SearchLink, frame: &WireFrame) -> Result<()> {
        let link = self
            .inner
            .neighbors
            .lock()
            .await
            .get(&hop.peer)
            .filter(|entry| entry.link_id == hop.generation)
            .map(|entry| entry.link.clone());
        if let Some(link) = link {
            let bucket = if matches!(frame, WireFrame::Announce { .. }) {
                TrafficBucket::Announcement
            } else {
                TrafficBucket::PathMaintenance
            };
            self.send_service(&link, frame, false, bucket, ServiceAdmission::Background)
                .await?;
        }
        Ok(())
    }

    async fn controlled_route_find(
        &self,
        upstream: SearchLink,
        query: (NodeId, [u8; 16]),
        target: NodeId,
        hop_limit: u8,
        mut visited: Vec<NodeId>,
    ) -> Result<()> {
        let (origin, query_id) = query;
        let local = self.node_id();
        if !controlled_depth(&visited, hop_limit)
            || visited.first() != Some(&origin)
            || visited.last() != Some(&upstream.peer)
            || visited.contains(&local)
            || visited.contains(&target)
            || !visited.iter().all(|peer| self.discovery_pinned(*peer))
        {
            return Ok(());
        }
        let terminal = target == local;
        if !terminal
            && (hop_limit == 0
                || !self.discovery_pinned(target)
                || !self.effective_policy().await.transit.allowed)
        {
            return Ok(());
        }
        let now = Instant::now();
        if !self
            .inner
            .discovery_state
            .lock()
            .await
            .admit(query, upstream, now)
        {
            return Ok(());
        }
        let downstream = {
            let neighbors = self.inner.neighbors.lock().await;
            if !neighbors
                .get(&upstream.peer)
                .is_some_and(|entry| entry.link_id == upstream.generation)
            {
                return Ok(());
            }
            let mut router = self.inner.router.lock().await;
            if visited.len() > 1
                && !router.relay_current(&upstream.peer, self.inner.clock.route_time())
            {
                return Ok(());
            }
            if !router.mark_seen_query(query_id) {
                return Ok(());
            }
            if terminal {
                None
            } else {
                let mut downstream = neighbors
                    .iter()
                    .filter(|(peer, _)| {
                        **peer == target
                            || (hop_limit > 1
                                && !visited.contains(peer)
                                && self.discovery_pinned(**peer)
                                && router.relay_current(peer, self.inner.clock.route_time()))
                    })
                    .map(|(&peer, entry)| SearchLink {
                        peer,
                        generation: entry.link_id,
                    })
                    .collect::<Vec<_>>();
                downstream.sort_by_key(|link| link.peer);
                if let Some(target_link) = downstream.iter().find(|link| link.peer == target) {
                    Some(*target_link)
                } else if downstream.is_empty() {
                    None
                } else {
                    let fingerprint = u16::from_be_bytes([query_id[0], query_id[1]]);
                    Some(downstream[usize::from(fingerprint) % downstream.len()])
                }
            }
        };
        if terminal {
            self.inner
                .discovery_state
                .lock()
                .await
                .remember_reverse(origin, upstream, &visited, now);
            visited.push(local);
            let announcement = self.build_signed_announcement().await?;
            return self
                .send_route_control(
                    upstream,
                    &WireFrame::RouteFound {
                        query_id,
                        origin,
                        target,
                        path: visited,
                        target_announcement: Some(announcement),
                    },
                )
                .await;
        }
        let Some(downstream) = downstream else {
            return Ok(());
        };
        visited.push(local);
        self.inner.discovery_state.lock().await.forward(
            query,
            TransitSearch {
                target,
                prefix: visited.clone(),
                upstream,
                downstream,
            },
        );
        if self.effective_policy().await.transit.allowed {
            self.send_route_control(
                downstream,
                &WireFrame::RouteFind {
                    query_id,
                    origin,
                    target,
                    hop_limit: hop_limit - 1,
                    visited,
                },
            )
            .await?;
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    async fn forward_blind_relay(
        &self,
        from_neighbor: NodeId,
        source_link: u64,
        packet_id: [u8; 12],
        src: NodeId,
        dst: NodeId,
        hop_limit: u8,
        mut next_hops: Vec<NodeId>,
        session_id: [u8; 16],
        traffic_class: TrafficClass,
        ciphertext: Vec<u8>,
        rx_wire_bytes: usize,
    ) -> Result<()> {
        let eff = self.effective_policy().await;
        if !eff.transit.allowed {
            self.inner
                .relay_blocked_policy
                .fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }
        if hop_limit == 0 {
            return Ok(());
        }

        // Determine next hop without touching ciphertext
        let next_hop = if !next_hops.is_empty() {
            next_hops.remove(0)
        } else {
            dst
        };
        if next_hop == from_neighbor || next_hop == self.node_id() {
            return Ok(());
        }

        // Record bounded audit proof that relay ONLY observed encrypted ciphertext bytes
        {
            let mut audit = self.inner.relay_audit_samples.lock().await;
            if audit.len() < 64 {
                let preview = hex::encode(&ciphertext[..ciphertext.len().min(24)]);
                audit.push(RelayAuditSample {
                    src: src.short_hex(),
                    dst: dst.short_hex(),
                    ciphertext_len: ciphertext.len(),
                    ciphertext_preview_hex: preview,
                    traffic_class,
                });
            }
        }

        let fwd_frame = WireFrame::RelayPacket {
            packet_id,
            src,
            dst,
            hop_limit: hop_limit - 1,
            next_hops,
            session_id,
            traffic_class,
            ciphertext,
        };

        // A queue slot belongs to the authenticated incoming link. Each item carries
        // its own destination because another link's receive task may drain this item.
        let Some(destination_link) = self
            .inner
            .neighbors
            .lock()
            .await
            .get(&next_hop)
            .map(|entry| entry.link_id)
        else {
            return Ok(());
        };
        let work = RelayWork {
            frame: fwd_frame,
            next_hop,
            destination_link,
            source_link,
            prefer_datagram: traffic_class == TrafficClass::Bulk,
        };
        {
            let mut sched = self.inner.scheduler.lock().await;
            if sched
                .enqueue(QueuedItem {
                    class: QueueClass::Transit,
                    peer_id: from_neighbor,
                    size_bytes: rx_wire_bytes,
                    payload: work,
                })
                .is_err()
            {
                self.inner
                    .relay_blocked_policy
                    .fetch_add(1, Ordering::Relaxed);
                return Ok(());
            }
        }
        let mut budget = self.inner.transit_gate.lock().await;
        let Some(item) = self.inner.scheduler.lock().await.dequeue() else {
            return Ok(());
        };
        let eff = self.effective_policy().await;
        if !eff.transit.allowed || self.inner.shutdown.load(Ordering::Acquire) {
            self.inner
                .relay_blocked_policy
                .fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }
        let work = item.payload;
        let link = {
            let mut neighbors = self.inner.neighbors.lock().await;
            let Some(source) = neighbors.get_mut(&item.peer_id) else {
                return Ok(());
            };
            if source.link_id != work.source_link {
                return Ok(());
            }
            source.socket_class = SocketClass::Transit;
            let Some(next) = neighbors.get_mut(&work.next_hop) else {
                return Ok(());
            };
            if next.link_id != work.destination_link {
                return Ok(());
            }
            next.socket_class = SocketClass::Transit;
            next.link.clone()
        };

        // Four bytes cover either reliable framing prefix. QUIC DATAGRAM has no prefix.
        // Debit before handing a frame to transport, even if the process dies immediately.
        let max_tx = work.frame.encode()?.len() + 4;
        let within_rate = budget.admit(
            Instant::now(),
            eff.transit.effective_rate_bps,
            item.size_bytes.saturating_add(max_tx),
        );
        let policy = self.inner.policy.lock().await.clone();
        let metered = self.inner.underlay.lock().await.is_cost_sensitive();
        let within_quota = self.inner.ledger.lock().await.reserve_transit(
            item.size_bytes as u64,
            if within_rate { max_tx as u64 } else { 0 },
            metered,
            self.inner.clock.utc()?,
            policy.daily_transit_quota_bytes,
            policy.monthly_transit_quota_bytes,
        )?;
        if !within_rate || !within_quota {
            self.inner
                .relay_blocked_policy
                .fetch_add(1, Ordering::Relaxed);
        } else {
            // A backpressured neighbor cannot hold up an underlay notification indefinitely.
            let sent = tokio::time::timeout(
                Duration::from_millis(250),
                link.send_frame(&work.frame, work.prefer_datagram),
            )
            .await;
            if matches!(sent, Ok(Ok(bytes)) if bytes > 0) {
                self.inner.relay_forwarded.fetch_add(1, Ordering::Relaxed);
            }
        }
        if !self.effective_policy().await.transit.allowed {
            self.apply_assistance_policy().await;
        }
        Ok(())
    }

    async fn handle_e2e_delivery(
        &self,
        incoming: SearchLink,
        src: NodeId,
        session_id: [u8; 16],
        raw_env: Vec<u8>,
    ) -> Result<TrafficBucket> {
        let via_neighbor = incoming.peer;
        let env = E2eEnvelope::decode(&raw_env)?;
        match env {
            E2eEnvelope::HandshakeInit(init) => {
                if init.initiator_id != src || init.session_id != session_id {
                    bail!("handshake origin or session mismatch");
                }
                if init.target_id != self.node_id()
                    || init.signature.len() != 64
                    || ProtocolVersion::CURRENT.negotiated(init.version).is_none()
                {
                    bail!("invalid handshake target, signature length or version");
                }
                let key = (src, session_id);
                let (flight, original_session) = {
                    let mut sessions = self.inner.e2e_sessions.lock().await;
                    let original = sessions.baseline(&src);
                    if original == Some(session_id) {
                        bail!("duplicate handshake");
                    }
                    let flight = self.inner.responder_admission.reserve(key, via_neighbor)?;
                    sessions.admit(&src)?;
                    (flight, original)
                };
                let policy = self.inner.policy.lock().await.clone();
                let effective = self.effective_policy().await;
                let local_caps = self.advertised_capabilities(&policy, &effective, Some(src));
                let identity = self.inner.identity.clone();
                // If this link retires during verification, the blocking worker keeps
                // its slot until the operation really finishes. No queue of waiters.
                let (flight, (session, resp)) = tokio::task::spawn_blocking(move || {
                    respond_e2e_handshake(&identity, local_caps, &init)
                        .map(|result| (flight, result))
                })
                .await??;
                let resp_bytes = E2eEnvelope::HandshakeResp(resp).encode()?;
                let reply = {
                    let mut sessions = self.inner.e2e_sessions.lock().await;
                    if sessions.baseline(&src) != original_session {
                        bail!("session changed during handshake");
                    }
                    sessions.admit(&src)?;
                    sessions.check_replacement(&session)?;
                    let reservation = original_session
                        .map(|_| self.inner.session_uses.take(src, Use::Replacement))
                        .transpose()?;
                    self.inner.initiations.accept_inbound(self.node_id(), src)?;
                    flight.install(session, original_session, reservation)?
                };
                self.send_return_packet(
                    via_neighbor,
                    src,
                    session_id,
                    TrafficClass::Control,
                    resp_bytes,
                    false,
                    TrafficBucket::SessionSetup,
                )
                .await?;
                reply.sent();
            }
            E2eEnvelope::HandshakeResp(resp) => {
                if resp.responder_id != src || resp.session_id != session_id {
                    bail!("handshake response identity or session mismatch");
                }
                self.inner.initiations.response(src, via_neighbor, &resp)?;
            }
            E2eEnvelope::Data { .. } => {
                let inner_msg = {
                    let mut sessions = self.inner.e2e_sessions.lock().await;
                    if let Some(session) = sessions
                        .get_mut(&src)
                        .filter(|s| s.session_id == session_id)
                    {
                        let message = session.open(&env)?;
                        sessions.received(&src, via_neighbor);
                        Some(message)
                    } else if self.inner.initiations.confirmation(
                        src,
                        session_id,
                        via_neighbor,
                        &env,
                    )? {
                        None
                    } else {
                        let (session, message) = self.inner.responder_admission.confirm(
                            (src, session_id),
                            sessions.baseline(&src),
                            &env,
                        )?;
                        // A restarted peer no longer owns handles to the streams it
                        // opened on its previous session. Only its authenticated proof
                        // can revoke those upstreams. Never replay their payloads.
                        let mut served = self.inner.exit_tcp_flows.lock().await;
                        self.install_session(&mut sessions, session)?;
                        sessions.received(&src, via_neighbor);
                        served.retain(|(owner, id, _), _| *owner != src || *id == session_id);
                        Some(message)
                    }
                };
                if !self.inner.discovery_pins.is_empty() {
                    self.inner.discovery_state.lock().await.refresh_reverse(
                        src,
                        incoming,
                        Instant::now(),
                    );
                }
                let Some(inner_msg) = inner_msg else {
                    return Ok(TrafficBucket::PathMaintenance);
                };
                let specific = match &inner_msg {
                    E2eInnerMessage::ProbeResp { probe_id, .. } => self
                        .inner
                        .pending_probes
                        .lock()
                        .await
                        .get(&(src, *probe_id))
                        .map_or(TrafficBucket::PathMaintenance, |probe| probe.bucket),
                    other => local_message_bucket(other),
                };
                self.handle_e2e_inner(via_neighbor, src, session_id, inner_msg)
                    .await?;
                return Ok(specific);
            }
        }
        Ok(TrafficBucket::SessionSetup)
    }

    async fn handle_e2e_inner(
        &self,
        via_neighbor: NodeId,
        src: NodeId,
        session_id: [u8; 16],
        msg: E2eInnerMessage,
    ) -> Result<()> {
        match msg {
            E2eInnerMessage::ProbeReq {
                probe_id, sent_ms, ..
            } => {
                self.send_e2e_return(
                    via_neighbor,
                    src,
                    session_id,
                    E2eInnerMessage::ProbeResp {
                        probe_id,
                        echo_sent_ms: sent_ms,
                    },
                    TrafficClass::Control,
                )
                .await?;
            }
            E2eInnerMessage::ProbeResp { probe_id, .. } => {
                if let Some(p) = self
                    .inner
                    .pending_probes
                    .lock()
                    .await
                    .remove(&(src, probe_id))
                {
                    let rtt = p.sent_at.elapsed().as_secs_f64() * 1000.0;
                    let _ = p.tx.send(rtt);
                }
            }
            E2eInnerMessage::PeerData { channel_id, data } => {
                // Enforce local ACL: incoming connections to local services are forbidden
                // unless `src` is explicitly authorized in `allowed_own_device_peers`!
                let allowed = {
                    let policy = self.inner.policy.lock().await;
                    policy
                        .allowed_own_device_peers
                        .iter()
                        .any(|id| id == &src.to_hex())
                };
                if !allowed {
                    bail!("unauthorized PeerData from {src} rejected by local service ACL");
                }
                let tx = self.inner.client_peer_inbox.lock().await.clone();
                let _ = tx.send((src, channel_id, data)).await;
            }
            E2eInnerMessage::ExitOpenTcp {
                flow_id,
                target,
                port,
            } => {
                if !owns_flow(src, self.node_id(), flow_id) {
                    bail!("invalid TCP flow owner");
                }
                self.while_exit_permitted(self.handle_exit_open_tcp(
                    via_neighbor,
                    src,
                    session_id,
                    flow_id,
                    target,
                    port,
                ))
                .await?;
            }
            E2eInnerMessage::ExitOpenAck {
                flow_id,
                ok,
                reason,
            } => {
                if let Some(tx) = self
                    .inner
                    .pending_tcp_opens
                    .lock()
                    .await
                    .remove(&(src, flow_id))
                {
                    let _ = tx.send(if ok { Ok(()) } else { Err(reason) });
                }
            }
            E2eInnerMessage::ExitTcpData { flow_id, seq, data } => {
                let key = (src, flow_id);
                if owns_flow(self.node_id(), src, flow_id) {
                    let mut flows = self.inner.client_tcp_flows.lock().await;
                    if let Some(flow) = flows.get_mut(&key) {
                        if seq == flow.next_rx
                            && seq < u64::MAX
                            && !data.is_empty()
                            && flow.tx.try_send(Ok(data)).is_ok()
                        {
                            flow.next_rx += 1;
                            if flow.tx.capacity() == 0 {
                                let sender = flow.tx.clone();
                                drop(flows);
                                allow_tcp_drain(sender).await;
                            }
                        } else {
                            let _ = flow
                                .tx
                                .try_send(Err("TCP sequence gap or receive queue full".into()));
                            flows.remove(&key);
                        }
                    }
                } else {
                    let mut flows = self.inner.exit_tcp_flows.lock().await;
                    let key = (src, session_id, flow_id);
                    if let Some(flow) = flows.get_mut(&key) {
                        if seq == flow.next_rx
                            && seq < u64::MAX
                            && !data.is_empty()
                            && flow
                                .tx_to_upstream
                                .as_ref()
                                .is_some_and(|tx| tx.try_send(data).is_ok())
                        {
                            flow.next_rx += 1;
                            if let Some(sender) =
                                flow.tx_to_upstream.as_ref().filter(|tx| tx.capacity() == 0)
                            {
                                let sender = sender.clone();
                                drop(flows);
                                allow_tcp_drain(sender).await;
                            }
                        } else {
                            // Dropping _stop terminates the upstream task before any later record can be written.
                            flows.remove(&key);
                        }
                    }
                }
            }
            E2eInnerMessage::ExitTcpClose { flow_id, reason } => {
                // A close without a final sequence is always a reset.
                if owns_flow(self.node_id(), src, flow_id) {
                    if let Some(flow) = self
                        .inner
                        .client_tcp_flows
                        .lock()
                        .await
                        .remove(&(src, flow_id))
                    {
                        let _ = flow.tx.try_send(Err(reason));
                    }
                } else {
                    self.inner
                        .exit_tcp_flows
                        .lock()
                        .await
                        .remove(&(src, session_id, flow_id));
                }
            }
            E2eInnerMessage::ExitTcpFinish { flow_id, next_seq } => {
                if owns_flow(self.node_id(), src, flow_id) {
                    if let Some(flow) = self
                        .inner
                        .client_tcp_flows
                        .lock()
                        .await
                        .remove(&(src, flow_id))
                    {
                        let end = if flow.next_rx == next_seq {
                            Ok(Vec::new())
                        } else {
                            Err("TCP stream ended with missing data".into())
                        };
                        let _ = flow.tx.try_send(end);
                    }
                } else {
                    let mut flows = self.inner.exit_tcp_flows.lock().await;
                    let key = (src, session_id, flow_id);
                    if let Some(flow) = flows.get_mut(&key) {
                        if flow.next_rx == next_seq {
                            // All accepted records drain before the upstream writer sees EOF.
                            flow.tx_to_upstream.take();
                        } else {
                            flows.remove(&key);
                        }
                    }
                }
            }
            E2eInnerMessage::ExitUdpDatagram {
                flow_id,
                target,
                port,
                data,
            } => {
                if !owns_flow(src, self.node_id(), flow_id) {
                    bail!("invalid UDP request owner");
                }
                self.while_exit_permitted(self.handle_exit_udp(
                    via_neighbor,
                    src,
                    session_id,
                    flow_id,
                    target,
                    port,
                    data,
                ))
                .await?;
            }
            E2eInnerMessage::ExitUdpReply { flow_id, data } => {
                if let Some(waiter) = self
                    .inner
                    .client_udp_waiters
                    .lock()
                    .await
                    .remove(&(src, flow_id))
                {
                    let _ = waiter.send(data);
                }
            }
            E2eInnerMessage::ExitDnsQuery { req_id, wire_query } => {
                self.while_exit_permitted(self.handle_exit_dns(
                    via_neighbor,
                    src,
                    session_id,
                    req_id,
                    wire_query,
                ))
                .await?;
            }
            E2eInnerMessage::ExitDnsResponse {
                req_id,
                ok,
                wire_response,
                error,
            } => {
                if let Some(waiter) = self
                    .inner
                    .client_dns_waiters
                    .lock()
                    .await
                    .remove(&(src, req_id))
                {
                    let _ = waiter.send(if ok { Ok(wire_response) } else { Err(error) });
                }
            }
            E2eInnerMessage::IpPacket { ip_version, packet } => {
                self.check_ip_policy(&packet, true).await?;
                let link = self
                    .inner
                    .ip_link
                    .as_ref()
                    .ok_or_else(|| anyhow!("IP interface disabled"))?;
                if link.is_internet()
                    || src != link.peer
                    || link.check(&packet, true)? != ip_version
                {
                    bail!("IP packet outside assigned peer link");
                }
                if link.gateway {
                    self.admit_exit_io(0, packet.len()).await?;
                }
                self.deliver_current_ip(link, session_id, || link.deliver(src, ip_version, packet))
                    .await?;
            }
            E2eInnerMessage::ExitIpRequest { ip_version, packet } => {
                self.receive_internet_ip(src, session_id, ip_version, packet, true)
                    .await?;
            }
            E2eInnerMessage::ExitIpReply { ip_version, packet } => {
                self.receive_internet_ip(src, session_id, ip_version, packet, false)
                    .await?;
            }
            E2eInnerMessage::RekeyNotice { .. } => {}
        }
        Ok(())
    }

    async fn receive_internet_ip(
        &self,
        src: NodeId,
        session_id: [u8; 16],
        version: u8,
        packet: Vec<u8>,
        request: bool,
    ) -> Result<()> {
        let link = self
            .inner
            .ip_link
            .as_ref()
            .filter(|link| link.is_internet() && link.gateway == request && link.peer == src)
            .ok_or_else(|| anyhow!("unexpected Internet IP peer or direction"))?;
        if self.current_ip_session(link).await? != session_id {
            bail!("stale Internet IP session");
        }
        let (actual_version, flow) = link.inspect(&packet, true)?;
        if actual_version != version {
            bail!("IP version mismatch");
        }
        if request {
            let mut gate = self.inner.transit_gate.lock().await;
            self.check_ip_policy(&packet, true).await?;
            self.reserve_exit_io(0, packet.len(), &mut gate).await?;
            let limit = self
                .inner
                .policy
                .lock()
                .await
                .exit_policy
                .as_ref()
                .map_or(0, |p| p.max_concurrent_flows as usize);
            return self
                .deliver_current_ip(link, session_id, || {
                    link.admit_request(flow, session_id, limit, &packet)?;
                    link.deliver(src, version, packet)
                })
                .await;
        }
        if !self.ip_exit_active().await {
            bail!("protected path is unavailable");
        }
        let successful = positive_reply(&packet, version);
        self.deliver_current_ip(link, session_id, || {
            link.observe_reply(flow, session_id, &packet)?;
            link.deliver(src, version, packet)
        })
        .await?;
        if successful {
            self.inner.exit_observation.lock().await.received(
                src,
                session_id,
                Instant::now(),
                now_ms(),
            );
        }
        Ok(())
    }

    /// Account the internet-facing side of an exit flow before handing data on.
    /// Transit and exit share the configured assistance allowance. The published
    /// exit bandwidth ceiling uses bits/s; the token bucket takes bytes/s.
    async fn admit_exit_io(&self, rx: usize, tx: usize) -> Result<()> {
        let mut budget = self.inner.transit_gate.lock().await;
        self.reserve_exit_io(rx, tx, &mut budget).await
    }

    async fn reserve_exit_io(
        &self,
        rx: usize,
        tx: usize,
        budget: &mut TransitBudget,
    ) -> Result<()> {
        let eff = self.effective_policy().await;
        if !eff.exit_allowed {
            bail!("exit paused");
        }
        let policy = self.inner.policy.lock().await.clone();
        let exit = policy
            .exit_policy
            .as_ref()
            .ok_or_else(|| anyhow!("exit policy absent"))?;
        let rate = eff.exit_rate_bytes_per_sec.min(exit.max_bandwidth_bps / 8);
        let admitted = budget.admit(Instant::now(), rate, rx.saturating_add(tx));
        let within_quota = self.inner.ledger.lock().await.reserve_transit(
            rx as u64,
            if admitted { tx as u64 } else { 0 },
            false,
            self.inner.clock.utc()?,
            policy.daily_transit_quota_bytes,
            policy.monthly_transit_quota_bytes,
        )?;
        if !within_quota || !admitted {
            bail!("exit bandwidth or byte allowance exhausted");
        }
        Ok(())
    }

    async fn while_exit_permitted(
        &self,
        operation: impl std::future::Future<Output = Result<()>>,
    ) -> Result<()> {
        let mut policy_change = self.inner.exit_revision.subscribe();
        tokio::select! {
            biased;
            _ = policy_change.changed() => bail!("exit operation cancelled by policy change"),
            result = tokio::time::timeout(Duration::from_secs(5), operation) =>
                result.map_err(|_| anyhow!("exit operation timed out"))?,
        }
    }

    async fn handle_exit_open_tcp(
        &self,
        via_neighbor: NodeId,
        client_id: NodeId,
        session_id: [u8; 16],
        flow_id: u64,
        target: String,
        port: u16,
    ) -> Result<()> {
        let session_use = {
            let sessions = self.inner.e2e_sessions.lock().await;
            if !sessions.permits_stream(&client_id)
                || sessions.baseline(&client_id) != Some(session_id)
            {
                bail!("original exit session ended or replacement pending");
            }
            self.inner.served_streams.take(client_id, Use::Stream)?
        };
        let eff = self.effective_policy().await;
        let guard = self.inner.egress_guard.lock().await.clone();
        let Some(guard) = guard.filter(|_| eff.exit_allowed) else {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitOpenAck {
                    flow_id,
                    ok: false,
                    reason: "exit role disabled".into(),
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        };

        if !self.inner.exit_testbed_allowlist.is_empty()
            && target.parse::<std::net::IpAddr>().is_err()
        {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return self
                .send_e2e_return(
                    via_neighbor,
                    client_id,
                    session_id,
                    E2eInnerMessage::ExitOpenAck {
                        flow_id,
                        ok: false,
                        reason: "isolated exit requires an exact numeric target".into(),
                    },
                    TrafficClass::Control,
                )
                .await;
        }
        // Resolve target and check EVERY resolved IP against EgressGuard (blocks DNS rebinding + LAN/loopback!)
        let resolved: Vec<SocketAddr> = match tokio::net::lookup_host((target.as_str(), port)).await
        {
            Ok(iter) => iter.collect(),
            Err(e) => {
                self.send_e2e_return(
                    via_neighbor,
                    client_id,
                    session_id,
                    E2eInnerMessage::ExitOpenAck {
                        flow_id,
                        ok: false,
                        reason: format!("DNS lookup failed: {e}"),
                    },
                    TrafficClass::Control,
                )
                .await?;
                return Ok(());
            }
        };

        let mut chosen_addr = None;
        let mut last_deny = "no resolved addresses".to_string();
        for addr in resolved {
            match guard.check_target(EgressProtocol::Tcp, addr) {
                EgressDecision::Allowed => {
                    chosen_addr = Some(addr);
                    break;
                }
                EgressDecision::Denied(reason) => {
                    last_deny = reason;
                }
            }
        }

        let Some(dest_addr) = chosen_addr else {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitOpenAck {
                    flow_id,
                    ok: false,
                    reason: last_deny,
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        };

        let slot = self.inner.exit_slots.clone().try_acquire_owned();
        if slot.is_err()
            || MAX_PENDING - self.inner.exit_slots.available_permits()
                > guard.policy().max_concurrent_flows as usize
            || self
                .inner
                .exit_tcp_flows
                .lock()
                .await
                .contains_key(&(client_id, session_id, flow_id))
        {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitOpenAck {
                    flow_id,
                    ok: false,
                    reason: "exit flow limit reached or duplicate flow".into(),
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        }
        let slot = slot?;
        let stream =
            match tokio::time::timeout(Duration::from_secs(3), TcpStream::connect(dest_addr)).await
            {
                Ok(Ok(s)) => s,
                _ => {
                    self.send_e2e_return(
                        via_neighbor,
                        client_id,
                        session_id,
                        E2eInnerMessage::ExitOpenAck {
                            flow_id,
                            ok: false,
                            reason: format!("upstream connect failed for {dest_addr}"),
                        },
                        TrafficClass::Control,
                    )
                    .await?;
                    return Ok(());
                }
            };

        let (mut r_half, mut w_half) = stream.into_split();
        let (tx_up, mut rx_up) = mpsc::channel::<Vec<u8>>(64);
        let (stop, closed) = oneshot::channel();
        {
            let _gate = self.inner.transit_gate.lock().await;
            if !self.effective_policy().await.exit_allowed {
                bail!("exit permission revoked");
            }
            let sessions = self.inner.e2e_sessions.lock().await;
            if sessions
                .get(&client_id)
                .is_none_or(|s| s.session_id != session_id)
            {
                bail!("exit session changed during upstream open");
            }
            let mut flows = self.inner.exit_tcp_flows.lock().await;
            if flows.contains_key(&(client_id, session_id, flow_id)) {
                bail!("duplicate flow");
            }
            flows.insert(
                (client_id, session_id, flow_id),
                ActiveExitFlow {
                    tx_to_upstream: Some(tx_up),
                    next_rx: 0,
                    _stop: stop,
                },
            );
        }
        self.inner.exit_flows_opened.fetch_add(1, Ordering::Relaxed);

        let (ready, opened) = oneshot::channel();
        let node = self.clone();
        tokio::spawn(async move {
            let _session_use = session_use;
            let _slot = slot;
            let upstream_io = async {
                opened.await.map_err(|_| anyhow!("flow open cancelled"))?;
                let mut buf = [0u8; 8192];
                let mut seq = 0u64;
                loop {
                    tokio::select! {
                        data = rx_up.recv() => {
                            let Some(data) = data else { break; };
                            node.admit_exit_io(0, data.len()).await?;
                            w_half.write_all(&data).await?;
                        }
                        result = r_half.read(&mut buf) => {
                            let n = result?;
                            if n == 0 { break; }
                            node.admit_exit_io(n, 0).await?;
                            node.send_e2e_return_best(via_neighbor, client_id, session_id, E2eInnerMessage::ExitTcpData {
                                flow_id, seq, data: buf[..n].to_vec()
                            }, TrafficClass::Interactive).await?;
                            seq += 1;
                        }
                        _ = tokio::time::sleep(Duration::from_secs(120)) => bail!("idle flow expired"),
                    }
                }
                Ok::<_, anyhow::Error>(seq)
            };
            let (finish, remove_entry) = tokio::select! {
                biased;
                _ = closed => (E2eInnerMessage::ExitTcpClose { flow_id, reason: "exit flow revoked".into() }, false),
                result = upstream_io => (match result {
                    Ok(next_seq) => E2eInnerMessage::ExitTcpFinish { flow_id, next_seq },
                    Err(_) => E2eInnerMessage::ExitTcpClose { flow_id, reason: "upstream or return path lost".into() },
                }, true),
            };
            drop(r_half);
            drop(w_half);
            if remove_entry {
                node.inner
                    .exit_tcp_flows
                    .lock()
                    .await
                    .remove(&(client_id, session_id, flow_id));
            }
            let _ = node
                .send_e2e_return_best(
                    via_neighbor,
                    client_id,
                    session_id,
                    finish,
                    TrafficClass::Control,
                )
                .await;
        });

        if let Err(e) = self
            .send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitOpenAck {
                    flow_id,
                    ok: true,
                    reason: "ok".into(),
                },
                TrafficClass::Control,
            )
            .await
        {
            self.inner
                .exit_tcp_flows
                .lock()
                .await
                .remove(&(client_id, session_id, flow_id));
            return Err(e);
        }

        let _ = ready.send(());
        Ok(())
    }

    async fn handle_exit_udp(
        &self,
        via_neighbor: NodeId,
        client_id: NodeId,
        session_id: [u8; 16],
        flow_id: u64,
        target: String,
        port: u16,
        data: Vec<u8>,
    ) -> Result<()> {
        let eff = self.effective_policy().await;
        let guard = self.inner.egress_guard.lock().await.clone();
        let Some(guard) = guard.filter(|_| eff.exit_allowed) else {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        };
        let _slot = self.inner.exit_slots.clone().try_acquire_owned()?;
        if MAX_PENDING - self.inner.exit_slots.available_permits()
            > guard.policy().max_concurrent_flows as usize
        {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }
        if !self.inner.exit_testbed_allowlist.is_empty()
            && target.parse::<std::net::IpAddr>().is_err()
        {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }
        let dest: SocketAddr = tokio::net::lookup_host((target.as_str(), port))
            .await?
            .next()
            .ok_or_else(|| anyhow!("UDP target did not resolve"))?;
        if !matches!(
            guard.check_target(EgressProtocol::Udp, dest),
            EgressDecision::Allowed
        ) {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }

        let bind_addr = if dest.is_ipv6() {
            "[::]:0"
        } else {
            "0.0.0.0:0"
        };
        let sock = UdpSocket::bind(bind_addr).await?;
        sock.connect(dest).await?;
        self.admit_exit_io(0, data.len()).await?;
        sock.send(&data).await?;
        self.inner.exit_flows_opened.fetch_add(1, Ordering::Relaxed);

        let mut buf = [0u8; 4096];
        if let Ok(Ok(n)) = tokio::time::timeout(Duration::from_secs(2), sock.recv(&mut buf)).await {
            self.admit_exit_io(n, 0).await?;
            let _ = self
                .send_e2e_return_best(
                    via_neighbor,
                    client_id,
                    session_id,
                    E2eInnerMessage::ExitUdpReply {
                        flow_id,
                        data: buf[..n].to_vec(),
                    },
                    TrafficClass::Interactive,
                )
                .await;
        }
        Ok(())
    }

    async fn handle_exit_dns(
        &self,
        via_neighbor: NodeId,
        client_id: NodeId,
        session_id: [u8; 16],
        req_id: u64,
        wire_query: Vec<u8>,
    ) -> Result<()> {
        let eff = self.effective_policy().await;
        let guard = self.inner.egress_guard.lock().await.clone();
        let Some(guard) = guard.filter(|_| eff.exit_allowed) else {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitDnsResponse {
                    req_id,
                    ok: false,
                    wire_response: Vec::new(),
                    error: "exit disabled".into(),
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        };

        let _slot = self.inner.exit_slots.clone().try_acquire_owned()?;
        if MAX_PENDING - self.inner.exit_slots.available_permits()
            > guard.policy().max_concurrent_flows as usize
        {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }
        let Some(upstream) = self.inner.exit_dns_upstream else {
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitDnsResponse {
                    req_id,
                    ok: false,
                    wire_response: Vec::new(),
                    error: "no DNS upstream configured on exit".into(),
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        };
        if !matches!(
            guard.check_target(EgressProtocol::Dns, upstream),
            EgressDecision::Allowed
        ) {
            self.inner.exit_flows_denied.fetch_add(1, Ordering::Relaxed);
            self.send_e2e_return(
                via_neighbor,
                client_id,
                session_id,
                E2eInnerMessage::ExitDnsResponse {
                    req_id,
                    ok: false,
                    wire_response: Vec::new(),
                    error: "DNS upstream blocked by egress guard".into(),
                },
                TrafficClass::Control,
            )
            .await?;
            return Ok(());
        }

        let bind_addr = if upstream.is_ipv6() {
            "[::]:0"
        } else {
            "0.0.0.0:0"
        };
        let sock = UdpSocket::bind(bind_addr).await?;
        sock.connect(upstream).await?;
        self.admit_exit_io(0, wire_query.len()).await?;
        sock.send(&wire_query).await?;
        let mut buf = [0u8; 4096];
        match tokio::time::timeout(Duration::from_secs(2), sock.recv(&mut buf)).await {
            Ok(Ok(n)) => {
                self.admit_exit_io(n, 0).await?;
                self.send_e2e_return_best(
                    via_neighbor,
                    client_id,
                    session_id,
                    E2eInnerMessage::ExitDnsResponse {
                        req_id,
                        ok: true,
                        wire_response: buf[..n].to_vec(),
                        error: String::new(),
                    },
                    TrafficClass::Interactive,
                )
                .await?;
            }
            _ => {
                self.send_e2e_return_best(
                    via_neighbor,
                    client_id,
                    session_id,
                    E2eInnerMessage::ExitDnsResponse {
                        req_id,
                        ok: false,
                        wire_response: Vec::new(),
                        error: "upstream DNS timeout".into(),
                    },
                    TrafficClass::Control,
                )
                .await?;
            }
        }
        Ok(())
    }

    async fn send_e2e_return(
        &self,
        via_neighbor: NodeId,
        dst: NodeId,
        session_id: [u8; 16],
        msg: E2eInnerMessage,
        traffic_class: TrafficClass,
    ) -> Result<()> {
        let env_bytes = self.seal_return(dst, session_id, &msg).await?;
        let bucket = local_message_bucket(&msg);
        self.send_return_packet(
            via_neighbor,
            dst,
            session_id,
            traffic_class,
            env_bytes,
            false,
            bucket,
        )
        .await
    }

    /// Return path helper: tries `preferred_neighbor` first, and if that relay died mid-flow,
    /// sends back through another live neighbor so failover is bidirectional!
    async fn send_e2e_return_best(
        &self,
        preferred_neighbor: NodeId,
        dst: NodeId,
        session_id: [u8; 16],
        msg: E2eInnerMessage,
        traffic_class: TrafficClass,
    ) -> Result<()> {
        let prefer_dg = matches!(
            msg,
            E2eInnerMessage::ExitUdpReply { .. }
                | E2eInnerMessage::IpPacket { .. }
                | E2eInnerMessage::ExitIpRequest { .. }
                | E2eInnerMessage::ExitIpReply { .. }
                | E2eInnerMessage::ProbeReq { .. }
                | E2eInnerMessage::ProbeResp { .. }
        );
        let env_bytes = self.seal_return(dst, session_id, &msg).await?;
        let via = self
            .inner
            .e2e_sessions
            .lock()
            .await
            .return_hop(&dst)
            .unwrap_or(preferred_neighbor);
        let bucket = local_message_bucket(&msg);
        self.send_return_packet(
            via,
            dst,
            session_id,
            traffic_class,
            env_bytes,
            prefer_dg,
            bucket,
        )
        .await
    }

    async fn seal_return(
        &self,
        dst: NodeId,
        session_id: [u8; 16],
        msg: &E2eInnerMessage,
    ) -> Result<Vec<u8>> {
        let mut sessions = self.inner.e2e_sessions.lock().await;
        let session = sessions
            .get_mut(&dst)
            .filter(|s| s.session_id == session_id)
            .ok_or_else(|| anyhow!("original E2E session ended for {dst}"))?;
        let record = session.seal(msg)?.encode()?;
        if local_message_bucket(msg) == TrafficBucket::OwnApp {
            sessions.sent_application(&dst);
        }
        Ok(record)
    }

    #[allow(clippy::too_many_arguments)]
    async fn send_return_packet(
        &self,
        via_neighbor: NodeId,
        dst: NodeId,
        session_id: [u8; 16],
        traffic_class: TrafficClass,
        ciphertext: Vec<u8>,
        prefer_dg: bool,
        bucket: TrafficBucket,
    ) -> Result<()> {
        let (link, via) = self
            .inner
            .neighbors
            .lock()
            .await
            .get(&via_neighbor)
            .map(|entry| {
                (
                    entry.link.clone(),
                    SearchLink {
                        peer: via_neighbor,
                        generation: entry.link_id,
                    },
                )
            })
            .ok_or_else(|| anyhow!("return neighbor {via_neighbor} offline"))?;
        let next_hops = if via_neighbor == dst {
            Vec::new()
        } else if self.inner.discovery_pins.is_empty() {
            vec![dst]
        } else {
            self.inner
                .discovery_state
                .lock()
                .await
                .reverse(dst, via, Instant::now(), false)
                .unwrap_or_else(|| vec![dst])
        };
        if !self.relay_path_allowed(
            dst,
            std::iter::once(via_neighbor).chain(next_hops.iter().copied()),
        ) {
            bail!("introduced neighbor lacks return relay permission");
        }
        let frame = WireFrame::RelayPacket {
            packet_id: random_packet_id()?,
            src: self.node_id(),
            dst,
            hop_limit: 3,
            next_hops,
            session_id,
            traffic_class,
            ciphertext,
        };
        if bucket != TrafficBucket::OwnApp {
            return self
                .send_service(
                    &link,
                    &frame,
                    prefer_dg,
                    bucket,
                    ServiceAdmission::Background,
                )
                .await;
        }
        let wire_len = link.send_frame(&frame, prefer_dg).await?;
        self.record_bytes(bucket, 0, wire_len as u64).await;
        Ok(())
    }

    fn make_hello(&self, transit_channel: bool) -> Result<NeighborHello> {
        let mut nonce = [0u8; 16];
        SystemRandom::new()
            .fill(&mut nonce)
            .map_err(|_| anyhow!("rng failed"))?;
        let caps = Capabilities::new(
            Capabilities::PARTICIPANT
                | Capabilities::TLS_TCP
                | if self.quic_endpoint().is_some() {
                    Capabilities::QUIC_DATAGRAM
                } else {
                    0
                },
        );
        let roles = RoleFlags::PARTICIPANT_ONLY;
        Ok(NeighborHello::sign(
            &self.inner.identity,
            caps,
            roles,
            nonce,
            self.inner.clock.utc()?,
            transit_channel,
        )?)
    }

    async fn record_service(&self, event: ServiceEvent) {
        self.inner
            .ledger
            .lock()
            .await
            .record_service(event, self.inner.clock.accounting_time());
    }

    async fn take_service_credit(&self, class: ServiceAdmission, cost: u64) -> bool {
        let admitted = self
            .inner
            .service_budget
            .lock()
            .await
            .admit(Instant::now(), class, cost);
        if !admitted {
            self.record_service(ServiceEvent::BudgetDenied).await;
        }
        admitted
    }

    async fn send_service(
        &self,
        link: &NeighborLink,
        frame: &WireFrame,
        datagram: bool,
        bucket: TrafficBucket,
        class: ServiceAdmission,
    ) -> Result<()> {
        let economy = self.effective_policy().await.active_profile == ResourceProfile::Economy;
        if economy {
            // Reserve the largest encoded KNP length before hand-off. The transport
            // may add up to four bytes of reliable framing. IP, TLS and retransmits
            // are visible only at the separately observed interface.
            let cost = (frame.encode()?.len() + 4) as u64;
            if !self.take_service_credit(class, cost).await {
                return Err(ServiceCreditExhausted.into());
            }
            self.record_service(ServiceEvent::ControlTxReserved(cost))
                .await;
        }
        let wire =
            tokio::time::timeout(Duration::from_millis(250), link.send_frame(frame, datagram))
                .await??;
        self.record_bytes(bucket, 0, wire as u64).await;
        Ok(())
    }

    async fn record_bytes(&self, bucket: TrafficBucket, rx: u64, tx: u64) {
        let metered = self.inner.underlay.lock().await.is_cost_sensitive();
        self.inner.ledger.lock().await.record(
            bucket,
            rx,
            tx,
            metered,
            self.inner.clock.accounting_time(),
        );
    }

    pub async fn relay_audit_samples(&self) -> Vec<RelayAuditSample> {
        self.inner.relay_audit_samples.lock().await.clone()
    }

    pub async fn snapshot(&self) -> NodeSnapshot {
        let policy = self.inner.policy.lock().await.clone();
        let underlay = self.inner.underlay.lock().await.clone();
        let eff = self.effective_policy().await;
        let accounting = self.inner.ledger.lock().await.snapshot().clone();
        let scheduler = self.inner.scheduler.lock().await.stats().clone();
        let neighbors: Vec<String> = self
            .inner
            .neighbors
            .lock()
            .await
            .keys()
            .map(|id| id.to_hex())
            .collect();
        let active = self.inner.active_exit.lock().await.clone();
        let active_exit_first_hop = match &active {
            Some((_, path, generation)) if self.path_link_id(path).await == Some(*generation) => {
                path.first_hop().map(|id| id.to_hex())
            }
            _ => None,
        };
        let (rtt_stats, rtt_target) = {
            let router = self.inner.router.lock().await;
            match active {
                Some((exit_id, path, _)) => (
                    router.metrics_for(&path).and_then(|m| m.percentiles()),
                    Some(format!("E2E to exit {}", exit_id.short_hex())),
                ),
                None => (None, None),
            }
        };
        let route_history = self.inner.router.lock().await.history();
        let has_peers =
            !neighbors.is_empty() || !self.inner.static_contacts.lock().await.is_empty();
        let setting_conflicts = validate_settings(&policy, &underlay, has_peers);
        let mut connection_state = self.inner.connection_state.lock().await.clone();
        let pinned_exit = self.internet_client().map(|(pin, _)| pin);
        let selected_exit = if pinned_exit.is_some() {
            pinned_exit
        } else {
            self.inner
                .path_watch
                .lock()
                .await
                .as_ref()
                .map(|(pin, _, _)| *pin)
        };
        let path_live = if pinned_exit.is_some() {
            self.ip_exit_active().await
        } else {
            active_exit_first_hop.is_some()
                && matches!(connection_state, NodeConnectionState::Connected { .. })
        };
        let mut exit_connectivity = self.inner.exit_observation.lock().await.view(
            !neighbors.is_empty(),
            selected_exit,
            path_live,
            pinned_exit.is_some(),
            Instant::now(),
        );
        if let Some(selected) = selected_exit.filter(|_| path_live) {
            exit_connectivity.key_epoch = self
                .inner
                .e2e_sessions
                .lock()
                .await
                .get(&selected)
                .map(E2eSession::epoch);
        }
        let protection_mode = match self.inner.ip_link.as_ref() {
            Some(link) if link.internet_client_addresses().is_some() => {
                if !path_live {
                    connection_state = NodeConnectionState::ProtectedTrafficStopped {
                        reason: "no live authenticated route to the pinned exit".into(),
                    };
                }
                "System traffic assigned to an Internet exit tunnel; OS filtering depends on the platform adapter."
            }
            Some(link) if link.gateway => "Authorized gateway egress for a pinned participant.",
            Some(_) => "Direct access to assigned participant addresses.",
            None => "KNP sessions use E2E ChaCha20-Poly1305 + TLS 1.3. OS traffic protection is unverified.",
        };

        let expires = if let Some(exit) = selected_exit.filter(|_| !path_live) {
            self.inner
                .router
                .lock()
                .await
                .get_announcement(&exit)
                .map(|a| a.body.expires_at_secs)
        } else {
            None
        };
        NodeSnapshot {
            clock_status: self.inner.clock.status(path_live, expires),
            name: self.inner.name.clone(),
            node_id: self.node_id().to_hex(),
            roles: policy.roles,
            quic_addr: self.quic_endpoint().map(|addr| addr.to_string()),
            tls_tcp_addr: self.inner.tls_tcp_addr.to_string(),
            connection_state,
            protection_mode: protection_mode.into(),
            protection_scope: self.inner.protection_scope.clone(),
            exit_connectivity,
            active_profile: eff.active_profile,
            preferred_profile: policy.preferred_profile,
            low_latency_mode: policy.low_latency_mode,
            underlay,
            assist_allowed: eff.transit.allowed,
            assist_pause_reason: eff.transit.pause_reason,
            exit_allowed: eff.exit_allowed,
            neighbors,
            active_exit_rtt: rtt_stats,
            active_exit_first_hop,
            rtt_measurement_target: rtt_target,
            accounting,
            scheduler,
            route_history,
            setting_conflicts,
            relay_packets_forwarded: self.inner.relay_forwarded.load(Ordering::Relaxed),
            relay_packets_blocked_policy: self.inner.relay_blocked_policy.load(Ordering::Relaxed),
            exit_flows_opened: self.inner.exit_flows_opened.load(Ordering::Relaxed),
            exit_flows_denied_egress: self.inner.exit_flows_denied.load(Ordering::Relaxed),
        }
    }
}

fn local_message_bucket(msg: &E2eInnerMessage) -> TrafficBucket {
    match msg {
        E2eInnerMessage::ProbeReq { .. } | E2eInnerMessage::ProbeResp { .. } => {
            TrafficBucket::PathMaintenance
        }
        E2eInnerMessage::RekeyNotice { .. } => TrafficBucket::Overhead,
        // TCP setup and DNS proxy records are requested by an application, even
        // when they use the control queue for ordering or low latency.
        _ => TrafficBucket::OwnApp,
    }
}

fn wall_clock_jumped_forward(
    previous: (SystemTime, Instant),
    current: (SystemTime, Instant),
) -> bool {
    let active = current.1.saturating_duration_since(previous.1);
    current.0.duration_since(previous.0).is_ok_and(|wall| {
        wall.saturating_sub(active) >= Duration::from_secs(keystone_proto::MAX_CLOCK_SKEW_SECS)
    })
}

#[cfg(test)]
#[test]
fn announcement_refresh_distinguishes_forward_utc_steps_from_elapsed_time() {
    let mono = Instant::now();
    let utc = UNIX_EPOCH + Duration::from_secs(100_000);
    let elapsed = Duration::from_secs(300);
    let base = (utc, mono);
    assert!(!wall_clock_jumped_forward(
        base,
        (utc + elapsed, mono + elapsed)
    ));
    assert!(!wall_clock_jumped_forward(
        base,
        (utc - elapsed, mono + elapsed)
    ));
    assert!(wall_clock_jumped_forward(
        base,
        (utc + Duration::from_secs(35_712), mono + elapsed)
    ));
}

fn now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

fn random_packet_id() -> Result<[u8; 12]> {
    let mut id = [0u8; 12];
    SystemRandom::new()
        .fill(&mut id)
        .map_err(|_| anyhow!("rng failed"))?;
    Ok(id)
}

#[cfg(test)]
mod exit_flow_tests {
    use super::*;

    #[tokio::test]
    async fn cached_internet_route_rejects_expiry_and_signed_withdrawal_before_monitor() {
        let client_id = NodeIdentity::generate().unwrap();
        let exit_id = NodeIdentity::generate().unwrap();
        let target = exit_id.node_id();
        let addresses = vec!["10.77.0.1".parse().unwrap()];
        let (client_link, _client_queue) =
            IpLink::internet_client(target, addresses.clone()).unwrap();
        let (gateway_link, _gateway_queue) =
            IpLink::internet_gateway(client_id.node_id(), addresses).unwrap();
        let mut cfg = NodeConfig::test_participant("client");
        cfg.ip_link = Some(client_link);
        let client = KeystoneNode::start(client_id, cfg).await.unwrap();
        let mut cfg = NodeConfig::test_participant("exit");
        cfg.ip_link = Some(gateway_link);
        cfg.exit_testbed_allowlist = vec!["198.51.100.10:443".parse().unwrap()];
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary::default());
        let gateway = KeystoneNode::start(exit_id, cfg).await.unwrap();
        client
            .connect_neighbor(
                Some(target),
                None,
                Some(gateway.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
        client.prepare_ip_exit().await.unwrap();
        // Keep the selected route unchanged throughout. Only the authenticated
        // directory contents or wall time can affect the decision under test.
        let selection = client.inner.selection_gate.lock().await;
        assert!(client.ip_exit_active().await);
        let packet = [
            0x45, 0, 0, 28, 0, 0, 0, 0, 64, 17, 0, 0, 10, 77, 0, 1, 198, 51, 100, 10, 0xa8, 0x70,
            0x01, 0xbb, 0, 8, 0, 0,
        ];
        client.send_ip_packet(packet.to_vec()).await.unwrap();
        let mut body = gateway.build_signed_announcement().await.unwrap().body;
        body.exit_policy.as_mut().unwrap().allow_ipv4 = false;
        let withdrawn = NodeAnnouncement::sign(&gateway.inner.identity, body).unwrap();
        client.ingest_announcement(withdrawn).await.unwrap();
        assert!(!client.ip_exit_active().await);
        assert!(client.send_ip_packet(packet.to_vec()).await.is_err());
        let mut renewed = gateway.build_signed_announcement().await.unwrap().body;
        renewed.expires_at_secs = now_secs() + 2;
        let expires = renewed.expires_at_secs;
        client
            .ingest_announcement(NodeAnnouncement::sign(&gateway.inner.identity, renewed).unwrap())
            .await
            .unwrap();
        assert!(client.ip_exit_active().await);
        while now_secs() < expires {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        assert!(!client.ip_exit_active().await);
        assert!(client.send_ip_packet(packet.to_vec()).await.is_err());
        assert_eq!(
            client.snapshot().await.clock_status,
            ClockStatus::AnnouncementExpired
        );

        // A previously expired route must stay blocked if local UTC rolls back.
        client.inner.clock.set_test_time(Some(expires - 1));
        assert_eq!(
            client.snapshot().await.clock_status,
            ClockStatus::LocalTimeRollback
        );
        assert!(client.send_ip_packet(packet.to_vec()).await.is_err());
        client.inner.clock.set_test_time(None);
        assert!(!client.ip_exit_active().await);

        // Only signed evidence from the pinned exit can raise the clock hint.
        let mut future = gateway.build_signed_announcement().await.unwrap().body;
        future.issued_at_secs += 600;
        future.expires_at_secs += 600;
        let future = NodeAnnouncement::sign(&gateway.inner.identity, future).unwrap();
        let mut corrupt = future.clone();
        corrupt.signature[0] ^= 1;
        assert!(client.ingest_announcement(corrupt).await.is_err());
        assert_eq!(
            client.snapshot().await.clock_status,
            ClockStatus::AnnouncementExpired
        );
        assert!(client.ingest_announcement(future).await.is_err());
        assert_eq!(
            client.snapshot().await.clock_status,
            ClockStatus::PeerTimeMismatch
        );
        assert!(client.send_ip_packet(packet.to_vec()).await.is_err());
        client
            .ingest_announcement(gateway.build_signed_announcement().await.unwrap())
            .await
            .unwrap();
        assert_eq!(client.snapshot().await.clock_status, ClockStatus::Ok);
        client.send_ip_packet(packet.to_vec()).await.unwrap();
        drop(selection);
        client.shutdown().await;
        gateway.shutdown().await;
    }

    #[tokio::test(start_paused = true)]
    async fn tcp_receivers_allow_a_full_queue_to_drain_without_holding_the_flow_map() {
        let local = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("flow-drain"),
        )
        .await
        .unwrap();
        let peer = NodeIdentity::generate().unwrap().node_id();
        let id = local.new_exit_flow_id(peer).unwrap();
        let session = [1; 16];
        let key = (peer, session, id ^ 1);
        let (out, mut from_client) = mpsc::channel(1);
        let (stop, closed) = oneshot::channel();
        local.inner.exit_tcp_flows.lock().await.insert(
            key,
            ActiveExitFlow {
                tx_to_upstream: Some(out),
                next_rx: 0,
                _stop: stop,
            },
        );
        let (tx, mut received) = mpsc::channel(1);
        local
            .inner
            .client_tcp_flows
            .lock()
            .await
            .insert((peer, id), ClientTcpFlow { tx, next_rx: 0 });
        let record = |flow_id, seq| E2eInnerMessage::ExitTcpData {
            flow_id,
            seq,
            data: vec![seq as u8 + 1],
        };
        for seq in 0..3 {
            let upload = local.handle_e2e_inner(peer, peer, session, record(id ^ 1, seq));
            let download = local.handle_e2e_inner(peer, peer, session, record(id, seq));
            let started = tokio::time::Instant::now();
            tokio::pin!(upload, download);
            tokio::select! {
                biased;
                _ = &mut upload => panic!("upstream did not wait for capacity"),
                _ = &mut download => panic!("client did not wait for capacity"),
                _ = tokio::task::yield_now() => {}
            }
            assert_eq!(
                local.inner.exit_tcp_flows.try_lock().unwrap()[&key].next_rx,
                seq + 1
            );
            assert_eq!(
                local.inner.client_tcp_flows.try_lock().unwrap()[&(peer, id)].next_rx,
                seq + 1
            );
            assert_eq!(from_client.try_recv().unwrap(), vec![seq as u8 + 1]);
            assert_eq!(received.try_recv().unwrap().unwrap(), vec![seq as u8 + 1]);
            tokio::try_join!(upload, download).unwrap();
            assert!(started.elapsed() < Duration::from_millis(50));
        }
        let finish = E2eInnerMessage::ExitTcpFinish {
            flow_id: id,
            next_seq: 3,
        };
        local
            .handle_e2e_inner(peer, peer, session, finish)
            .await
            .unwrap();
        assert_eq!(received.recv().await, Some(Ok(Vec::new())));

        // A stalled consumer cannot block other frames on this neighbor indefinitely.
        let started = tokio::time::Instant::now();
        local
            .handle_e2e_inner(peer, peer, session, record(id ^ 1, 3))
            .await
            .unwrap();
        assert!(
            (Duration::from_millis(50)..=Duration::from_millis(55)).contains(&started.elapsed())
        );
        local
            .handle_e2e_inner(peer, peer, session, record(id ^ 1, 4))
            .await
            .unwrap();
        assert!(closed.await.is_err());
        assert_eq!(from_client.recv().await, Some(vec![4]));
        assert_eq!(from_client.recv().await, None);
        local.shutdown().await;
    }

    #[tokio::test]
    async fn reordered_records_and_truncated_finish_reset_tcp_in_both_directions() {
        let local = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("flow-test"),
        )
        .await
        .unwrap();
        let peer = NodeIdentity::generate().unwrap().node_id();
        let id = local.new_exit_flow_id(peer).unwrap();
        let remote_id = id ^ 1;
        let key = (peer, id);
        let remote_key = (peer, [1; 16], remote_id);
        let (out, mut from_client) = mpsc::channel(8);
        let (stop, closed) = oneshot::channel();
        local.inner.exit_tcp_flows.lock().await.insert(
            remote_key,
            ActiveExitFlow {
                tx_to_upstream: Some(out),
                next_rx: 0,
                _stop: stop,
            },
        );
        let (tx, mut received) = mpsc::channel(4);
        local
            .inner
            .client_tcp_flows
            .lock()
            .await
            .insert(key, ClientTcpFlow { tx, next_rx: 0 });
        let record = |flow_id, seq| E2eInnerMessage::ExitTcpData {
            flow_id,
            seq,
            data: vec![42],
        };
        local
            .handle_e2e_inner(peer, peer, [2; 16], record(remote_id, 0))
            .await
            .unwrap();
        assert!(matches!(
            from_client.try_recv(),
            Err(mpsc::error::TryRecvError::Empty)
        ));
        local
            .handle_e2e_inner(peer, peer, [1; 16], record(remote_id, 0))
            .await
            .unwrap();
        local
            .handle_e2e_inner(peer, peer, [1; 16], record(remote_id, 2))
            .await
            .unwrap();
        assert_eq!(from_client.recv().await, Some(vec![42]));
        assert_eq!(from_client.recv().await, None);
        assert!(closed.await.is_err());
        assert!(local.inner.client_tcp_flows.lock().await.contains_key(&key));
        local
            .handle_e2e_inner(peer, peer, [1; 16], record(id, 0))
            .await
            .unwrap();
        local
            .handle_e2e_inner(
                peer,
                peer,
                [1; 16],
                E2eInnerMessage::ExitTcpFinish {
                    flow_id: id,
                    next_seq: 2,
                },
            )
            .await
            .unwrap();
        assert_eq!(received.recv().await, Some(Ok(vec![42])));
        assert!(received.recv().await.unwrap().is_err());
        local.shutdown().await;
    }

    #[tokio::test]
    async fn a_late_udp_reply_cannot_open_an_upstream_socket() {
        let mut cfg = NodeConfig::test_participant("exit-with-expired-waiter");
        cfg.policy.roles = RoleFlags::EXIT_NODE;
        cfg.policy.exit_policy = Some(ExitPolicySummary::default());
        let local = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
            .await
            .unwrap();
        let peer = NodeIdentity::generate().unwrap().node_id();
        let other = NodeIdentity::generate().unwrap().node_id();
        let id = local.new_exit_flow_id(peer).unwrap();
        let reply = E2eInnerMessage::ExitUdpReply {
            flow_id: id,
            data: vec![9],
        };
        let (tx, rx) = oneshot::channel();
        local
            .inner
            .client_udp_waiters
            .lock()
            .await
            .insert((peer, id), tx);
        local
            .handle_e2e_inner(other, other, [1; 16], reply.clone())
            .await
            .unwrap();
        assert!(local
            .inner
            .client_udp_waiters
            .lock()
            .await
            .contains_key(&(peer, id)));
        local
            .handle_e2e_inner(peer, peer, [1; 16], reply.clone())
            .await
            .unwrap();
        assert_eq!(rx.await.unwrap(), vec![9]);
        local
            .handle_e2e_inner(peer, peer, [1; 16], reply)
            .await
            .unwrap();
        let snapshot = local.snapshot().await;
        assert_eq!(
            (
                snapshot.exit_flows_opened,
                snapshot.exit_flows_denied_egress
            ),
            (0, 0)
        );
        local.shutdown().await;
    }
}

#[cfg(test)]
mod neighbor_lifetime_tests {
    use super::*;

    #[tokio::test]
    async fn participant_passive_policy_tracks_device_limits_on_the_same_wifi() {
        let mut cfg = NodeConfig::test_participant("device limits");
        let mut wifi = UnderlayState::default();
        cfg.initial_underlay = wifi.clone();
        cfg.policy.preferred_profile = ResourceProfile::Normal;
        let node = KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg)
            .await
            .unwrap();
        let mut revision = node.inner.passive_revision.subscribe();
        for (saver, captive, changed) in [
            (true, false, true),
            (true, false, false),
            (false, true, false),
            (false, false, true),
            (false, true, true),
            (false, false, true),
        ] {
            wifi.os_power_saver = saver;
            wifi.captive_portal = captive;
            node.set_underlay_state(wifi.clone()).await;
            assert_eq!(revision.has_changed().unwrap(), changed);
            revision.borrow_and_update();
            let effective = node.effective_policy().await;
            assert_eq!(
                effective.active_profile == ResourceProfile::Economy,
                saver || captive
            );
            assert!(!effective.transit.allowed && !effective.exit_allowed);
        }
        node.shutdown().await;
    }

    #[tokio::test]
    async fn active_assigned_route_refreshes_before_its_measurement_expires() {
        use crate::ip_link::IpPair;
        let local = NodeIdentity::generate().unwrap();
        let other = NodeIdentity::generate().unwrap();
        let target = other.node_id();
        let mut a = NodeConfig::test_participant("idle assigned client");
        a.initial_underlay = UnderlayState::unknown(); // No background tick during this fixture.
        a.ip_link = Some(
            IpLink::new(
                target,
                vec![IpPair {
                    local: "192.0.2.1".parse().unwrap(),
                    remote: "192.0.2.2".parse().unwrap(),
                }],
            )
            .unwrap()
            .0,
        );
        let mut b = NodeConfig::test_participant("assigned peer");
        b.ip_link = Some(
            IpLink::new(
                local.node_id(),
                vec![IpPair {
                    local: "192.0.2.2".parse().unwrap(),
                    remote: "192.0.2.1".parse().unwrap(),
                }],
            )
            .unwrap()
            .0,
        );
        let client = KeystoneNode::start(local, a).await.unwrap();
        let peer = KeystoneNode::start(other, b).await.unwrap();
        client
            .connect_neighbor(
                Some(target),
                None,
                Some(peer.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
        client
            .ingest_announcement(peer.build_signed_announcement().await.unwrap())
            .await
            .unwrap();
        let path = PathCandidate::direct(target, TransportKind::TlsTcp);
        client.establish_e2e_session(target, &path).await.unwrap();

        let stale = client.inner.clock.measurement_ms().saturating_sub(100_000);
        let req = RouteRequirement::default();
        {
            let mut router = client.inner.router.lock().await;
            router.record_e2e_rtt(&path, 4.0, false, stale);
            assert!(router
                .select_path(
                    target,
                    &req,
                    now_secs(),
                    client.inner.clock.measurement_ms()
                )
                .is_none());
        }
        client.refresh_ip_path().await;
        {
            let mut router = client.inner.router.lock().await;
            assert!(router.metrics_for(&path).unwrap().last_success_ms() > stale);
            assert_eq!(
                router
                    .select_path(
                        target,
                        &req,
                        now_secs(),
                        client.inner.clock.measurement_ms()
                    )
                    .unwrap()
                    .primary,
                path
            );
        }

        client.shutdown().await;
        peer.shutdown().await;
    }

    #[tokio::test]
    async fn delayed_reader_cannot_advertise_or_measure_after_replacement() {
        let local = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("local"),
        )
        .await
        .unwrap();
        let other = KeystoneNode::start(
            NodeIdentity::generate().unwrap(),
            NodeConfig::test_participant("other"),
        )
        .await
        .unwrap();
        let peer = other.node_id();
        let path = PathCandidate::direct(peer, TransportKind::TlsTcp);
        local
            .connect_neighbor(
                Some(peer),
                None,
                Some(other.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
        let retired = local.path_link_id(&path).await.unwrap();
        local
            .connect_neighbor(
                Some(peer),
                None,
                Some(other.tls_tcp_addr()),
                SocketClass::Own,
            )
            .await
            .unwrap();
        let current = local.path_link_id(&path).await.unwrap();
        assert_ne!(retired, current);

        // Model a decoded, valid announcement and measurement racing with replacement.
        let announcement = other.build_signed_announcement().await.unwrap();
        let seq = announcement.body.seq_no;
        let frame = WireFrame::Announce {
            hop_limit: 0,
            announcement,
        };
        let size = frame.encode().unwrap().len();
        local
            .handle_neighbor_frame(peer, retired, frame.clone(), size)
            .await
            .unwrap();
        assert!(local
            .inner
            .router
            .lock()
            .await
            .get_announcement(&peer)
            .is_none_or(|a| a.body.seq_no < seq));
        assert!(local
            .record_path_measurement(&path, retired, Some((50.0, false)))
            .await
            .is_err());
        assert!(local
            .record_path_measurement(&path, retired, None)
            .await
            .is_err());
        local
            .handle_neighbor_frame(peer, current, frame, size)
            .await
            .unwrap();
        assert_eq!(
            local
                .inner
                .router
                .lock()
                .await
                .get_announcement(&peer)
                .unwrap()
                .body
                .seq_no,
            seq
        );

        local.establish_e2e_session(peer, &path).await.unwrap();
        local.probe_path(peer, &path).await.unwrap();
        other.shutdown().await;
        local.shutdown().await;
    }
}

#[cfg(test)]
#[path = "session_boundary_tests.rs"]
mod session_boundary_tests;
