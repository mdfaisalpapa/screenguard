//! Break reminder / Pomodoro tracker (20-20-20 eye breaks & focus intervals).
//!
//! Tracks continuous active usage per UID and signals when a short break is due.
//! Pure state machine so it can be unit-tested independently of D-Bus/timers.

#![allow(dead_code)]

use std::collections::HashMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BreakPolicy {
    /// Continuous active minutes before a break reminder fires (0 = disabled).
    pub interval_minutes: u32,
    /// Minimum idle/unlocked pause (seconds) that resets the continuous timer.
    pub reset_after_idle_secs: u64,
    /// Recommended break length shown to the user (minutes).
    pub break_minutes: u32,
}

impl Default for BreakPolicy {
    fn default() -> Self {
        Self {
            interval_minutes: 0, // opt-in per profile
            reset_after_idle_secs: 300,
            break_minutes: 5,
        }
    }
}

#[derive(Debug, Default)]
struct UserBreakState {
    active_secs: u64,
    idle_secs: u64,
}

#[derive(Debug, Default)]
pub struct BreakTracker {
    users: HashMap<u32, UserBreakState>,
}

impl BreakTracker {
    pub fn new() -> Self {
        Self::default()
    }

    /// Advance the user's timer by `elapsed_secs`.
    /// Returns `Some(break_minutes)` when a break reminder should be displayed.
    pub fn tick(&mut self, uid: u32, active: bool, elapsed_secs: u64, policy: BreakPolicy) -> Option<u32> {
        if policy.interval_minutes == 0 {
            self.users.remove(&uid);
            return None;
        }
        let st = self.users.entry(uid).or_default();
        if active {
            st.idle_secs = 0;
            st.active_secs = st.active_secs.saturating_add(elapsed_secs);
            let threshold = policy.interval_minutes as u64 * 60;
            if st.active_secs >= threshold {
                st.active_secs = 0;
                return Some(policy.break_minutes.max(1));
            }
        } else {
            st.idle_secs = st.idle_secs.saturating_add(elapsed_secs);
            if st.idle_secs >= policy.reset_after_idle_secs {
                st.active_secs = 0;
                st.idle_secs = 0;
            }
        }
        None
    }

    pub fn forget(&mut self, uid: u32) {
        self.users.remove(&uid);
    }
}

#[cfg(test)]
mod tests {
    use super::{BreakPolicy, BreakTracker};

    #[test]
    fn disabled_policy_never_triggers() {
        let mut t = BreakTracker::new();
        assert_eq!(t.tick(1000, true, 3600, BreakPolicy::default()), None);
    }

    #[test]
    fn triggers_after_interval_and_resets() {
        let mut t = BreakTracker::new();
        let p = BreakPolicy { interval_minutes: 20, reset_after_idle_secs: 300, break_minutes: 5 };
        assert_eq!(t.tick(1000, true, 600, p), None);
        assert_eq!(t.tick(1000, true, 600, p), Some(5));
        assert_eq!(t.tick(1000, true, 600, p), None);
    }

    #[test]
    fn idle_gap_resets_continuous_counter() {
        let mut t = BreakTracker::new();
        let p = BreakPolicy { interval_minutes: 20, reset_after_idle_secs: 300, break_minutes: 5 };
        assert_eq!(t.tick(1000, true, 900, p), None);
        assert_eq!(t.tick(1000, false, 300, p), None);
        assert_eq!(t.tick(1000, true, 600, p), None);
    }
}
