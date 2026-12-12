//! Test-only probe for platforms/linux/vm_ledger_cut.py. Build it once per feature set.

use keystone_policy::TrafficLedger;
use serde_json::{json, Value};
use std::io::{self, Write};
use std::path::Path;

const RESERVED: bool = cfg!(all(unix, feature = "transit-reservations"));
const MODE: &str = if RESERVED { "reserved" } else { "exact" };
const NOW: u64 = 1_767_225_600;
const LIMIT: u64 = 66_000;

fn totals(ledger: &TrafficLedger) -> (u64, u64) {
    let snapshot = ledger.snapshot();
    assert_eq!(snapshot.daily_transit, snapshot.monthly_transit);
    assert_eq!(snapshot.metered_transit_bytes, 0);
    let daily = snapshot.daily_transit;
    (daily.rx_bytes, daily.tx_bytes)
}

fn debit(path: &Path) -> TrafficLedger {
    assert!(!path.try_exists().unwrap());
    let mut ledger = TrafficLedger::open(path, NOW).unwrap();
    for (rx, tx) in [(10, 4), (150, 300)] {
        assert!(ledger
            .reserve_transit(rx, tx, false, NOW, Some(LIMIT), Some(LIMIT))
            .unwrap());
    }
    assert_eq!(totals(&ledger), (160, 304));
    ledger
}

fn reopen(path: &Path) -> Value {
    assert!(path.is_file());
    let mut ledger = TrafficLedger::open(path, NOW + 1).unwrap();
    let recovered = totals(&ledger);
    let expected = if RESERVED {
        (32_778, 32_772)
    } else {
        (160, 304)
    };
    assert_eq!(recovered, expected);
    let remaining = LIMIT - ledger.daily_transit_total();
    // Test each limit independently. A rejected send with no inbound bytes
    // must not change either counter.
    for (day, month) in [(Some(LIMIT), None), (None, Some(LIMIT))] {
        assert!(!ledger
            .reserve_transit(0, remaining + 1, false, NOW + 1, day, month)
            .unwrap());
        assert_eq!(totals(&ledger), recovered);
    }
    assert!(ledger
        .reserve_transit(0, remaining, false, NOW + 1, Some(LIMIT), Some(LIMIT))
        .unwrap());
    assert!(!ledger
        .reserve_transit(0, 1, false, NOW + 1, Some(LIMIT), Some(LIMIT))
        .unwrap());
    ledger.close().unwrap();
    let checked = TrafficLedger::open(path, NOW + 1).unwrap();
    assert_eq!(totals(&checked), (recovered.0, recovered.1 + remaining));
    assert_eq!(checked.daily_transit_total(), LIMIT);
    json!({"mode": MODE, "recovered": recovered, "remaining": remaining,
           "limit": LIMIT, "daily_and_monthly_rejected_over_limit": true})
}

fn main() {
    let path = Path::new("/var/lib/knp-ledger-cut").join(format!("{MODE}.json"));
    match std::env::args().nth(1).as_deref() {
        Some("debit") => {
            let ledger = debit(&path);
            println!("{}", json!({"mode": MODE, "live": totals(&ledger)}));
            io::stdout().flush().unwrap();
            // Keep the lock and live ledger until the host cuts guest power.
            loop {
                std::thread::park();
            }
        }
        Some("reopen") => println!("{}", reopen(&path)),
        _ => panic!("run this test through vm_ledger_cut.py"),
    }
}

#[test]
fn reopen_without_explicit_close() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("test.json");
    drop(debit(&file));
    assert_eq!(
        reopen(&file)["remaining"],
        if RESERVED { 450 } else { 65_536 }
    );
}
