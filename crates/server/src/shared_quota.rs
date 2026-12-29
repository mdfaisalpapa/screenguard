//! Cross-device Linux combined quota ledger.
//!
//! Aggregates daily usage reported by multiple agents linked to the same
//! profile so a child cannot exceed their daily allowance by switching PCs.

#![allow(dead_code)]

use std::collections::HashMap;
use uuid::Uuid;

#[derive(Debug, Default)]
pub struct SharedQuotaLedger {
    /// profile_id -> (agent_id -> used_seconds_today)
    usage: HashMap<Uuid, HashMap<Uuid, u64>>,
}

impl SharedQuotaLedger {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record the latest daily usage reported by `agent_id` for `profile_id`.
    pub fn record(&mut self, profile_id: Uuid, agent_id: Uuid, used_seconds: u64) {
        self.usage
            .entry(profile_id)
            .or_default()
            .insert(agent_id, used_seconds);
    }

    /// Combined seconds used today across all agents for `profile_id`.
    pub fn total_used_seconds(&self, profile_id: Uuid) -> u64 {
        self.usage
            .get(&profile_id)
            .map(|m| m.values().copied().sum())
            .unwrap_or(0)
    }

    /// Remaining minutes across all linked devices given `daily_limit_minutes`.
    pub fn remaining_minutes(&self, profile_id: Uuid, daily_limit_minutes: i32) -> i32 {
        let used_mins = (self.total_used_seconds(profile_id) / 60) as i32;
        daily_limit_minutes - used_mins
    }

    pub fn reset_day(&mut self) {
        self.usage.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::SharedQuotaLedger;
    use uuid::Uuid;

    #[test]
    fn sums_usage_across_devices_and_resets() {
        let mut ledger = SharedQuotaLedger::new();
        let profile = Uuid::new_v4();
        let pc1 = Uuid::new_v4();
        let pc2 = Uuid::new_v4();

        ledger.record(profile, pc1, 25 * 60);
        ledger.record(profile, pc2, 20 * 60);
        assert_eq!(ledger.total_used_seconds(profile), 45 * 60);
        assert_eq!(ledger.remaining_minutes(profile, 60), 15);

        // Updated report from pc1 replaces its previous value rather than double-counting.
        ledger.record(profile, pc1, 30 * 60);
        assert_eq!(ledger.remaining_minutes(profile, 60), 10);

        ledger.reset_day();
        assert_eq!(ledger.total_used_seconds(profile), 0);
    }
}
