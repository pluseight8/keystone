use std::ffi::CString;
use std::net::{Ipv4Addr, Ipv6Addr, SocketAddr};
use std::os::raw::c_char;
use std::ptr;
use std::slice;
use std::time::Duration;

use keystone_node::ip_link::{IpLink, IpPair, IP_LINK_MTU};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::{SocketClass, UnderlayState};
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_router::PathCandidate;
use serde::Deserialize;
use tokio::sync::{mpsc, watch, Mutex};

use super::{runtime, KeystoneHandle};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    peer_id: String,
    peer_tcp: String,
    local_ip: Ipv4Addr,
    remote_ip: Ipv4Addr,
    local_ipv6: Option<Ipv6Addr>,
    remote_ipv6: Option<Ipv6Addr>,
}

impl Config {
    fn endpoint(&self) -> Option<SocketAddr> {
        // Never resolve names or interpret an interface zone on the caller's device.
        if self.peer_tcp.contains('%') {
            return None;
        }
        let addr = self.peer_tcp.parse::<SocketAddr>().ok()?;
        if addr.port() == 0 || addr.ip().is_unspecified() || addr.ip().is_multicast() {
            return None;
        }
        // Keep the bootstrap transport outside both assigned host pairs.
        let allowed = match addr {
            SocketAddr::V4(v4) => {
                let ip = *v4.ip();
                !ip.is_broadcast() && ip != self.local_ip && ip != self.remote_ip
            }
            SocketAddr::V6(v6) => {
                let ip = *v6.ip();
                !ip.is_unicast_link_local()
                    && ip.to_ipv4_mapped().is_none()
                    && Some(ip) != self.local_ipv6
                    && Some(ip) != self.remote_ipv6
            }
        };
        allowed.then_some(addr)
    }
}

pub(crate) struct Packets {
    from_peer: Mutex<mpsc::Receiver<Vec<u8>>>,
    send_gate: Mutex<()>,
    pub(super) stop: watch::Sender<bool>,
}

pub(super) fn identity(seed: &[u8]) -> Option<NodeIdentity> {
    NodeIdentity::from_seed(seed.try_into().ok()?).ok()
}

pub(super) unsafe fn input<'a>(p: *const u8, len: usize, max: usize) -> Option<&'a [u8]> {
    if p.is_null() || len == 0 || len > max {
        return None;
    }
    Some(unsafe { slice::from_raw_parts(p, len) })
}

/// Return the public node ID for a device's Keychain seed. Free with ks_string_free.
///
/// # Safety
/// Caller must supply a readable 32-byte seed for the duration of this call.
#[no_mangle]
pub unsafe extern "C" fn ks_ip_id(seed: *const u8, seed_len: usize) -> *mut c_char {
    unsafe { input(seed, seed_len, 32) }
        .and_then(identity)
        .and_then(|id| CString::new(id.node_id().to_hex()).ok())
        .map_or(ptr::null_mut(), CString::into_raw)
}

pub(super) fn connect(seed: &[u8], config: &[u8]) -> Option<KeystoneHandle> {
    let identity = identity(seed)?;
    let config: Config = serde_json::from_slice(config).ok()?;
    let peer = NodeId::from_hex(&config.peer_id).ok()?;
    let endpoint = config.endpoint()?;
    if peer == identity.node_id() {
        return None;
    }
    let mut pairs = vec![IpPair {
        local: config.local_ip.into(),
        remote: config.remote_ip.into(),
    }];
    match (config.local_ipv6, config.remote_ipv6) {
        (Some(local), Some(remote)) => pairs.push(IpPair {
            local: local.into(),
            remote: remote.into(),
        }),
        (None, None) => {}
        _ => return None,
    }
    let (link, from_peer) = IpLink::new(peer, pairs).ok()?;
    let mut cfg = NodeConfig::test_participant("embedded-ip-client");
    cfg.initial_underlay = UnderlayState::unknown();
    cfg.ip_link = Some(link);
    let rt = runtime().ok()?;
    let node = rt.block_on(KeystoneNode::start(identity, cfg)).ok()?;
    let ready = rt.block_on(async {
        tokio::time::timeout(Duration::from_secs(8), async {
            let (_, kind) = node
                .connect_neighbor(Some(peer), None, Some(endpoint), SocketClass::Own)
                .await
                .ok()?;
            let path = PathCandidate::direct(peer, kind);
            node.establish_e2e_session(peer, &path).await.ok()?;
            if !node.has_ip_session(peer).await {
                return None;
            }
            node.probe_path(peer, &path).await.ok()
        })
        .await
        .ok()
        .flatten()
        .is_some()
    });
    if !ready {
        rt.block_on(node.shutdown());
        return None;
    }
    let (stop, _) = watch::channel(false);
    Some(KeystoneHandle {
        node,
        rt,
        packets: Some(Packets {
            from_peer: Mutex::new(from_peer),
            send_gate: Mutex::new(()),
            stop,
        }),
    })
}

/// Start a participant after verifying the pinned peer, its negotiated IP capability
/// and an authenticated end-to-end probe. NULL indicates failure.
///
/// # Safety
/// Each pointer must be readable for its corresponding byte length during the call.
#[no_mangle]
pub unsafe extern "C" fn ks_ip_connect(
    seed: *const u8,
    seed_len: usize,
    config: *const u8,
    config_len: usize,
) -> *mut KeystoneHandle {
    let (Some(seed), Some(config)) = (unsafe { input(seed, seed_len, 32) }, unsafe {
        input(config, config_len, 1024)
    }) else {
        return ptr::null_mut();
    };
    connect(seed, config).map_or(ptr::null_mut(), |h| Box::into_raw(Box::new(h)))
}

/// Send a complete IP packet through the authenticated peer session.
///
/// # Safety
/// Handle is live. Input must remain readable for len bytes until return.
#[no_mangle]
pub unsafe extern "C" fn ks_ip_send(
    handle: *mut KeystoneHandle,
    packet: *const u8,
    len: usize,
) -> i32 {
    let (Some(h), Some(bytes)) = (unsafe { handle.as_ref() }, unsafe {
        input(packet, len, IP_LINK_MTU)
    }) else {
        return -1;
    };
    send(h, bytes)
}

pub(super) fn send(h: &KeystoneHandle, bytes: &[u8]) -> i32 {
    let Some(io) = &h.packets else {
        return -1;
    };
    let Ok(_writer) = io.send_gate.try_lock() else {
        return -2;
    };
    let mut stop = io.stop.subscribe();
    if *stop.borrow() {
        return -3;
    }
    h.rt.block_on(async {
        tokio::select! {
            biased;
            _ = stop.changed() => -3,
            res = tokio::time::timeout(Duration::from_secs(1), h.node.send_ip_packet(bytes.to_vec())) =>
                if matches!(res, Ok(Ok(()))) { 0 } else { -4 },
        }
    })
}

/// Receive a complete IP packet already validated for the configured peer and assignment.
///
/// # Safety
/// Handle is live. Output is writable for at least 1280 bytes while this call runs.
#[no_mangle]
pub unsafe extern "C" fn ks_ip_read(
    handle: *mut KeystoneHandle,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    let Some(h) = (unsafe { handle.as_ref() }) else {
        return -1;
    };
    unsafe { read(h, output, capacity) }
}

pub(super) unsafe fn read(h: &KeystoneHandle, output: *mut u8, capacity: usize) -> i32 {
    let Some(io) = &h.packets else {
        return -1;
    };
    if output.is_null() || capacity < IP_LINK_MTU {
        return -1;
    }
    let Ok(mut receiver) = io.from_peer.try_lock() else {
        return -2;
    };
    let mut stop = io.stop.subscribe();
    if *stop.borrow() {
        return -3;
    }
    h.rt.block_on(async {
        tokio::select! {
            biased;
            _ = stop.changed() => -3,
            packet = receiver.recv() => {
                let Some(packet) = packet else { return -3; };
                if packet.len() > IP_LINK_MTU { return -4; }
                unsafe { ptr::copy_nonoverlapping(packet.as_ptr(), output, packet.len()); }
                packet.len() as i32
            }
        }
    })
}

/// Wake blocked I/O and reject new sends and reads.
///
/// # Safety
/// Handle must be live. Foreign callers join active calls before freeing the node.
#[no_mangle]
pub unsafe extern "C" fn ks_ip_interrupt(handle: *mut KeystoneHandle) {
    if let Some(h) = unsafe { handle.as_ref() } {
        interrupt(h);
    }
}

pub(super) fn interrupt(h: &KeystoneHandle) {
    if let Some(io) = &h.packets {
        io.stop.send_replace(true);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ks_node_stop, ks_string_free};
    use std::ffi::CStr;

    #[test]
    fn only_numeric_endpoints_outside_the_assigned_tunnel_are_accepted() {
        let endpoint = |address: &str| {
            let config: Config = serde_json::from_value(serde_json::json!({
                "peer_id": "ff".repeat(32), "peer_tcp": address,
                "local_ip": "192.0.2.1", "remote_ip": "192.0.2.2",
                "local_ipv6": "fd71::1", "remote_ipv6": "fd71::2",
            }))
            .unwrap();
            config.endpoint()
        };
        for value in ["192.0.2.10:7443", "[2001:db8::1]:7443", "[fd71::3]:65535"] {
            assert_eq!(endpoint(value), Some(value.parse().unwrap()));
        }
        for value in [
            "peer.test:7443",
            "192.0.2.1:80",
            "192.0.2.2:80",
            "0.0.0.0:80",
            "192.0.2.3:0",
            "224.0.0.1:80",
            "255.255.255.255:80",
            "[fd71::1]:443",
            "[fd71:0::2]:443",
            "[::]:80",
            "[ff02::1]:80",
            "[fe80::a]:80",
            "[::ffff:192.0.2.1]:80",
            "[2001:db8::1%0]:80",
            "[2001:db8::1%2]:80",
            "2001:db8::1:80",
            "[2001:db8::1]:65536",
            "[2001:db8::1]:0",
        ] {
            assert_eq!(endpoint(value), None, "{value}");
        }
    }

    fn udp(from: [u8; 4], to: [u8; 4], value: u8) -> Vec<u8> {
        let mut bytes = vec![0; 29];
        bytes[0] = 0x45;
        bytes[3] = 29;
        bytes[8] = 64;
        bytes[9] = 17;
        bytes[12..16].copy_from_slice(&from);
        bytes[16..20].copy_from_slice(&to);
        bytes[20..24].copy_from_slice(&[0x09, 0x29, 0x09, 0x29]);
        bytes[25] = 9;
        bytes[28] = value;
        bytes
    }

    #[test]
    fn pinned_c_api_moves_packets_and_interrupts_reader() {
        let rt = runtime().unwrap();
        let seed = [0x71; 32];
        let client_id = identity(&seed).unwrap().node_id();
        let server_id = NodeIdentity::generate().unwrap();
        let pin = server_id.node_id().to_hex();
        let (link, mut queue) = IpLink::new(
            client_id,
            vec![IpPair {
                local: "192.0.2.2".parse().unwrap(),
                remote: "192.0.2.1".parse().unwrap(),
            }],
        )
        .unwrap();
        let mut cfg = NodeConfig::test_participant("peer");
        cfg.ip_link = Some(link);
        let peer = rt.block_on(KeystoneNode::start(server_id, cfg)).unwrap();
        let config = |pin: &str| {
            serde_json::to_vec(&serde_json::json!({
            "peer_id":pin,"peer_tcp":peer.tls_tcp_addr(),"local_ip":"192.0.2.1","remote_ip":"192.0.2.2",
        })).unwrap()
        };
        let connect = |pin: &str| {
            let bytes = config(pin);
            unsafe { ks_ip_connect(seed.as_ptr(), seed.len(), bytes.as_ptr(), bytes.len()) }
        };
        unsafe {
            let id = ks_ip_id(seed.as_ptr(), seed.len());
            assert_eq!(CStr::from_ptr(id).to_str().unwrap(), client_id.to_hex());
            ks_string_free(id);
        }
        assert!(connect(&NodeIdentity::generate().unwrap().node_id().to_hex()).is_null());
        let client = connect(&pin);
        assert!(!client.is_null());
        let outbound = udp([192, 0, 2, 1], [192, 0, 2, 2], 0x42);
        let inbound = udp([192, 0, 2, 2], [192, 0, 2, 1], 0x99);
        unsafe {
            assert_ne!(ks_ip_send(client, inbound.as_ptr(), inbound.len()), 0);
            assert_eq!(ks_ip_send(client, outbound.as_ptr(), outbound.len()), 0);
        }
        rt.block_on(async {
            let got = tokio::time::timeout(Duration::from_secs(2), queue.recv())
                .await
                .unwrap()
                .unwrap();
            assert_eq!(got, outbound);
            peer.send_ip_packet(inbound.clone()).await.unwrap();
        });
        // Use the owning thread to interrupt either read if delivery regresses.
        let address = client as usize;
        let (result_tx, result_rx) = std::sync::mpsc::channel();
        let reader = std::thread::spawn(move || {
            let h = address as *mut KeystoneHandle;
            let mut out = [0u8; IP_LINK_MTU];
            let n = unsafe { ks_ip_read(h, out.as_mut_ptr(), out.len()) };
            result_tx.send((n, out)).unwrap();
            unsafe { ks_ip_read(h, out.as_mut_ptr(), out.len()) }
        });
        let result = result_rx.recv_timeout(Duration::from_secs(3));
        unsafe {
            ks_ip_interrupt(client);
        }
        assert_eq!(reader.join().unwrap(), -3);
        unsafe {
            assert_eq!(ks_ip_send(client, outbound.as_ptr(), outbound.len()), -3);
            ks_node_stop(client);
        }
        let (n, out) = result.unwrap();
        assert_eq!(n as usize, inbound.len());
        assert_eq!(&out[..n as usize], inbound.as_slice());
        rt.block_on(peer.shutdown());
    }

    #[test]
    fn ip_connect_rejects_an_authenticated_peer_without_the_ip_capability() {
        let rt = runtime().unwrap();
        let peer = rt
            .block_on(KeystoneNode::start(
                NodeIdentity::generate().unwrap(),
                NodeConfig::test_participant("non-ip-peer"),
            ))
            .unwrap();
        let bytes = serde_json::to_vec(&serde_json::json!({
            "peer_id":peer.node_id().to_hex(),"peer_tcp":peer.tls_tcp_addr(),
            "local_ip":"192.0.2.1","remote_ip":"192.0.2.2",
        }))
        .unwrap();
        assert!(
            unsafe { ks_ip_connect([0x72; 32].as_ptr(), 32, bytes.as_ptr(), bytes.len()) }
                .is_null()
        );
        rt.block_on(peer.shutdown());
    }
}
