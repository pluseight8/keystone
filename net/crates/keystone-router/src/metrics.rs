//! End-to-end path quality metrics: distributions (p50/p95/p99), jitter, loss,
//! EWMA-smoothed RTT, real data-plane goodput, and consecutive failure detection.
//!
//! Advertised peer claims are NEVER inserted here; only authenticated E2E probe
//! results and real data-plane observations feed `PathMetrics`.

use std::collections::VecDeque;

use serde::{Deserialize, Serialize};

const MAX_RTT_SAMPLES: usize = 64;
const MAX_OUTCOME_WINDOW: usize = 32;

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct PercentileStats {
    pub count: usize,
    pub min_ms: f64,
    pub p50_ms: f64,
    pub p95_ms: f64,
    pub p99_ms: f64,
    pub jitter_ms: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PathMetrics {
    rtt_samples_ms: VecDeque<f64>,
    ewma_rtt_ms: Option<f64>,
    ewma_jitter_ms: f64,
    outcomes: VecDeque<bool>, // true = success/acked, false = lost/timeout
    consecutive_failures: u32,
    observed_goodput_bps: f64,
    #[serde(default)]
    last_success_ms: u64,
    last_updated_ms: u64,
    /// Differentiates whether we have real data-plane observations or only probes.
    pub real_traffic_samples: u64,
    pub probe_samples: u64,
}

impl Default for PathMetrics {
    fn default() -> Self {
        Self {
            rtt_samples_ms: VecDeque::with_capacity(MAX_RTT_SAMPLES),
            ewma_rtt_ms: None,
            ewma_jitter_ms: 0.0,
            outcomes: VecDeque::with_capacity(MAX_OUTCOME_WINDOW),
            consecutive_failures: 0,
            observed_goodput_bps: 0.0,
            last_updated_ms: 0,
            last_success_ms: 0,
            real_traffic_samples: 0,
            probe_samples: 0,
        }
    }
}

impl PathMetrics {
    pub fn record_rtt(&mut self, rtt_ms: f64, from_real_traffic: bool, now_ms: u64) {
        if !rtt_ms.is_finite() || rtt_ms < 0.0 {
            return;
        }
        self.last_success_ms = now_ms;
        let clamped = rtt_ms.clamp(0.05, 30_000.0);
        if self.rtt_samples_ms.len() >= MAX_RTT_SAMPLES {
            self.rtt_samples_ms.pop_front();
        }
        self.rtt_samples_ms.push_back(clamped);

        match self.ewma_rtt_ms {
            None => {
                self.ewma_rtt_ms = Some(clamped);
                self.ewma_jitter_ms = 0.0;
            }
            Some(prev) => {
                // Real traffic gets higher smoothing weight than synthetic probes.
                let alpha = if from_real_traffic { 0.30 } else { 0.20 };
                let diff = (clamped - prev).abs();
                self.ewma_jitter_ms = 0.8 * self.ewma_jitter_ms + 0.2 * diff;
                self.ewma_rtt_ms = Some((1.0 - alpha) * prev + alpha * clamped);
            }
        }

        self.push_outcome(true);
        self.consecutive_failures = 0;
        self.last_updated_ms = now_ms;
        if from_real_traffic {
            self.real_traffic_samples += 1;
        } else {
            self.probe_samples += 1;
        }
    }

    pub fn record_goodput(&mut self, bytes: u64, duration_ms: u64, now_ms: u64) {
        if duration_ms == 0 {
            return;
        }
        let bps = (bytes as f64) * 1000.0 / (duration_ms as f64);
        if self.observed_goodput_bps == 0.0 {
            self.observed_goodput_bps = bps;
        } else {
            self.observed_goodput_bps = 0.7 * self.observed_goodput_bps + 0.3 * bps;
        }
        self.last_updated_ms = now_ms;
    }

    pub fn record_failure(&mut self, now_ms: u64) {
        self.push_outcome(false);
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        self.last_updated_ms = now_ms;
    }

    fn push_outcome(&mut self, ok: bool) {
        if self.outcomes.len() >= MAX_OUTCOME_WINDOW {
            self.outcomes.pop_front();
        }
        self.outcomes.push_back(ok);
    }

    pub fn consecutive_failures(&self) -> u32 {
        self.consecutive_failures
    }

    pub fn loss_ratio(&self) -> f64 {
        if self.outcomes.is_empty() {
            return 0.0;
        }
        let lost = self.outcomes.iter().filter(|ok| !**ok).count();
        (lost as f64) / (self.outcomes.len() as f64)
    }

    pub fn ewma_rtt_ms(&self) -> Option<f64> {
        self.ewma_rtt_ms
    }

    pub fn goodput_bps(&self) -> f64 {
        self.observed_goodput_bps
    }

    pub fn last_success_ms(&self) -> u64 {
        self.last_success_ms
    }

    pub fn last_updated_ms(&self) -> u64 {
        self.last_updated_ms
    }

    pub fn percentiles(&self) -> Option<PercentileStats> {
        if self.rtt_samples_ms.is_empty() {
            return None;
        }
        let mut sorted: Vec<f64> = self.rtt_samples_ms.iter().copied().collect();
        sorted.sort_by(|a, b| a.total_cmp(b));
        let pick = |p: f64| -> f64 {
            let idx = ((sorted.len() - 1) as f64 * p).round() as usize;
            sorted[idx.min(sorted.len() - 1)]
        };
        Some(PercentileStats {
            count: sorted.len(),
            min_ms: sorted[0],
            p50_ms: pick(0.50),
            p95_ms: pick(0.95),
            p99_ms: pick(0.99),
            jitter_ms: self.ewma_jitter_ms,
        })
    }

    /// Compute composite penalty score (lower is better).
    /// Returns `None` if no authenticated measurement exists yet.
    pub fn quality_score(&self, low_latency_mode: bool, extra_hops: usize) -> Option<f64> {
        let stats = self.percentiles()?;
        let loss = self.loss_ratio();
        let rtt_term = if low_latency_mode {
            0.4 * stats.p50_ms + 0.6 * stats.p95_ms + 2.0 * stats.jitter_ms
        } else {
            0.7 * stats.p50_ms + 0.3 * stats.p95_ms + 1.0 * stats.jitter_ms
        };
        // Heavy penalty for packet loss (e.g. 10% loss adds +100ms effective penalty)
        let loss_penalty = loss * 1000.0;
        // Slight hop overhead penalty so direct wins ties, while allowing a genuinely
        // better multi-hop path to win when proven measurably better.
        let hop_penalty = (extra_hops as f64) * 2.5;
        Some(rtt_term + loss_penalty + hop_penalty)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percentiles_and_loss_penalize_jittery_or_lossy_paths() {
        let mut clean = PathMetrics::default();
        let mut spiky = PathMetrics::default();
        for i in 0..20 {
            clean.record_rtt(20.0 + (i % 2) as f64, true, i * 100);
            let spike = if i % 4 == 0 { 180.0 } else { 18.0 };
            spiky.record_rtt(spike, true, i * 100);
        }
        let s_clean = clean.quality_score(true, 0).unwrap();
        let s_spiky = spiky.quality_score(true, 0).unwrap();
        assert!(
            s_clean < s_spiky,
            "clean={s_clean} should beat spiky={s_spiky}"
        );
        let p = spiky.percentiles().unwrap();
        assert!(p.p95_ms >= 180.0);
    }
}
