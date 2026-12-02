use std::fmt::Write;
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
use keystone_node::{KeystoneNode, NodeConfig, PathEvent, ProtectionScope, Reachability};
use keystone_policy::{SocketClass, UnderlayState};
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

struct Screen {
    status: &'static str,
    details: String,
}

struct Client {
    runtime: Runtime,
    node: KeystoneNode,
    tasks: Vec<JoinHandle<()>>,
    screen: Arc<Mutex<Screen>>,
    binding: watch::Sender<Binding>,
    policy: watch::Sender<UnderlayState>,
    internet: bool,
}

// Lifecycle entry points run on the service worker. No Java-visible native pointer.
static CLIENT: Mutex<Option<Client>> = Mutex::new(None);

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
        Ok(contact
            .tls_tcp_addr
            .ok_or_else(|| anyhow::anyhow!("TLS endpoint required"))?
            .to_string())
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

fn start(
    fd: File,
    id: NodeIdentity,
    profile: Profile,
    ledger: String,
    transport: ProtectedTransport,
) -> Result<Client> {
    let target = NodeId::from_hex(&profile.target)?;
    let first_hop = NodeId::from_hex(&profile.first_hop)?;
    let endpoint = profile.endpoint;
    ensure!(
        endpoint.port() != 0 && !endpoint.ip().is_unspecified() && !endpoint.ip().is_multicast()
    );
    let internet = profile.internet;
    ensure!(profile.backups.len() <= 3, "too many backup contacts");
    let mut contacts = vec![(first_hop, endpoint)];
    for backup in &profile.backups {
        let pin = NodeId::from_hex(&backup.pin)?;
        let addr = backup.endpoint;
        ensure!(
            internet || pin == target,
            "personal routes require the selected peer"
        );
        ensure!(addr.port() != 0 && !addr.ip().is_unspecified() && !addr.ip().is_multicast());
        ensure!(!contacts.contains(&(pin, addr)), "duplicate contact");
        contacts.push((pin, addr));
    }
    let (link, inbound) = if internet {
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
    let mut cfg = NodeConfig::test_participant("Android");
    match profile.mode.as_str() {
        "" | "Normal" => {}
        "Economy" => cfg.policy.preferred_profile = keystone_policy::ResourceProfile::Economy,
        "Low Latency" => cfg.policy.low_latency_mode = true,
        _ => anyhow::bail!("unknown profile mode"),
    }
    cfg.router.low_latency_mode = cfg.policy.low_latency_mode;
    cfg.initial_underlay = UnderlayState::unknown();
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
    let policy_node = node.clone();
    let apply_policy = runtime.spawn(async move {
        while policy_changes.changed().await.is_ok() {
            let state = policy_changes.borrow_and_update().clone();
            policy_node.set_underlay_state(state).await;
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
                    loop {
                        let delay = if internet {
                            3
                        } else {
                            worker.effective_policy().await.probe_interval_secs
                        };
                        let health = async {
                            tokio::time::sleep(Duration::from_secs(delay)).await;
                            if let Some(path) = path.as_ref() {
                                match worker.probe_path(target, path).await {
                                    Ok(ms) => observed.lock().unwrap().record_rtt(ms, false, 0),
                                    Err(_) => {
                                        observed.lock().unwrap().record_failure(0);
                                        return false;
                                    }
                                }
                            } else if !worker.has_neighbor(first_hop).await {
                                return false;
                            } else if !worker.ip_exit_active().await {
                                let _ = worker.prepare_ip_exit().await;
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
            contact_index = (contact_index + 1) % contacts.len();
            // Try the remaining authenticated contacts before lengthening the retry delay.
            let retry_delay = if contact_index == 0 { backoff } else { 2 };
            if *changes.borrow() != opened {
                backoff = 2;
                continue;
            }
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
    let screen = Arc::new(Mutex::new(Screen {
        status: recovering,
        details: String::new(),
    }));
    let presentation = screen.clone();
    let presentation_node = node.clone();
    let update_screen = runtime.spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(1));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            tick.tick().await;
            let mut shown = *status.lock().unwrap();
            let snapshot = presentation_node.snapshot().await;
            if internet
                && shown == "Authenticated internet exit"
                && !presentation_node.ip_exit_active().await
            {
                shown = recovering;
            }
            let ledger = snapshot.accounting;
            let path_metric = if internet {
                snapshot.active_exit_rtt
            } else {
                metrics.lock().unwrap().percentiles()
            };
            let rtt = path_metric.map_or_else(
                || "waiting for authenticated path".to_owned(),
                |dist| format!("p50 {:.1} ms, p95 {:.1} ms ({} probes)", dist.p50_ms, dist.p95_ms, dist.count),
            );
            let mut details = format!(
                "{:?} · {:?} · {}\nAuthenticated {} RTT: {}\nToday, KNP bytes: own {}, transit {}, overhead {} (route checks {})\nRelay off · Exit operation off",
                snapshot.active_profile,
                snapshot.underlay.link_type,
                if snapshot.underlay.metered { "metered" } else { "unmetered" },
                if internet { "exit" } else { "peer" },
                rtt,
                ledger.daily_own_app.total(),
                ledger.daily_transit.total(),
                ledger.daily_overhead.total(),
                ledger.daily_path_maintenance.total(),
            );
            if internet {
                let exit = snapshot.exit_connectivity;
                let _ = write!(
                    details,
                    "\nKeystone: {} · Selected exit: {}",
                    if exit.network_reachable { "neighbor reachable" } else { "no reachable neighbor" },
                    if exit.identity_verified { "identity verified" } else { "awaiting verification" },
                );
                let last = match exit.external {
                    Reachability::Observed { last_success_unix_ms } => {
                        details.push_str("\nObserved external reply through the selected exit");
                        Some(last_success_unix_ms)
                    }
                    Reachability::Unconfirmed { reason, last_success_unix_ms } => {
                        let _ = write!(details, "\nExternal availability unconfirmed · {reason}");
                        last_success_unix_ms
                    }
                };
                if let Some(last) = last {
                    let wall_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
                    let _ = write!(details, "\nLast external reply: {} s ago", wall_ms.saturating_sub(last.into()) / 1000);
                }
                if let Some(event) = exit.last_change {
                    details.push_str(match event.kind {
                        PathEvent::RelayChanged => "\nLast change: relay switched, same exit",
                        PathEvent::ExitSessionReestablished => "\nLast change: exit session re-established",
                        PathEvent::ExitChanged => "\nLast change: a different exit was selected",
                    });
                }
            }
            *presentation.lock().unwrap() = Screen { status: shown, details };
        }
    });
    Ok(Client {
        runtime,
        node,
        tasks: vec![pump, connect, apply_policy, update_screen],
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

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_status(env: JNIEnv, _: JObject) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot.as_ref().map_or("Stopped", |c| {
        if c.tasks[0].is_finished() {
            if c.internet {
                "Tunnel unavailable · internet traffic blocked"
            } else {
                "Interface stopped"
            }
        } else {
            c.screen.lock().unwrap().status
        }
    });
    env.new_string(value)
        .map_or(std::ptr::null_mut(), |s| s.into_raw())
}

#[no_mangle]
pub extern "system" fn Java_org_keystone_net_Bridge_details(env: JNIEnv, _: JObject) -> jstring {
    let slot = CLIENT.lock().unwrap();
    let value = slot
        .as_ref()
        .map_or_else(String::new, |c| c.screen.lock().unwrap().details.clone());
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
