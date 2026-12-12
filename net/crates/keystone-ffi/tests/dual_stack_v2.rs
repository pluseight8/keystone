use keystone_ffi::{
    ks_v2_ip_connect, ks_v2_ip_interrupt, ks_v2_ip_read, ks_v2_ip_send, ks_v2_node_stop,
};
use keystone_node::ip_link::{IpLink, IpPair, IP_LINK_MTU};
use keystone_node::{KeystoneNode, NodeConfig};
use keystone_proto::identity::NodeIdentity;
use std::net::Ipv6Addr;
use std::sync::mpsc;
use std::time::Duration;

fn checksum(bytes: &[u8]) -> u16 {
    let mut sum = bytes
        .chunks(2)
        .map(|p| u32::from(p[0]) << 8 | u32::from(*p.get(1).unwrap_or(&0)))
        .sum::<u32>();
    while sum > 0xffff {
        sum = (sum & 0xffff) + (sum >> 16);
    }
    !(sum as u16)
}

fn udp6(local: &str, remote: &str) -> Vec<u8> {
    let mut bytes = vec![0; 49];
    bytes[0] = 0x60;
    bytes[5] = 9;
    bytes[6] = 17;
    bytes[7] = 64;
    bytes[8..24].copy_from_slice(&local.parse::<Ipv6Addr>().unwrap().octets());
    bytes[24..40].copy_from_slice(&remote.parse::<Ipv6Addr>().unwrap().octets());
    bytes[40..49].copy_from_slice(&[0x09, 0x29, 0x09, 0x29, 0, 9, 0, 0, 42]);
    let mut pseudo = bytes[8..40].to_vec();
    pseudo.extend([0, 0, 0, 9, 0, 0, 0, 17]);
    pseudo.extend(&bytes[40..]);
    let digest = checksum(&pseudo);
    let digest = if digest == 0 { 0xffff } else { digest };
    bytes[46..48].copy_from_slice(&digest.to_be_bytes());
    bytes
}

fn udp4(local: u8, remote: u8) -> Vec<u8> {
    let mut bytes = vec![0; 29];
    bytes[0] = 0x45;
    bytes[3] = 29;
    bytes[8] = 64;
    bytes[9] = 17;
    bytes[12..20].copy_from_slice(&[192, 0, 2, local, 192, 0, 2, remote]);
    let digest = checksum(&bytes[..20]);
    bytes[10..12].copy_from_slice(&digest.to_be_bytes());
    bytes[20..].copy_from_slice(&[0x09, 0x29, 0x09, 0x29, 0, 9, 0, 0, 41]);
    bytes
}

#[test]
fn assigned_v4_and_v6_share_one_pinned_session_and_reject_other_hosts() {
    exchange("127.0.0.1:0");
}

#[test]
fn both_inner_families_use_one_pinned_ipv6_endpoint() {
    exchange("[::1]:0");
}

fn exchange(listen: &str) {
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    let client = NodeIdentity::generate().unwrap();
    let seed = client.export_seed();
    let local6 = "fd71::1";
    let remote6 = "fd71::2";
    let pairs = vec![
        IpPair {
            local: "192.0.2.2".parse().unwrap(),
            remote: "192.0.2.1".parse().unwrap(),
        },
        IpPair {
            local: remote6.parse().unwrap(),
            remote: local6.parse().unwrap(),
        },
    ];
    let (link, mut queue) = IpLink::new(client.node_id(), pairs).unwrap();
    let mut cfg = NodeConfig::test_participant("peer");
    cfg.bind_tls_tcp = listen.parse().unwrap();
    cfg.ip_link = Some(link);
    let peer = rt
        .block_on(KeystoneNode::start(NodeIdentity::generate().unwrap(), cfg))
        .unwrap();
    assert_eq!(peer.tls_tcp_addr().is_ipv6(), listen.starts_with('['));
    let mut config = serde_json::json!({"peer_id": peer.node_id().to_hex(), "peer_tcp":peer.tls_tcp_addr(),
        "local_ip":"192.0.2.1","remote_ip":"192.0.2.2","local_ipv6":local6});
    let connect = |config: &serde_json::Value| {
        let bytes = serde_json::to_vec(config).unwrap();
        unsafe { ks_v2_ip_connect(seed.as_ptr(), seed.len(), bytes.as_ptr(), bytes.len()) }
    };
    assert_eq!(connect(&config), 0);
    config["remote_ipv6"] = local6.into();
    assert_eq!(connect(&config), 0);
    config["remote_ipv6"] = "ff02::1".into();
    assert_eq!(connect(&config), 0);
    config["remote_ipv6"] = remote6.into();
    let mut wrong_peer = config.clone();
    wrong_peer["peer_id"] = NodeIdentity::generate().unwrap().node_id().to_hex().into();
    assert_eq!(connect(&wrong_peer), 0);
    let h = connect(&config);
    assert_ne!(h, 0);
    let denied = udp6(local6, "fd71::3");
    assert_ne!(
        unsafe { ks_v2_ip_send(h, denied.as_ptr(), denied.len()) },
        0
    );
    let (tx, rx) = mpsc::channel();
    let reader = std::thread::spawn(move || {
        for _ in 0..2 {
            let mut out = [0; IP_LINK_MTU];
            let size = unsafe { ks_v2_ip_read(h, out.as_mut_ptr(), out.len()) };
            if size < 0 {
                return;
            }
            tx.send(out[..size as usize].to_vec()).unwrap();
        }
    });
    let outbound = [udp4(1, 2), udp6(local6, remote6)];
    let inbound = [udp4(2, 1), udp6(remote6, local6)];
    for (out, reply) in outbound.iter().zip(inbound.iter()) {
        assert_eq!(unsafe { ks_v2_ip_send(h, out.as_ptr(), out.len()) }, 0);
        rt.block_on(async {
            let packet = tokio::time::timeout(Duration::from_secs(3), queue.recv())
                .await
                .unwrap()
                .unwrap();
            assert_eq!(packet, *out);
            peer.send_ip_packet(reply.clone()).await.unwrap();
        });
        let result = rx.recv_timeout(Duration::from_secs(3));
        if result.is_err() {
            ks_v2_ip_interrupt(h);
        }
        assert_eq!(result.unwrap(), *reply);
    }
    reader.join().unwrap();
    assert_eq!(ks_v2_node_stop(h), 0);
    rt.block_on(peer.shutdown());
}
