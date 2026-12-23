//! Voluntary Exit egress guard: isolates loopback, home LAN (RFC 1918), link-local,
//! CGNAT, ULA, multicast, cloud metadata, and NAT64-embedded private IPv4 targets.
//!
//! Isolated lab/testbed targets may only be enabled via an explicit `testbed_allowlist`.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};

use ipnet::{IpNet, Ipv4Net, Ipv6Net};
use keystone_proto::wire::ExitPolicySummary;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EgressProtocol {
    Tcp,
    Udp,
    Dns,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EgressDecision {
    Allowed,
    Denied(String),
}

/// Enforces operator exit policy + mandatory private/LAN/loopback isolation.
#[derive(Debug, Clone)]
pub struct EgressGuard {
    policy: ExitPolicySummary,
    /// Optional explicit allowlist ONLY for isolated local testbed verification.
    testbed_allowlist: Vec<SocketAddr>,
    on_link: Option<Vec<IpNet>>,
    denied_prefixes: Vec<IpNet>,
    blocked_v4: Vec<Ipv4Net>,
    blocked_v6: Vec<Ipv6Net>,
    nat64_well_known: Ipv6Net,
}

impl EgressGuard {
    pub fn new(policy: ExitPolicySummary) -> Self {
        let blocked_v4 = vec![
            "0.0.0.0/8".parse().unwrap(),       // Unspecified / current network
            "10.0.0.0/8".parse().unwrap(),      // RFC 1918
            "100.64.0.0/10".parse().unwrap(),   // CGNAT RFC 6598
            "127.0.0.0/8".parse().unwrap(),     // Loopback
            "169.254.0.0/16".parse().unwrap(),  // Link-local & cloud metadata (169.254.169.254)
            "172.16.0.0/12".parse().unwrap(),   // RFC 1918
            "192.0.0.0/24".parse().unwrap(),    // IETF protocol assignments
            "192.0.2.0/24".parse().unwrap(),    // TEST-NET-1
            "192.88.99.0/24".parse().unwrap(),  // Deprecated 6to4 relay anycast
            "198.51.100.0/24".parse().unwrap(), // TEST-NET-2
            "203.0.113.0/24".parse().unwrap(),  // TEST-NET-3
            "192.168.0.0/16".parse().unwrap(),  // RFC 1918
            "198.18.0.0/15".parse().unwrap(),   // Benchmarking
            "224.0.0.0/4".parse().unwrap(),     // Multicast
            "240.0.0.0/4".parse().unwrap(),     // Reserved / broadcast
        ];
        let blocked_v6 = vec![
            "2001::/23".parse().unwrap(), // IETF protocol assignments incl. Teredo
            "2001:db8::/32".parse().unwrap(), // Documentation
            "2002::/16".parse().unwrap(), // 6to4
            "3fff::/20".parse().unwrap(), // Documentation
        ];
        Self {
            policy,
            testbed_allowlist: Vec::new(),
            on_link: Self::interface_networks(),
            denied_prefixes: Vec::new(),
            blocked_v4,
            blocked_v6,
            nat64_well_known: "64:ff9b::/96".parse().unwrap(),
        }
    }

    fn interface_networks() -> Option<Vec<IpNet>> {
        let interfaces = if_addrs::get_if_addrs().ok()?;
        if interfaces.is_empty() {
            return None;
        }
        interfaces
            .into_iter()
            .map(|iface| {
                let prefix = match &iface.addr {
                    if_addrs::IfAddr::V4(v4) => v4.prefixlen,
                    if_addrs::IfAddr::V6(v6) => v6.prefixlen,
                };
                IpNet::new(iface.ip(), prefix).ok()
            })
            .collect()
    }

    pub fn refresh_interfaces(&mut self) {
        self.on_link = Self::interface_networks();
    }

    /// Local routing boundaries, including routed home subnets and site-specific
    /// translation prefixes. These stay private to the exit operator.
    pub fn with_denied_prefixes(mut self, prefixes: Vec<IpNet>) -> Self {
        self.denied_prefixes = prefixes;
        self
    }

    /// Explicitly allow a controlled local test service in an isolated testbed.
    pub fn with_testbed_allowlist(mut self, allowlist: Vec<SocketAddr>) -> Self {
        self.testbed_allowlist = allowlist;
        self
    }

    pub fn policy(&self) -> &ExitPolicySummary {
        &self.policy
    }

    pub fn check_target(&self, proto: EgressProtocol, target: SocketAddr) -> EgressDecision {
        // Protocol check
        match proto {
            EgressProtocol::Tcp if !self.policy.allow_tcp => {
                return EgressDecision::Denied("exit policy disables TCP".into());
            }
            EgressProtocol::Udp if !self.policy.allow_udp => {
                return EgressDecision::Denied("exit policy disables UDP".into());
            }
            EgressProtocol::Dns if !self.policy.allow_dns => {
                return EgressDecision::Denied("exit policy disables DNS".into());
            }
            _ => {}
        }

        // Port check (DNS allowed on port 53 or configured resolver port if allowlisted)
        let lab_target = self.testbed_allowlist.contains(&target);
        if !self.testbed_allowlist.is_empty() && !lab_target {
            return EgressDecision::Denied("outside the testbed socket allowlist".into());
        }
        if target.port() == 0
            || (proto == EgressProtocol::Dns && target.port() != 53 && !lab_target)
            || (proto != EgressProtocol::Dns && !self.policy.allows_port(target.port()))
        {
            return EgressDecision::Denied("port denied by exit policy".into());
        }

        let special = match target.ip() {
            IpAddr::V4(v4) => {
                if !self.policy.allow_ipv4 {
                    return EgressDecision::Denied("exit policy disables IPv4".into());
                }
                self.is_private_or_special_v4(v4)
            }
            IpAddr::V6(v6) => {
                if !self.policy.allow_ipv6 {
                    return EgressDecision::Denied("exit policy disables IPv6".into());
                }
                if let Some(mapped) = v6.to_ipv4_mapped() {
                    if !self.policy.allow_ipv4 {
                        return EgressDecision::Denied("exit policy disables IPv4".into());
                    }
                    self.is_private_or_special_v4(mapped)
                } else if self.nat64_well_known.contains(&v6) {
                    if !(self.policy.allow_nat64 && self.policy.allow_ipv4) {
                        return EgressDecision::Denied("IPv4 via NAT64 disabled".into());
                    }
                    self.is_private_or_special_v4(extract_nat64_ipv4(v6))
                } else {
                    self.is_private_or_special_v6(v6)
                }
            }
        };
        let embedded = match target.ip() {
            IpAddr::V6(ip) if self.nat64_well_known.contains(&ip) => Some(extract_nat64_ipv4(ip)),
            IpAddr::V6(ip) => ip.to_ipv4_mapped(),
            IpAddr::V4(_) => None,
        };
        let local = self.on_link.as_ref().is_none_or(|nets| {
            nets.iter().any(|net| {
                net.contains(&target.ip())
                    || embedded.is_some_and(|v4| net.contains(&IpAddr::V4(v4)))
            })
        });
        if self.denied_prefixes.iter().any(|net| {
            net.contains(&target.ip()) || embedded.is_some_and(|v4| net.contains(&IpAddr::V4(v4)))
        }) {
            return EgressDecision::Denied("excluded by exit operator".into());
        }
        if (special || local) && !lab_target {
            EgressDecision::Denied("private or special destination".into())
        } else {
            EgressDecision::Allowed
        }
    }

    pub fn is_private_or_special_v4(&self, ip: Ipv4Addr) -> bool {
        self.blocked_v4.iter().any(|net| net.contains(&ip))
    }

    pub fn is_private_or_special_v6(&self, ip: Ipv6Addr) -> bool {
        // Permit global unicast 2000::/3. Mapped addresses and the well-known
        // translation prefix have a separate embedded IPv4 check above.
        ip.segments()[0] >> 13 != 1 || self.blocked_v6.iter().any(|net| net.contains(&ip))
    }
}

/// Extract embedded IPv4 address from RFC 6052 `/96` NAT64 IPv6 address (`64:ff9b::a.b.c.d`).
pub fn extract_nat64_ipv4(v6: Ipv6Addr) -> Ipv4Addr {
    let octets = v6.octets();
    Ipv4Addr::new(octets[12], octets[13], octets[14], octets[15])
}

/// Synthesize a NAT64 IPv6 address (`64:ff9b::/96`) from an IPv4 address.
pub fn synthesize_nat64_ipv6(v4: Ipv4Addr) -> Ipv6Addr {
    let o = v4.octets();
    Ipv6Addr::new(
        0x0064,
        0xff9b,
        0,
        0,
        0,
        0,
        u16::from_be_bytes([o[0], o[1]]),
        u16::from_be_bytes([o[2], o[3]]),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn operator_excludes_routed_and_site_translation_prefixes() {
        let guard = EgressGuard::new(ExitPolicySummary::default()).with_denied_prefixes(vec![
            "11.12.13.0/24".parse().unwrap(),
            "2001:abcd:123::/96".parse().unwrap(),
        ]);
        for target in [
            "11.12.13.14:443",
            "[64:ff9b::b0c:d0e]:443",
            "[2001:abcd:123::1]:443",
        ] {
            assert!(matches!(
                guard.check_target(EgressProtocol::Tcp, target.parse().unwrap()),
                EgressDecision::Denied(_)
            ));
        }
    }

    #[test]
    fn public_on_link_prefixes_and_missing_interface_inventory_are_private() {
        let mut guard = EgressGuard::new(ExitPolicySummary::default());
        guard.on_link = Some(vec![
            "2606:4700:abcd::/64".parse().unwrap(),
            "8.9.10.0/24".parse().unwrap(),
        ]);
        for addr in [
            "[2606:4700:abcd::42]:443",
            "8.9.10.23:443",
            "[64:ff9b::809:a17]:443",
        ] {
            assert!(matches!(
                guard.check_target(EgressProtocol::Tcp, addr.parse().unwrap()),
                EgressDecision::Denied(_)
            ));
        }
        guard.on_link = None;
        assert!(matches!(
            guard.check_target(EgressProtocol::Tcp, "1.1.1.1:443".parse().unwrap()),
            EgressDecision::Denied(_)
        ));
    }

    #[test]
    fn blocks_loopback_lan_metadata_ipv4_mapped_and_nat64_private() {
        let mut guard = EgressGuard::new(ExitPolicySummary::default());
        // Address classification must not depend on the CI worker's own
        // interfaces. Missing and public on-link inventory are covered above.
        guard.on_link = Some(vec![
            "10.99.0.0/24".parse().unwrap(),
            "fd00:99::/64".parse().unwrap(),
        ]);

        let blocked = [
            "127.0.0.1:80",
            "192.168.1.1:443",
            "10.0.0.5:443",
            "169.254.169.254:80",
            "[::1]:443",
            "[fe80::1]:443",
            "[fc00::1]:443",
            "[::ffff:127.0.0.1]:80",
            "[64:ff9b::127.0.0.1]:80",
            "[64:ff9b::192.168.0.1]:443",
            "93.184.216.34:25", // Denied SMTP port
        ];
        for addr in blocked {
            let sa: SocketAddr = addr.parse().unwrap();
            assert!(
                matches!(
                    guard.check_target(EgressProtocol::Tcp, sa),
                    EgressDecision::Denied(_)
                ),
                "expected {addr} to be denied"
            );
        }

        // Public IPv4, IPv6, and public NAT64 allowed on 443
        for addr in [
            "93.184.216.34:443",
            "[2606:2800:220:1:248:1893:25c8:1946]:443",
            "[64:ff9b::93.184.216.34]:443",
        ] {
            let sa: SocketAddr = addr.parse().unwrap();
            assert_eq!(
                guard.check_target(EgressProtocol::Tcp, sa),
                EgressDecision::Allowed,
                "expected {addr} to be allowed"
            );
        }
    }

    #[test]
    fn exact_lab_exception_respects_family_and_excludes_all_other_sockets() {
        let local = "127.0.0.1:5349".parse().unwrap();
        let other = "93.184.216.34:443".parse().unwrap();
        let mut policy = ExitPolicySummary::default();
        let guard = EgressGuard::new(policy.clone()).with_testbed_allowlist(vec![local]);
        assert!(matches!(
            guard.check_target(EgressProtocol::Tcp, other),
            EgressDecision::Denied(_)
        ));
        policy.allow_ipv4 = false;
        let guard = EgressGuard::new(policy).with_testbed_allowlist(vec![local]);
        assert!(matches!(
            guard.check_target(EgressProtocol::Dns, local),
            EgressDecision::Denied(_)
        ));
    }

    #[test]
    fn testbed_allowlist_only_opens_exact_controlled_socket() {
        let target: SocketAddr = "127.0.0.1:18080".parse().unwrap();
        let other: SocketAddr = "127.0.0.1:18081".parse().unwrap();
        let guard =
            EgressGuard::new(ExitPolicySummary::default()).with_testbed_allowlist(vec![target]);
        assert_eq!(
            guard.check_target(EgressProtocol::Tcp, target),
            EgressDecision::Allowed
        );
        assert!(matches!(
            guard.check_target(EgressProtocol::Tcp, other),
            EgressDecision::Denied(_)
        ));
    }
}
