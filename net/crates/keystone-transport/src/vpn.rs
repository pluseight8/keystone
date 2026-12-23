//! Linux and Android binding to the VPN device selected by the local supervisor.
//! The name alone can be reused after a tunnel has gone away.

use socket2::{Domain, Protocol, Socket, Type};
use std::io;
#[cfg(target_os = "linux")]
use std::net::SocketAddr;
use std::num::NonZeroU32;
use std::str::FromStr;

#[derive(Debug, Clone)]
pub struct VpnInterface {
    name: String,
    index: NonZeroU32,
}

impl FromStr for VpnInterface {
    type Err = &'static str;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        const INVALID: &str = "expected a VPN interface NAME@INDEX";
        let (name, number) = value.split_once('@').ok_or(INVALID)?;
        if matches!(name, "" | "." | ".." | "lo")
            || name.len() > 15
            || !name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
            || number.starts_with('0')
            || !number.bytes().all(|c| c.is_ascii_digit())
        {
            return Err(INVALID);
        }
        let index = number.parse::<NonZeroU32>().map_err(|_| INVALID)?;
        if !(2..=i32::MAX as u32).contains(&index.get()) {
            return Err(INVALID);
        }
        Ok(Self {
            name: name.into(),
            index,
        })
    }
}

impl VpnInterface {
    pub fn bind(&self, socket: &Socket) -> io::Result<()> {
        socket.bind_device(Some(self.name.as_bytes()))?;
        // On Linux both families use SOL_SOCKET/SO_BINDTOIFINDEX.
        if socket.device_index_v4()? != Some(self.index)
            || socket.device()?.as_deref() != Some(self.name.as_bytes())
        {
            return Err(io::Error::new(
                io::ErrorKind::NotFound,
                "VPN device changed",
            ));
        }
        Ok(())
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn check(&self) -> io::Result<()> {
        self.bind(&Socket::new(
            Domain::IPV4,
            Type::DGRAM,
            Some(Protocol::UDP),
        )?)
    }

    #[cfg(target_os = "linux")]
    pub(crate) fn tcp(&self, addr: SocketAddr) -> io::Result<tokio::net::TcpSocket> {
        let socket = Socket::new(Domain::for_address(addr), Type::STREAM, Some(Protocol::TCP))?;
        self.bind(&socket)?;
        socket.set_nonblocking(true)?;
        Ok(tokio::net::TcpSocket::from_std_stream(socket.into()))
    }

    #[cfg(target_os = "linux")]
    pub(crate) fn udp(&self, local: SocketAddr) -> io::Result<std::net::UdpSocket> {
        let socket = Socket::new(Domain::for_address(local), Type::DGRAM, Some(Protocol::UDP))?;
        self.bind(&socket)?;
        socket.bind(&local.into())?;
        socket.set_nonblocking(true)?;
        Ok(socket.into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{FaultProfile, NeighborDialer};
    use keystone_policy::SocketClass;
    use keystone_proto::identity::NodeIdentity;
    use std::time::Duration;

    #[test]
    fn interface_requires_a_name_and_a_canonical_non_loopback_index() {
        for value in ["tun0@2", "wg-office.7@15", "test_vpn@2147483647"] {
            assert!(value.parse::<VpnInterface>().is_ok());
        }
        for value in [
            "tun0",
            "@42",
            "tun0@",
            "tun0@0",
            "lo@1",
            "lo@42",
            "tun0@1",
            "tun0@02",
            "tun0@+2",
            "tun0@2@3",
            "tun0@2147483648",
            "abcdefghijklmno1@2",
            "../tun0@2",
            ".@2",
            "..@2",
            "tun0\0@2",
            "tun 0@2",
            "tun0@2\n",
        ] {
            assert!(value.parse::<VpnInterface>().is_err(), "{value:?}");
        }
    }

    #[tokio::test]
    async fn stale_device_cannot_send_a_quic_attempt_or_a_tls_retry() {
        // The loopback device always has index 1. Construct an invalid selector
        // here to model a known name pointing at a different kernel device.
        let stale = VpnInterface {
            name: "lo".into(),
            index: NonZeroU32::new(2).unwrap(),
        };
        assert!(stale.check().is_err());
        let dialer = NeighborDialer::Vpn(stale);
        let identity = NodeIdentity::from_seed([1; 32]).unwrap();
        let peer = NodeIdentity::from_seed([2; 32]).unwrap().node_id();
        let udp = tokio::net::UdpSocket::bind("127.0.0.1:0").await.unwrap();
        let tcp = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoints = (
            Some(udp.local_addr().unwrap()),
            Some(tcp.local_addr().unwrap()),
        );
        for _ in 0..2 {
            let mut datagram = [0; 1];
            tokio::select! {
                _ = udp.recv_from(&mut datagram) => panic!("sent UDP on the default route"),
                _ = tcp.accept() => panic!("sent TCP on the default route"),
                result = dialer.dial(&identity, Some(peer), endpoints, SocketClass::Own,
                                     FaultProfile::none(), Duration::from_secs(1)) =>
                    assert!(matches!(result, Err(crate::TransportError::Io(_)))),
            }
        }
    }
}
