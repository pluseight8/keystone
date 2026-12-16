//! Portable session policy and health checks shared by the Android JNI bridge
//! and host tests. Only Linux and Android expose the required TUN descriptor.

use std::net::{IpAddr, SocketAddr};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

use anyhow::Result;
use keystone_node::NodeConfig;
use keystone_policy::{NetworkPolicyConfig, ResourceProfile, UnderlayState};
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
// A status is sampled once a second. A suspended phone can advance its
// wall clock without advancing Android's monotonic clock. A clock step
// also requires a new sample before displaying a positive indication.
const STATUS_WINDOW: Duration = Duration::from_secs(5);

#[derive(Clone, Copy)]
struct SampleTime {
    monotonic: Instant,
    wall: SystemTime,
}

impl SampleTime {
    fn now() -> Self {
        Self {
            monotonic: Instant::now(),
            wall: SystemTime::now(),
        }
    }

    fn fresh_at(self, now: Self) -> bool {
        now.monotonic
            .checked_duration_since(self.monotonic)
            .is_some_and(|d| d < STATUS_WINDOW)
            && now
                .wall
                .duration_since(self.wall)
                .is_ok_and(|d| d < STATUS_WINDOW)
    }
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct PathState {
    binding: Binding,
    // Ordered TLS contact that completed both the pinned handshake and
    // endpoint preparation. Zero denotes the primary contact.
    authenticated_contact: Option<usize>,
    // A backup can replace a failed connection on the very same radio.
    revision: u64,
}

impl PathState {
    fn verified_contact(self, internet: bool, exit_verified: bool) -> Option<usize> {
        self.authenticated_contact
            .filter(|_| !internet || exit_verified)
    }
}

struct ScreenCache {
    value: Screen,
    path: PathState,
    sampled: Option<SampleTime>,
    details_until: Instant,
}

impl ScreenCache {
    fn new(status: &'static str, now: SampleTime) -> Self {
        Self {
            value: Screen {
                status,
                details: String::new(),
            },
            path: PathState::default(),
            sampled: Some(now),
            details_until: now.monotonic + DETAILS_WINDOW,
        }
    }

    fn invalidate(&mut self) {
        self.path.revision = self.path.revision.wrapping_add(1);
        self.sampled = None;
        self.value.details.clear();
    }

    fn bind(&mut self, next: Binding) {
        if next != self.path.binding {
            self.path.binding = next;
            self.path.authenticated_contact = None;
            self.invalidate();
        }
    }

    fn set_authenticated(&mut self, opened: Binding, contact: Option<usize>) {
        if opened == self.path.binding && opened.ready && self.path.authenticated_contact != contact
        {
            self.path.authenticated_contact = contact;
            self.invalidate();
        }
    }

    fn publish(&mut self, path: PathState, started: SampleTime, value: Screen) {
        // The node snapshot may have awaited locks while the path changed.
        if path == self.path {
            self.value = value;
            self.sampled = Some(started);
        }
    }

    fn needs_details(&self, now: Instant) -> bool {
        now < self.details_until
    }

    fn read(&mut self, generation: i64, details: bool, now: SampleTime) -> Screen {
        if details {
            // Do not export counters from a previous display interval.
            if !self.needs_details(now.monotonic) {
                self.value.details.clear();
            }
            self.details_until = now.monotonic + DETAILS_WINDOW;
        }
        if self.sampled.is_some_and(|time| !time.fresh_at(now)) {
            // Never resurrect a stale frame after a subsequent clock correction.
            self.invalidate();
        }
        if self.path.binding.generation != generation || self.sampled.is_none() {
            return Screen {
                status: "Session status unavailable",
                details: String::new(),
            };
        }
        if !details {
            return Screen {
                status: self.value.status,
                details: String::new(),
            };
        }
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

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, serde::Deserialize)]
#[serde(try_from = "String")]
enum SessionMode {
    #[default]
    Normal,
    Economy,
    LowLatency,
}

impl TryFrom<String> for SessionMode {
    type Error = &'static str;

    fn try_from(value: String) -> std::result::Result<Self, Self::Error> {
        match value.as_str() {
            "" | "Normal" => Ok(Self::Normal),
            "Economy" => Ok(Self::Economy),
            "Low Latency" => Ok(Self::LowLatency),
            _ => Err("unknown profile mode"),
        }
    }
}

impl SessionMode {
    fn apply(self, policy: &mut NetworkPolicyConfig) {
        // A preference can only change participant scheduling. Leave the
        // current network, system cost limits, roles and trust policy alone.
        policy.preferred_profile = if self == Self::Economy {
            ResourceProfile::Economy
        } else {
            ResourceProfile::Normal
        };
        policy.low_latency_mode = self == Self::LowLatency;
    }
}

fn participant_config(mode: SessionMode) -> NodeConfig {
    let mut cfg = NodeConfig::test_participant("Android");
    mode.apply(&mut cfg.policy);
    cfg.router.low_latency_mode = cfg.policy.low_latency_mode;
    cfg.initial_underlay = UnderlayState::unknown();
    cfg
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

// Local display only. A limit does not change the saved preference or
// imply a different billing status on the underlying network.
fn economy_reason(link: &UnderlayState) -> Option<&'static str> {
    if link.thermal >= keystone_policy::ThermalState::Serious {
        Some("heat")
    } else if link.os_power_saver {
        Some("battery_saver")
    } else if link.os_data_saver {
        Some("data_saver")
    } else if link.captive_portal {
        Some("portal")
    } else if link.roaming {
        Some("roaming")
    } else if link.metered {
        Some("metered")
    } else if link.is_cost_sensitive() {
        Some("network")
    } else {
        None
    }
}

// All four tasks must stay alive for cached verification and counters to be current.
// Only the packet pump stopping implies that the retained internet TUN blocks traffic.
fn current_screen(
    tasks: &[JoinHandle<()>; 4],
    cache: &Mutex<ScreenCache>,
    internet: bool,
    generation: i64,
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
        return screen.read(generation, details, SampleTime::now());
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

    fn later(start: SampleTime, after: Duration) -> SampleTime {
        SampleTime {
            monotonic: start.monotonic + after,
            wall: start.wall + after,
        }
    }

    fn verified_frame() -> Screen {
        Screen {
            status: "Authenticated internet exit",
            details: "verified metrics".to_owned(),
        }
    }

    fn assert_unavailable(cache: &mut ScreenCache, generation: i64, now: SampleTime) {
        for details in [false, true] {
            let screen = cache.read(generation, details, now);
            assert_eq!(screen.status, "Session status unavailable");
            assert!(screen.details.is_empty());
        }
    }

    #[test]
    fn tls_contact_follows_the_authenticated_dial_and_exit_verification() {
        let now = SampleTime::now();
        let mut cache = ScreenCache::new("Recovering", now);
        let link = Binding {
            generation: 4,
            ready: true,
        };
        cache.bind(link);
        assert_eq!(cache.path.verified_contact(true, true), None);
        cache.set_authenticated(link, Some(0));
        let primary = cache.path;
        assert_eq!(primary.verified_contact(true, false), None);
        assert_eq!(primary.verified_contact(true, true), Some(0));
        assert_eq!(primary.verified_contact(false, false), Some(0));
        cache.publish(primary, now, verified_frame());
        cache.set_authenticated(link, Some(3));
        cache.publish(primary, now, verified_frame());
        assert_unavailable(&mut cache, 4, now);
        let backup = cache.path;
        assert_eq!(backup.verified_contact(true, true), Some(3));
        assert_eq!(backup.verified_contact(true, false), None);
        cache.set_authenticated(link, None);
        assert_eq!(cache.path.verified_contact(false, false), None);
        cache.set_authenticated(link, Some(3));
        cache.publish(backup, now, verified_frame());
        assert_unavailable(&mut cache, 4, now);
    }

    #[test]
    fn network_changes_reject_queued_screens_and_stale_authentication() {
        let now = SampleTime::now();
        let mut cache = ScreenCache::new("Recovering", now);
        let wifi = Binding {
            generation: 1,
            ready: true,
        };
        let mobile = Binding {
            generation: 2,
            ready: true,
        };
        cache.bind(wifi);
        cache.set_authenticated(wifi, Some(0));
        let first = cache.path;
        cache.publish(first, now, verified_frame());
        // Metering changed without a rebind.
        cache.bind(wifi);
        assert_eq!(cache.read(1, true, now).details, "verified metrics");
        // Android observed the switch before its worker delivered the update.
        assert_unavailable(&mut cache, 2, now);
        cache.bind(mobile);
        cache.set_authenticated(wifi, Some(0));
        cache.publish(first, now, verified_frame());
        assert!(cache.path.authenticated_contact.is_none());
        assert_unavailable(&mut cache, 2, now);
        cache.set_authenticated(mobile, Some(0));
        let second = cache.path;
        cache.publish(second, now, verified_frame());
        cache.set_authenticated(wifi, None);
        assert_eq!(cache.read(2, true, now).details, "verified metrics");
        // The backup dial succeeds on the same radio during snapshot collection.
        cache.set_authenticated(mobile, None);
        cache.set_authenticated(mobile, Some(1));
        cache.publish(second, now, verified_frame());
        assert_unavailable(&mut cache, 2, now);
        cache.publish(cache.path, now, verified_frame());
        assert_eq!(
            cache.read(2, false, now).status,
            "Authenticated internet exit"
        );
        let lost = Binding {
            generation: 3,
            ready: false,
        };
        cache.bind(lost);
        cache.set_authenticated(lost, Some(0));
        assert!(cache.path.authenticated_contact.is_none());
        assert_unavailable(&mut cache, 3, now);
    }

    #[test]
    fn delayed_or_suspended_sampler_cannot_keep_a_verified_session() {
        let start = SampleTime::now();
        let binding = Binding {
            generation: 8,
            ready: true,
        };
        let delayed = later(start, STATUS_WINDOW);
        let before = later(start, STATUS_WINDOW - Duration::from_millis(1));
        for stale in [
            delayed,
            SampleTime {
                wall: delayed.wall,
                ..start
            },
            SampleTime {
                monotonic: delayed.monotonic,
                ..start
            },
            SampleTime {
                wall: start.wall - Duration::from_secs(1),
                ..start
            },
        ] {
            let mut cache = ScreenCache::new("Recovering", start);
            cache.bind(binding);
            cache.set_authenticated(binding, Some(0));
            let pending = cache.path;
            cache.publish(pending, start, verified_frame());
            assert_eq!(
                cache.read(8, false, before).status,
                "Authenticated internet exit"
            );
            assert_unavailable(&mut cache, 8, stale);
            cache.publish(pending, start, verified_frame());
            assert_unavailable(&mut cache, 8, before);
            cache.publish(cache.path, delayed, verified_frame());
            assert_eq!(cache.read(8, true, delayed).details, "verified metrics");
        }
    }

    #[test]
    fn notification_reads_do_not_extend_the_activity_refresh_window() {
        let start = SampleTime::now();
        let mut cached = ScreenCache::new("Authenticated internet exit", start);
        cached.value.details = "old metrics".to_owned();
        for second in 0..=3600 {
            let now = later(start, Duration::from_secs(second));
            assert_eq!(cached.needs_details(now.monotonic), second < 4);
            cached.publish(cached.path, now, verified_frame());
            if second % 2 == 0 {
                let notification = cached.read(0, false, now);
                assert_eq!(notification.status, "Authenticated internet exit");
                assert!(notification.details.is_empty());
            }
        }
        let resume = later(start, Duration::from_secs(3601));
        assert!(cached.read(0, true, resume).details.is_empty());
        assert!(cached.read(0, true, resume).details.is_empty());
        for frame in 1..=100 {
            let now = later(resume, Duration::from_millis(1500 * frame));
            assert!(cached.needs_details(now.monotonic));
            cached.publish(cached.path, now, verified_frame());
            assert_eq!(cached.read(0, true, now).details, "verified metrics");
        }
        let expired = later(resume, Duration::from_secs(150) + DETAILS_WINDOW);
        assert!(!cached.needs_details(expired.monotonic));
        assert!(cached.read(0, true, expired).details.is_empty());
    }

    #[tokio::test]
    async fn stopped_tasks_cannot_keep_a_verified_screen_or_export_stale_metrics() {
        let cached = Mutex::new(ScreenCache::new(
            "Authenticated internet exit",
            SampleTime::now(),
        ));
        cached.lock().unwrap().value.details = "previous metrics".to_owned();
        for index in 0..4 {
            let mut tasks = std::array::from_fn(|_| tokio::spawn(std::future::pending::<()>()));
            let live = current_screen(&tasks, &cached, true, 0, true);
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
                let inactive = current_screen(&tasks, &cached, internet, 0, true);
                assert_eq!(inactive.status, expected);
                assert!(inactive.details.is_empty());
            }
            for task in tasks {
                task.abort();
            }
        }
    }

    #[test]
    fn modes_follow_actual_policy_and_restore_after_device_or_network_limits() {
        for (requested, interval) in [("Normal", 20), ("Low Latency", 10), ("Economy", 120)] {
            let config = participant_config(SessionMode::try_from(requested.to_owned()).unwrap());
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
                    os_power_saver: true,
                    ..Default::default()
                },
                UnderlayState {
                    thermal: keystone_policy::ThermalState::Serious,
                    ..Default::default()
                },
                UnderlayState {
                    captive_portal: true,
                    ..Default::default()
                },
            ] {
                check(&link, "Economy", 120);
                assert!(economy_reason(&link).is_some());
            }
            check(&UnderlayState::default(), requested, interval);
        }
        assert!(SessionMode::try_from("MaxAssist".to_owned()).is_err());
    }

    #[test]
    fn accounting_and_display_keep_battery_saver_separate_from_network_cost() {
        let mut link = UnderlayState::default();
        assert_eq!(economy_reason(&link), None);
        link.os_power_saver = true;
        assert_eq!(economy_reason(&link), Some("battery_saver"));
        assert!(!link.is_cost_sensitive());
        link.os_data_saver = true;
        link.thermal = keystone_policy::ThermalState::Critical;
        assert_eq!(economy_reason(&link), Some("heat"));
        link.thermal = keystone_policy::ThermalState::Fair;
        assert_eq!(economy_reason(&link), Some("battery_saver"));
        link.os_power_saver = false;
        assert_eq!(economy_reason(&link), Some("data_saver"));
        link.os_data_saver = false;
        assert_eq!(economy_reason(&link), None);
    }

    #[test]
    fn session_choices_change_only_the_two_scheduling_preferences() {
        let mut policy = participant_config(SessionMode::Normal).policy;
        let original = policy.clone();
        for (mode, base, low) in [
            (SessionMode::LowLatency, ResourceProfile::Normal, true),
            (SessionMode::Economy, ResourceProfile::Economy, false),
            (SessionMode::Normal, ResourceProfile::Normal, false),
            (SessionMode::Economy, ResourceProfile::Economy, false),
            (SessionMode::LowLatency, ResourceProfile::Normal, true),
        ] {
            mode.apply(&mut policy);
            let mut expected = original.clone();
            expected.preferred_profile = base;
            expected.low_latency_mode = low;
            assert_eq!(policy, expected);
            let limited = policy.evaluate(&UnderlayState::cellular_metered(), 0, 0);
            assert_eq!(limited.active_profile, ResourceProfile::Economy);
            assert_eq!(limited.probe_interval_secs, 120);
            assert!(!limited.transit.allowed && !limited.exit_allowed);
        }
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
