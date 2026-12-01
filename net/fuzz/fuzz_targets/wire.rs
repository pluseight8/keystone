#![no_main]

use keystone_proto::{session::E2eEnvelope, wire::WireFrame};
use libfuzzer_sys::fuzz_target;

fuzz_target!(|input: &[u8]| {
    if let Ok(frame) = WireFrame::decode(input) {
        let encoded = frame.encode().expect("decoded frame fits the wire limits");
        assert_eq!(WireFrame::decode(&encoded), Ok(frame));
    }
    if let Ok(envelope) = E2eEnvelope::decode(input) {
        let encoded = envelope.encode().expect("decoded envelope is encodable");
        assert_eq!(E2eEnvelope::decode(&encoded), Ok(envelope));
    }
});
