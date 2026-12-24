//! Local participation never installs routes, starts an exit or writes a key.
use anyhow::{ensure, Context, Result};
use keystone_node::{
    node::nearby::{LinkPeer, Nearby, GROUP},
    KeystoneNode, NodeConfig, StaticContact,
};
use keystone_policy::UnderlayState;
use std::net::{Ipv4Addr, UdpSocket};
use std::path::Path;
use std::time::Duration;
use tokio::io::AsyncBufReadExt;

fn selected_address(scope: Option<&keystone_transport::VpnInterface>) -> Result<Ipv4Addr> {
    // UDP connect selects a route without sending a datagram.
    let socket = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0))?;
    if let Some(vpn) = scope {
        vpn.bind(&socket2::SockRef::from(&socket))?;
    }
    socket.connect((GROUP, 1))?;
    let std::net::IpAddr::V4(ip) = socket.local_addr()?.ip() else {
        anyhow::bail!("IPv4 required")
    };
    ensure!(ip.is_private(), "no private LAN selected");
    Ok(ip)
}

async fn primary_network(scope: Option<&keystone_transport::VpnInterface>) -> Result<String> {
    let source = selected_address(scope)?;
    let result = tokio::process::Command::new("ip")
        .args(["-j", "-details", "address", "show", "up"])
        .kill_on_drop(true)
        .output()
        .await?;
    ensure!(result.status.success(), "cannot read local address");
    let rows: Vec<serde_json::Value> = serde_json::from_slice(&result.stdout)?;
    // A split tunnel can leave the multicast route on Ethernet. Inspect all
    // active interfaces before choosing the first matching LAN address.
    if scope.is_none() {
        for row in &rows {
            let info = &row["linkinfo"];
            let tunnel = match info["info_kind"].as_str() {
                Some("wireguard" | "amneziawg") => true,
                Some("tun") => info["info_data"]["type"] != "tap",
                _ => false,
            };
            ensure!(!tunnel, "VPN detected; stop direct LAN discovery");
        }
    }
    for item in rows {
        if scope.map_or_else(
            || item["link_type"] != "ether",
            |vpn| item["ifname"] != vpn.name(),
        ) || !item["flags"]
            .as_array()
            .is_some_and(|flags| flags.iter().any(|f| f == "MULTICAST"))
        {
            continue;
        }
        for addr in item["addr_info"].as_array().into_iter().flatten() {
            if addr["local"] == source.to_string() {
                let prefix = addr["prefixlen"].as_u64().context("missing local prefix")?;
                return Ok(format!("{source}/{prefix}"));
            }
        }
    }
    anyhow::bail!("select a multicast-capable local network")
}

enum Host {
    Local(Nearby, String),
    Pinned(KeystoneNode, keystone_proto::identity::NodeId),
}

pub async fn run(
    state_dir: &Path,
    contact: Option<StaticContact>,
    link_peer: Option<LinkPeer>,
    vpn_interface: Option<keystone_transport::VpnInterface>,
    ephemeral: bool,
    vpn_discovery: Option<keystone_transport::VpnInterface>,
) -> Result<()> {
    let scope = vpn_discovery.as_ref();
    ensure!(
        scope.is_none() || ephemeral,
        "VPN discovery requires a session key"
    );
    ensure!(
        vpn_interface.is_none() || (contact.is_some() && link_peer.is_none()),
        "VPN binding requires a pinned contact without LAN discovery"
    );
    let identity = if ephemeral {
        ensure!(contact.is_none() && link_peer.is_none(), "LAN only");
        keystone_proto::identity::NodeIdentity::generate()?
    } else {
        crate::cli_state::existing_identity(state_dir)?
    };
    // Subscribe before reading the initial state. No periodic ip subprocess.
    let mut observer = if contact.is_none() {
        Some(
            tokio::process::Command::new("ip")
                .args(["monitor", "link", "address", "route"])
                .stdout(std::process::Stdio::piped())
                .kill_on_drop(true)
                .spawn()?,
        )
    } else {
        None
    };
    let mut changes = observer
        .as_mut()
        .and_then(|child| child.stdout.take())
        .map(|pipe| tokio::io::BufReader::new(pipe).lines());
    let host = if let Some(contact) = contact {
        let pin = contact.node_id.context("missing pin")?;
        ensure!(
            pin != identity.node_id(),
            "contact must be another participant"
        );
        let mut cfg = NodeConfig::test_participant("Keystone");
        cfg.initial_underlay = UnderlayState::unknown();
        cfg.static_contacts = vec![contact];
        Host::Pinned(
            super::start_client(identity, cfg, vpn_interface).await?,
            pin,
        )
    } else {
        let network = primary_network(scope).await?;
        Host::Local(
            if let Some(vpn) = scope {
                Nearby::start_vpn(identity, &network, vpn.clone()).await?
            } else {
                Nearby::start_with_link(identity, &network, link_peer).await?
            },
            network,
        )
    };
    let mut previous = false;
    let mut tick = tokio::time::interval(Duration::from_secs(2));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let watch = async {
        loop {
            let changed = match changes.as_mut() {
                Some(lines) => tokio::select! {
                    _=tick.tick()=>false,
                    line=lines.next_line()=> {
                        ensure!(line?.is_some(),"link observer stopped");
                        true
                    },
                },
                None => {
                    tick.tick().await;
                    false
                }
            };
            let count = match &host {
                Host::Local(session, address) => {
                    if changed {
                        ensure!(
                            primary_network(scope).await? == *address,
                            "local network changed"
                        );
                        continue;
                    }
                    ensure!(
                        address
                            .split_once('/')
                            .is_some_and(|(addr, _)| selected_address(scope)
                                .is_ok_and(|ip| ip.to_string() == addr)),
                        "local address changed"
                    );
                    session.neighbors().await?
                }
                Host::Pinned(node, pin) => usize::from(node.has_neighbor(*pin).await),
            };
            let state = if count > 0 {
                "connected"
            } else if previous {
                "reconnecting"
            } else {
                "connecting"
            };
            previous |= count > 0;
            println!("{}", serde_json::json!({"state":state,"neighbors":count}));
        }
    };
    let result = tokio::select! {
        result=watch=>result,
        done=tokio::signal::ctrl_c()=>Ok(done?),
    };
    match host {
        Host::Local(session, _) => session.shutdown().await,
        Host::Pinned(node, _) => node.shutdown().await,
    }
    result
}
