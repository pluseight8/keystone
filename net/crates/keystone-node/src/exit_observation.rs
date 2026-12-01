use std::time::{Duration, Instant};

use keystone_proto::identity::NodeId;
use serde::{Deserialize, Serialize};

const FRESH_FOR: Duration = Duration::from_secs(120);

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ProtectionScope {
    #[default]
    Unverified,
    LinuxApplication {
        command: String,
    },
    LinuxSystem,
    AndroidSystem,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct SelectedPath {
    pub exit: NodeId,
    pub session: [u8; 16],
    pub first_hop: NodeId,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PathEvent {
    RelayChanged,
    ExitSessionReestablished,
    ExitChanged,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Event {
    pub kind: PathEvent,
    pub at_unix_ms: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum Reachability {
    Unconfirmed {
        reason: String,
        last_success_unix_ms: Option<u64>,
    },
    Observed {
        last_success_unix_ms: u64,
    },
}

impl Default for Reachability {
    fn default() -> Self {
        Self::Unconfirmed {
            reason: "no exit selected".into(),
            last_success_unix_ms: None,
        }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct ExitConnectivity {
    pub network_reachable: bool,
    pub selected_exit: Option<String>,
    pub identity_verified: bool,
    pub key_epoch: Option<u32>,
    pub recovering: bool,
    pub protection_blocked: bool,
    pub external: Reachability,
    pub last_change: Option<Event>,
}

#[derive(Default)]
pub(crate) struct ExitObservation {
    previous: Option<SelectedPath>,
    received: Option<(SelectedPath, Instant, u64)>,
    last_change: Option<Event>,
}

impl ExitObservation {
    pub(crate) fn selected(&mut self, current: SelectedPath, wall_ms: u64) {
        let kind = self.previous.and_then(|previous| {
            if previous.exit != current.exit {
                Some(PathEvent::ExitChanged)
            } else if previous.session != current.session {
                Some(PathEvent::ExitSessionReestablished)
            } else if previous.first_hop != current.first_hop {
                Some(PathEvent::RelayChanged)
            } else {
                None
            }
        });
        if let Some(kind) = kind {
            self.last_change = Some(Event {
                kind,
                at_unix_ms: wall_ms,
            });
        }
        self.previous = Some(current);
    }

    pub(crate) fn received(&mut self, exit: NodeId, session: [u8; 16], now: Instant, wall_ms: u64) {
        if let Some(path) = self
            .previous
            .filter(|previous| previous.exit == exit && previous.session == session)
        {
            self.received = Some((path, now, wall_ms));
        }
    }

    pub(crate) fn view(
        &self,
        network: bool,
        selected_pin: Option<NodeId>,
        path_live: bool,
        blocks_when_down: bool,
        now: Instant,
    ) -> ExitConnectivity {
        let last_success = self
            .received
            .filter(|(path, _, _)| Some(path.exit) == selected_pin);
        let fresh = last_success.filter(|(old, when, _)| {
            path_live
                && now.saturating_duration_since(*when) < FRESH_FOR
                && self
                    .previous
                    .is_some_and(|p| p.exit == old.exit && p.session == old.session)
        });
        let external = match fresh {
            Some((_, _, at)) => Reachability::Observed {
                last_success_unix_ms: at,
            },
            None => Reachability::Unconfirmed {
                reason: if selected_pin.is_none() {
                    "no exit selected"
                } else if !path_live {
                    "no current authenticated exit path"
                } else if last_success.is_none() {
                    "no successful application reply observed"
                } else {
                    "no recent successful reply for this exit session"
                }
                .into(),
                last_success_unix_ms: last_success.map(|(_, _, ms)| ms),
            },
        };
        ExitConnectivity {
            network_reachable: network,
            selected_exit: selected_pin.map(|pin| pin.to_hex()),
            identity_verified: path_live,
            key_epoch: None,
            recovering: blocks_when_down && !path_live,
            protection_blocked: blocks_when_down && !path_live,
            external,
            last_change: self.last_change,
        }
    }
}

/// Inner headers have already passed IP/TCP/UDP validation. ICMP errors and
/// TCP reset packets do not establish successful external reachability.
pub(crate) fn positive_reply(packet: &[u8], version: u8) -> bool {
    let (header, protocol) = if version == 4 { (20, 9) } else { (40, 6) };
    let Some(segment) = packet.get(header..) else {
        return false;
    };
    match packet.get(protocol) {
        Some(17) => segment.len() > 8,
        Some(6) if segment.len() >= 20 => {
            let flags = segment[13];
            flags & 0x04 == 0
                && (flags & 0x12 == 0x12 || segment.len() > usize::from(segment[12] >> 4) * 4)
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reachability_expires_and_is_tied_to_the_same_exit_session() {
        let mut history = ExitObservation::default();
        let now = Instant::now();
        let initial = SelectedPath {
            exit: NodeId([1; 32]),
            session: [1; 16],
            first_hop: NodeId([2; 32]),
        };
        let view = |history: &ExitObservation, path, live, elapsed| {
            history.view(
                true,
                Some(path),
                live,
                true,
                now + Duration::from_secs(elapsed),
            )
        };
        history.selected(initial, 10);
        assert!(matches!(
            view(&history, initial.exit, true, 0).external,
            Reachability::Unconfirmed {
                last_success_unix_ms: None,
                ..
            }
        ));
        history.received(initial.exit, initial.session, now, 12);
        history.selected(
            SelectedPath {
                first_hop: NodeId([3; 32]),
                ..initial
            },
            14,
        );
        assert!(matches!(
            view(&history, initial.exit, true, 1).external,
            Reachability::Observed { .. }
        ));
        assert_eq!(
            view(&history, initial.exit, true, 1)
                .last_change
                .unwrap()
                .kind,
            PathEvent::RelayChanged
        );
        assert!(matches!(
            view(&history, initial.exit, true, 120).external,
            Reachability::Unconfirmed {
                last_success_unix_ms: Some(12),
                ..
            }
        ));
        let reset = SelectedPath {
            session: [2; 16],
            ..initial
        };
        history.selected(reset, 15);
        history.received(initial.exit, initial.session, now, 16);
        assert!(matches!(
            view(&history, initial.exit, true, 1).external,
            Reachability::Unconfirmed {
                last_success_unix_ms: Some(12),
                ..
            }
        ));
        assert_eq!(
            view(&history, initial.exit, true, 1)
                .last_change
                .unwrap()
                .kind,
            PathEvent::ExitSessionReestablished
        );
        assert!(view(&history, initial.exit, false, 1).protection_blocked);
        let other = SelectedPath {
            exit: NodeId([4; 32]),
            ..reset
        };
        history.selected(other, 17);
        let state = view(&history, other.exit, true, 1);
        assert!(matches!(
            state.external,
            Reachability::Unconfirmed {
                last_success_unix_ms: None,
                ..
            }
        ));
        assert_eq!(state.last_change.unwrap().kind, PathEvent::ExitChanged);
    }
}
