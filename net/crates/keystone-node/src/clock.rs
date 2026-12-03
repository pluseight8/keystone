//! Signed authority uses UTC. Peer timestamps never set local time.
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use keystone_proto::identity::NodeId;
use serde::{Deserialize, Serialize};

#[derive(Debug, Default, PartialEq, Eq, Copy, Clone, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ClockStatus {
    #[default]
    Ok,
    LocalTimeRollback,
    PeerTimeMismatch,
    AnnouncementExpired,
}

pub(crate) struct Clock {
    state: Mutex<State>,
    started: Instant,
    origin_ms: u64,
}

struct State {
    floor: u64,
    advanced: Instant,
    peer_hint: Option<(NodeId, ClockStatus, Instant)>,
    #[cfg(test)]
    test_wall: Option<u64>,
}

impl State {
    fn observe(&mut self, wall: u64, active: Instant) -> Option<u64> {
        if wall < self.floor {
            return None;
        }
        if wall > self.floor {
            self.floor = wall;
            self.advanced = active;
        }
        // Allow a whole second of rounding, but do not indefinitely preserve
        // signatures when UTC stops advancing on an active device.
        (active.duration_since(self.advanced) < Duration::from_secs(2)).then_some(wall)
    }
}

impl Clock {
    pub(crate) fn new(floor: u64) -> Self {
        let started = Instant::now();
        Self {
            state: Mutex::new(State {
                floor,
                advanced: started,
                peer_hint: None,
                #[cfg(test)]
                test_wall: None,
            }),
            started,
            origin_ms: floor.saturating_mul(1_000),
        }
    }

    pub(crate) fn utc(&self) -> anyhow::Result<u64> {
        // Read after taking the lock so concurrent calls cannot be reordered.
        let mut state = self.state.lock().unwrap();
        let wall = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        #[cfg(test)]
        let wall = state.test_wall.unwrap_or(wall);
        state.observe(wall, Instant::now()).ok_or_else(|| {
            anyhow::anyhow!("device time moved backwards or stalled; check automatic date and time")
        })
    }

    /// Count bytes already exchanged even while new authorizations are blocked.
    pub(crate) fn accounting_time(&self) -> u64 {
        self.utc()
            .unwrap_or_else(|_| self.state.lock().unwrap().floor)
    }

    #[cfg(test)]
    pub(crate) fn set_test_time(&self, wall: Option<u64>) {
        self.state.lock().unwrap().test_wall = wall;
    }

    /// Only for testing signed expiry. At u64::MAX every announcement is expired.
    pub(crate) fn route_time(&self) -> u64 {
        self.utc().unwrap_or(u64::MAX)
    }

    pub(crate) fn measurement_ms(&self) -> u64 {
        self.origin_ms
            .saturating_add(self.started.elapsed().as_millis() as u64)
    }

    pub(crate) fn peer_hint(&self, peer: NodeId, hint: ClockStatus) {
        self.state.lock().unwrap().peer_hint = Some((peer, hint, Instant::now()));
    }

    pub(crate) fn clear_hint(&self, peer: NodeId) {
        let mut state = self.state.lock().unwrap();
        if state.peer_hint.is_some_and(|(id, _, _)| peer == id) {
            state.peer_hint = None;
        }
    }

    pub(crate) fn status(&self, path_live: bool, expires: Option<u64>) -> ClockStatus {
        let Ok(wall) = self.utc() else {
            return ClockStatus::LocalTimeRollback;
        };
        if !path_live {
            if let Some((_, hint, at)) = self.state.lock().unwrap().peer_hint {
                if at.elapsed() < Duration::from_secs(keystone_proto::MAX_CLOCK_SKEW_SECS) {
                    return hint;
                }
            }
            if expires.is_some_and(|expiry| wall >= expiry) {
                return ClockStatus::AnnouncementExpired;
            }
        }
        ClockStatus::Ok
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expiry_survives_sleep_rollback_and_clock_stall() {
        let clock = Clock::new(100);
        let now = clock.started;
        let mut state = clock.state.lock().unwrap();
        assert_eq!(state.observe(100, now), Some(100));
        assert_eq!(state.observe(35_812, now), Some(35_812));
        assert_eq!(state.observe(101, now), None);
        let later = now + Duration::from_secs(4);
        assert_eq!(state.observe(35_812, later), None);
        assert_eq!(state.observe(35_813, later), Some(35_813));
    }
}
