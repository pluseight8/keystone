use super::{AccountingSnapshot, TrafficLedger};
use std::{fs, path::Path};
use tempfile::tempdir;

fn read(path: &Path) -> AccountingSnapshot {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

#[test]
fn shared_persist_is_exact_and_ledger_remains_send_sync() {
    fn assert_send_sync<T: Send + Sync>() {}
    assert_send_sync::<TrafficLedger>();
    let dir = tempdir().unwrap();
    let file = dir.path().join("usage.json");
    let mut ledger = TrafficLedger::open(&file, 42).unwrap();
    assert!(ledger
        .reserve_transit(10, 4, false, 42, None, None)
        .unwrap());
    let shared = &ledger;
    shared.persist().unwrap();
    assert_eq!(read(&file), *shared.snapshot());
    assert!(ledger.reserve_transit(1, 2, false, 42, None, None).unwrap());
    assert!(read(&file).daily_transit.total() >= 17);
    ledger.close().unwrap();
    assert_eq!(read(&file), *ledger.snapshot());
    let reopened = TrafficLedger::open(&file, 42).unwrap();
    assert_eq!(reopened.daily_transit_total(), 17);
}

#[cfg(not(all(unix, feature = "transit-reservations")))]
#[test]
fn default_or_non_unix_writes_each_reservation_exactly() {
    let dir = tempdir().unwrap();
    let file = dir.path().join("usage.json");
    let mut ledger = TrafficLedger::open(&file, 42).unwrap();
    for (rx, tx) in [(7, 11), (0, 130), (2048, 0)] {
        assert!(ledger
            .reserve_transit(rx, tx, false, 42, None, None)
            .unwrap());
        assert_eq!(read(&file), *ledger.snapshot());
    }
}

#[cfg(all(unix, feature = "transit-reservations"))]
mod reservations {
    use super::*;
    const CREDIT: u64 = 65_536;

    #[test]
    fn abrupt_exit_charges_unused_credit_once() {
        const CHILD: &str = "KEYSTONE_LEDGER_CRASH_TEST_CHILD";
        const PREFIX: &str = "keystone-crash-test-";
        if std::env::var_os(CHILD).is_some() {
            // Only the parent-created temporary working directory is eligible.
            // No path is accepted from the child marker.
            let cwd = std::env::current_dir().unwrap();
            assert_eq!(
                cwd.parent().unwrap(),
                fs::canonicalize(std::env::temp_dir()).unwrap()
            );
            assert!(cwd
                .file_name()
                .unwrap()
                .as_encoded_bytes()
                .starts_with(PREFIX.as_bytes()));
            let mut ledger = TrafficLedger::open("usage.json", 42).unwrap();
            assert!(ledger
                .reserve_transit(10, 4, false, 42, None, None)
                .unwrap());
            assert!(ledger
                .reserve_transit(150, 300, false, 42, None, None)
                .unwrap());
            assert_eq!(ledger.daily_transit_total(), 464);
            // A distinct exit code also rules out a successful empty test run.
            std::process::exit(42);
        }
        let dir = tempfile::Builder::new().prefix(PREFIX).tempdir().unwrap();
        let child = std::process::Command::new(std::env::current_exe().unwrap())
            .current_dir(dir.path())
            .arg("--exact")
            .arg("accounting::persistence_tests::reservations::abrupt_exit_charges_unused_credit_once")
            .env(CHILD, "1")
            .status()
            .unwrap();
        assert_eq!(child.code(), Some(42));
        let file = dir.path().join("usage.json");
        let mut ledger = TrafficLedger::open(&file, 41).unwrap();
        assert_eq!(ledger.daily_transit_total(), 14 + CREDIT);
        assert_eq!(ledger.monthly_transit_total(), 14 + CREDIT);
        assert!(!ledger.reserve_transit(0, 1, false, 41, None, None).unwrap());
        assert!(!ledger
            .reserve_transit(0, 1, false, 42, None, Some(14 + CREDIT))
            .unwrap());
        ledger.close().unwrap();
        assert_eq!(read(&file).daily_transit.total(), 14 + CREDIT);
    }

    #[test]
    fn both_rx_and_tx_need_durable_coverage() {
        for (rx, tx) in [(0, 1), (1, 0)] {
            let dir = tempdir().unwrap();
            let file = dir.path().join("usage.json");
            let mut ledger = TrafficLedger::open(&file, 40).unwrap();
            assert!(ledger
                .reserve_transit(7, 11, false, 40, None, None)
                .unwrap());
            let first = read(&file);
            assert_eq!(first.daily_transit.total(), 18 + CREDIT);
            assert!(ledger
                .reserve_transit(rx * 32768, tx * 32768, false, 40, None, None)
                .unwrap());
            assert_eq!(first, read(&file));
            assert!(ledger
                .reserve_transit(rx, tx, false, 40, None, None)
                .unwrap());
            let next = read(&file);
            assert_eq!(next.daily_transit.total(), 18 + 32769 + CREDIT);
            assert_eq!(next.monthly_transit, next.daily_transit);
        }
    }

    #[test]
    fn second_day_month_and_rollback_respect_the_utc_floor() {
        const APR1: u64 = 1_743_465_600;
        let dir = tempdir().unwrap();
        let file = dir.path().join("usage.json");
        let t = APR1 - 86_400;
        let mut ledger = TrafficLedger::open(&file, t - 2).unwrap();
        for (sec, daily, monthly) in [
            (t - 2, 12, 12),
            (t - 1, 24, 24),
            (t, 12, 36),
            (APR1, 12, 12),
        ] {
            assert!(ledger
                .reserve_transit(5, 7, false, sec, None, None)
                .unwrap());
            let disk = read(&file);
            assert_eq!(disk.latest_utc_secs, sec);
            assert_eq!(disk.daily_transit.total(), daily + CREDIT);
            assert_eq!(disk.monthly_transit.total(), monthly + CREDIT);
            assert_eq!(ledger.monthly_transit_total(), monthly);
        }
        assert!(!ledger
            .reserve_transit(1, 10, false, APR1 - 1, None, None)
            .unwrap());
        assert_eq!(read(&file).daily_transit.total(), 13);
        assert_eq!(read(&file).latest_utc_secs, APR1);
    }

    #[test]
    fn low_remaining_quota_overrides_an_existing_reservation() {
        for (daily, monthly) in [(Some(CREDIT + 15), None), (None, Some(CREDIT + 15))] {
            let dir = tempdir().unwrap();
            let file = dir.path().join("usage.json");
            let mut ledger = TrafficLedger::open(&file, 42).unwrap();
            assert!(ledger
                .reserve_transit(5, 10, false, 42, daily, monthly)
                .unwrap());
            assert_eq!(read(&file).daily_transit.total(), 15 + CREDIT);
            assert!(ledger
                .reserve_transit(0, 1, false, 42, daily, monthly)
                .unwrap());
            assert_eq!(read(&file), *ledger.snapshot());
            assert!(ledger
                .reserve_transit(1, 1, false, 42, Some(18), monthly)
                .unwrap());
            assert_eq!(read(&file).daily_transit.total(), 18);
            assert!(!ledger
                .reserve_transit(2, 1, false, 42, Some(18), monthly)
                .unwrap());
            assert_eq!(read(&file).daily_transit.total(), 20);
        }
    }

    #[test]
    fn unlimited_quotas_still_require_space_in_the_counters() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("usage.json");
        let mut ledger = TrafficLedger::open(&file, 42).unwrap();
        assert!(ledger
            .reserve_transit(u64::MAX - CREDIT, 0, false, 42, None, None)
            .unwrap());
        assert_eq!(read(&file).daily_transit.total(), u64::MAX);
        assert!(ledger.reserve_transit(1, 0, false, 42, None, None).unwrap());
        assert_eq!(read(&file), *ledger.snapshot());
        assert!(ledger
            .reserve_transit(CREDIT - 1, 0, false, 42, None, None)
            .unwrap());
        assert_eq!(read(&file).daily_transit.rx_bytes, u64::MAX);
    }

    #[test]
    fn metered_debits_and_refusals_are_exact() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("usage.json");
        let mut ledger = TrafficLedger::open(&file, 42).unwrap();
        assert!(ledger
            .reserve_transit(5, 10, false, 42, None, None)
            .unwrap());
        assert!(ledger.reserve_transit(2, 8, true, 42, None, None).unwrap());
        assert_eq!(read(&file), *ledger.snapshot());
        assert!(!ledger
            .reserve_transit(3, 10, true, 42, Some(29), None)
            .unwrap());
        assert_eq!(read(&file).metered_transit_bytes, 13);
        assert_eq!(read(&file).daily_transit.total(), 28);
    }

    #[test]
    fn failed_sync_never_arms_or_preserves_credit() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("usage.json");
        let mut ledger = TrafficLedger::open(&file, 42).unwrap();
        assert!(ledger
            .reserve_transit(5, 10, false, 42, None, None)
            .unwrap());
        ledger.reservation.fail_after_rename = true;
        assert!(ledger.persist().is_err());
        assert!(ledger.reserve_transit(1, 1, false, 42, None, None).is_err());
        assert!(ledger.reserve_transit(1, 1, false, 42, None, None).is_err());
        assert!(ledger.close().is_err());
        assert!(TrafficLedger::open(&file, 42).is_err());
        ledger.reservation.fail_after_rename = false;
        assert!(ledger.reserve_transit(1, 1, false, 42, None, None).unwrap());
        assert_eq!(read(&file).daily_transit.total(), 21 + CREDIT);
        ledger.close().unwrap();
        assert!(ledger.reserve_transit(1, 1, false, 42, None, None).is_err());
        assert_eq!(read(&file).daily_transit.total(), 21);
    }

    #[test]
    fn trace_matches_exact_decisions_and_bounds_crash_cost() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("usage.json");
        let start = 1_743_465_596;
        let mut ledger = TrafficLedger::open(&file, start).unwrap();
        let mut exact = TrafficLedger::in_memory(start);
        for i in 0..384u64 {
            let now = start + i / 48 - u64::from(i % 37 == 0);
            let daily = Some(if i % 7 == 0 { 80_000 } else { 200_000 });
            let monthly = Some(if i % 13 == 0 { 70_000 } else { 180_000 });
            let (rx, tx, metered) = ((317 * i) % 1079, (661 * i) % 1219, i % 53 == 0);
            let allowed = ledger
                .reserve_transit(rx, tx, metered, now, daily, monthly)
                .unwrap();
            assert_eq!(
                allowed,
                exact
                    .reserve_transit(rx, tx, metered, now, daily, monthly)
                    .unwrap()
            );
            assert_eq!(exact.snapshot(), ledger.snapshot());
            let disk = read(&file);
            let live = ledger.snapshot();
            assert_eq!(disk.latest_utc_secs, live.latest_utc_secs);
            assert_eq!(disk.metered_transit_bytes, live.metered_transit_bytes);
            for (stored, used) in [
                (disk.daily_transit, live.daily_transit),
                (disk.monthly_transit, live.monthly_transit),
            ] {
                assert!(stored.rx_bytes >= used.rx_bytes && stored.tx_bytes >= used.tx_bytes);
                assert!(stored.total() - used.total() <= CREDIT);
            }
        }
    }
}
