//! Synchronous C ABI with length-delimited buffers and process-local handles.
use std::collections::BTreeMap;
use std::ptr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, RwLock};

use keystone_node::ip_link::IP_LINK_MTU;
use keystone_node::node::nearby::Nearby;
use keystone_policy::UnderlayState;

use super::{ip, start_participant, KeystoneHandle};

const MAX_HANDLES: usize = 16;
const MAX_NAME: usize = 128;
const MAX_UNDERLAY: usize = 4096;
const INVALID: i32 = -1;
const CLOSED: i32 = -3;
const SMALL_BUFFER: i32 = -5;
const INVALID_CONTEXT: i32 = -6;

// Both modes share the admission limit and close barrier. A nearby host never
// exposes the policy, snapshot or IP entry points of a general node.
enum Session {
    Node(KeystoneHandle),
    Local {
        rt: tokio::runtime::Runtime,
        host: Nearby,
    },
}

struct Entry {
    handle: RwLock<Option<Session>>,
    interrupt: Option<tokio::sync::watch::Sender<bool>>,
    closing: AtomicBool,
}

struct Registry {
    last: u64,
    // Empty slots reserve capacity while a constructor is running.
    slots: BTreeMap<u64, Option<Arc<Entry>>>,
}

static REGISTRY: Mutex<Registry> = Mutex::new(Registry {
    last: 0,
    slots: BTreeMap::new(),
});

// block_on and runtime destruction need live thread-local state and cannot
// nest in an entered runtime. In particular, a C atexit callback can run
// after the native thread has already destroyed its Tokio thread-local.
fn on_native_thread() -> bool {
    tokio::runtime::Handle::try_current().is_err_and(|e| e.is_missing_context())
}

fn register(create: impl FnOnce() -> Option<Session>) -> u64 {
    if !on_native_thread() {
        return 0;
    }
    let id = {
        let mut registry = REGISTRY.lock().unwrap();
        if registry.slots.len() >= MAX_HANDLES {
            return 0;
        }
        let Some(id) = registry.last.checked_add(1) else {
            return 0;
        };
        registry.last = id;
        registry.slots.insert(id, None);
        id
    };
    let handle = create();
    let mut registry = REGISTRY.lock().unwrap();
    let Some(handle) = handle else {
        registry.slots.remove(&id);
        return 0;
    };
    registry.slots.insert(
        id,
        Some(Arc::new(Entry {
            interrupt: match &handle {
                Session::Node(h) => h.packets.as_ref().map(|io| io.stop.clone()),
                Session::Local { .. } => None,
            },
            handle: RwLock::new(Some(handle)),
            closing: AtomicBool::new(false),
        })),
    );
    id
}

fn lookup(id: u64) -> Option<Arc<Entry>> {
    REGISTRY.lock().unwrap().slots.get(&id)?.clone()
}

fn with_session(id: u64, call: impl FnOnce(&Session) -> i32) -> i32 {
    if !on_native_thread() {
        return INVALID_CONTEXT;
    }
    let Some(entry) = lookup(id) else {
        return CLOSED;
    };
    // Closing flips admission before interrupting I/O. Recheck after the read
    // lock as a caller can be descheduled between lookup and acquiring it.
    if entry.closing.load(Ordering::Acquire) {
        return CLOSED;
    }
    let active = entry.handle.read().unwrap();
    if entry.closing.load(Ordering::Acquire) {
        return CLOSED;
    }
    active.as_ref().map_or(CLOSED, call)
}

fn with_handle(id: u64, call: impl FnOnce(&KeystoneHandle) -> i32) -> i32 {
    with_session(id, |session| match session {
        Session::Node(h) => call(h),
        Session::Local { .. } => INVALID,
    })
}

/// Start a foreground LAN participant on one selected private IPv4 subnet.
///
/// # Safety
/// Supply initialized, readable, immutable regions during the call. The caller
/// must obtain permission to announce this device's public identity on the LAN.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_nearby_start(
    seed: *const u8,
    seed_len: usize,
    address: *const u8,
    address_len: usize,
) -> u64 {
    if seed_len != 32 {
        return 0;
    }
    let (Some(seed), Some(address)) = (unsafe { ip::input(seed, seed_len, 32) }, unsafe {
        ip::input(address, address_len, 18)
    }) else {
        return 0;
    };
    let Ok(address) = std::str::from_utf8(address) else {
        return 0;
    };
    register(|| {
        let identity = ip::identity(seed)?;
        let rt = super::runtime().ok()?;
        let host = rt.block_on(Nearby::start(identity, address)).ok()?;
        Some(Session::Local { rt, host })
    })
}

/// Count authenticated local neighbors. Zero is a live standalone host.
#[no_mangle]
pub extern "C" fn ks_v2_nearby_neighbors(id: u64) -> i32 {
    with_session(id, |session| match session {
        Session::Local { rt, host } => rt
            .block_on(host.neighbors())
            .ok()
            .and_then(|n| i32::try_from(n).ok())
            .unwrap_or(-4),
        Session::Node(_) => INVALID,
    })
}

/// Start a participant with an explicitly sized, printable UTF-8 name.
///
/// # Safety
/// Supply one initialized, readable, immutable region for this call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_node_start(name: *const u8, len: usize) -> u64 {
    let Some(bytes) = (unsafe { ip::input(name, len, MAX_NAME) }) else {
        return 0;
    };
    let Ok(name) = std::str::from_utf8(bytes) else {
        return 0;
    };
    if name.chars().any(char::is_control) {
        return 0;
    }
    register(|| start_participant(name).map(Session::Node))
}

/// Apply one bounded UTF-8 JSON document.
///
/// # Safety
/// Supply one initialized, readable, immutable region for this call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_set_underlay_json(id: u64, json: *const u8, len: usize) -> i32 {
    let Some(bytes) = (unsafe { ip::input(json, len, MAX_UNDERLAY) }) else {
        return INVALID;
    };
    let Ok(text) = std::str::from_utf8(bytes) else {
        return INVALID;
    };
    let Ok(state) = serde_json::from_str::<UnderlayState>(text) else {
        return INVALID;
    };
    with_handle(id, |h| {
        h.rt.block_on(h.node.set_underlay_state(state));
        0
    })
}

unsafe fn write_bytes(bytes: &[u8], output: *mut u8, capacity: usize) -> i32 {
    let Ok(len) = i32::try_from(bytes.len()) else {
        return INVALID;
    };
    if output.is_null() || capacity < bytes.len() {
        return SMALL_BUFFER;
    }
    unsafe { ptr::copy_nonoverlapping(bytes.as_ptr(), output, bytes.len()) };
    len
}

/// Copy the current snapshot into caller-owned storage as UTF-8 without a terminator.
///
/// # Safety
/// Non-null output must be writable and exclusive for capacity bytes during the call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_get_status_json(id: u64, output: *mut u8, capacity: usize) -> i32 {
    with_handle(id, |h| {
        let Ok(json) = serde_json::to_vec(&h.rt.block_on(h.node.snapshot())) else {
            return INVALID;
        };
        unsafe { write_bytes(&json, output, capacity) }
    })
}

/// Copy the 64 ASCII hex digits of the public node ID into caller-owned storage.
///
/// # Safety
/// Supply readable seed and separate writable output regions for this call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_ip_id(
    seed: *const u8,
    len: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if len != 32 {
        return INVALID;
    }
    let Some(seed) = (unsafe { ip::input(seed, len, 32) }) else {
        return INVALID;
    };
    let Some(identity) = ip::identity(seed) else {
        return INVALID;
    };
    unsafe { write_bytes(identity.node_id().to_hex().as_bytes(), output, capacity) }
}

/// Establish a pinned IP session. Zero means rejection.
///
/// # Safety
/// Supply initialized, readable, immutable regions during the call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_ip_connect(
    seed: *const u8,
    seed_len: usize,
    config: *const u8,
    config_len: usize,
) -> u64 {
    if seed_len != 32 {
        return 0;
    }
    let (Some(seed), Some(config)) = (unsafe { ip::input(seed, seed_len, 32) }, unsafe {
        ip::input(config, config_len, 1024)
    }) else {
        return 0;
    };
    register(|| ip::connect(seed, config).map(Session::Node))
}

/// Send one complete IP packet.
///
/// # Safety
/// Supply one initialized, readable, immutable region during the call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_ip_send(id: u64, packet: *const u8, len: usize) -> i32 {
    let Some(bytes) = (unsafe { ip::input(packet, len, IP_LINK_MTU) }) else {
        return INVALID;
    };
    with_handle(id, |h| ip::send(h, bytes))
}

/// Read one complete IP packet into caller-owned storage.
///
/// # Safety
/// Non-null output must be writable and exclusive for capacity bytes during the call.
#[no_mangle]
pub unsafe extern "C" fn ks_v2_ip_read(id: u64, output: *mut u8, capacity: usize) -> i32 {
    with_handle(id, |h| unsafe { ip::read(h, output, capacity) })
}

/// Wake current and future packet I/O.
#[no_mangle]
pub extern "C" fn ks_v2_ip_interrupt(id: u64) -> i32 {
    with_handle(id, |h| {
        ip::interrupt(h);
        0
    })
}

/// Claim close, reject new calls, wake I/O and drain admitted operations before shutdown.
#[no_mangle]
pub extern "C" fn ks_v2_node_stop(id: u64) -> i32 {
    if !on_native_thread() {
        return INVALID_CONTEXT;
    }
    let Some(entry) = lookup(id) else {
        return CLOSED;
    };
    if entry.closing.swap(true, Ordering::AcqRel) {
        return CLOSED;
    }
    if let Some(stop) = &entry.interrupt {
        stop.send_replace(true);
    }
    // Taking ownership here also destroys the runtime before the slot can
    // be reused, even if a preempted foreign caller still holds Entry.
    let handle = entry.handle.write().unwrap().take().unwrap();
    // Drop the runtime before releasing capacity in the shared registry.
    match handle {
        Session::Node(h) => h.rt.block_on(h.node.shutdown()),
        Session::Local { rt, host } => rt.block_on(host.shutdown()),
    }
    REGISTRY.lock().unwrap().slots.remove(&id);
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use keystone_node::ip_link::{IpLink, IpPair};
    use keystone_node::{KeystoneNode, NodeConfig};
    use keystone_proto::identity::NodeIdentity;
    use std::sync::mpsc;
    use std::time::Duration;

    #[test]
    fn local_mode_rejects_bad_inputs_and_other_handle_types() {
        let seed = [7; 33];
        let address = b"10.0.0.1/24";
        let start = |bytes: &[u8], len| unsafe {
            ks_v2_nearby_start(seed.as_ptr(), len, bytes.as_ptr(), bytes.len())
        };
        assert_eq!(start(address, 31), 0);
        assert_eq!(start(address, 33), 0);
        for bad in [&[][..], &[0xff], b"127.0.0.1/8", b"10.0.0.0/24", &[1; 19]] {
            assert_eq!(start(bad, 32), 0);
        }
        let plain = unsafe { ks_v2_node_start(b"test".as_ptr(), 4) };
        assert_ne!(plain, 0);
        assert_eq!(ks_v2_nearby_neighbors(plain), INVALID);
        assert_eq!(ks_v2_node_stop(plain), 0);
        assert_eq!(ks_v2_nearby_neighbors(plain), CLOSED);
    }

    #[test]
    fn bounded_buffers_and_caller_owned_outputs() {
        let start = |s: &[u8]| unsafe { ks_v2_node_start(s.as_ptr(), s.len()) };
        for s in [&[][..], &[0xff], b"a\0b", &[b'x'; MAX_NAME + 1]] {
            assert_eq!(start(s), 0);
        }
        let h = start(&[b'x'; MAX_NAME]);
        assert_ne!(h, 0);
        let state = serde_json::to_vec(&UnderlayState::cellular_metered()).unwrap();
        let mut largest = state.clone();
        largest.resize(MAX_UNDERLAY, b' ');
        unsafe {
            assert_eq!(
                ks_v2_set_underlay_json(h, largest.as_ptr(), largest.len()),
                0
            );
            largest.push(b' ');
            assert_eq!(
                ks_v2_set_underlay_json(h, largest.as_ptr(), largest.len()),
                INVALID
            );
            assert_eq!(ks_v2_set_underlay_json(h, [0xff].as_ptr(), 1), INVALID);
            assert_eq!(ks_v2_set_underlay_json(h, ptr::null(), 5), INVALID);
            let mut out = [0xa5; 8192];
            assert_eq!(ks_v2_get_status_json(h, out.as_mut_ptr(), 4), SMALL_BUFFER);
            assert_eq!(out, [0xa5; 8192]);
            let n = ks_v2_get_status_json(h, out.as_mut_ptr(), out.len());
            assert!(n > 0);
            let status = std::str::from_utf8(&out[..n as usize]).unwrap();
            assert!(status.contains("Cellular"));
            assert_eq!(out[n as usize], 0xa5);

            let seed = [7; 32];
            let public = ip::identity(&seed).unwrap().node_id().to_hex();
            let mut digits = [0xa5; 65];
            assert_eq!(
                ks_v2_ip_id(seed.as_ptr(), 31, digits.as_mut_ptr(), 64),
                INVALID
            );
            assert_eq!(
                ks_v2_ip_id(seed.as_ptr(), 32, digits.as_mut_ptr(), 63),
                SMALL_BUFFER
            );
            assert_eq!(digits, [0xa5; 65]);
            assert_eq!(ks_v2_ip_id(seed.as_ptr(), 32, digits.as_mut_ptr(), 64), 64);
            assert_eq!(&digits[..64], public.as_bytes());
            assert_eq!(digits[64], 0xa5);
            assert_eq!(ks_v2_ip_connect(seed.as_ptr(), 32, [0xff].as_ptr(), 1), 0);
        }
        let nested = super::super::runtime().unwrap();
        nested.block_on(async {
            let mut out = [0; 128];
            assert_eq!(
                unsafe { ks_v2_get_status_json(h, out.as_mut_ptr(), out.len()) },
                INVALID_CONTEXT
            );
            assert_eq!(start(b"nested"), 0);
            assert_eq!(ks_v2_node_stop(h), INVALID_CONTEXT);
        });
        assert_eq!(ks_v2_node_stop(h), 0);
        let replacement = start(b"replacement");
        assert_ne!(replacement, 0);
        assert_ne!(replacement, h);
        assert_eq!(ks_v2_ip_interrupt(h), CLOSED);
        assert_eq!(ks_v2_node_stop(h), CLOSED);
        assert_eq!(ks_v2_node_stop(replacement), 0);
    }

    #[test]
    fn close_drains_pinned_read_and_rejects_late_calls() {
        let rt = super::super::runtime().unwrap();
        let seed = [9; 32];
        let client_id = ip::identity(&seed).unwrap().node_id();
        let (link, _packets) = IpLink::new(
            client_id,
            vec![IpPair {
                local: "192.0.2.2".parse().unwrap(),
                remote: "192.0.2.1".parse().unwrap(),
            }],
        )
        .unwrap();
        let mut cfg = NodeConfig::test_participant("peer");
        cfg.ip_link = Some(link);
        let peer = rt
            .block_on(KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg))
            .unwrap();
        let config = serde_json::to_vec(&serde_json::json!({
            "peer_id": peer.node_id().to_hex(), "peer_tcp": peer.tls_tcp_addr(),
            "local_ip": "192.0.2.1", "remote_ip": "192.0.2.2"
        }))
        .unwrap();
        let h = unsafe { ks_v2_ip_connect(seed.as_ptr(), 32, config.as_ptr(), config.len()) };
        assert_ne!(h, 0);
        let (entered, ready) = mpsc::channel();
        let reader = std::thread::spawn(move || {
            with_handle(h, |node| {
                let mut out = [0; IP_LINK_MTU];
                entered.send(()).unwrap();
                unsafe { ip::read(node, out.as_mut_ptr(), out.len()) }
            })
        });
        ready.recv_timeout(Duration::from_secs(3)).unwrap();
        // Race a snapshot, two close attempts and a reader holding an operation guard.
        let snapshot = std::thread::spawn(move || {
            let mut out = [0; 8192];
            unsafe { ks_v2_get_status_json(h, out.as_mut_ptr(), out.len()) }
        });
        let closer = std::thread::spawn(move || ks_v2_node_stop(h));
        let one = ks_v2_node_stop(h);
        let two = closer.join().unwrap();
        assert!(matches!((one, two), (0, CLOSED) | (CLOSED, 0)));
        assert_eq!(reader.join().unwrap(), CLOSED);
        let n = snapshot.join().unwrap();
        assert!(n > 0 || n == CLOSED);
        let mut out = [0; IP_LINK_MTU];
        unsafe {
            assert_eq!(ks_v2_ip_read(h, out.as_mut_ptr(), out.len()), CLOSED);
            assert_eq!(ks_v2_ip_send(h, out.as_ptr(), out.len()), CLOSED);
        }
        rt.block_on(peer.shutdown());
    }
}
