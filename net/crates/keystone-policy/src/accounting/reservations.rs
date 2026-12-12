//! Unix-only durable transit credit. The ledger on disk remains readable by
//! exact-accounting builds. On restart any unused credit counts as spent.

use super::{AccountingError, AccountingSnapshot, DirectionCounters, TrafficLedger};
use std::sync::atomic::{AtomicBool, Ordering};

const CREDIT: u64 = 64 * 1024;

#[derive(Default)]
pub(super) struct Reservation {
    valid: AtomicBool,
    pub(super) closed: bool,
    #[cfg(test)]
    pub(super) fail_after_rename: bool,
    utc_second: u64,
    day: u64,
    month: u64,
    daily: DirectionCounters,
    monthly: DirectionCounters,
    metered: u64,
}

impl Reservation {
    pub(super) fn invalidate(&self) {
        // Shared persist() callers can only revoke credit. Publishing and using
        // bounds both require exclusive ledger access, so no lock is needed.
        self.valid.store(false, Ordering::Relaxed);
    }

    fn covers(&mut self, live: &AccountingSnapshot) -> bool {
        *self.valid.get_mut()
            && self.utc_second == live.latest_utc_secs
            && self.day == live.day_index
            && self.month == live.month_index
            && self.metered == live.metered_transit_bytes
            && self.daily.rx_bytes >= live.daily_transit.rx_bytes
            && self.daily.tx_bytes >= live.daily_transit.tx_bytes
            && self.monthly.rx_bytes >= live.monthly_transit.rx_bytes
            && self.monthly.tx_bytes >= live.monthly_transit.tx_bytes
    }

    fn confirm(&mut self, disk: &AccountingSnapshot) {
        self.utc_second = disk.latest_utc_secs;
        self.day = disk.day_index;
        self.month = disk.month_index;
        self.metered = disk.metered_transit_bytes;
        self.daily = disk.daily_transit;
        self.monthly = disk.monthly_transit;
        *self.valid.get_mut() = true;
    }
}

impl TrafficLedger {
    // Called only after recording the actual debit and checking UTC and quotas.
    pub(super) fn persist_unmetered(
        &mut self,
        daily_limit: Option<u64>,
        monthly_limit: Option<u64>,
    ) -> Result<(), AccountingError> {
        // Recheck remaining room before reusing credit, even in the same second.
        // This also bounds both additions when a quota is unlimited.
        if daily_limit
            .unwrap_or(u64::MAX)
            .saturating_sub(self.daily_transit_total())
            < CREDIT
            || monthly_limit
                .unwrap_or(u64::MAX)
                .saturating_sub(self.monthly_transit_total())
                < CREDIT
        {
            return self.persist();
        }
        if self.reservation.covers(&self.snapshot) {
            return Ok(());
        }
        let mut disk = self.snapshot.clone();
        for counts in [&mut disk.daily_transit, &mut disk.monthly_transit] {
            counts.rx_bytes += CREDIT / 2;
            counts.tx_bytes += CREDIT / 2;
        }
        // write_snapshot revokes the old bounds before any I/O. Both the
        // replacement file and its directory must sync before arming new credit.
        self.write_snapshot(&disk)?;
        self.reservation.confirm(&disk);
        Ok(())
    }
}
