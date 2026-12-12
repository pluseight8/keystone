//! Backpressure before reliable frames enter the single ordered writer.
use std::sync::Arc;
use tokio::sync::{mpsc, Mutex, OwnedSemaphorePermit, Semaphore};

use crate::{Result, TransportError};

pub(crate) const INBOUND_FRAMES: usize = 32;
const OUTBOUND_FRAMES: usize = 16;
const OUTBOUND_BYTES: usize = 16 * 1024;

pub(crate) struct Pending {
    pub bytes: Vec<u8>,
    // Retained through a partially completed transport write.
    _permit: OwnedSemaphorePermit,
}

#[derive(Clone)]
pub(crate) struct ReliableSender {
    tx: mpsc::Sender<Pending>,
    budget: Arc<Semaphore>,
    admission: Arc<Mutex<()>>,
}

impl ReliableSender {
    pub fn new() -> (Self, mpsc::Receiver<Pending>) {
        let (tx, rx) = mpsc::channel(OUTBOUND_FRAMES);
        let budget = Arc::new(Semaphore::new(OUTBOUND_BYTES));
        let admission = Arc::new(Mutex::new(()));
        (
            Self {
                tx,
                budget,
                admission,
            },
            rx,
        )
    }

    // At most one extra encoded record may wait for writer credit. Other
    // callers keep their original frames, in FIFO order, until their turn.
    pub async fn encode_and_send(
        &self,
        encode: impl FnOnce() -> keystone_proto::Result<Vec<u8>>,
    ) -> Result<usize> {
        let _turn = self.admission.lock().await;
        self.send(encode()?).await
    }

    // A QUIC datagram may turn out to need the ordered stream. Reuse its
    // encoding only if we can take the turn immediately.
    pub async fn send_fallback(
        &self,
        frame: &keystone_proto::wire::WireFrame,
        encoded: Vec<u8>,
    ) -> Result<usize> {
        if let Ok(_turn) = self.admission.try_lock() {
            return self.send(encoded).await;
        }
        drop(encoded);
        self.encode_and_send(|| frame.encode()).await
    }

    async fn send(&self, encoded: Vec<u8>) -> Result<usize> {
        let total = 4 + encoded.len();
        // A legal frame larger than the budget occupies the writer exclusively.
        // Cancelling before admission releases both reservations without sending a prefix.
        let permit = self
            .budget
            .clone()
            .acquire_many_owned(total.min(OUTBOUND_BYTES) as u32)
            .await
            .map_err(|_| TransportError::Closed)?;
        let slot = self
            .tx
            .reserve()
            .await
            .map_err(|_| TransportError::Closed)?;
        let mut bytes = Vec::with_capacity(total);
        bytes.extend_from_slice(&(encoded.len() as u32).to_be_bytes());
        bytes.extend_from_slice(&encoded);
        #[cfg(feature = "benchmark-observer")]
        tracing::trace!(target: "knp_queue", admitted = total);
        slot.send(Pending {
            bytes,
            _permit: permit,
        });
        Ok(total)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    use std::future::Future;
    use std::task::{Context, Waker};

    #[tokio::test]
    async fn stalled_writer_only_retains_one_waiting_encoding() {
        let (tx, mut rx) = ReliableSender::new();
        tx.send(vec![0; OUTBOUND_BYTES]).await.unwrap();
        let writing = rx.recv().await.unwrap();
        let encoded = Cell::new(0);
        let mut pending = (1..=64)
            .map(|n| {
                let encoded = &encoded;
                Box::pin(tx.encode_and_send(move || {
                    encoded.set(encoded.get() + 1);
                    Ok(vec![n; OUTBOUND_BYTES])
                }))
            })
            .collect::<Vec<_>>();
        let mut cx = Context::from_waker(Waker::noop());
        for request in &mut pending {
            assert!(request.as_mut().poll(&mut cx).is_pending());
        }
        assert_eq!(encoded.get(), 1);
        // Cancel both the oldest request and a later waiter.
        drop(pending.remove(0));
        drop(pending.remove(1));
        drop(writing);
        for n in [2, 4] {
            assert_eq!(pending.remove(0).await.unwrap(), OUTBOUND_BYTES + 4);
            let frame = rx.recv().await.unwrap();
            assert_eq!(frame.bytes[4], n);
        }
        assert_eq!(encoded.get(), 3);
        assert!(rx.try_recv().is_err());
    }

    #[tokio::test]
    async fn datagram_fallback_takes_its_turn_in_the_same_fifo() {
        let (tx, mut rx) = ReliableSender::new();
        let frame = keystone_proto::wire::WireFrame::Keepalive {
            seq: 42,
            timestamp_ms: 10,
        };
        let bytes = frame.encode().unwrap();
        let mut first = Box::pin(tx.encode_and_send(|| Ok(vec![7; OUTBOUND_BYTES])));
        let mut fallback = Box::pin(tx.send_fallback(&frame, bytes.clone()));
        tx.send(vec![0; OUTBOUND_BYTES]).await.unwrap();
        let mut cx = Context::from_waker(Waker::noop());
        assert!(first.as_mut().poll(&mut cx).is_pending());
        assert!(fallback.as_mut().poll(&mut cx).is_pending());
        drop(rx.recv().await.unwrap());
        first.await.unwrap();
        assert_eq!(rx.recv().await.unwrap().bytes[4], 7);
        assert_eq!(fallback.await.unwrap(), bytes.len() + 4);
        assert_eq!(&rx.recv().await.unwrap().bytes[4..], &bytes);
        tx.send_fallback(&frame, bytes.clone()).await.unwrap();
        assert_eq!(&rx.recv().await.unwrap().bytes[4..], &bytes);
    }

    #[tokio::test]
    async fn large_frame_holds_permit_through_write_and_cancel_does_not_send() {
        let (tx, mut rx) = ReliableSender::new();
        let bytes = keystone_proto::MAX_WIRE_FRAME_BYTES;
        assert_eq!(tx.send(vec![0; bytes]).await.unwrap(), bytes + 4);
        let writing = rx.recv().await.unwrap();
        assert_eq!(tx.budget.available_permits(), 0);
        let blocked = tx.send(vec![1]);
        assert!(
            tokio::time::timeout(std::time::Duration::from_millis(10), blocked)
                .await
                .is_err()
        );
        drop(writing);
        tx.send(vec![2]).await.unwrap();
        assert_eq!(rx.try_recv().unwrap().bytes, [0, 0, 0, 1, 2]);
        assert!(rx.try_recv().is_err());
        drop(rx);
        assert!(matches!(
            tx.send(vec![3]).await,
            Err(TransportError::Closed)
        ));
    }
}
