//! Offline-safe time-windowed site schedule evaluator.
//!
//! Allows the agent to decide which domains are blocked during study/bedtime
//! windows locally, even when the central server is unreachable.

#![allow(dead_code)]

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SiteSchedule {
    pub name: String,
    /// ISO weekdays: 1 = Monday .. 7 = Sunday.
    pub days: Vec<u8>,
    /// Start minute of day (0..1439).
    pub start_minute: u16,
    /// End minute of day (0..1439). If `end_minute < start_minute`, wraps past midnight.
    pub end_minute: u16,
    pub domains: Vec<String>,
    pub enabled: bool,
}

impl SiteSchedule {
    pub fn is_active_at(&self, iso_weekday: u8, minute_of_day: u16) -> bool {
        if !self.enabled || !self.days.contains(&iso_weekday) {
            return false;
        }
        if self.start_minute <= self.end_minute {
            minute_of_day >= self.start_minute && minute_of_day < self.end_minute
        } else {
            minute_of_day >= self.start_minute || minute_of_day < self.end_minute
        }
    }
}

/// Merge static blocked domains with domains from all active schedules.
pub fn effective_blocked_domains(
    base_blocked: &[String],
    schedules: &[SiteSchedule],
    iso_weekday: u8,
    minute_of_day: u16,
) -> Vec<String> {
    let mut out: Vec<String> = base_blocked.to_vec();
    for s in schedules {
        if s.is_active_at(iso_weekday, minute_of_day) {
            for d in &s.domains {
                let norm = d.trim().to_ascii_lowercase();
                if !norm.is_empty() && !out.iter().any(|x| x.eq_ignore_ascii_case(&norm)) {
                    out.push(norm);
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::{effective_blocked_domains, SiteSchedule};

    #[test]
    fn normal_window_blocks_only_inside_window() {
        let s = SiteSchedule {
            name: "Homework".into(),
            days: vec![1, 2, 3, 4, 5],
            start_minute: 16 * 60,
            end_minute: 18 * 60,
            domains: vec!["youtube.com".into(), "roblox.com".into()],
            enabled: true,
        };
        assert!(!s.is_active_at(1, 15 * 60 + 59));
        assert!(s.is_active_at(1, 16 * 60));
        assert!(!s.is_active_at(1, 18 * 60));
        assert!(!s.is_active_at(6, 17 * 60));
    }

    #[test]
    fn overnight_window_wraps_midnight() {
        let s = SiteSchedule {
            name: "Bedtime".into(),
            days: vec![1, 2, 3, 4, 5],
            start_minute: 22 * 60,
            end_minute: 7 * 60,
            domains: vec!["tiktok.com".into()],
            enabled: true,
        };
        assert!(s.is_active_at(1, 23 * 60));
        assert!(s.is_active_at(1, 6 * 60 + 30));
        assert!(!s.is_active_at(1, 12 * 60));
    }

    #[test]
    fn merges_without_duplicates() {
        let base = vec!["tiktok.com".into()];
        let s = vec![SiteSchedule {
            name: "Study".into(),
            days: vec![3],
            start_minute: 900,
            end_minute: 1000,
            domains: vec!["tiktok.com".into(), "YouTube.com".into()],
            enabled: true,
        }];
        let merged = effective_blocked_domains(&base, &s, 3, 950);
        assert_eq!(merged, vec!["tiktok.com", "youtube.com"]);
    }
}
