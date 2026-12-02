// A separate test process owns the process-wide ABI registry for this check.
use keystone_ffi::{ks_v2_ip_connect, ks_v2_node_start, ks_v2_node_stop};

#[test]
fn constructors_share_a_bounded_registry_and_return_slots_on_error_and_close() {
    let seed = [0; 32];
    let bad_config = b"{}";
    for _ in 0..32 {
        assert_eq!(
            unsafe {
                ks_v2_ip_connect(
                    seed.as_ptr(),
                    seed.len(),
                    bad_config.as_ptr(),
                    bad_config.len(),
                )
            },
            0
        );
    }
    let start = || unsafe { ks_v2_node_start(b"capacity".as_ptr(), 8) };
    let handles = std::thread::scope(|scope| {
        let jobs: Vec<_> = (0..20).map(|_| scope.spawn(start)).collect();
        jobs.into_iter()
            .map(|job| job.join().unwrap())
            .filter(|h| *h != 0)
            .collect::<Vec<_>>()
    });
    assert_eq!(handles.len(), 16);
    assert_eq!(start(), 0);
    for h in handles {
        assert_eq!(ks_v2_node_stop(h), 0);
    }
    let next = start();
    assert_ne!(next, 0);
    assert_eq!(ks_v2_node_stop(next), 0);
}
