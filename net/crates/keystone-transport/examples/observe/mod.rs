//! Synthetic one-link, one-uni-stream observer. No packet bytes, IDs, or addresses.
use std::{
    collections::{BTreeMap, VecDeque},
    sync::{Arc, Mutex},
    time::Instant,
};
use tracing::{field, span, Event, Metadata, Subscriber};

fn elapsed(start: Instant) -> u64 {
    start.elapsed().as_micros() as u64
}

#[derive(Default)]
struct Queue {
    entries: VecDeque<(Instant, u64)>,
    bytes: u64,
    peak_bytes: u64,
    max_wait: u64,
}

impl Queue {
    fn push(&mut self, size: u64) {
        self.entries.push_back((Instant::now(), size));
        self.bytes += size;
        self.peak_bytes = self.peak_bytes.max(self.bytes);
    }

    fn pop(&mut self, size: u64) {
        let (start, expected) = self.entries.pop_front().expect("unobserved queue entry");
        assert_eq!(expected, size);
        self.bytes -= size;
        self.max_wait = self.max_wait.max(elapsed(start));
    }

    fn report(&self, name: &str) {
        let pending = self.entries.front().map_or(0, |(time, _)| elapsed(*time));
        println!("STAGE {name}_peak_bytes {}", self.peak_bytes);
        println!("STAGE {name}_max_us {}", self.max_wait.max(pending));
    }
}

#[derive(Default)]
struct Stream {
    submitted: u64,
    emitted: u64,
    dispatches: VecDeque<(u64, Instant)>,
    max_unsent: u64,
    max_dispatch: u64,
    repeated: u64,
    next: u64,
    ahead: BTreeMap<u64, (u64, Instant)>,
    blocked: u64,
    max_hol: u64,
}

impl Stream {
    fn submitted(&mut self, bytes: u64) {
        self.submitted += bytes;
        self.max_unsent = self
            .max_unsent
            .max(self.submitted.saturating_sub(self.emitted));
        if self.emitted < self.submitted {
            self.dispatches.push_back((self.submitted, Instant::now()));
        }
    }

    // Quinn emits new STREAM payload in order. Count coverage of previous
    // offsets separately from first transmission, even after resegmentation.
    fn sent(&mut self, offset: u64, len: u64) {
        assert!(offset <= self.emitted);
        self.repeated += len.min(self.emitted - offset);
        self.emitted = self.emitted.max(offset + len);
        while self
            .dispatches
            .front()
            .is_some_and(|(end, _)| *end <= self.emitted)
        {
            let (_, start) = self.dispatches.pop_front().unwrap();
            self.max_dispatch = self.max_dispatch.max(elapsed(start));
        }
    }

    // Later bytes already received cannot reach read_exact until the missing
    // prefix arrives. Measure their residence, including overlapping ranges.
    fn received(&mut self, offset: u64, len: u64) {
        if len == 0 {
            return;
        }
        let end = offset + len;
        if offset > self.next {
            self.blocked += 1;
            self.ahead
                .entry(offset)
                .and_modify(|(last, _)| *last = end.max(*last))
                .or_insert((end, Instant::now()));
            return;
        }
        self.next = self.next.max(end);
        while self
            .ahead
            .first_key_value()
            .is_some_and(|(start, _)| *start <= self.next)
        {
            let (_, (end, start)) = self.ahead.pop_first().unwrap();
            self.next = self.next.max(end);
            self.max_hol = self.max_hol.max(elapsed(start));
        }
    }
}

#[derive(Default)]
struct Stats {
    out: Queue,
    input: Queue,
    write: Queue,
    window: u64,
    stream: Stream,
    credit_max: u64,
    cwnd_min: u64,
    cwnd_max: u64,
    tick_lag: u64,
    echo_wait: u64,
}

impl Stats {
    fn report(&self) {
        self.out.report("out_fifo");
        self.input.report("in_fifo");
        self.write.report("write_call");
        println!("STAGE task_lag_max_us {}", self.tick_lag);
        println!("STAGE echo_service_max_us {}", self.echo_wait);
        if self.cwnd_max != 0 {
            println!("STAGE cwnd_min_bytes {}", self.cwnd_min);
            println!("STAGE cwnd_max_bytes {}", self.cwnd_max);
        }
        if self.window == 0 {
            return;
        }
        let s = &self.stream;
        assert!(s.emitted > 0 && s.next > 0, "missing Quinn STREAM events");
        let pending = s.dispatches.front().map_or(0, |(_, time)| elapsed(*time));
        let blocked = s
            .ahead
            .values()
            .map(|(_, time)| elapsed(*time))
            .max()
            .unwrap_or(0);
        println!("STAGE receive_credit_max_bytes {}", self.credit_max);
        println!("STAGE write_window_max_bytes {}", self.window);
        println!("STAGE quinn_unsent_peak_bytes {}", s.max_unsent);
        println!(
            "STAGE quinn_dispatch_max_us {}",
            s.max_dispatch.max(pending)
        );
        println!("STAGE unique_stream_tx_bytes {}", s.emitted);
        println!("STAGE repeated_stream_tx_bytes {}", s.repeated);
        println!("STAGE stream_fragments_after_gap {}", s.blocked);
        println!("STAGE stream_hol_max_us {}", s.max_hol.max(blocked));
    }
}

#[derive(Clone, Default)]
pub struct Observer(Arc<Mutex<Stats>>);

impl Observer {
    pub fn install() -> Option<Self> {
        std::env::var_os("KNP_LAB_STAGES")?;
        let observer = Self::default();
        tracing::subscriber::set_global_default(observer.clone()).unwrap();
        Some(observer)
    }

    pub fn report(&self) {
        self.0.lock().unwrap().report();
    }
}

#[derive(Default)]
struct Fields {
    stage: Option<(&'static str, u64)>,
    length: u64,
    window: u64,
}

impl field::Visit for Fields {
    fn record_debug(&mut self, _: &field::Field, _: &dyn std::fmt::Debug) {}

    fn record_u64(&mut self, f: &field::Field, value: u64) {
        match f.name() {
            "len" => self.length = value,
            "window" => self.window = value,
            name => self.stage = Some((name, value)),
        }
    }
}

impl Subscriber for Observer {
    fn enabled(&self, meta: &Metadata<'_>) -> bool {
        meta.target() == "knp_queue"
            || (meta.target().starts_with("quinn_proto")
                && meta.fields().field("fin").is_some()
                && meta.fields().field("len").is_some())
    }

    fn event(&self, e: &Event<'_>) {
        let mut f = Fields::default();
        e.record(&mut f);
        let Some((name, v)) = f.stage else {
            return;
        };
        let mut a = self.0.lock().unwrap();
        match name {
            "admitted" => a.out.push(v),
            "writing" => {
                a.out.pop(v);
                a.window = a.window.max(f.window);
                a.write.push(v);
            }
            "submitted" => {
                a.write.pop(v);
                if a.window > 0 {
                    a.stream.submitted(v);
                }
            }
            "parsed" => a.input.push(v),
            "delivered" => a.input.pop(v),
            "off" => a.stream.sent(v, f.length),
            "offset" => a.stream.received(v, f.length),
            "echo_us" => a.echo_wait = a.echo_wait.max(v),
            "lag_us" => a.tick_lag = a.tick_lag.max(v),
            "receive_credit" => a.credit_max = a.credit_max.max(v),
            "cwnd" => {
                if a.cwnd_max == 0 {
                    a.cwnd_min = v;
                }
                a.cwnd_min = a.cwnd_min.min(v);
                a.cwnd_max = a.cwnd_max.max(v);
            }
            _ => {}
        }
    }
    fn new_span(&self, _: &span::Attributes<'_>) -> span::Id {
        unreachable!()
    }
    fn record(&self, _: &span::Id, _: &span::Record<'_>) {}
    fn record_follows_from(&self, _: &span::Id, _: &span::Id) {}
    fn enter(&self, _: &span::Id) {}
    fn exit(&self, _: &span::Id) {}
}
