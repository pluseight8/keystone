//! Measure one in-process authenticated record round trip through seal and open.
use keystone_proto::identity::NodeIdentity;
use keystone_proto::session::{respond_e2e_handshake, E2eHandshakeInitiator, E2eInnerMessage};
use keystone_proto::{Capabilities, Result};
use std::hint::black_box;
use std::time::Instant;

fn main() -> Result<()> {
    let identity = NodeIdentity::generate()?;
    let peer = NodeIdentity::generate()?;
    let caps = Capabilities::new(Capabilities::PARTICIPANT | Capabilities::KEY_ROTATION);
    for (size, records) in [(64, 250_000), (1200, 100_000), (12_000, 10_000)] {
        let (handshake, init) = E2eHandshakeInitiator::start(&identity, peer.node_id(), caps)?;
        let (mut rx, resp) = respond_e2e_handshake(&peer, caps, &init)?;
        let mut tx = handshake.finish(&resp)?;
        let payload = E2eInnerMessage::PeerData {
            channel_id: 1,
            data: vec![0x42; size],
        };
        let mut run = || -> Result<()> {
            let frame = tx.seal(black_box(&payload))?;
            let verified = rx.open(black_box(&frame))?;
            assert_eq!(black_box(verified), payload);
            Ok(())
        };
        for _ in 0..1024 {
            run()?
        }
        let start = Instant::now();
        for _ in 0..records {
            run()?
        }
        println!("{size} {records} {}", start.elapsed().as_nanos());
    }
    Ok(())
}
