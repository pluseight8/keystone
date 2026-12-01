//! Minimal, memory-bounded C-ABI FFI boundary for embedding Keystone Network Protocol
//! into Android (`VpnService` via JNI), iOS (`NEPacketTunnelProvider` under OS-managed memory limits),
//! macOS (`NEPacketTunnelProvider` + separate relay daemon), Windows (`Wintun` + WFP service),
//! and Linux (`tun` + `CAP_NET_ADMIN` daemon).

use std::ffi::{CStr, CString};
use std::os::raw::c_char;
use std::ptr;

use keystone_node::{KeystoneNode, NodeConfig};
use keystone_policy::UnderlayState;
use keystone_proto::identity::NodeIdentity;
use tokio::runtime::Runtime;

mod ip;
pub use ip::{ks_ip_connect, ks_ip_id, ks_ip_interrupt, ks_ip_read, ks_ip_send};

pub struct KeystoneHandle {
    rt: Runtime,
    node: KeystoneNode,
    packets: Option<ip::Packets>,
}

fn runtime() -> std::io::Result<Runtime> {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
}

/// Start a participant-only Keystone node with one background I/O worker.
///
/// # Safety
/// `name_utf8` must be a valid NUL-terminated UTF-8 string or NULL.
#[no_mangle]
pub unsafe extern "C" fn ks_node_start(name_utf8: *const c_char) -> *mut KeystoneHandle {
    let name = if name_utf8.is_null() {
        "mobile-client".to_string()
    } else {
        match CStr::from_ptr(name_utf8).to_str() {
            Ok(s) => s.to_string(),
            Err(_) => return ptr::null_mut(),
        }
    };
    let rt = match runtime() {
        Ok(r) => r,
        Err(_) => return ptr::null_mut(),
    };
    let identity = match NodeIdentity::generate() {
        Ok(id) => id,
        Err(_) => return ptr::null_mut(),
    };
    let mut cfg = NodeConfig::test_participant(name);
    cfg.initial_underlay = UnderlayState::unknown();
    let node = match rt.block_on(KeystoneNode::start(identity, cfg)) {
        Ok(n) => n,
        Err(_) => return ptr::null_mut(),
    };
    Box::into_raw(Box::new(KeystoneHandle {
        rt,
        node,
        packets: None,
    }))
}

/// Update OS-observed underlay state (JSON-encoded `UnderlayState`).
/// Returns `0` on success, non-zero on error.
///
/// # Safety
/// `handle` must come from `ks_node_start`; `underlay_json` must be valid NUL-terminated UTF-8.
#[no_mangle]
pub unsafe extern "C" fn ks_set_underlay_json(
    handle: *mut KeystoneHandle,
    underlay_json: *const c_char,
) -> i32 {
    if handle.is_null() || underlay_json.is_null() {
        return -1;
    }
    let h = &*handle;
    let Ok(json_str) = CStr::from_ptr(underlay_json).to_str() else {
        return -2;
    };
    let Ok(state) = serde_json::from_str::<UnderlayState>(json_str) else {
        return -3;
    };
    h.rt.block_on(h.node.set_underlay_state(state));
    0
}

/// Obtain a JSON snapshot of node status, protection mode, RTT percentiles, and traffic accounting.
/// Caller MUST free the returned string with `ks_string_free`.
///
/// # Safety
/// `handle` must come from `ks_node_start`.
#[no_mangle]
pub unsafe extern "C" fn ks_get_status_json(handle: *mut KeystoneHandle) -> *mut c_char {
    if handle.is_null() {
        return ptr::null_mut();
    }
    let h = &*handle;
    let snap = h.rt.block_on(h.node.snapshot());
    let Ok(json) = serde_json::to_string(&snap) else {
        return ptr::null_mut();
    };
    match CString::new(json) {
        Ok(cstr) => cstr.into_raw(),
        Err(_) => ptr::null_mut(),
    }
}

/// Free a string previously returned by `ks_get_status_json`.
///
/// # Safety
/// `s` must be NULL or a pointer returned by `ks_get_status_json`.
#[no_mangle]
pub unsafe extern "C" fn ks_string_free(s: *mut c_char) {
    if !s.is_null() {
        drop(CString::from_raw(s));
    }
}

/// Cleanly shut down and free a `KeystoneHandle`.
///
/// # Safety
/// `handle` must be NULL or a pointer returned by `ks_node_start` (called once).
#[no_mangle]
pub unsafe extern "C" fn ks_node_stop(handle: *mut KeystoneHandle) {
    if !handle.is_null() {
        let h = Box::from_raw(handle);
        h.rt.block_on(h.node.shutdown());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ffi_lifecycle_underlay_update_and_status_json() {
        unsafe {
            let name = CString::new("ffi-test").unwrap();
            let h = ks_node_start(name.as_ptr());
            assert!(!h.is_null());

            let cell_json =
                CString::new(serde_json::to_string(&UnderlayState::cellular_metered()).unwrap())
                    .unwrap();
            assert_eq!(ks_set_underlay_json(h, cell_json.as_ptr()), 0);

            let status_ptr = ks_get_status_json(h);
            assert!(!status_ptr.is_null());
            let status_str = CStr::from_ptr(status_ptr).to_str().unwrap();
            assert!(status_str.contains("Economy"));
            assert!(status_str.contains("Cellular"));
            ks_string_free(status_ptr);

            ks_node_stop(h);
        }
    }
}
