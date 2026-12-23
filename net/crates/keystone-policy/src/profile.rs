//! Underlay classification, Economy/Normal/MaxAssist profiles, transit migration
//! firewall, and contradictory settings validation.

use keystone_proto::wire::{ExitPolicySummary, RoleFlags};
use serde::{Deserialize, Serialize};

/// Socket class separating user's own connections from foreign transit connections.
/// Transport migration rules apply strictly per class: `Transit` MUST NOT migrate
/// onto cellular, metered, roaming, or disallowed links.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum SocketClass {
    Own,
    Transit,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum LinkType {
    Ethernet,
    Wifi,
    Cellular,
    TetheredHotspot,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum ThermalState {
    Nominal,
    Fair,
    Serious,
    Critical,
}

/// Real-time OS-observed properties of the physical underlay network & device state.
/// Note: Wi-Fi is NOT assumed unmetered; `metered`, `tethered`, and `os_data_saver`
/// are tracked independently of network name (SSID).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnderlayState {
    pub link_type: LinkType,
    pub metered: bool,
    pub roaming: bool,
    pub os_data_saver: bool,
    /// Device Battery Saver, independent of billing and the data saver.
    /// Older platform reports omit this flag.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub os_power_saver: bool,
    pub captive_portal: bool,
    /// Opaque interface/network identifier (never assumed permanent for trust).
    pub interface_id: String,
    pub battery_percent: u8,
    pub charging: bool,
    pub thermal: ThermalState,
    /// True when the user's own foreground apps are generating heavy active load.
    pub own_app_active_load: bool,
}

impl Default for UnderlayState {
    fn default() -> Self {
        Self {
            link_type: LinkType::Wifi,
            metered: false,
            roaming: false,
            os_data_saver: false,
            os_power_saver: false,
            captive_portal: false,
            interface_id: "wlan0".into(),
            battery_percent: 100,
            charging: true,
            thermal: ThermalState::Nominal,
            own_app_active_load: false,
        }
    }
}

impl UnderlayState {
    pub fn unknown() -> Self {
        Self {
            link_type: LinkType::Unknown,
            metered: true,
            interface_id: String::new(),
            battery_percent: 0,
            charging: false,
            ..Self::default()
        }
    }

    /// True if the underlay should be treated as cost-sensitive / metered.
    pub fn is_cost_sensitive(&self) -> bool {
        self.metered
            || self.roaming
            || self.os_data_saver
            || matches!(
                self.link_type,
                LinkType::Cellular | LinkType::TetheredHotspot | LinkType::Unknown
            )
    }

    pub fn is_power_limited(&self) -> bool {
        self.os_power_saver || self.thermal >= ThermalState::Serious
    }

    pub fn cellular_metered() -> Self {
        Self {
            link_type: LinkType::Cellular,
            metered: true,
            roaming: false,
            os_data_saver: false,
            os_power_saver: false,
            captive_portal: false,
            interface_id: "rmnet0".into(),
            battery_percent: 75,
            charging: false,
            thermal: ThermalState::Nominal,
            own_app_active_load: false,
        }
    }

    pub fn metered_wifi_hotspot() -> Self {
        Self {
            link_type: LinkType::TetheredHotspot,
            metered: true,
            roaming: false,
            os_data_saver: false,
            os_power_saver: false,
            captive_portal: false,
            interface_id: "wlan0".into(),
            battery_percent: 80,
            charging: false,
            thermal: ThermalState::Nominal,
            own_app_active_load: false,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum ResourceProfile {
    /// Mobile / metered / roaming: zero transit, minimal overhead, full E2E crypto.
    Economy,
    /// Permitted unmetered network: adaptive path probing, bounded voluntary transit.
    Normal,
    /// Explicitly chosen unmetered network: optional no monthly quota, still bounded
    /// by queue/CPU/bandwidth share, own-traffic priority, charging & thermal guards.
    MaxAssist,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NetworkPolicyConfig {
    pub roles: RoleFlags,
    pub preferred_profile: ResourceProfile,
    /// Low-latency mode biases path selection towards p95 RTT & jitter over bulk throughput.
    pub low_latency_mode: bool,
    /// Explicit list of interface IDs (or `"*"` for any verified unmetered non-hotspot link)
    /// where voluntary transit is permitted.
    pub transit_allowed_interfaces: Vec<String>,
    /// Strictly false by default: transit must NEVER run on metered/cellular/hotspot links.
    pub allow_transit_on_metered: bool,
    /// Require AC power for `MaxAssist` (or all transit if desired).
    pub assist_only_while_charging: bool,
    /// Pause transit if battery drops below this threshold while unplugged.
    pub min_battery_percent_for_transit: u8,
    /// Daily transit byte cap (`None` = no daily cap in MaxAssist; still bounded by rate/queues).
    pub daily_transit_quota_bytes: Option<u64>,
    /// Monthly transit byte cap (`None` = no monthly cap in MaxAssist).
    pub monthly_transit_quota_bytes: Option<u64>,
    /// Maximum transit throughput cap (bytes/sec) so channel/CPU are never saturated.
    pub max_transit_bytes_per_sec: u64,
    /// Maximum transit queue bytes before tail/shed drop.
    pub max_transit_queue_bytes: usize,
    /// Share of transit bandwidth allowed when own apps are actively loaded (0..=100).
    pub transit_share_under_own_load_pct: u8,
    /// Block own protected traffic outside tunnel when no authenticated path is available.
    pub strict_kill_switch: bool,
    /// Explicit exit policy required if `roles.exit == true`.
    pub exit_policy: Option<ExitPolicySummary>,
    /// Explicitly authorized personal peer NodeIds allowed to reach local home services.
    pub allowed_own_device_peers: Vec<String>,
}

impl Default for NetworkPolicyConfig {
    fn default() -> Self {
        Self {
            roles: RoleFlags::PARTICIPANT_ONLY,
            preferred_profile: ResourceProfile::Normal,
            low_latency_mode: false,
            transit_allowed_interfaces: vec!["*".into()],
            allow_transit_on_metered: false,
            assist_only_while_charging: false,
            min_battery_percent_for_transit: 30,
            daily_transit_quota_bytes: Some(2 * 1024 * 1024 * 1024), // 2 GiB/day default in Normal
            monthly_transit_quota_bytes: Some(30 * 1024 * 1024 * 1024), // 30 GiB/month default
            max_transit_bytes_per_sec: 10 * 1024 * 1024,             // 10 MiB/s ceiling
            max_transit_queue_bytes: 256 * 1024,                     // 256 KiB short queue
            transit_share_under_own_load_pct: 15,
            strict_kill_switch: true,
            exit_policy: None,
            allowed_own_device_peers: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum AssistPauseReason {
    RoleDisabled,
    MeteredOrCellularLink,
    Roaming,
    OsDataSaverActive,
    TetheredHotspot,
    CaptivePortal,
    InterfaceNotPermitted,
    NotCharging,
    LowBattery,
    ThermalThrottling,
    RateLimit,
    DailyQuotaReached,
    MonthlyQuotaReached,
    ClockRollback,
    OsPowerSaverActive,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct TransitDecision {
    pub allowed: bool,
    pub pause_reason: Option<AssistPauseReason>,
    /// True if all existing transit connections and queued transit packets MUST be
    /// dropped immediately (e.g. Wi-Fi -> Cellular switch).
    pub tear_down_existing_transit: bool,
    /// Effective transit rate cap in bytes/sec (reduced under own app load).
    pub effective_rate_bps: u64,
}

impl TransitDecision {
    fn blocked(reason: AssistPauseReason) -> Self {
        Self {
            allowed: false,
            pause_reason: Some(reason),
            tear_down_existing_transit: true,
            effective_rate_bps: 0,
        }
    }
}

/// Effective runtime parameters computed from `NetworkPolicyConfig` + `UnderlayState` + quotas.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EffectivePolicy {
    pub active_profile: ResourceProfile,
    pub transit: TransitDecision,
    pub exit_allowed: bool,
    pub exit_rate_bytes_per_sec: u64,
    pub keepalive_interval_secs: u64,
    pub probe_interval_secs: u64,
    pub max_backup_paths: usize,
    pub max_overhead_ratio_pct: u8,
    pub reconnect_initial_backoff_ms: u64,
    pub reconnect_max_backoff_ms: u64,
}

impl NetworkPolicyConfig {
    /// Compute the effective policy for the current underlay and accumulated transit usage.
    /// Security and user cost constraints ALWAYS override performance preferences.
    pub fn evaluate(
        &self,
        underlay: &UnderlayState,
        daily_transit_used: u64,
        monthly_transit_used: u64,
    ) -> EffectivePolicy {
        let active_profile = if underlay.is_cost_sensitive()
            || underlay.captive_portal
            || underlay.is_power_limited()
        {
            ResourceProfile::Economy
        } else {
            self.preferred_profile
        };

        let assistance = self.evaluate_assistance(
            underlay,
            active_profile,
            daily_transit_used,
            monthly_transit_used,
        );
        let transit = if self.roles.relay {
            assistance
        } else {
            TransitDecision::blocked(AssistPauseReason::RoleDisabled)
        };
        let exit_allowed = self.roles.exit
            && self.exit_policy.is_some()
            && assistance.allowed
            && !underlay.is_cost_sensitive();
        let exit_rate_bytes_per_sec = if exit_allowed {
            assistance.effective_rate_bps
        } else {
            0
        };

        match active_profile {
            ResourceProfile::Economy => EffectivePolicy {
                active_profile,
                transit,
                exit_allowed,
                exit_rate_bytes_per_sec,
                keepalive_interval_secs: 90,
                probe_interval_secs: 120,
                max_backup_paths: 1,
                max_overhead_ratio_pct: 5,
                reconnect_initial_backoff_ms: 1_500,
                reconnect_max_backoff_ms: 60_000,
            },
            ResourceProfile::Normal => EffectivePolicy {
                active_profile,
                transit,
                exit_allowed,
                exit_rate_bytes_per_sec,
                keepalive_interval_secs: 25,
                probe_interval_secs: if self.low_latency_mode { 10 } else { 20 },
                max_backup_paths: 1,
                max_overhead_ratio_pct: 10,
                reconnect_initial_backoff_ms: 500,
                reconnect_max_backoff_ms: 15_000,
            },
            ResourceProfile::MaxAssist => EffectivePolicy {
                active_profile,
                transit,
                exit_allowed,
                exit_rate_bytes_per_sec,
                keepalive_interval_secs: 20,
                probe_interval_secs: if self.low_latency_mode { 10 } else { 15 },
                max_backup_paths: 1,
                max_overhead_ratio_pct: 10,
                reconnect_initial_backoff_ms: 500,
                reconnect_max_backoff_ms: 15_000,
            },
        }
    }

    fn evaluate_assistance(
        &self,
        underlay: &UnderlayState,
        active_profile: ResourceProfile,
        daily_transit_used: u64,
        monthly_transit_used: u64,
    ) -> TransitDecision {
        if underlay.captive_portal {
            return TransitDecision::blocked(AssistPauseReason::CaptivePortal);
        }
        if underlay.roaming {
            return TransitDecision::blocked(AssistPauseReason::Roaming);
        }
        if underlay.os_data_saver {
            return TransitDecision::blocked(AssistPauseReason::OsDataSaverActive);
        }
        if underlay.link_type == LinkType::TetheredHotspot {
            return TransitDecision::blocked(AssistPauseReason::TetheredHotspot);
        }
        if (underlay.metered
            || matches!(underlay.link_type, LinkType::Cellular | LinkType::Unknown))
            && !self.allow_transit_on_metered
        {
            return TransitDecision::blocked(AssistPauseReason::MeteredOrCellularLink);
        }
        if !self
            .transit_allowed_interfaces
            .iter()
            .any(|i| i == &underlay.interface_id || (i == "*" && !underlay.is_cost_sensitive()))
        {
            return TransitDecision::blocked(AssistPauseReason::InterfaceNotPermitted);
        }
        if underlay.thermal >= ThermalState::Serious {
            return TransitDecision::blocked(AssistPauseReason::ThermalThrottling);
        }
        if underlay.os_power_saver {
            return TransitDecision::blocked(AssistPauseReason::OsPowerSaverActive);
        }
        if self.assist_only_while_charging && !underlay.charging {
            return TransitDecision::blocked(AssistPauseReason::NotCharging);
        }
        if !underlay.charging && underlay.battery_percent < self.min_battery_percent_for_transit {
            return TransitDecision::blocked(AssistPauseReason::LowBattery);
        }
        if let Some(daily_cap) = self.daily_transit_quota_bytes {
            if daily_transit_used >= daily_cap {
                return TransitDecision::blocked(AssistPauseReason::DailyQuotaReached);
            }
        }
        if let Some(monthly_cap) = self.monthly_transit_quota_bytes {
            if monthly_transit_used >= monthly_cap {
                return TransitDecision::blocked(AssistPauseReason::MonthlyQuotaReached);
            }
        }
        if active_profile == ResourceProfile::Economy && !self.allow_transit_on_metered {
            return TransitDecision::blocked(AssistPauseReason::MeteredOrCellularLink);
        }

        // Even in MaxAssist without monthly quota, we cap rate and yield to own-app load.
        let mut rate = self.max_transit_bytes_per_sec;
        if underlay.own_app_active_load {
            let pct = self.transit_share_under_own_load_pct.min(100) as u128;
            rate = ((rate as u128 * pct) / 100) as u64;
        }
        if underlay.thermal == ThermalState::Fair {
            rate /= 2;
        }

        if rate == 0 {
            return TransitDecision::blocked(AssistPauseReason::RateLimit);
        }

        TransitDecision {
            allowed: true,
            pause_reason: None,
            tear_down_existing_transit: false,
            effective_rate_bps: rate,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ConflictSeverity {
    Warning,
    Error,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SettingConflict {
    pub code: String,
    pub severity: ConflictSeverity,
    pub message: String,
}

/// Detect contradictory or unsafe combinations of user settings before applying them.
pub fn validate_settings(
    cfg: &NetworkPolicyConfig,
    underlay: &UnderlayState,
    has_contacts_or_bootstrap: bool,
) -> Vec<SettingConflict> {
    let mut conflicts = Vec::new();
    if cfg.roles.exit && cfg.exit_policy.is_none() {
        conflicts.push(SettingConflict {
            code: "EXIT_WITHOUT_POLICY".into(),
            severity: ConflictSeverity::Error,
            message: "Internet exit role requires an explicit exit policy".into(),
        });
    }
    if cfg.allow_transit_on_metered && cfg.preferred_profile == ResourceProfile::Economy {
        conflicts.push(SettingConflict {
            code: "TRANSIT_ON_METERED_WITH_ECONOMY".into(),
            severity: ConflictSeverity::Warning,
            message: "Economy profile conflicts with allowing transit on metered connections"
                .into(),
        });
    }
    if cfg.preferred_profile == ResourceProfile::MaxAssist && underlay.is_cost_sensitive() {
        conflicts.push(SettingConflict {
            code: "MAX_ASSIST_ON_METERED_LINK".into(),
            severity: ConflictSeverity::Warning,
            message:
                "MaxAssist is paused automatically because the current link is metered/cellular"
                    .into(),
        });
    }
    if cfg.roles.relay && cfg.assist_only_while_charging && !underlay.charging {
        conflicts.push(SettingConflict {
            code: "ASSIST_WAITING_FOR_CHARGER".into(),
            severity: ConflictSeverity::Warning,
            message: "Network assist is enabled only while charging; transit is currently paused"
                .into(),
        });
    }
    if cfg.strict_kill_switch && !has_contacts_or_bootstrap {
        conflicts.push(SettingConflict {
            code: "KILL_SWITCH_NO_PEERS".into(),
            severity: ConflictSeverity::Error,
            message: "Strict kill switch with zero contacts or bootstrap sources will block all protected traffic".into(),
        });
    }
    if cfg.max_transit_queue_bytes > 4 * 1024 * 1024 {
        conflicts.push(SettingConflict {
            code: "EXCESSIVE_TRANSIT_QUEUE".into(),
            severity: ConflictSeverity::Warning,
            message:
                "Transit queue > 4 MiB increases bufferbloat and violates bounded-queue guidance"
                    .into(),
        });
    }
    conflicts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn battery_saver_reports_are_optional_strict_and_independent_of_cost() {
        let mut link = UnderlayState::default();
        let mut legacy = serde_json::to_value(&link).unwrap();
        assert!(legacy.get("os_power_saver").is_none());
        assert_eq!(
            serde_json::from_value::<UnderlayState>(legacy.clone()).unwrap(),
            link
        );
        link.os_power_saver = true;
        legacy["os_power_saver"] = true.into();
        assert_eq!(
            serde_json::from_value::<UnderlayState>(legacy.clone()).unwrap(),
            link
        );
        assert_eq!(serde_json::to_value(&link).unwrap(), legacy);
        assert!(!link.is_cost_sensitive());
        for invalid in [serde_json::Value::Null, 1.into(), "false".into()] {
            legacy["os_power_saver"] = invalid;
            assert!(serde_json::from_value::<UnderlayState>(legacy.clone()).is_err());
        }
    }

    #[test]
    fn device_limits_reduce_probes_and_suspend_both_assistance_roles() {
        let cfg = NetworkPolicyConfig {
            roles: RoleFlags::RELAY_AND_EXIT,
            exit_policy: Some(ExitPolicySummary::default()),
            preferred_profile: ResourceProfile::MaxAssist,
            low_latency_mode: true,
            allow_transit_on_metered: true,
            ..Default::default()
        };
        let mut link = UnderlayState::default();
        let before = cfg.evaluate(&link, 0, 0);
        assert!(before.transit.allowed && before.exit_allowed);
        assert_eq!(before.probe_interval_secs, 10);
        for (saver, thermal, reason) in [
            (
                true,
                ThermalState::Nominal,
                AssistPauseReason::OsPowerSaverActive,
            ),
            (
                true,
                ThermalState::Serious,
                AssistPauseReason::ThermalThrottling,
            ),
            (
                false,
                ThermalState::Critical,
                AssistPauseReason::ThermalThrottling,
            ),
        ] {
            link.os_power_saver = saver;
            link.thermal = thermal;
            let active = cfg.evaluate(&link, 0, 0);
            assert_eq!(active.active_profile, ResourceProfile::Economy);
            assert_eq!(active.probe_interval_secs, 120);
            assert_eq!(active.transit.pause_reason, Some(reason));
            assert!(active.transit.tear_down_existing_transit);
            assert!(!active.transit.allowed && !active.exit_allowed);
            assert_eq!(active.exit_rate_bytes_per_sec, 0);
        }
        link.thermal = ThermalState::Fair;
        assert_eq!(
            cfg.evaluate(&link, 0, 0).active_profile,
            ResourceProfile::MaxAssist
        );
        link.thermal = ThermalState::Nominal;
        assert_eq!(cfg.evaluate(&link, 0, 0), before);
    }

    #[test]
    fn wifi_to_cellular_immediately_tears_down_transit_and_switches_to_economy() {
        let mut cfg = NetworkPolicyConfig::default();
        cfg.roles = RoleFlags::RELAY_NODE;
        cfg.preferred_profile = ResourceProfile::MaxAssist;
        cfg.daily_transit_quota_bytes = None;
        cfg.monthly_transit_quota_bytes = None;

        let wifi = UnderlayState::default();
        let eff_wifi = cfg.evaluate(&wifi, 0, 0);
        assert_eq!(eff_wifi.active_profile, ResourceProfile::MaxAssist);
        assert!(eff_wifi.transit.allowed);
        assert!(!eff_wifi.transit.tear_down_existing_transit);

        // Wi-Fi disappears -> Cellular active
        let cell = UnderlayState::cellular_metered();
        let eff_cell = cfg.evaluate(&cell, 0, 0);
        assert_eq!(eff_cell.active_profile, ResourceProfile::Economy);
        assert!(!eff_cell.transit.allowed);
        assert!(eff_cell.transit.tear_down_existing_transit);
        assert_eq!(
            eff_cell.transit.pause_reason,
            Some(AssistPauseReason::MeteredOrCellularLink)
        );
    }

    #[test]
    fn metered_wifi_and_hotspot_never_assumed_unlimited() {
        let mut cfg = NetworkPolicyConfig::default();
        cfg.roles = RoleFlags::RELAY_NODE;

        let mut metered_wifi = UnderlayState::default();
        metered_wifi.metered = true;
        let eff = cfg.evaluate(&metered_wifi, 0, 0);
        assert_eq!(eff.active_profile, ResourceProfile::Economy);
        assert!(!eff.transit.allowed);
        assert!(eff.transit.tear_down_existing_transit);

        let hotspot = UnderlayState::metered_wifi_hotspot();
        let eff_hs = cfg.evaluate(&hotspot, 0, 0);
        assert!(!eff_hs.transit.allowed);
        assert_eq!(
            eff_hs.transit.pause_reason,
            Some(AssistPauseReason::TetheredHotspot)
        );
    }

    #[test]
    fn thermal_and_charging_and_own_load_govern_max_assist() {
        let mut cfg = NetworkPolicyConfig::default();
        cfg.roles = RoleFlags::RELAY_NODE;
        cfg.preferred_profile = ResourceProfile::MaxAssist;
        cfg.assist_only_while_charging = true;
        cfg.max_transit_bytes_per_sec = 10_000_000;
        cfg.transit_share_under_own_load_pct = 10;

        let mut u = UnderlayState::default();
        u.own_app_active_load = true;
        let eff_load = cfg.evaluate(&u, 0, 0);
        assert!(eff_load.transit.allowed);
        assert_eq!(eff_load.transit.effective_rate_bps, 1_000_000);

        u.charging = false;
        let eff_unplugged = cfg.evaluate(&u, 0, 0);
        assert!(!eff_unplugged.transit.allowed);
        assert_eq!(
            eff_unplugged.transit.pause_reason,
            Some(AssistPauseReason::NotCharging)
        );

        u.charging = true;
        u.thermal = ThermalState::Serious;
        let eff_hot = cfg.evaluate(&u, 0, 0);
        assert!(!eff_hot.transit.allowed);
        assert_eq!(
            eff_hot.transit.pause_reason,
            Some(AssistPauseReason::ThermalThrottling)
        );
    }

    #[test]
    fn exit_only_respects_resource_limits_and_empty_interface_allowlist() {
        let mut cfg = NetworkPolicyConfig {
            roles: RoleFlags::EXIT_NODE,
            exit_policy: Some(ExitPolicySummary::default()),
            assist_only_while_charging: true,
            ..Default::default()
        };
        let mut link = UnderlayState::default();
        let allowed = cfg.evaluate(&link, 0, 0);
        assert!(allowed.exit_allowed);
        assert_eq!(
            allowed.exit_rate_bytes_per_sec,
            cfg.max_transit_bytes_per_sec
        );
        link.charging = false;
        let denied = cfg.evaluate(&link, 0, 0);
        assert!(!denied.exit_allowed);
        assert_eq!(denied.exit_rate_bytes_per_sec, 0);
        link.charging = true;
        let denied = cfg.evaluate(&link, u64::MAX, 0);
        assert!(!denied.exit_allowed);
        assert_eq!(denied.exit_rate_bytes_per_sec, 0);
        cfg.transit_allowed_interfaces.clear();
        let denied = cfg.evaluate(&link, 0, 0);
        assert!(!denied.exit_allowed);
        assert_eq!(denied.exit_rate_bytes_per_sec, 0);
    }

    #[test]
    fn zero_own_load_share_pauses_assistance() {
        let cfg = NetworkPolicyConfig {
            roles: RoleFlags::RELAY_NODE,
            transit_share_under_own_load_pct: 0,
            ..Default::default()
        };
        let link = UnderlayState {
            own_app_active_load: true,
            ..Default::default()
        };
        assert_eq!(
            cfg.evaluate(&link, 0, 0).transit.pause_reason,
            Some(AssistPauseReason::RateLimit)
        );
    }

    #[test]
    fn relay_role_never_implicitly_enables_exit() {
        let mut cfg = NetworkPolicyConfig::default();
        cfg.roles = RoleFlags::RELAY_NODE;
        let eff = cfg.evaluate(&UnderlayState::default(), 0, 0);
        assert!(eff.transit.allowed);
        assert!(!eff.exit_allowed);
        assert_eq!(eff.exit_rate_bytes_per_sec, 0);
    }
}
