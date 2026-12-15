use std::fs::File;
use std::net::{IpAddr, SocketAddr};
use std::os::fd::{AsRawFd, FromRawFd};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{ensure, Result};
use jni::objects::{GlobalRef, JByteArray, JObject, JString, JValue};
use jni::sys::{jint, jlong, jstring};
use jni::{JNIEnv, JavaVM};
use keystone_node::ip_link::{drive_linux_tun, IpLink, IpPair};
use keystone_node::{KeystoneNode, NodeConfig, ProtectionScope, Reachability};
use keystone_policy::{ResourceProfile, SocketClass, UnderlayState};
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_router::{PathCandidate, PathMetrics};
use tokio::net::TcpSocket;
use tokio::runtime::Runtime;
use tokio::sync::watch;
use tokio::task::JoinHandle;
use zeroize::Zeroizing;

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct Binding {
    generation: i64,
    ready: bool,
}

#[derive(Clone)]
struct Screen {
    status: &'static str,
    details: String,
}

// The Activity asks for details every 1.5 s while visible. The service polls
// status even with the screen off. Keep checking the authenticated path then,
// but avoid walking the router, copying its history and building JSON for it.
const DETAILS_WINDOW: Duration = Duration::from_secs(4);

struct ScreenCache {
    value: Screen,
    details_until: std::time::Instant,
}

impl ScreenCache {
    fn new(status: &'static str, now: std::time::Instant) -> Self {
        Self {
            value: Screen {
                status,
                details: String::new(),
            },
            details_until: now + DETAILS_WINDOW,
        }
    }

    fn needs_details(&self, now: std::time::Instant) -> bool {
        now < self.details_until
    }

    fn read(&mut self, details: bool, now: std::time::Instant) -> Screen {
        if !details {
            return Screen {
                status: self.value.status,
                details: String::new(),
            };
        }
        // After a pause, never export counters from a previous display
        // interval, even if the worker has not run its next tick yet.
        if !self.needs_details(now) {
            self.value.details.clear();
        }
        self.details_until = now + DETAILS_WINDOW;
        self.value.clone()
    }
}

struct Client {
    runtime: Runtime,
    node: KeystoneNode,
    tasks: [JoinHandle<()>; 4],
    screen: Arc<Mutex<ScreenCache>>,
    binding: watch::Sender<Binding>,
    policy: watch::Sender<UnderlayState>,
    internet: bool,
}

// Lifecycle entry points run on the service worker. No Java-visible native pointer.
static CLIENT: Mutex<Option<Client>> = Mutex::new(None);

// One foreground participant at a time. An Android Always-on start takes
// precedence over either kind of foreground participation.
struct Local {
    runtime: Runtime,
    host: Foreground,
}

enum Foreground {
    Lan(keystone_node::node::nearby::Nearby),
    VpnPeer {
        node: KeystoneNode,
        pin: NodeId,
        dial: Option<JoinHandle<Result<()>>>,
    },
}

impl Local {
    fn neighbors(&mut self) -> Result<usize> {
        match &mut self.host {
            Foreground::Lan(lan) => self.runtime.block_on(lan.neighbors()),
            Foreground::VpnPeer { node, pin, dial } => {
                if dial.as_ref().is_some_and(|task| !task.is_finished()) {
                    return Ok(0);
                }
                if let Some(task) = dial.take() {
                    self.runtime.block_on(task)??;
                }
                ensure!(self.runtime.block_on(node.has_neighbor(*pin)), "peer lost");
                Ok(1)
            }
        }
    }
}

static LOCAL: Mutex<Option<Local>> = Mutex::new(None);

fn leave(slot: &mut Option<Local>) {
    if let Some(local) = slot.take() {
        local.runtime.block_on(async {
            match local.host {
                Foreground::Lan(lan) => lan.shutdown().await,
                Foreground::VpnPeer { node, dial, .. } => {
                    if let Some(task) = dial {
                        task.abort();
                        let _ = task.await;
                    }
                    node.shutdown().await;
                }
            }
        });
        local.runtime.shutdown_timeout(Duration::from_secs(1));
    }
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_joinLocal(
    mut env: JNIEnv,
    _: JObject,
    seed: JByteArray,
    network: JString,
) -> jint {
    let result = (|| -> Result<()> {
        let address: String = env.get_string(&network)?.into();
        let id = identity(&env, seed)?;
        let mut slot = LOCAL.lock().unwrap();
        ensure!(
            slot.is_none() && CLIENT.lock().unwrap().is_none(),
            "already started"
        );
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()?;
        let host = runtime.block_on(keystone_node::node::nearby::Nearby::start(id, &address))?;
        *slot = Some(Local {
            runtime,
            host: Foreground::Lan(host),
        });
        Ok(())
    })();
    if result.is_ok() {
        0
    } else {
        -1
    }
}

// Match VpnProfile before using an address on an Android network. Link-local
// endpoints require interface scope which these portable profiles lack.
fn usable_address(ip: IpAddr) -> bool {
    if ip.is_loopback() || ip.is_unspecified() || ip.is_multicast() {
        return false;
    }
    match ip {
        IpAddr::V4(v4) => !v4.is_broadcast() && !v4.is_link_local(),
        IpAddr::V6(v6) => !v6.is_unicast_link_local() && v6.to_ipv4_mapped().is_none(),
    }
}

fn usable_contact(addr: SocketAddr) -> bool {
    addr.port() != 0
        && usable_address(addr.ip())
        && !matches!(addr, SocketAddr::V6(v6) if v6.scope_id() != 0)
}

// One attempt on the Android-selected VPN. No discovery, alternate sockets,
// TUN, IP forwarding or reconnect. Rust keeps ownership of the socket.
#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_joinVpnPeer(
    mut env: JNIEnv,
    _: JObject,
    seed: JByteArray,
    pin: JString,
    endpoint: JString,
    session: JObject,
) -> jint {
    let result = (|| -> Result<()> {
        let id = identity(&env, seed)?;
        let pin: String = env.get_string(&pin)?.into();
        let pin = NodeId::from_hex(&pin)?;
        let endpoint: String = env.get_string(&endpoint)?.into();
        let endpoint: SocketAddr = endpoint.parse()?;
        ensure!(
            pin != id.node_id() && usable_contact(endpoint),
            "invalid peer"
        );
        let vm = env.get_java_vm()?;
        let session = env.new_global_ref(session)?;
        let mut slot = LOCAL.lock().unwrap();
        ensure!(
            slot.is_none() && CLIENT.lock().unwrap().is_none(),
            "already started"
        );
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()?;
        let mut cfg = NodeConfig::test_participant("Android");
        cfg.initial_underlay = UnderlayState::unknown();
        cfg.router.max_neighbors = 1;
        let node = runtime.block_on(KeystoneNode::start(id, cfg))?;
        let peer = node.clone();
        let dial = runtime.spawn(async move {
            let socket = if endpoint.is_ipv4() {
                TcpSocket::new_v4()?
            } else {
                TcpSocket::new_v6()?
            };
            {
                let mut env = vm.attach_current_thread()?;
                let bound = env.call_method(
                    session.as_obj(),
                    "bindVpnSocket",
                    "(I)Z",
                    &[JValue::Int(socket.as_raw_fd())],
                );
                if env.exception_check()? {
                    env.exception_clear()?;
                }
                ensure!(bound?.z()?, "VPN binding failed");
            }
            tokio::time::timeout(Duration::from_secs(12), async {
                let stream = socket.connect(endpoint).await?;
                peer.connect_neighbor_tls_stream(pin, stream, endpoint, SocketClass::Own)
                    .await?;
                Ok::<_, anyhow::Error>(())
            })
            .await?
        });
        *slot = Some(Local {
            runtime,
            host: Foreground::VpnPeer {
                node,
                pin,
                dial: Some(dial),
            },
        });
        Ok(())
    })();
    if result.is_ok() {
        0
    } else {
        -1
    }
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_localNeighbors(_: JNIEnv, _: JObject) -> jint {
    LOCAL
        .lock()
        .unwrap()
        .as_mut()
        .and_then(|local| local.neighbors().ok())
        .map_or(-1, |count| count as jint)
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_leaveLocal(_: JNIEnv, _: JObject) {
    leave(&mut LOCAL.lock().unwrap());
}

fn identity(env: &JNIEnv, bytes: JByteArray) -> Result<NodeIdentity> {
    ensure!(env.get_array_length(&bytes)? == 32, "invalid seed");
    let seed = Zeroizing::new(env.convert_byte_array(bytes)?);
    Ok(NodeIdentity::from_seed(seed.as_slice().try_into()?)?)
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_identity(
    env: JNIEnv,
    _: JObject,
    seed: JByteArray,
) -> jstring {
    identity(&env, seed)
        .ok()
        .and_then(|id| env.new_string(id.node_id().to_hex()).ok())
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_invitation(
    mut env: JNIEnv,
    _: JObject,
    bytes: JByteArray,
    expected: JString,
) -> jstring {
    let parse = |env: &mut JNIEnv| -> Result<String> {
        ensure!(
            env.get_array_length(&bytes)? as usize
                <= keystone_node::invitation::MAX_INVITATION_BYTES
        );
        let pin: String = env.get_string(&expected)?.into();
        let contact = keystone_node::invitation::verify_invitation(
            &env.convert_byte_array(&bytes)?,
            NodeId::from_hex(&pin)?,
            SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs(),
        )?;
        let addr = contact
            .tls_tcp_addr
            .ok_or_else(|| anyhow::anyhow!("TLS endpoint required"))?;
        ensure!(usable_contact(addr), "unusable TLS endpoint");
        Ok(addr.to_string())
    };
    parse(&mut env)
        .ok()
        .and_then(|endpoint| env.new_string(endpoint).ok())
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[derive(serde::Deserialize)]
struct Contact {
    pin: String,
    endpoint: SocketAddr,
}

#[derive(serde::Deserialize)]
struct Profile {
    target: String,
    first_hop: String,
    endpoint: SocketAddr,
    internet: bool,
    assigned: Vec<IpAddr>,
    #[serde(default)]
    backups: Vec<Contact>,
    #[serde(default)]
    mode: String,
}

struct ProtectedTransport {
    vm: JavaVM,
    service: GlobalRef,
}

impl ProtectedTransport {
    fn protect(&self, socket: &TcpSocket, generation: i64, contact_index: usize) -> Result<()> {
        let mut env = self.vm.attach_current_thread()?;
        let result = env.call_method(
            self.service.as_obj(),
            "protectTransport",
            "(IJI)Z",
            &[
                JValue::Int(socket.as_raw_fd()),
                JValue::Long(generation),
                JValue::Int(contact_index as jint),
            ],
        );
        // A platform exception fails this particular dial; do not leave it pending on
        // a JVM thread attached to the long-lived Rust runtime.
        if env.exception_check()? {
            env.exception_clear()?;
        }
        ensure!(result?.z()?, "no protected Android network socket");
        Ok(())
    }
    fn event(&self, generation: i64, stage: &'static str) {
        let Ok(mut env) = self.vm.attach_current_thread() else {
            return;
        };
        let Ok(name) = env.new_string(stage) else {
            return;
        };
        let _ = env.call_method(
            self.service.as_obj(),
            "pathEvent",
            "(JLjava/lang/String;)V",
            &[JValue::Long(generation), JValue::Object(name.as_ref())],
        );
        let _ = env.exception_clear();
    }
}

// A cost-only update does not retire the own socket. Its separate policy
// watch is processed even when the generation and pinned endpoint are stable.
async fn changed_binding(receiver: &mut watch::Receiver<Binding>, active: Binding) -> bool {
    loop {
        if *receiver.borrow_and_update() != active {
            return true;
        }
        if receiver.changed().await.is_err() {
            return false;
        }
    }
}

#[derive(Default)]
struct ExitHealth {
    inactive_checks: u8,
}

#[derive(Debug, PartialEq, Eq)]
enum ExitAction {
    Wait,
    Repair,
    NextContact,
}

impl ExitHealth {
    fn observe(&mut self, active: bool, has_alternative: bool) -> ExitAction {
        if active {
            self.inactive_checks = 0;
            return ExitAction::Wait;
        }
        if !has_alternative {
            return ExitAction::Repair;
        }
        // A live TLS neighbor can lose its onward route. Allow the node's
        // maintenance loop two more 3 s intervals to recover the pinned exit.
        // Do not block this timer on another discovery through the same hop.
        self.inactive_checks = self.inactive_checks.saturating_add(1);
        if self.inactive_checks >= 3 {
            ExitAction::NextContact
        } else {
            ExitAction::Wait
        }
    }
}

// A billing change can leave the authenticated peer socket in place. Rebase
// the deadline on the last completed probe, even across repeated changes.
async fn wait_for_peer_probe(interval: &mut watch::Receiver<u64>) -> bool {
    let start = tokio::time::Instant::now();
    loop {
        let seconds = *interval.borrow_and_update();
        tokio::select! {
            biased;
            changed = interval.changed() => if changed.is_err() { return false; },
            _ = tokio::time::sleep_until(start + Duration::from_secs(seconds)) => return true,
        }
    }
}

fn participant_config(mode: &str) -> Result<NodeConfig> {
    let mut cfg = NodeConfig::test_participant("Android");
    match mode {
        "" | "Normal" => {}
        "Economy" => cfg.policy.preferred_profile = ResourceProfile::Economy,
        "Low Latency" => cfg.policy.low_latency_mode = true,
        _ => anyhow::bail!("unknown profile mode"),
    }
    cfg.router.low_latency_mode = cfg.policy.low_latency_mode;
    cfg.initial_underlay = UnderlayState::unknown();
    Ok(cfg)
}

// Low Latency shares the Normal resource profile. Only show it while
// the link actually permits that profile, even when the preference persists.
fn active_mode(profile: ResourceProfile, low_latency: bool) -> &'static str {
    match profile {
        ResourceProfile::Economy => "Economy",
        ResourceProfile::Normal if low_latency => "Low Latency",
        ResourceProfile::Normal => "Normal",
        ResourceProfile::MaxAssist => "MaxAssist",
    }
}

fn start(
    fd: File,
    id: NodeIdentity,
    profile: Profile,
    ledger: String,
    transport: ProtectedTransport,
) -> Result<Client> {
    let target = NodeId::from_hex(&profile.target)?;
    let first_hop = NodeId::from_hex(&profile.first_hop)?;
    let device = id.node_id();
    ensure!(
        target != device && first_hop != device,
        "remote identity required"
    );
    let endpoint = profile.endpoint;
    ensure!(usable_contact(endpoint), "unusable TLS endpoint");
    let internet = profile.internet;
    ensure!(profile.backups.len() <= 3, "too many backup contacts");
    let mut contacts = vec![(first_hop, endpoint)];
    for backup in &profile.backups {
        let pin = NodeId::from_hex(&backup.pin)?;
        ensure!(pin != device, "remote identity required");
        let addr = backup.endpoint;
        ensure!(
            internet || pin == target,
            "personal routes require the selected peer"
        );
        ensure!(usable_contact(addr), "unusable backup endpoint");
        ensure!(!contacts.contains(&(pin, addr)), "duplicate contact");
        contacts.push((pin, addr));
    }
    let (link, inbound) = if internet {
        ensure!(
            profile.assigned.iter().copied().all(usable_address),
            "invalid tunnel address"
        );
        ensure!(
            contacts
                .iter()
                .all(|(_, endpoint)| !profile.assigned.contains(&endpoint.ip())),
            "underlay overlaps tunnel"
        );
        IpLink::internet_client(target, profile.assigned)?
    } else {
        ensure!(
            target == first_hop,
            "personal peer must be the configured contact"
        );
        let pairs = vec![
            IpPair {
                local: "192.0.2.1".parse()?,
                remote: "192.0.2.2".parse()?,
            },
            IpPair {
                local: "2001:db8:1::1".parse()?,
                remote: "2001:db8:1::2".parse()?,
            },
        ];
        ensure!(
            pairs.iter().all(|p| contacts
                .iter()
                .all(|(_, ep)| ep.ip() != p.remote && ep.ip() != p.local)),
            "underlay overlaps tunnel"
        );
        IpLink::new(target, pairs)?
    };
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()?;
    let mut cfg = participant_config(&profile.mode)?;
    cfg.ip_link = Some(link);
    if internet {
        cfg.protection_scope = ProtectionScope::AndroidSystem;
    }
    cfg.ledger_path = Some(ledger.into());
    let node = runtime.block_on(KeystoneNode::start(id, cfg))?;
    let recovering = if internet {
        "Recovering · internet traffic blocked"
    } else {
        "Recovering"
    };
    let status = Arc::new(Mutex::new(recovering));
    let pump_node = node.clone();
    let pump = runtime.spawn(async move {
        let _ = drive_linux_tun(pump_node, fd, inbound).await;
    });
    let metrics = Arc::new(Mutex::new(PathMetrics::default()));
    let observed = metrics.clone();
    let (binding, mut changes) = watch::channel(Binding::default());
    let (policy, mut policy_changes) = watch::channel(UnderlayState::unknown());
    let (interval, mut probe_period) = watch::channel(
        runtime
            .block_on(node.effective_policy())
            .probe_interval_secs,
    );
    let policy_node = node.clone();
    let apply_policy = runtime.spawn(async move {
        while policy_changes.changed().await.is_ok() {
            let state = policy_changes.borrow_and_update().clone();
            policy_node.set_underlay_state(state).await;
            let seconds = policy_node.effective_policy().await.probe_interval_secs;
            if *interval.borrow() != seconds {
                interval.send_replace(seconds);
            }
        }
    });
    let worker = node.clone();
    let path_status = status.clone();
    let connect = runtime.spawn(async move {
        let mut backoff = 2;
        let mut next_dial = tokio::time::Instant::now();
        let mut contact_index = 0;
        loop {
            let opened = *changes.borrow_and_update();
            if !opened.ready {
                if !changed_binding(&mut changes, opened).await {
                    return;
                }
                backoff = 2;
                continue;
            }

            // Flapping OS callbacks can cancel an attempt immediately, but
            // opening sockets has a fixed shared rate cap across generations.
            tokio::select! {
                biased;
                open = changed_binding(&mut changes, opened) => {
                    if !open { return; }
                    continue;
                }
                _ = tokio::time::sleep_until(next_dial) => {},
            }
            next_dial = tokio::time::Instant::now() + Duration::from_secs(2);
            // Every stage is cancellable on a binding change, even if a stale
            // socket is still connecting or waiting for the old peer to reply.
            let (first_hop, endpoint) = contacts[contact_index];
            let mut failed_stage = "socket-create-failed";
            transport.event(opened.generation, "dial");
            let dial = async {
                let sock = if endpoint.is_ipv4() {
                    TcpSocket::new_v4()?
                } else {
                    TcpSocket::new_v6()?
                };
                failed_stage = "protect-or-bind-failed";
                transport.protect(&sock, opened.generation, contact_index)?;
                failed_stage = "tcp-connect-failed";
                let stream = sock.connect(endpoint).await?;
                failed_stage = "neighbor-verification-failed";
                let (_, kind) = worker
                    .connect_neighbor_tls_stream(first_hop, stream, endpoint, SocketClass::Own)
                    .await?;
                failed_stage = "endpoint-verification-failed";
                if internet {
                    worker.prepare_ip_exit().await?;
                    return Ok::<_, anyhow::Error>(None);
                }
                let path = PathCandidate::direct(target, kind);
                worker.establish_e2e_session(target, &path).await?;
                ensure!(
                    worker.has_ip_session(target).await,
                    "peer lacks the raw IP capability"
                );
                let ms = worker.probe_path(target, &path).await?;
                observed.lock().unwrap().record_rtt(ms, false, 0);
                Ok(Some(path))
            };
            let result = tokio::select! {
                biased;
                open = changed_binding(&mut changes, opened) => {
                    if !open { return; }
                    None
                }
                result = tokio::time::timeout(Duration::from_secs(8), dial) => Some(result)
            };
            match result {
                Some(Ok(Ok(path))) => {
                    backoff = 2;
                    transport.event(opened.generation, "authenticated");
                    *path_status.lock().unwrap() = if internet {
                        "Authenticated internet exit"
                    } else {
                        "Authenticated peer route"
                    };
                    let mut exit_health = ExitHealth::default();
                    loop {
                        let health = async {
                            if let Some(path) = path.as_ref() {
                                if !wait_for_peer_probe(&mut probe_period).await {
                                    return false;
                                }
                                match worker.probe_path(target, path).await {
                                    Ok(ms) => observed.lock().unwrap().record_rtt(ms, false, 0),
                                    Err(_) => {
                                        observed.lock().unwrap().record_failure(0);
                                        return false;
                                    }
                                }
                            } else {
                                tokio::time::sleep(Duration::from_secs(3)).await;
                                if !worker.has_neighbor(first_hop).await {
                                    return false;
                                }
                                let active = worker.ip_exit_active().await;
                                match exit_health.observe(active, contacts.len() > 1) {
                                    ExitAction::Wait => {}
                                    ExitAction::Repair => {
                                        let _ = worker.prepare_ip_exit().await;
                                    }
                                    ExitAction::NextContact => return false,
                                }
                            }
                            true
                        };
                        tokio::select! {
                            biased;
                            open = changed_binding(&mut changes, opened) => {
                                if !open { return; }
                                transport.event(opened.generation, "retired-for-network-change");
                                break;
                            }
                            healthy = health => if !healthy {
                                transport.event(opened.generation, "authenticated-path-lost");
                                break;
                            }
                        }
                    }
                }
                Some(_) => transport.event(opened.generation, failed_stage),
                None => transport.event(opened.generation, "dial-cancelled-by-network-change"),
            }
            *path_status.lock().unwrap() = recovering;
            worker.disconnect_neighbor(first_hop).await;
            if *changes.borrow() != opened {
                // Moving to a new radio invalidates the socket. Retry this
                // authorized contact first, including a working backup.
                // A failed dial on the new radio resumes ordinary rotation.
                backoff = 2;
                continue;
            }
            contact_index = (contact_index + 1) % contacts.len();
            let retry_delay = if contact_index == 0 { backoff } else { 2 };
            transport.event(opened.generation, "retry-backoff");
            let woke = tokio::select! {
                open = changed_binding(&mut changes, opened) => {
                    if !open { return; }
                    true
                }
                _ = tokio::time::sleep(Duration::from_secs(retry_delay)) => false,
            };
            if woke {
                backoff = 2;
            } else if contact_index == 0 {
                backoff = (backoff * 2).min(120);
            }
        }
    });

    // Android's service/Activity threads read cached presentation state only.
    // They never wait for the Tokio scheduler, a path lock, or a disk reservation.
    let screen = Arc::new(Mutex::new(ScreenCache::new(
        recovering,
        std::time::Instant::now(),
    )));
    let presentation = screen.clone();
    let presentation_node = node.clone();
    let update_screen = runtime.spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(1));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            tick.tick().await;
            let mut shown = *status.lock().unwrap();
            let collect = presentation
                .lock()
                .unwrap()
                .needs_details(std::time::Instant::now());
            let snapshot = if collect {
                Some(presentation_node.snapshot().await)
            } else {
                None
            };
            if internet
                && shown == "Authenticated internet exit"
                && !presentation_node.ip_exit_active().await
            {
                shown = recovering;
            }
            let Some(snapshot) = snapshot else {
                let mut screen = presentation.lock().unwrap();
                screen.value.status = shown;
                screen.value.details.clear();
                continue;
            };
            let ledger = snapshot.accounting;
            let path_metric = if internet {
                snapshot.active_exit_rtt
            } else {
                metrics.lock().unwrap().percentiles()
            };
            let exit = snapshot.exit_connectivity;
            let (observed, last) = match exit.external {
                Reachability::Observed {
                    last_success_unix_ms,
                } => (true, Some(last_success_unix_ms)),
                Reachability::Unconfirmed {
                    last_success_unix_ms,
                    ..
                } => (false, last_success_unix_ms),
            };
            let age = last.and_then(|last| {
                let wall_ms = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .ok()?
                    .as_millis();
                wall_ms.checked_sub(last.into()).map(|delta| delta / 1000)
            });
            // A deliberately small export surface. Never serialize NodeSnapshot or a
            // diagnostic string from a peer into the shareable part of this record.
            let rtt = path_metric.map(|p| {
                serde_json::json!({
                    "count": p.count, "p50_ms": p.p50_ms, "p95_ms": p.p95_ms,
                    "p99_ms": p.p99_ms, "jitter_ms": p.jitter_ms,
                })
            });
            let details = serde_json::json!({
                "metrics": {
                    "schema": 1,
                    "profile": format!("{:?}", snapshot.active_profile),
                    "underlay": format!("{:?}", snapshot.underlay.link_type),
                    "metered": snapshot.underlay.metered,
                    "clock_status": snapshot.clock_status,
                    "internet_profile": internet,
                    "neighbor_reachable": exit.network_reachable,
                    "exit_verified": internet && exit.identity_verified,
                    "external_reply": internet && observed,
                    "rtt": rtt,
                    "own_bytes": ledger.daily_own_app.total(),
                    "transit_bytes": ledger.daily_transit.total(),
                    "overhead_bytes": ledger.daily_overhead.total(),
                    "route_check_bytes": ledger.daily_path_maintenance.total(),
                },
                "active_mode": active_mode(snapshot.active_profile, snapshot.low_latency_mode),
                "mode_limited": snapshot.active_profile != snapshot.preferred_profile,
                "reply_age_s": age,
                "last_change": exit.last_change.map(|event| event.kind),
            })
            .to_string();
            presentation.lock().unwrap().value = Screen {
                status: shown,
                details,
            };
        }
    });
    Ok(Client {
        runtime,
        node,
        tasks: [pump, connect, apply_policy, update_screen],
        screen,
        binding,
        policy,
        internet,
    })
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_start(
    mut env: JNIEnv,
    _: JObject,
    tun_fd: jint,
    seed: JByteArray,
    profile: JString,
    ledger: JString,
    service: JObject,
) -> jint {
    if tun_fd < 0 {
        return -1;
    }
    // SAFETY: Android transfers exactly one ParcelFileDescriptor via detachFd().
    let tun = unsafe { File::from_raw_fd(tun_fd) };
    let result = (|| -> Result<()> {
        let profile = serde_json::from_slice::<Profile>(env.get_string(&profile)?.to_bytes())?;
        let ledger: String = env.get_string(&ledger)?.into();
        let transport = ProtectedTransport {
            vm: env.get_java_vm()?,
            service: env.new_global_ref(service)?,
        };
        let mut local = LOCAL.lock().unwrap();
        leave(&mut local);
        ensure!(CLIENT.lock().unwrap().is_none(), "already started");
        let client = start(tun, identity(&env, seed)?, profile, ledger, transport)?;
        let mut slot = CLIENT.lock().unwrap();
        ensure!(slot.is_none(), "already started");
        *slot = Some(client);
        Ok(())
    })();
    if result.is_ok() {
        0
    } else {
        -1
    }
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_underlay(
    mut env: JNIEnv,
    _: JObject,
    json: JString,
    generation: jlong,
) {
    let Ok(value) = env.get_string(&json) else {
        return;
    };
    let Ok(state) = serde_json::from_slice::<UnderlayState>(value.to_bytes()) else {
        return;
    };
    if let Some(client) = CLIENT.lock().unwrap().as_ref() {
        let next = Binding {
            generation,
            ready: !state.interface_id.is_empty(),
        };
        client.binding.send_if_modified(|previous| {
            if next == *previous {
                return false;
            }
            *previous = next;
            true
        });
        client.policy.send_replace(state);
    }
}

// All four tasks must stay alive for cached verification and counters to be current.
// Only the packet pump stopping implies that the retained internet TUN blocks traffic.
fn current_screen(
    tasks: &[JoinHandle<()>; 4],
    cache: &Mutex<ScreenCache>,
    internet: bool,
    details: bool,
) -> Screen {
    let status = if tasks[0].is_finished() {
        if internet {
            "Tunnel unavailable · internet traffic blocked"
        } else {
            "Interface stopped"
        }
    } else if tasks[1..].iter().any(JoinHandle::is_finished) {
        "Session status unavailable"
    } else if let Ok(mut screen) = cache.lock() {
        return screen.read(details, std::time::Instant::now());
    } else {
        "Session status unavailable"
    };
    Screen {
        status,
        details: String::new(),
    }
}

impl Client {
    fn current_screen(&self, details: bool) -> Screen {
        current_screen(&self.tasks, &self.screen, self.internet, details)
    }
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_status(env: JNIEnv, _: JObject) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot
        .as_ref()
        .map_or("Stopped", |c| c.current_screen(false).status);
    env.new_string(value)
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_details(env: JNIEnv, _: JObject) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot
        .as_ref()
        .map_or_else(String::new, |c| c.current_screen(true).details);
    env.new_string(value)
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_stop(_: JNIEnv, _: JObject) {
    let client = CLIENT.lock().unwrap().take();
    if let Some(client) = client {
        client.runtime.block_on(async {
            for task in client.tasks {
                task.abort();
                let _ = task.await;
            }
            client.node.shutdown().await;
        });
        client.runtime.shutdown_timeout(Duration::from_secs(1));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::{timeout, Instant};

    #[test]
    fn portable_addresses_must_identify_unscoped_unicast_destinations() {
        for text in [
            "127.0.0.2",
            "::1",
            "0.0.0.0",
            "::",
            "255.255.255.255",
            "224.0.0.1",
            "ff02::1",
            "169.254.31.9",
            "fe80::3",
            "febf::a",
            "::ffff:10.0.2.2",
        ] {
            let ip = text.parse().unwrap();
            assert!(!usable_address(ip), "{text}");
            assert!(!usable_contact(SocketAddr::new(ip, 443)), "{text}");
        }
        for text in ["10.0.2.2", "192.0.2.3", "fd01::5", "2001:db8::1"] {
            let ip = text.parse().unwrap();
            assert!(usable_address(ip), "{text}");
            assert!(usable_contact(SocketAddr::new(ip, 443)), "{text}");
            assert!(!usable_contact(SocketAddr::new(ip, 0)), "{text}");
        }
        assert!(!usable_contact("[fd01::5%7]:443".parse().unwrap()));
    }

    #[test]
    fn notification_reads_do_not_extend_the_activity_refresh_window() {
        let start = std::time::Instant::now();
        let mut cached = ScreenCache::new("Authenticated internet exit", start);
        cached.value.details = "old metrics".to_owned();
        for second in 0..=3600 {
            let now = start + Duration::from_secs(second);
            assert_eq!(cached.needs_details(now), second < 4);
            if second % 2 == 0 {
                let notification = cached.read(false, now);
                assert_eq!(notification.status, "Authenticated internet exit");
                assert!(notification.details.is_empty());
            }
        }
        let resume = start + Duration::from_secs(3601);
        assert!(cached.read(true, resume).details.is_empty());
        assert!(cached.read(true, resume).details.is_empty());
        cached.value.details = "fresh metrics".to_owned();
        for frame in 1..=100 {
            let now = resume + Duration::from_millis(1500 * frame);
            assert!(cached.needs_details(now));
            assert_eq!(cached.read(true, now).details, "fresh metrics");
        }
        let expired = resume + Duration::from_secs(150) + DETAILS_WINDOW;
        assert!(!cached.needs_details(expired));
        assert!(cached.read(true, expired).details.is_empty());
    }

    #[tokio::test]
    async fn stopped_tasks_cannot_keep_a_verified_screen_or_export_stale_metrics() {
        let cached = Mutex::new(ScreenCache::new(
            "Authenticated internet exit",
            std::time::Instant::now(),
        ));
        cached.lock().unwrap().value.details = "previous metrics".to_owned();
        for index in 0..4 {
            let mut tasks = std::array::from_fn(|_| tokio::spawn(std::future::pending::<()>()));
            let live = current_screen(&tasks, &cached, true, true);
            assert_eq!(live.status, "Authenticated internet exit");
            assert_eq!(live.details, "previous metrics");
            tasks[index].abort();
            assert!((&mut tasks[index]).await.unwrap_err().is_cancelled());
            for internet in [true, false] {
                let expected = match (index, internet) {
                    (0, true) => "Tunnel unavailable · internet traffic blocked",
                    (0, false) => "Interface stopped",
                    _ => "Session status unavailable",
                };
                let inactive = current_screen(&tasks, &cached, internet, true);
                assert_eq!(inactive.status, expected);
                assert!(inactive.details.is_empty());
            }
            for task in tasks {
                task.abort();
            }
        }
    }

    #[test]
    fn modes_follow_actual_policy_and_restore_after_cost_changes() {
        for (requested, interval) in [("Normal", 20), ("Low Latency", 10), ("Economy", 120)] {
            let config = participant_config(requested).unwrap();
            let check = |link: &UnderlayState, expected, seconds| {
                let effective = config.policy.evaluate(link, 0, 0);
                assert_eq!(
                    active_mode(effective.active_profile, config.policy.low_latency_mode),
                    expected
                );
                assert_eq!(effective.probe_interval_secs, seconds);
                assert!(!effective.exit_allowed && !effective.transit.allowed);
            };
            check(&config.initial_underlay, "Economy", 120);
            check(&UnderlayState::default(), requested, interval);
            for link in [
                UnderlayState::cellular_metered(),
                UnderlayState {
                    metered: true,
                    ..Default::default()
                },
                UnderlayState {
                    roaming: true,
                    ..Default::default()
                },
                UnderlayState {
                    os_data_saver: true,
                    ..Default::default()
                },
                UnderlayState {
                    captive_portal: true,
                    ..Default::default()
                },
            ] {
                check(&link, "Economy", 120);
            }
            check(&UnderlayState::default(), requested, interval);
        }
        assert!(participant_config("MaxAssist").is_err());
    }

    #[test]
    fn a_live_neighbor_without_a_route_retires_only_after_three_inactive_checks() {
        let mut health = ExitHealth::default();
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(true, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::NextContact);
    }

    #[test]
    fn an_only_contact_keeps_its_socket_during_extended_route_loss() {
        let mut health = ExitHealth::default();
        for _ in 0..300 {
            assert_eq!(health.observe(false, false), ExitAction::Repair);
        }
        assert_eq!(health.observe(true, false), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
    }

    #[tokio::test(start_paused = true)]
    async fn policy_stop_cancels_the_pending_probe() {
        let (tx, mut rx) = watch::channel(10);
        drop(tx);
        assert!(!wait_for_peer_probe(&mut rx).await);
    }

    #[tokio::test(start_paused = true)]
    async fn cost_change_defers_pending_probe_without_resetting_its_origin() {
        let (tx, mut rx) = watch::channel(10);
        let start = Instant::now();
        let pending = wait_for_peer_probe(&mut rx);
        tokio::pin!(pending);
        assert!(timeout(Duration::from_secs(5), &mut pending).await.is_err());
        tx.send_replace(120);
        assert!(pending.await);
        assert_eq!(start.elapsed(), Duration::from_secs(120));
    }

    #[tokio::test(start_paused = true)]
    async fn unmetered_recovery_restores_normal_or_low_latency_without_catch_up_burst() {
        for (seconds, elapsed) in [(20, 20), (10, 15)] {
            let (tx, mut rx) = watch::channel(120);
            let start = Instant::now();
            {
                let pending = wait_for_peer_probe(&mut rx);
                tokio::pin!(pending);
                assert!(timeout(Duration::from_secs(15), &mut pending)
                    .await
                    .is_err());
                tx.send_replace(seconds);
                assert!(pending.await);
                assert_eq!(start.elapsed(), Duration::from_secs(elapsed));
            }
            assert!(wait_for_peer_probe(&mut rx).await);
            assert_eq!(start.elapsed(), Duration::from_secs(elapsed + seconds));
        }
    }

    #[tokio::test]
    async fn handover_cancels_even_if_the_change_arrived_before_the_old_dial_polled() {
        let wifi = Binding {
            generation: 1,
            ready: true,
        };
        let mobile = Binding {
            generation: 2,
            ready: true,
        };
        let (source, mut observer) = watch::channel(wifi);
        source.send_replace(mobile);
        assert!(changed_binding(&mut observer, wifi).await);
        assert!(tokio::time::timeout(
            Duration::from_millis(15),
            changed_binding(&mut observer, mobile)
        )
        .await
        .is_err());
        source.send_replace(Binding {
            generation: 3,
            ready: false,
        });
        assert!(changed_binding(&mut observer, mobile).await);
    }
}
