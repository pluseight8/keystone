//! Portable session policy and health checks shared by the Android JNI bridge
//! and host tests. Only Linux and Android expose the required TUN descriptor.

use std::net::{IpAddr, SocketAddr};
use std::sync::Mutex;
use std::time::Duration;

use anyhow::Result;
use keystone_node::NodeConfig;
use keystone_policy::{ResourceProfile, UnderlayState};
use tokio::sync::watch;
use tokio::task::JoinHandle;

#[cfg(any(target_os = "linux", target_os = "android"))]
mod bridge;

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct Binding {
    generation: i64,
    ready: bool,
}

#[derive(Clone)]
struct Screen {
    status: &'static str,
    details: String,
}

// The Activity asks for details every 1.5 s while visible. The service polls
// status even with the screen off. Keep checking the authenticated path then,
// but avoid walking the router, copying its history and building JSON for it.
const DETAILS_WINDOW: Duration = Duration::from_secs(4);

struct ScreenCache {
    value: Screen,
    details_until: std::time::Instant,
}

impl ScreenCache {
    fn new(status: &'static str, now: std::time::Instant) -> Self {
        Self {
            value: Screen {
                status,
                details: String::new(),
            },
            details_until: now + DETAILS_WINDOW,
        }
    }

    fn needs_details(&self, now: std::time::Instant) -> bool {
        now < self.details_until
    }

    fn read(&mut self, details: bool, now: std::time::Instant) -> Screen {
        if !details {
            return Screen {
                status: self.value.status,
                details: String::new(),
            };
        }
        // After a pause, never export counters from a previous display
        // interval, even if the worker has not run its next tick yet.
        if !self.needs_details(now) {
            self.value.details.clear();
        }
        self.details_until = now + DETAILS_WINDOW;
        self.value.clone()
    }
}

// Match VpnProfile before using an address on an Android network. Link-local
// endpoints require interface scope which these portable profiles lack.
fn usable_address(ip: IpAddr) -> bool {
    if ip.is_loopback() || ip.is_unspecified() || ip.is_multicast() {
        return false;
    }
    match ip {
        IpAddr::V4(v4) => !v4.is_broadcast() && !v4.is_link_local(),
        IpAddr::V6(v6) => !v6.is_unicast_link_local() && v6.to_ipv4_mapped().is_none(),
    }
}

fn usable_contact(addr: SocketAddr) -> bool {
    addr.port() != 0
        && usable_address(addr.ip())
        && !matches!(addr, SocketAddr::V6(v6) if v6.scope_id() != 0)
}

// A cost-only update does not retire the own socket. Its separate policy
// watch is processed even when the generation and pinned endpoint are stable.
async fn changed_binding(receiver: &mut watch::Receiver<Binding>, active: Binding) -> bool {
    loop {
        if *receiver.borrow_and_update() != active {
            return true;
        }
        if receiver.changed().await.is_err() {
            return false;
        }
    }
}

#[derive(Default)]
struct ExitHealth {
    inactive_checks: u8,
}

#[derive(Debug, PartialEq, Eq)]
enum ExitAction {
    Wait,
    Repair,
    NextContact,
}

impl ExitHealth {
    fn observe(&mut self, active: bool, has_alternative: bool) -> ExitAction {
        if active {
            self.inactive_checks = 0;
            return ExitAction::Wait;
        }
        if !has_alternative {
            return ExitAction::Repair;
        }
        // A live TLS neighbor can lose its onward route. Allow the node's
        // maintenance loop two more 3 s intervals to recover the pinned exit.
        // Do not block this timer on another discovery through the same hop.
        self.inactive_checks = self.inactive_checks.saturating_add(1);
        if self.inactive_checks >= 3 {
            ExitAction::NextContact
        } else {
            ExitAction::Wait
        }
    }
}

// A billing change can leave the authenticated peer socket in place. Rebase
// the deadline on the last completed probe, even across repeated changes.
async fn wait_for_peer_probe(interval: &mut watch::Receiver<u64>) -> bool {
    let start = tokio::time::Instant::now();
    loop {
        let seconds = *interval.borrow_and_update();
        tokio::select! {
            biased;
            changed = interval.changed() => if changed.is_err() { return false; },
            _ = tokio::time::sleep_until(start + Duration::from_secs(seconds)) => return true,
        }
    }
}

fn participant_config(mode: &str) -> Result<NodeConfig> {
    let mut cfg = NodeConfig::test_participant("Android");
    match mode {
        "" | "Normal" => {}
        "Economy" => cfg.policy.preferred_profile = ResourceProfile::Economy,
        "Low Latency" => cfg.policy.low_latency_mode = true,
        _ => anyhow::bail!("unknown profile mode"),
    }
    cfg.router.low_latency_mode = cfg.policy.low_latency_mode;
    cfg.initial_underlay = UnderlayState::unknown();
    Ok(cfg)
}

// Low Latency shares the Normal resource profile. Only show it while
// the link actually permits that profile, even when the preference persists.
fn active_mode(profile: ResourceProfile, low_latency: bool) -> &'static str {
    match profile {
        ResourceProfile::Economy => "Economy",
        ResourceProfile::Normal if low_latency => "Low Latency",
        ResourceProfile::Normal => "Normal",
        ResourceProfile::MaxAssist => "MaxAssist",
    }
}

// All four tasks must stay alive for cached verification and counters to be current.
// Only the packet pump stopping implies that the retained internet TUN blocks traffic.
fn current_screen(
    tasks: &[JoinHandle<()>; 4],
    cache: &Mutex<ScreenCache>,
    internet: bool,
    details: bool,
) -> Screen {
    let status = if tasks[0].is_finished() {
        if internet {
            "Tunnel unavailable · internet traffic blocked"
        } else {
            "Interface stopped"
        }
    } else if tasks[1..].iter().any(JoinHandle::is_finished) {
        "Session status unavailable"
    } else if let Ok(mut screen) = cache.lock() {
        return screen.read(details, std::time::Instant::now());
    } else {
        "Session status unavailable"
    };
    Screen {
        status,
        details: String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::{timeout, Instant};

    #[test]
    fn portable_addresses_must_identify_unscoped_unicast_destinations() {
        for text in [
            "127.0.0.2",
            "::1",
            "0.0.0.0",
            "::",
            "255.255.255.255",
            "224.0.0.1",
            "ff02::1",
            "169.254.31.9",
            "fe80::3",
            "febf::a",
            "::ffff:10.0.2.2",
        ] {
            let ip = text.parse().unwrap();
            assert!(!usable_address(ip), "{text}");
            assert!(!usable_contact(SocketAddr::new(ip, 443)), "{text}");
        }
        for text in ["10.0.2.2", "192.0.2.3", "fd01::5", "2001:db8::1"] {
            let ip = text.parse().unwrap();
            assert!(usable_address(ip), "{text}");
            assert!(usable_contact(SocketAddr::new(ip, 443)), "{text}");
            assert!(!usable_contact(SocketAddr::new(ip, 0)), "{text}");
        }
        assert!(!usable_contact("[fd01::5%7]:443".parse().unwrap()));
    }

    #[test]
    fn notification_reads_do_not_extend_the_activity_refresh_window() {
        let start = std::time::Instant::now();
        let mut cached = ScreenCache::new("Authenticated internet exit", start);
        cached.value.details = "old metrics".to_owned();
        for second in 0..=3600 {
            let now = start + Duration::from_secs(second);
            assert_eq!(cached.needs_details(now), second < 4);
            if second % 2 == 0 {
                let notification = cached.read(false, now);
                assert_eq!(notification.status, "Authenticated internet exit");
                assert!(notification.details.is_empty());
            }
        }
        let resume = start + Duration::from_secs(3601);
        assert!(cached.read(true, resume).details.is_empty());
        assert!(cached.read(true, resume).details.is_empty());
        cached.value.details = "fresh metrics".to_owned();
        for frame in 1..=100 {
            let now = resume + Duration::from_millis(1500 * frame);
            assert!(cached.needs_details(now));
            assert_eq!(cached.read(true, now).details, "fresh metrics");
        }
        let expired = resume + Duration::from_secs(150) + DETAILS_WINDOW;
        assert!(!cached.needs_details(expired));
        assert!(cached.read(true, expired).details.is_empty());
    }

    #[tokio::test]
    async fn stopped_tasks_cannot_keep_a_verified_screen_or_export_stale_metrics() {
        let cached = Mutex::new(ScreenCache::new(
            "Authenticated internet exit",
            std::time::Instant::now(),
        ));
        cached.lock().unwrap().value.details = "previous metrics".to_owned();
        for index in 0..4 {
            let mut tasks = std::array::from_fn(|_| tokio::spawn(std::future::pending::<()>()));
            let live = current_screen(&tasks, &cached, true, true);
            assert_eq!(live.status, "Authenticated internet exit");
            assert_eq!(live.details, "previous metrics");
            tasks[index].abort();
            assert!((&mut tasks[index]).await.unwrap_err().is_cancelled());
            for internet in [true, false] {
                let expected = match (index, internet) {
                    (0, true) => "Tunnel unavailable · internet traffic blocked",
                    (0, false) => "Interface stopped",
                    _ => "Session status unavailable",
                };
                let inactive = current_screen(&tasks, &cached, internet, true);
                assert_eq!(inactive.status, expected);
                assert!(inactive.details.is_empty());
            }
            for task in tasks {
                task.abort();
            }
        }
    }

    #[test]
    fn modes_follow_actual_policy_and_restore_after_cost_changes() {
        for (requested, interval) in [("Normal", 20), ("Low Latency", 10), ("Economy", 120)] {
            let config = participant_config(requested).unwrap();
            let check = |link: &UnderlayState, expected, seconds| {
                let effective = config.policy.evaluate(link, 0, 0);
                assert_eq!(
                    active_mode(effective.active_profile, config.policy.low_latency_mode),
                    expected
                );
                assert_eq!(effective.probe_interval_secs, seconds);
                assert!(!effective.exit_allowed && !effective.transit.allowed);
            };
            check(&config.initial_underlay, "Economy", 120);
            check(&UnderlayState::default(), requested, interval);
            for link in [
                UnderlayState::cellular_metered(),
                UnderlayState {
                    metered: true,
                    ..Default::default()
                },
                UnderlayState {
                    roaming: true,
                    ..Default::default()
                },
                UnderlayState {
                    os_data_saver: true,
                    ..Default::default()
                },
                UnderlayState {
                    captive_portal: true,
                    ..Default::default()
                },
            ] {
                check(&link, "Economy", 120);
            }
            check(&UnderlayState::default(), requested, interval);
        }
        assert!(participant_config("MaxAssist").is_err());
    }

    #[test]
    fn a_live_neighbor_without_a_route_retires_only_after_three_inactive_checks() {
        let mut health = ExitHealth::default();
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(true, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::NextContact);
    }

    #[test]
    fn an_only_contact_keeps_its_socket_during_extended_route_loss() {
        let mut health = ExitHealth::default();
        for _ in 0..300 {
            assert_eq!(health.observe(false, false), ExitAction::Repair);
        }
        assert_eq!(health.observe(true, false), ExitAction::Wait);
        assert_eq!(health.observe(false, true), ExitAction::Wait);
    }

    #[tokio::test(start_paused = true)]
    async fn policy_stop_cancels_the_pending_probe() {
        let (tx, mut rx) = watch::channel(10);
        drop(tx);
        assert!(!wait_for_peer_probe(&mut rx).await);
    }

    #[tokio::test(start_paused = true)]
    async fn cost_change_defers_pending_probe_without_resetting_its_origin() {
        let (tx, mut rx) = watch::channel(10);
        let start = Instant::now();
        let pending = wait_for_peer_probe(&mut rx);
        tokio::pin!(pending);
        assert!(timeout(Duration::from_secs(5), &mut pending).await.is_err());
        tx.send_replace(120);
        assert!(pending.await);
        assert_eq!(start.elapsed(), Duration::from_secs(120));
    }

    #[tokio::test(start_paused = true)]
    async fn unmetered_recovery_restores_normal_or_low_latency_without_catch_up_burst() {
        for (seconds, elapsed) in [(20, 20), (10, 15)] {
            let (tx, mut rx) = watch::channel(120);
            let start = Instant::now();
            {
                let pending = wait_for_peer_probe(&mut rx);
                tokio::pin!(pending);
                assert!(timeout(Duration::from_secs(15), &mut pending)
                    .await
                    .is_err());
                tx.send_replace(seconds);
                assert!(pending.await);
                assert_eq!(start.elapsed(), Duration::from_secs(elapsed));
            }
            assert!(wait_for_peer_probe(&mut rx).await);
            assert_eq!(start.elapsed(), Duration::from_secs(elapsed + seconds));
        }
    }

    #[tokio::test]
    async fn handover_cancels_even_if_the_change_arrived_before_the_old_dial_polled() {
        let wifi = Binding {
            generation: 1,
            ready: true,
        };
        let mobile = Binding {
            generation: 2,
            ready: true,
        };
        let (source, mut observer) = watch::channel(wifi);
        source.send_replace(mobile);
        assert!(changed_binding(&mut observer, wifi).await);
        assert!(tokio::time::timeout(
            Duration::from_millis(15),
            changed_binding(&mut observer, mobile)
        )
        .await
        .is_err());
        source.send_replace(Binding {
            generation: 3,
            ready: false,
        });
        assert!(changed_binding(&mut observer, mobile).await);
    }
}
