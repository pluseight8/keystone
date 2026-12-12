//! Persistent 3-bucket byte accounting (`own_app`, `transit`, `overhead`)
//! with atomic persistence across restarts so daily/monthly limits hold across reboots.

use std::fs;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use thiserror::Error;

#[cfg(test)]
mod persistence_tests;
#[cfg(all(unix, feature = "transit-reservations"))]
mod reservations;

#[derive(Debug, Error)]
pub enum AccountingError {
    #[error("ledger I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("ledger serialization error: {0}")]
    Serde(#[from] serde_json::Error),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum TrafficBucket {
    OwnApp,
    Transit,
    Overhead,
    /// A subset of overhead initiated by discovery and authenticated path probes.
    PathMaintenance,
    Announcement,
    SessionSetup,
    BackupProbe,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectionCounters {
    pub rx_bytes: u64,
    pub tx_bytes: u64,
}

impl DirectionCounters {
    pub fn total(&self) -> u64 {
        self.rx_bytes.saturating_add(self.tx_bytes)
    }
}

/// KNP-level byte subdivisions. Event counts do not estimate transport bytes.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServiceActivity {
    pub announcements: DirectionCounters,
    pub session_setup: DirectionCounters,
    pub backup_probes: DirectionCounters,
    pub dial_groups_started: u64,
    pub dial_groups_failed: u64,
    pub bootstrap_retries: u64,
    pub inbound_handshakes_started: u64,
    pub inbound_refused_before_handshake: u64,
    pub inbound_failed_after_admission: u64,
    pub budget_denials: u64,
    pub economy_control_tx_reserved_bytes: u64,
}

pub enum ServiceEvent {
    DialStarted,
    DialFailed,
    BootstrapRetry,
    PassiveHandshakeStarted,
    PassiveRefused,
    PassiveFailed,
    BudgetDenied,
    ControlTxReserved(u64),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AccountingSnapshot {
    #[serde(default)]
    pub calendar_month_utc: bool,
    #[serde(default)]
    pub latest_utc_secs: u64,
    pub day_index: u64,
    pub month_index: u64,
    pub daily_own_app: DirectionCounters,
    pub daily_transit: DirectionCounters,
    pub daily_overhead: DirectionCounters,
    pub monthly_own_app: DirectionCounters,
    pub monthly_transit: DirectionCounters,
    pub monthly_overhead: DirectionCounters,
    #[serde(default)]
    pub daily_path_maintenance: DirectionCounters,
    #[serde(default)]
    pub monthly_path_maintenance: DirectionCounters,
    #[serde(default)]
    pub daily_service: ServiceActivity,
    #[serde(default)]
    pub monthly_service: ServiceActivity,
    /// Transit bytes recorded while on a metered/cellular link (MUST remain 0 under default policy).
    pub metered_transit_bytes: u64,
}

impl AccountingSnapshot {
    pub fn new(now_secs: u64) -> Self {
        Self {
            calendar_month_utc: true,
            latest_utc_secs: now_secs,
            day_index: now_secs / 86_400,
            month_index: calendar_month(now_secs),
            daily_own_app: DirectionCounters::default(),
            daily_transit: DirectionCounters::default(),
            daily_overhead: DirectionCounters::default(),
            monthly_own_app: DirectionCounters::default(),
            monthly_transit: DirectionCounters::default(),
            monthly_overhead: DirectionCounters::default(),
            daily_path_maintenance: DirectionCounters::default(),
            monthly_path_maintenance: DirectionCounters::default(),
            daily_service: ServiceActivity::default(),
            monthly_service: ServiceActivity::default(),
            metered_transit_bytes: 0,
        }
    }

    pub fn roll_window(&mut self, now_secs: u64) {
        self.latest_utc_secs = now_secs
            .max(self.latest_utc_secs)
            .max(self.day_index.saturating_mul(86_400));
        let day = now_secs / 86_400;
        let month = calendar_month(now_secs);
        if !self.calendar_month_utc {
            // Previous files counted fixed 30-day periods. Retain the entire previous
            // balance for the month containing the most recently observed day.
            self.month_index = calendar_month(self.day_index.saturating_mul(86_400));
            self.calendar_month_utc = true;
        }
        // A backward wall-clock adjustment must never grant a second allowance.
        if day > self.day_index {
            self.day_index = day;
            self.daily_own_app = DirectionCounters::default();
            self.daily_transit = DirectionCounters::default();
            self.daily_overhead = DirectionCounters::default();
            self.daily_path_maintenance = DirectionCounters::default();
            self.daily_service = ServiceActivity::default();
        }
        if month > self.month_index {
            self.month_index = month;
            self.monthly_own_app = DirectionCounters::default();
            self.monthly_transit = DirectionCounters::default();
            self.monthly_overhead = DirectionCounters::default();
            self.monthly_path_maintenance = DirectionCounters::default();
            self.monthly_service = ServiceActivity::default();
        }
    }
}

fn calendar_month(epoch_secs: u64) -> u64 {
    let date = i64::try_from(epoch_secs)
        .ok()
        .and_then(|secs| time::OffsetDateTime::from_unix_timestamp(secs).ok());
    date.map_or(u64::MAX, |d| d.year() as u64 * 12 + d.month() as u64 - 1)
}

/// Durable traffic ledger persisted via atomic temp-file + fsync + rename.
pub struct TrafficLedger {
    path: Option<PathBuf>,
    lock: Option<fs::File>,
    snapshot: AccountingSnapshot,
    #[cfg(all(unix, feature = "transit-reservations"))]
    reservation: reservations::Reservation,
}

impl TrafficLedger {
    pub fn in_memory(now_secs: u64) -> Self {
        Self {
            path: None,
            lock: None,
            snapshot: AccountingSnapshot::new(now_secs),
            #[cfg(all(unix, feature = "transit-reservations"))]
            reservation: Default::default(),
        }
    }

    pub fn open(path: impl AsRef<Path>, now_secs: u64) -> Result<Self, AccountingError> {
        let path = path.as_ref().to_path_buf();
        let parent = path
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        fs::create_dir_all(parent)?;
        let mut lock_name = path.as_os_str().to_os_string();
        lock_name.push(".lock");
        let lock = fs::File::options()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(lock_name)?;
        lock.try_lock().map_err(std::io::Error::from)?;
        let mut snapshot = match fs::File::open(&path) {
            Ok(file) => {
                let mut raw = Vec::new();
                file.take(16_385).read_to_end(&mut raw)?;
                if raw.len() > 16_384 {
                    return Err(std::io::Error::new(
                        ErrorKind::InvalidData,
                        "traffic ledger exceeds 16 KiB",
                    )
                    .into());
                }
                serde_json::from_slice(&raw)?
            }
            Err(err) if err.kind() == ErrorKind::NotFound => AccountingSnapshot::new(now_secs),
            Err(err) => return Err(err.into()),
        };
        snapshot.roll_window(now_secs);
        Ok(Self {
            path: Some(path),
            lock: Some(lock),
            snapshot,
            #[cfg(all(unix, feature = "transit-reservations"))]
            reservation: Default::default(),
        })
    }

    pub fn record(
        &mut self,
        bucket: TrafficBucket,
        rx_bytes: u64,
        tx_bytes: u64,
        on_metered_link: bool,
        now_secs: u64,
    ) {
        self.snapshot.roll_window(now_secs);
        match bucket {
            TrafficBucket::OwnApp => {
                self.snapshot.daily_own_app.rx_bytes = self
                    .snapshot
                    .daily_own_app
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.daily_own_app.tx_bytes = self
                    .snapshot
                    .daily_own_app
                    .tx_bytes
                    .saturating_add(tx_bytes);
                self.snapshot.monthly_own_app.rx_bytes = self
                    .snapshot
                    .monthly_own_app
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.monthly_own_app.tx_bytes = self
                    .snapshot
                    .monthly_own_app
                    .tx_bytes
                    .saturating_add(tx_bytes);
            }
            TrafficBucket::Transit => {
                self.snapshot.daily_transit.rx_bytes = self
                    .snapshot
                    .daily_transit
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.daily_transit.tx_bytes = self
                    .snapshot
                    .daily_transit
                    .tx_bytes
                    .saturating_add(tx_bytes);
                self.snapshot.monthly_transit.rx_bytes = self
                    .snapshot
                    .monthly_transit
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.monthly_transit.tx_bytes = self
                    .snapshot
                    .monthly_transit
                    .tx_bytes
                    .saturating_add(tx_bytes);
                if on_metered_link {
                    self.snapshot.metered_transit_bytes = self
                        .snapshot
                        .metered_transit_bytes
                        .saturating_add(rx_bytes.saturating_add(tx_bytes));
                }
            }
            TrafficBucket::Overhead
            | TrafficBucket::PathMaintenance
            | TrafficBucket::Announcement
            | TrafficBucket::SessionSetup
            | TrafficBucket::BackupProbe => {
                if matches!(
                    bucket,
                    TrafficBucket::PathMaintenance | TrafficBucket::BackupProbe
                ) {
                    for counter in [
                        &mut self.snapshot.daily_path_maintenance,
                        &mut self.snapshot.monthly_path_maintenance,
                    ] {
                        counter.rx_bytes = counter.rx_bytes.saturating_add(rx_bytes);
                        counter.tx_bytes = counter.tx_bytes.saturating_add(tx_bytes);
                    }
                }
                for activity in [
                    &mut self.snapshot.daily_service,
                    &mut self.snapshot.monthly_service,
                ] {
                    let specific = match bucket {
                        TrafficBucket::Announcement => &mut activity.announcements,
                        TrafficBucket::SessionSetup => &mut activity.session_setup,
                        TrafficBucket::BackupProbe => &mut activity.backup_probes,
                        _ => continue,
                    };
                    specific.rx_bytes = specific.rx_bytes.saturating_add(rx_bytes);
                    specific.tx_bytes = specific.tx_bytes.saturating_add(tx_bytes);
                }
                self.snapshot.daily_overhead.rx_bytes = self
                    .snapshot
                    .daily_overhead
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.daily_overhead.tx_bytes = self
                    .snapshot
                    .daily_overhead
                    .tx_bytes
                    .saturating_add(tx_bytes);
                self.snapshot.monthly_overhead.rx_bytes = self
                    .snapshot
                    .monthly_overhead
                    .rx_bytes
                    .saturating_add(rx_bytes);
                self.snapshot.monthly_overhead.tx_bytes = self
                    .snapshot
                    .monthly_overhead
                    .tx_bytes
                    .saturating_add(tx_bytes);
            }
        }
    }

    pub fn record_service(&mut self, event: ServiceEvent, now_secs: u64) {
        self.snapshot.roll_window(now_secs);
        for activity in [
            &mut self.snapshot.daily_service,
            &mut self.snapshot.monthly_service,
        ] {
            let counter = match event {
                ServiceEvent::DialStarted => &mut activity.dial_groups_started,
                ServiceEvent::DialFailed => &mut activity.dial_groups_failed,
                ServiceEvent::BootstrapRetry => &mut activity.bootstrap_retries,
                ServiceEvent::PassiveHandshakeStarted => &mut activity.inbound_handshakes_started,
                ServiceEvent::PassiveRefused => &mut activity.inbound_refused_before_handshake,
                ServiceEvent::PassiveFailed => &mut activity.inbound_failed_after_admission,
                ServiceEvent::BudgetDenied => &mut activity.budget_denials,
                ServiceEvent::ControlTxReserved(bytes) => {
                    activity.economy_control_tx_reserved_bytes = activity
                        .economy_control_tx_reserved_bytes
                        .saturating_add(bytes);
                    continue;
                }
            };
            *counter = counter.saturating_add(1);
        }
    }

    pub fn roll_window(&mut self, now_secs: u64) {
        self.snapshot.roll_window(now_secs);
    }

    /// Charge observed inbound bytes and reserve the maximum encoded send cost before
    /// queueing foreign traffic. A canceled or failed write can conservatively overcount.
    /// With `transit-reservations` on Unix, an unclean stop can additionally charge
    /// up to 64 KiB of unused credit per ledger. A successful close writes exact usage.
    pub fn reserve_transit(
        &mut self,
        rx: u64,
        tx: u64,
        metered: bool,
        now: u64,
        daily_limit: Option<u64>,
        monthly_limit: Option<u64>,
    ) -> Result<bool, AccountingError> {
        #[cfg(all(unix, feature = "transit-reservations"))]
        if self.reservation.closed {
            return Err(std::io::Error::other("traffic ledger is closed").into());
        }
        self.record(TrafficBucket::Transit, rx, 0, metered, now);
        let allowed = now >= self.snapshot.latest_utc_secs
            && [
                (daily_limit, self.daily_transit_total()),
                (monthly_limit, self.monthly_transit_total()),
            ]
            .iter()
            .all(|(limit, used)| limit.is_none_or(|cap| *used <= cap && tx <= cap - *used));
        if allowed {
            self.record(TrafficBucket::Transit, 0, tx, metered, now);
            #[cfg(all(unix, feature = "transit-reservations"))]
            if !metered && self.path.is_some() {
                self.persist_unmetered(daily_limit, monthly_limit)?;
                return Ok(true);
            }
        }
        self.persist()?;
        Ok(allowed)
    }

    pub fn close(&mut self) -> Result<(), AccountingError> {
        self.persist()?;
        #[cfg(all(unix, feature = "transit-reservations"))]
        {
            self.reservation.closed = true;
        }
        self.path.take();
        self.lock.take();
        Ok(())
    }

    pub fn snapshot(&self) -> &AccountingSnapshot {
        &self.snapshot
    }

    pub fn daily_transit_total(&self) -> u64 {
        self.snapshot.daily_transit.total()
    }

    pub fn monthly_transit_total(&self) -> u64 {
        self.snapshot.monthly_transit.total()
    }

    /// Persist atomically to disk so quotas cannot be bypassed by restarting the process.
    pub fn persist(&self) -> Result<(), AccountingError> {
        self.write_snapshot(&self.snapshot)
    }

    fn write_snapshot(&self, snapshot: &AccountingSnapshot) -> Result<(), AccountingError> {
        #[cfg(all(unix, feature = "transit-reservations"))]
        self.reservation.invalidate();
        let Some(path) = &self.path else {
            return Ok(());
        };
        let parent = path
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        let mut tmp = tempfile::NamedTempFile::new_in(parent)?;
        let data = serde_json::to_vec(snapshot)?;
        tmp.write_all(&data)?;
        tmp.as_file().sync_all()?;
        tmp.persist(path).map_err(|e| e.error)?;
        #[cfg(all(test, unix, feature = "transit-reservations"))]
        if self.reservation.fail_after_rename {
            return Err(std::io::Error::other("test directory sync failure").into());
        }
        #[cfg(unix)]
        fs::File::open(parent)?.sync_all()?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn quota_reservation_counts_inbound_and_prevents_overbudget_send_after_restart() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("ledger");
        let mut ledger = TrafficLedger::open(&file, 42).unwrap();
        assert!(TrafficLedger::open(&file, 42).is_err());
        assert!(ledger
            .reserve_transit(10, 4, false, 42, Some(21), None)
            .unwrap());
        assert!(!ledger
            .reserve_transit(4, 4, false, 42, Some(21), None)
            .unwrap());
        ledger.close().unwrap();
        let mut after = TrafficLedger::open(&file, 41).unwrap();
        assert_eq!(after.daily_transit_total(), 18);
        assert!(!after
            .reserve_transit(0, 1, false, 41, Some(21), None)
            .unwrap());
        assert!(after
            .reserve_transit(0, 1, false, 42, Some(21), None)
            .unwrap());
    }

    #[test]
    fn legacy_window_migrates_conservatively_and_only_rolls_forward_at_utc_boundaries() {
        let mar31 = 1_743_379_200u64; // 2025-03-31 00:00 UTC
        let mut snapshot = AccountingSnapshot::new(mar31);
        snapshot.month_index = mar31 / (30 * 86_400);
        snapshot.calendar_month_utc = false;
        snapshot.monthly_transit.rx_bytes = 99;
        snapshot.daily_transit.rx_bytes = 25;
        snapshot.roll_window(mar31 - 86_400);
        assert_eq!(snapshot.monthly_transit.total(), 99);
        assert_eq!(snapshot.daily_transit.total(), 25);
        snapshot.roll_window(mar31 + 86_400);
        assert_eq!(snapshot.monthly_transit.total(), 0);
        assert_eq!(snapshot.daily_transit.total(), 0);
    }

    #[test]
    fn ledger_persists_across_restarts_and_separates_buckets() {
        let dir = tempdir().unwrap();
        let file = dir.path().join("ledger.json");
        let now = 1_750_000_000;

        {
            let mut ledger = TrafficLedger::open(&file, now).unwrap();
            ledger.record(TrafficBucket::OwnApp, 1000, 500, false, now);
            ledger.record(TrafficBucket::Transit, 4000, 4000, false, now);
            ledger.record(TrafficBucket::Overhead, 120, 80, false, now);
            ledger.record(TrafficBucket::PathMaintenance, 16, 8, false, now);
            ledger.record(TrafficBucket::BackupProbe, 10, 4, false, now);
            ledger.record(TrafficBucket::Announcement, 0, 8, false, now);
            ledger.record_service(ServiceEvent::PassiveRefused, now);
            ledger.record_service(ServiceEvent::ControlTxReserved(22), now);
            ledger.persist().unwrap();
        }

        // Simulate restart
        let reopened = TrafficLedger::open(&file, now + 10).unwrap();
        assert_eq!(reopened.snapshot().daily_own_app.total(), 1500);
        assert_eq!(reopened.daily_transit_total(), 8000);
        assert_eq!(reopened.snapshot().daily_overhead.total(), 246);
        assert_eq!(reopened.snapshot().daily_path_maintenance.total(), 38);
        assert_eq!(reopened.snapshot().daily_service.backup_probes.total(), 14);
        assert_eq!(reopened.snapshot().daily_service.announcements.total(), 8);
        assert_eq!(
            reopened
                .snapshot()
                .daily_service
                .inbound_refused_before_handshake,
            1
        );
        assert_eq!(
            reopened
                .snapshot()
                .monthly_service
                .economy_control_tx_reserved_bytes,
            22
        );
        assert_eq!(reopened.snapshot().metered_transit_bytes, 0);
    }
}
