//! Monotonic, per-node admission for locally originated service traffic.
use std::time::{Duration, Instant};

const SECOND: u128 = 1_000_000_000;

#[derive(Clone, Copy)]
pub enum ServiceAdmission {
    Essential,
    Background,
    Dial,
    PassiveHandshake,
}

#[derive(Default)]
struct Credit {
    last: Option<Instant>,
    units: u128,
}

impl Credit {
    fn take(&mut self, now: Instant, count: u64, burst: u64, period: Duration) -> bool {
        // One token costs the refill period in nanoseconds.
        let token = period.as_nanos();
        let limit = u128::from(burst) * token;
        self.units = self.last.map_or(limit, |last| {
            self.units
                .saturating_add(now.saturating_duration_since(last).as_nanos())
                .min(limit)
        });
        self.last = Some(now);
        let wanted = u128::from(count) * token;
        if let Some(remaining) = self.units.checked_sub(wanted) {
            self.units = remaining;
            true
        } else {
            false
        }
    }
}

/// KNP's encoded transmit cost is reserved before enqueueing. Transport
/// handshakes use a separate admission count since their wire cost varies.
#[derive(Default)]
pub struct ServiceBudget {
    essential: Credit,
    background: Credit,
    dials: Credit,
    passive: Credit,
}

impl ServiceBudget {
    pub fn admit(&mut self, now: Instant, class: ServiceAdmission, cost: u64) -> bool {
        let (credit, burst, period) = match class {
            // Reserve enough for the initial authenticated setup and path
            // recovery even when optional background work has run out.
            ServiceAdmission::Essential => (
                &mut self.essential,
                6 * 1024,
                Duration::from_nanos((SECOND / 192) as u64),
            ),
            ServiceAdmission::Background => (
                &mut self.background,
                2 * 1024,
                Duration::from_nanos((SECOND / 64) as u64),
            ),
            ServiceAdmission::Dial => (&mut self.dials, 6, Duration::from_secs(2)),
            ServiceAdmission::PassiveHandshake => (&mut self.passive, 2, Duration::from_secs(10)),
        };
        credit.take(now, cost, burst, period)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn background_cannot_consume_recovery_credit_and_all_dials_share_one_bucket() {
        let at = Instant::now();
        let mut budget = ServiceBudget::default();
        assert!(budget.admit(at, ServiceAdmission::Background, 2 * 1024));
        assert!(!budget.admit(at, ServiceAdmission::Background, 1));
        assert!(budget.admit(at, ServiceAdmission::Essential, 6 * 1024));
        assert!(!budget.admit(at, ServiceAdmission::Essential, 1));
        assert!(budget.admit(
            at + Duration::from_secs(1),
            ServiceAdmission::Background,
            64
        ));
        assert!(budget.admit(
            at + Duration::from_secs(1),
            ServiceAdmission::Essential,
            192
        ));

        for _ in 0..6 {
            assert!(budget.admit(at, ServiceAdmission::Dial, 1));
        }
        assert!(!budget.admit(at, ServiceAdmission::Dial, 1));
        assert!(!budget.admit(at + Duration::from_millis(1999), ServiceAdmission::Dial, 1));
        assert!(budget.admit(at + Duration::from_secs(2), ServiceAdmission::Dial, 1));
        assert!(budget.admit(at, ServiceAdmission::PassiveHandshake, 2));
        assert!(!budget.admit(at, ServiceAdmission::PassiveHandshake, 1));
    }
}
