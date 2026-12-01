use keystone_proto::identity::NodeIdentity;
use keystone_proto::session::{
    respond_e2e_handshake, E2eEnvelope, E2eHandshakeInitiator, E2eInnerMessage,
};
use keystone_proto::{Capabilities, ProtoError};

const CAPS: Capabilities =
    Capabilities(Capabilities::PARTICIPANT | Capabilities::E2E_PROBE | Capabilities::KEY_ROTATION);

#[test]
fn signed_negotiation_and_rekey_remain_bound_across_restart() {
    // These identities belong exclusively to this in-process fixture.
    let seed = [19; 32];
    let client = NodeIdentity::from_seed(seed).unwrap();
    let exit = NodeIdentity::from_seed([83; 32]).unwrap();
    let (mut initiated, hello) =
        E2eHandshakeInitiator::start(&client, exit.node_id(), CAPS).unwrap();
    let (mut responder, response) = respond_e2e_handshake(&exit, CAPS, &hello).unwrap();

    let mut downgrade = response.clone();
    downgrade.negotiated_capabilities = Capabilities::new(Capabilities::PARTICIPANT);
    assert!(matches!(
        initiated.try_finish(&downgrade),
        Err(ProtoError::InvalidSignature)
    ));
    let mut retired = response.clone();
    retired.negotiated_version.major -= 1;
    assert!(matches!(
        initiated.try_finish(&retired),
        Err(ProtoError::IncompatibleVersion { .. })
    ));
    let mut initiator = initiated.try_finish(&response).unwrap();
    assert!(matches!(
        initiated.try_finish(&response),
        Err(ProtoError::CryptoFailure)
    ));

    let probe = |number| E2eInnerMessage::ProbeReq {
        probe_id: number,
        sent_ms: number,
        pad_bytes: 0,
    };
    let reply = |number| E2eInnerMessage::ProbeResp {
        probe_id: number,
        echo_sent_ms: number,
    };
    initiator.set_rekey_after_packets(3);

    let mut delayed = None;
    for number in 0..72 {
        let data = initiator.seal(&probe(number)).unwrap();
        if number == 1 {
            delayed = Some(data);
            continue;
        }
        assert_eq!(responder.open(&data).unwrap(), probe(number));
        assert_eq!(
            initiator
                .open(&responder.seal(&reply(number)).unwrap())
                .unwrap(),
            reply(number)
        );
    }
    assert_eq!((initiator.epoch(), responder.epoch()), (23, 23));
    assert_eq!(
        responder.open(&delayed.unwrap()),
        Err(ProtoError::DecryptionFailed)
    );

    let old_session = initiator.session_id;
    let last = initiator.seal(&probe(80)).unwrap();
    drop((initiator, responder, client));
    let restarted = NodeIdentity::from_seed(seed).unwrap();
    let (fresh, hello) = E2eHandshakeInitiator::start(&restarted, exit.node_id(), CAPS).unwrap();
    assert_ne!(hello.session_id, old_session);
    let (mut responder, response) = respond_e2e_handshake(&exit, CAPS, &hello).unwrap();
    let mut initiator = fresh.finish(&response).unwrap();
    assert_eq!(responder.open(&last), Err(ProtoError::DecryptionFailed));
    let first = initiator.seal(&probe(81)).unwrap();
    assert!(matches!(
        first,
        E2eEnvelope::Data {
            epoch: 0,
            counter: 0,
            ..
        }
    ));
    assert_eq!(responder.open(&first).unwrap(), probe(81));
}

#[cfg(unix)]
mod process_crash {
    use std::fs::{self, DirBuilder, OpenOptions};
    use std::io::{BufRead, BufReader, Write};
    use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
    use std::os::unix::process::ExitStatusExt;
    use std::path::{Path, PathBuf};
    use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};

    use ring::rand::{SecureRandom, SystemRandom};
    use serde::{de::DeserializeOwned, Serialize};

    use keystone_proto::session::{E2eHandshakeInit, E2eHandshakeResp};

    use super::*;

    const IDENTITY_ENV: &str = "KEYSTONE_CRASH_TEST_IDENTITY";
    const PROCESS_TEST: &str =
        "process_crash::sigkill_mid_rekey_preserves_identity_without_reusing_record_keystream";
    const MARKER: &str = "knp-crash-fixture ";
    const TAG_SIZE: usize = 16;

    struct TemporaryIdentity(PathBuf);

    impl TemporaryIdentity {
        fn create() -> Self {
            let mut suffix = [0; 16];
            let mut seed = [0; 32];
            let rng = SystemRandom::new();
            rng.fill(&mut suffix).unwrap();
            rng.fill(&mut seed).unwrap();
            let directory =
                std::env::temp_dir().join(format!("keystone-crash-test-{}", hex::encode(suffix)));
            DirBuilder::new().mode(0o700).create(&directory).unwrap();
            let fixture = Self(directory);
            OpenOptions::new()
                .create_new(true)
                .write(true)
                .mode(0o600)
                .open(fixture.seed_path())
                .unwrap()
                .write_all(&seed)
                .unwrap();
            fixture
        }

        fn seed_path(&self) -> PathBuf {
            self.0.join("test-identity")
        }
    }

    impl Drop for TemporaryIdentity {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    struct Worker {
        child: Child,
        writer: ChildStdin,
        reader: BufReader<ChildStdout>,
    }

    impl Worker {
        fn start(path: &Path) -> Self {
            let mut child = Command::new(std::env::current_exe().unwrap())
                .args(["--exact", PROCESS_TEST, "--nocapture"])
                .env(IDENTITY_ENV, path)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let reader = BufReader::new(child.stdout.take().unwrap());
            let writer = child.stdin.take().unwrap();
            Self {
                child,
                writer,
                reader,
            }
        }

        fn kill(&mut self) {
            self.child.kill().unwrap();
            assert_eq!(self.child.wait().unwrap().signal(), Some(9));
        }
    }

    impl Drop for Worker {
        fn drop(&mut self) {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }

    fn send<T: Serialize>(out: &mut impl Write, value: &T) {
        writeln!(out, "{MARKER}{}", serde_json::to_string(value).unwrap()).unwrap();
        out.flush().unwrap();
    }

    fn receive<T: DeserializeOwned>(input: &mut impl BufRead) -> T {
        loop {
            let mut line = String::new();
            assert_ne!(
                input.read_line(&mut line).unwrap(),
                0,
                "missing fixture frame"
            );
            if let Some((_, frame)) = line.split_once(MARKER) {
                return serde_json::from_str(frame.trim_end()).unwrap();
            }
        }
    }

    fn persisted_identity(seed_path: impl AsRef<Path>) -> NodeIdentity {
        let bytes = fs::read(seed_path).unwrap();
        NodeIdentity::from_seed(bytes.try_into().unwrap()).unwrap()
    }

    fn exit_identity() -> NodeIdentity {
        // This fixed seed is exclusive to the responder inside this test.
        NodeIdentity::from_seed([97; 32]).unwrap()
    }

    fn probe() -> E2eInnerMessage {
        E2eInnerMessage::ProbeReq {
            probe_id: 1,
            sent_ms: 2,
            pad_bytes: 0,
        }
    }

    fn crash_worker(path: PathBuf) {
        let identity = persisted_identity(path);
        let (handshake, hello) =
            E2eHandshakeInitiator::start(&identity, exit_identity().node_id(), CAPS).unwrap();
        let mut read = std::io::stdin().lock();
        let mut write = std::io::stdout().lock();
        send(&mut write, &hello);
        let response: E2eHandshakeResp = receive(&mut read);
        let mut session = handshake.finish(&response).unwrap();
        session.set_rekey_after_packets(1);
        send(&mut write, &session.seal(&probe()).unwrap());
        send(&mut write, &session.seal(&probe()).unwrap());
        // The parent deliberately kills this process while its new epoch is
        // live locally and the responder has received only the old epoch.
        let mut shutdown = String::new();
        let _ = read.read_line(&mut shutdown);
    }

    fn ciphertext(envelope: &E2eEnvelope, expected_epoch: u32) -> &[u8] {
        let E2eEnvelope::Data {
            epoch,
            counter,
            ciphertext,
            ..
        } = envelope
        else {
            panic!("expected fixture data");
        };
        assert_eq!((*epoch, *counter), (expected_epoch, 0));
        &ciphertext[..ciphertext.len() - TAG_SIZE]
    }

    #[test]
    fn sigkill_mid_rekey_preserves_identity_without_reusing_record_keystream() {
        if let Some(path) = std::env::var_os(IDENTITY_ENV) {
            crash_worker(path.into());
            return;
        }
        let fixture = TemporaryIdentity::create();
        let path = fixture.seed_path();
        let public_pin = persisted_identity(&path).node_id();
        let exit = exit_identity();
        let mut retiring = Worker::start(&path);
        let old_hello: E2eHandshakeInit = receive(&mut retiring.reader);
        assert_eq!(old_hello.initiator_id, public_pin);
        let (mut retired_exit, response) = respond_e2e_handshake(&exit, CAPS, &old_hello).unwrap();
        send(&mut retiring.writer, &response);
        let old_zero: E2eEnvelope = receive(&mut retiring.reader);
        let in_flight_rekey: E2eEnvelope = receive(&mut retiring.reader);
        assert_eq!(retired_exit.open(&old_zero).unwrap(), probe());
        assert_eq!(retired_exit.epoch(), 0);
        retiring.kill();

        let mut fresh = Worker::start(&path);
        let new_hello: E2eHandshakeInit = receive(&mut fresh.reader);
        assert_eq!(new_hello.initiator_id, public_pin);
        assert_ne!(new_hello.session_id, old_hello.session_id);
        assert_ne!(
            new_hello.initiator_ephemeral_x25519,
            old_hello.initiator_ephemeral_x25519
        );
        let (mut new_exit, response) = respond_e2e_handshake(&exit, CAPS, &new_hello).unwrap();
        assert_eq!(new_exit.local_id, exit.node_id());
        assert_eq!(new_exit.remote_id, public_pin);
        send(&mut fresh.writer, &response);
        let new_zero: E2eEnvelope = receive(&mut fresh.reader);
        let new_rekey: E2eEnvelope = receive(&mut fresh.reader);

        // Equal plaintext and the same epoch/counter reuse the nonce. Compare
        // the ciphertext without the AEAD tag so different session AAD cannot
        // mask accidental reuse of the encryption keystream.
        assert_ne!(ciphertext(&old_zero, 0), ciphertext(&new_zero, 0));
        assert_ne!(ciphertext(&in_flight_rekey, 1), ciphertext(&new_rekey, 1));
        assert_eq!(new_exit.open(&old_zero), Err(ProtoError::DecryptionFailed));
        assert_eq!(
            new_exit.open(&in_flight_rekey),
            Err(ProtoError::DecryptionFailed)
        );
        assert_eq!(new_exit.epoch(), 0);
        assert_eq!(new_exit.open(&new_zero).unwrap(), probe());
        assert_eq!(new_exit.open(&new_rekey).unwrap(), probe());
        assert_eq!(new_exit.epoch(), 1);
        assert!(new_exit.open(&new_rekey).is_err());
        fresh.kill();
    }
}
