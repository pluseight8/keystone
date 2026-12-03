//! Backpressure before reliable frames enter the single ordered writer.
use std::sync::Arc;
use tokio::sync::{mpsc, OwnedSemaphorePermit, Semaphore};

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
}

impl ReliableSender {
    pub fn new() -> (Self, mpsc::Receiver<Pending>) {
        let (tx, rx) = mpsc::channel(OUTBOUND_FRAMES);
        let budget = Arc::new(Semaphore::new(OUTBOUND_BYTES));
        (Self { tx, budget }, rx)
    }

    pub async fn send(&self, encoded: Vec<u8>) -> Result<usize> {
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
