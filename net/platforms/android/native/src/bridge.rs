//! Android JNI entry points and Linux file descriptor ownership.

use super::*;
use std::fs::File;
use std::os::fd::{AsRawFd, BorrowedFd};
use std::sync::Arc;
use std::time::UNIX_EPOCH;

use anyhow::ensure;
use jni::objects::{GlobalRef, JByteArray, JObject, JString, JValue};
use jni::sys::{jint, jlong, jstring};
use jni::{JNIEnv, JavaVM};
use keystone_node::ip_link::{drive_linux_tun, IpLink, IpPair};
use keystone_node::{KeystoneNode, ProtectionScope, Reachability};
use keystone_policy::SocketClass;
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_router::{PathCandidate, PathMetrics};
use tokio::net::TcpSocket;
use tokio::runtime::Runtime;
use zeroize::Zeroizing;

struct Client {
    runtime: Runtime,
    node: KeystoneNode,
    tasks: [JoinHandle<()>; 4],
    screen: Arc<Mutex<ScreenCache>>,
    binding: watch::Sender<Binding>,
    policy: watch::Sender<PolicyUpdate>,
    resume: watch::Sender<()>,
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
        use keystone_node::node::nearby::Nearby;
        let host = if let Some((subnet, interface)) = address.split_once('@') {
            let vpn = interface.parse().map_err(anyhow::Error::msg)?;
            runtime.block_on(Nearby::start_vpn(id, subnet, vpn))?
        } else {
            runtime.block_on(Nearby::start(id, &address))?
        };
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
    mode: SessionMode,
}

// Coalesce radio and preference updates together. A later battery or
// connectivity callback must not undo the latest choice for this session.
#[derive(Clone, serde::Deserialize)]
struct PolicyUpdate {
    #[serde(flatten)]
    underlay: UnderlayState,
    session_mode: Option<SessionMode>,
    interactive: Option<bool>,
}

// Only a real return from a non-interactive state may interrupt retry
// backoff. Keep it separate from the radio binding. A healthy transport
// must not be closed because the screen or power policy changed.
fn publish_policy(
    policy: &watch::Sender<PolicyUpdate>,
    resume: &watch::Sender<()>,
    update: PolicyUpdate,
) {
    let active = update.interactive;
    let previous = policy.send_replace(update);
    if previous.interactive == Some(false) && active == Some(true) {
        resume.send_replace(());
    }
}

async fn retry_delay(resume: &mut watch::Receiver<()>, seconds: u64) -> bool {
    tokio::select! {
        Ok(()) = resume.changed(), if seconds > 2 => true,
        _ = tokio::time::sleep(Duration::from_secs(seconds)) => false,
    }
}

#[tokio::test(start_paused = true)]
async fn only_a_new_wake_shortens_an_existing_long_retry() {
    use tokio::time::{sleep, Instant};

    let update = |interactive| PolicyUpdate {
        underlay: UnderlayState::unknown(),
        session_mode: None,
        interactive,
    };
    let (policy, _) = watch::channel(update(None));
    let (signal, mut events) = watch::channel(());
    let send = |state| publish_policy(&policy, &signal, update(state));
    send(Some(true));
    send(Some(false));
    assert!(!events.has_changed().unwrap());
    let start = Instant::now();
    let (woke, _) = tokio::join!(retry_delay(&mut events, 120), async {
        sleep(Duration::from_secs(15)).await;
        send(Some(false));
        let mut changed = update(Some(false));
        changed.session_mode = Some(SessionMode::Economy);
        changed.underlay.os_power_saver = true;
        publish_policy(&policy, &signal, changed);
        sleep(Duration::from_secs(10)).await;
        send(Some(true));
        send(Some(true));
    });
    assert!(woke);
    assert_eq!(start.elapsed(), Duration::from_secs(25));
    assert!(!events.has_changed().unwrap());
    assert!(!retry_delay(&mut events, 120).await);
    assert_eq!(start.elapsed(), Duration::from_secs(145));
}

#[tokio::test(start_paused = true)]
async fn a_wake_cannot_skip_the_dial_floor_or_shorten_a_later_outage() {
    use tokio::time::Instant;

    let (signal, mut events) = watch::channel(());
    let start = Instant::now();
    signal.send_replace(());
    assert!(!retry_delay(&mut events, 2).await);
    assert_eq!(start.elapsed(), Duration::from_secs(2));
    events.borrow_and_update();
    assert!(!retry_delay(&mut events, 32).await);
    assert_eq!(start.elapsed(), Duration::from_secs(34));
    drop(signal);
    assert!(!retry_delay(&mut events, 16).await);
    assert_eq!(start.elapsed(), Duration::from_secs(50));
}

async fn apply_session_policy(
    node: &KeystoneNode,
    applied: &mut SessionMode,
    update: PolicyUpdate,
) -> u64 {
    node.set_underlay_state(update.underlay).await;
    if let Some(mode) = update.session_mode.filter(|mode| mode != applied) {
        node.update_policy(|policy| mode.apply(policy)).await;
        *applied = mode;
    }
    node.effective_policy().await.probe_interval_secs
}

#[test]
fn policy_updates_bind_a_single_choice_to_the_same_observed_network() {
    let cost = UnderlayState::cellular_metered();
    let mut value = serde_json::to_value(&cost).unwrap();
    let previous: PolicyUpdate = serde_json::from_value(value.clone()).unwrap();
    assert_eq!(previous.session_mode, None);
    assert_eq!(previous.interactive, None);
    assert!(!previous.underlay.os_power_saver);
    value["interactive"] = "true".into();
    assert!(serde_json::from_value::<PolicyUpdate>(value.clone()).is_err());
    value["interactive"] = true.into();
    value["os_power_saver"] = true.into();
    assert!(
        serde_json::from_value::<PolicyUpdate>(value.clone())
            .unwrap()
            .underlay
            .os_power_saver
    );
    value["os_power_saver"] = false.into();
    for (label, mode) in [
        ("Economy", SessionMode::Economy),
        ("Normal", SessionMode::Normal),
        ("Low Latency", SessionMode::LowLatency),
    ] {
        value["session_mode"] = label.into();
        let update: PolicyUpdate = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(update.underlay, cost);
        assert_eq!(update.session_mode, Some(mode));
        assert_eq!(update.interactive, Some(true));
    }
    for invalid in [
        serde_json::json!("MaxAssist"),
        serde_json::json!("LowLatency"),
        serde_json::json!({"Normal": null}),
        serde_json::json!(1),
    ] {
        value["session_mode"] = invalid;
        assert!(serde_json::from_value::<PolicyUpdate>(value.clone()).is_err());
    }
}

// The minimum ARM test image contains only the Bionic runtime. Exercise a
// real node on loopback here and the Android TUN in the full emulator suite.
#[cfg(target_os = "linux")]
#[tokio::test]
async fn live_preferences_preserve_the_participant_and_follow_cost_recovery() {
    use SessionMode::{Economy, LowLatency, Normal};
    let mut applied = Normal;
    let node = KeystoneNode::start(
        NodeIdentity::generate().unwrap(),
        participant_config(applied),
    )
    .await
    .unwrap();
    let start = node.snapshot().await;
    for (session_mode, metered, os_power_saver, expected, seconds) in [
        (Some(LowLatency), false, false, "Low Latency", 10),
        (None, true, false, "Economy", 120),
        (Some(Normal), true, false, "Economy", 120),
        (Some(LowLatency), true, false, "Economy", 120),
        (None, false, true, "Economy", 120),
        (None, false, false, "Low Latency", 10),
        (Some(Economy), false, true, "Economy", 120),
        (None, false, false, "Economy", 120),
        (Some(Normal), false, true, "Economy", 120),
        (None, false, false, "Normal", 20),
    ] {
        let update = PolicyUpdate {
            underlay: UnderlayState {
                metered,
                os_power_saver,
                ..Default::default()
            },
            session_mode,
            interactive: Some(true),
        };
        assert_eq!(
            apply_session_policy(&node, &mut applied, update).await,
            seconds
        );
        let active = node.snapshot().await;
        assert_eq!(active.node_id, start.node_id);
        assert_eq!(active.tls_tcp_addr, start.tls_tcp_addr);
        assert_eq!(active.roles, start.roles);
        assert_eq!(active.underlay.metered, metered);
        assert_eq!(active.underlay.os_power_saver, os_power_saver);
        assert!(!active.assist_allowed && !active.exit_allowed);
        assert_eq!(
            active_mode(active.active_profile, active.low_latency_mode),
            expected
        );
    }
    node.shutdown().await;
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
    let mut applied = profile.mode;
    let mut cfg = participant_config(applied);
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
    let screen = Arc::new(Mutex::new(ScreenCache::new(recovering, SampleTime::now())));
    let pump_node = node.clone();
    let pump = runtime.spawn(async move {
        let _ = drive_linux_tun(pump_node, fd, inbound).await;
    });
    let metrics = Arc::new(Mutex::new(PathMetrics::default()));
    let observed = metrics.clone();
    let (binding, mut changes) = watch::channel(Binding::default());
    let (policy, mut policy_changes) = watch::channel(PolicyUpdate {
        underlay: UnderlayState::unknown(),
        session_mode: None,
        interactive: None,
    });
    let (resume, mut resumed) = watch::channel(());
    let (interval, mut probe_period) = watch::channel(
        runtime
            .block_on(node.effective_policy())
            .probe_interval_secs,
    );
    let policy_node = node.clone();
    let apply_policy = runtime.spawn(async move {
        while policy_changes.changed().await.is_ok() {
            let update = policy_changes.borrow_and_update().clone();
            let seconds = apply_session_policy(&policy_node, &mut applied, update).await;
            if *interval.borrow() != seconds {
                interval.send_replace(seconds);
            }
        }
    });
    let worker = node.clone();
    let path_status = screen.clone();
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
            // Discard wakes predating this attempt. A wake during the
            // dial itself still counts if the attempt subsequently fails.
            resumed.borrow_and_update();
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
                    path_status
                        .lock()
                        .unwrap()
                        .set_authenticated(opened, Some(contact_index));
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
            path_status.lock().unwrap().set_authenticated(opened, None);
            worker.disconnect_neighbor(first_hop).await;
            if *changes.borrow() != opened {
                // Moving to a new radio invalidates the socket. Retry this
                // authorized contact first, including a working backup.
                // A failed dial on the new radio resumes ordinary rotation.
                backoff = 2;
                continue;
            }
            contact_index = (contact_index + 1) % contacts.len();
            let delay = if contact_index == 0 { backoff } else { 2 };
            transport.event(opened.generation, "retry-backoff");
            let woke = tokio::select! {
                open = changed_binding(&mut changes, opened) => {
                    if !open { return; }
                    true
                }
                active = retry_delay(&mut resumed, delay) => {
                    if active {
                        transport.event(opened.generation, "retry-after-wake");
                    }
                    active
                }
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
    let presentation = screen.clone();
    let presentation_node = node.clone();
    let update_screen = runtime.spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(1));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            tick.tick().await;
            let started = SampleTime::now();
            let (path, collect) = {
                let cache = presentation.lock().unwrap();
                (cache.path, cache.needs_details(started.monotonic))
            };
            let snapshot = if collect {
                Some(presentation_node.snapshot().await)
            } else {
                None
            };
            let active = internet && presentation_node.ip_exit_active().await;
            let verified = path.authenticated_contact.is_some()
                && active
                && snapshot
                    .as_ref()
                    .is_none_or(|s| s.exit_connectivity.identity_verified);
            let shown = if verified {
                "Authenticated internet exit"
            } else if !internet && path.authenticated_contact.is_some() {
                "Authenticated peer route"
            } else if active {
                // An old node session may still be retiring on another radio.
                "Recovering"
            } else {
                recovering
            };
            let Some(snapshot) = snapshot else {
                presentation.lock().unwrap().publish(
                    path,
                    started,
                    Screen {
                        status: shown,
                        details: String::new(),
                    },
                );
                continue;
            };
            let ledger = snapshot.accounting;
            let path_metric = if path.authenticated_contact.is_none() {
                None
            } else if internet {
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
                    "neighbor_reachable": path.authenticated_contact.is_some() && exit.network_reachable,
                    "exit_verified": verified,
                    "external_reply": verified && observed,
                    "rtt": rtt,
                    "own_bytes": ledger.daily_own_app.total(),
                    "transit_bytes": ledger.daily_transit.total(),
                    "overhead_bytes": ledger.daily_overhead.total(),
                    "route_check_bytes": ledger.daily_path_maintenance.total(),
                },
                // Private screen field. Exclude even the index from the
                // exported diagnostics object above.
                "tls_contact": path.verified_contact(internet, verified),
                "session_state": shown,
                "active_mode": active_mode(snapshot.active_profile, snapshot.low_latency_mode),
                "requested_mode": active_mode(snapshot.preferred_profile, snapshot.low_latency_mode),
                "mode_limited": snapshot.active_profile != snapshot.preferred_profile,
                "economy_reason": economy_reason(&snapshot.underlay),
                "reply_age_s": age,
                "last_change": exit.last_change.map(|event| event.kind),
            })
            .to_string();
            presentation.lock().unwrap().publish(
                path,
                started,
                Screen {
                    status: shown,
                    details,
                },
            );
        }
    });
    Ok(Client {
        runtime,
        node,
        tasks: [pump, connect, apply_policy, update_screen],
        screen,
        binding,
        policy,
        resume,
        internet,
    })
}

fn pump_file(tun: BorrowedFd<'_>) -> std::io::Result<File> {
    tun.try_clone_to_owned().map(File::from)
}

#[cfg(test)]
#[test]
fn packet_pump_and_android_guard_have_independent_lifetimes() {
    use std::io::{Read, Write};
    use std::os::fd::AsFd;
    use std::os::unix::net::UnixStream;
    let (mut guard, mut android) = UnixStream::pair().unwrap();
    // Failure after the duplicate was made must leave the guard intact.
    drop(pump_file(guard.as_fd()).unwrap());
    android.write_all(b"ab").unwrap();
    let mut byte = [0];
    guard.read_exact(&mut byte).unwrap();
    assert_eq!(byte, *b"a");
    // Peer mode releases Android's copy immediately after start returns.
    let mut pump = pump_file(guard.as_fd()).unwrap();
    drop(guard);
    pump.read_exact(&mut byte).unwrap();
    assert_eq!(byte, *b"b");
    drop(pump);
    android.set_nonblocking(true).unwrap();
    assert_eq!(android.read(&mut byte).unwrap(), 0);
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
    let result = (|| -> Result<()> {
        // SAFETY: the service worker owns the ParcelFileDescriptor through
        // this call. Its close is serialized on that same worker.
        let tun = pump_file(unsafe { BorrowedFd::borrow_raw(tun_fd) })?;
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
    let Ok(update) = serde_json::from_slice::<PolicyUpdate>(value.to_bytes()) else {
        return;
    };
    if let Some(client) = CLIENT.lock().unwrap().as_ref() {
        let next = Binding {
            generation,
            ready: !update.underlay.interface_id.is_empty(),
        };
        if next.generation < client.binding.borrow().generation {
            return;
        }
        client.screen.lock().unwrap().bind(next);
        client.binding.send_if_modified(|previous| {
            if next == *previous {
                return false;
            }
            *previous = next;
            true
        });
        publish_policy(&client.policy, &client.resume, update);
    }
}

impl Client {
    fn current_screen(&self, generation: i64, details: bool) -> Screen {
        current_screen(
            &self.tasks,
            &self.screen,
            self.internet,
            generation,
            details,
        )
    }
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_status(
    env: JNIEnv,
    _: JObject,
    generation: jlong,
) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot
        .as_ref()
        .map_or("Stopped", |c| c.current_screen(generation, false).status);
    env.new_string(value)
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_details(
    env: JNIEnv,
    _: JObject,
    generation: jlong,
) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot
        .as_ref()
        .map_or_else(String::new, |c| c.current_screen(generation, true).details);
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

#[cfg(all(test, target_os = "linux"))]
mod mode_lab;
