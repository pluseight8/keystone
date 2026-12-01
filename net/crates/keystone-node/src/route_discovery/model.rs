use super::{ReverseHint, TransitSlot, AUTOMATIC_RELAYS, MAX_BRANCHES, SEARCH_WINDOW};
use keystone_proto::identity::{NodeId, NodeIdentity};
use keystone_proto::wire::{NodeAnnouncement, NodeAnnouncementBody, RoleFlags, WireFrame};
use keystone_proto::{Capabilities, ProtocolVersion};

struct Branch {
    anchor: bool,
    shortcut: bool,
    middle: bool,
    outer: bool,
}

#[derive(Debug, Default)]
struct Total {
    with_route: u32,
    with_backup: u32,
    encoded_bytes: usize,
    discovery_window_ms: u128,
}

impl Total {
    fn observe(&mut self, routes: usize, bytes: usize, windows: u128) {
        self.with_route += u32::from(routes > 0);
        self.with_backup += u32::from(routes > 1);
        self.encoded_bytes += bytes;
        self.discovery_window_ms += windows * SEARCH_WINDOW.as_millis();
    }
}

fn sample_announcement() -> NodeAnnouncement {
    let identity = NodeIdentity::from_seed([42; 32]).unwrap();
    NodeAnnouncement::sign(
        &identity,
        NodeAnnouncementBody {
            version: ProtocolVersion::CURRENT,
            node_id: identity.node_id(),
            public_key: identity.public_key(),
            seq_no: 1,
            issued_at_secs: 1,
            expires_at_secs: 300,
            capabilities: Capabilities::new(Capabilities::PARTICIPANT | Capabilities::RELAY),
            roles: RoleFlags::RELAY_NODE,
            transports: Vec::new(),
            exit_policy: None,
            advertised_capacity_hint_kbps: None,
        },
    )
    .unwrap()
}

fn encoded(frame: WireFrame) -> usize {
    frame.encode().unwrap().len()
}

/// Fixed test identities and a seeded edge-availability trace. The model counts
/// search frames with a representative signed body, avoiding transport and app timing.
#[test]
fn seeded_changing_topology_compares_discovery_cost_and_delivery() {
    const SITES: usize = 256;
    const EPOCHS: usize = 32;
    let mut random = 0x4B455953_u32;
    let mut available = |percent: u32| {
        random = random.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        (random >> 8) % 100 < percent
    };
    let announcement = sample_announcement();
    let sample_target = announcement.body.node_id;
    let [origin, anchor, leaf] = [NodeId([1; 32]), NodeId([2; 32]), NodeId([3; 32])];
    let query_id = [8; 16];
    let find = |hop_limit, visited| {
        encoded(WireFrame::RouteFind {
            query_id,
            origin,
            target: sample_target,
            hop_limit,
            visited,
        })
    };
    let found = |path| {
        encoded(WireFrame::RouteFound {
            query_id,
            origin,
            target: sample_target,
            path,
            target_announcement: Some(announcement.clone()),
        })
    };
    let upstream = find(AUTOMATIC_RELAYS, vec![origin]);
    let onward = find(1, vec![origin, anchor]);
    let terminal = find(0, vec![origin, anchor, leaf]);
    let shallow = found(vec![origin, anchor, sample_target]);
    let deep = found(vec![origin, anchor, leaf, sample_target]);
    let pinned_role = encoded(WireFrame::Announce {
        hop_limit: 0,
        announcement,
    });
    let (mut original, mut controlled) = (Total::default(), Total::default());
    let mut peak_terminal_slots = 0;
    for _ in 0..SITES * EPOCHS {
        let branches = [(); MAX_BRANCHES].map(|()| Branch {
            anchor: available(92),
            shortcut: available(25),
            middle: available(80),
            outer: available(84),
        });
        let active = branches.iter().filter(|branch| branch.anchor).count();
        let direct = branches
            .iter()
            .filter(|branch| branch.anchor && branch.shortcut)
            .count();
        let baseline = active * upstream + direct * shallow;
        original.observe(direct, baseline, u128::from(active > 0));
        if active == 0 || direct == MAX_BRANCHES {
            controlled.observe(direct, baseline, u128::from(active > 0));
            continue;
        }
        let mut routes = 0;
        let mut extra = 0;
        for branch in branches.iter().filter(|branch| branch.anchor) {
            extra += upstream;
            if branch.shortcut {
                extra += onward + shallow * 2;
                routes += 1;
            } else if branch.middle {
                extra += onward;
                if branch.outer {
                    extra += terminal + deep * 3 + pinned_role;
                    routes += 1;
                }
            }
        }
        controlled.observe(routes, baseline + extra, 2);
        peak_terminal_slots = peak_terminal_slots.max(routes);
    }
    assert!(controlled.with_route > original.with_route);
    assert!(controlled.with_backup > original.with_backup);
    assert!(controlled.encoded_bytes > original.encoded_bytes);
    assert_eq!(peak_terminal_slots, MAX_BRANCHES);
    println!("{} simulated nodes, {} searches; shallow {original:?}; controlled {controlled:?}; peak terminal: {peak_terminal_slots} active slots and reverse hints ({} and {} bytes per entry, excluding map allocation and vector contents)",
        SITES * 6, SITES * EPOCHS, std::mem::size_of::<TransitSlot>(), std::mem::size_of::<ReverseHint>());
}
