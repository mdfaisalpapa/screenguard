//! Server-side audit log & RBAC role helper.

#![allow(dead_code)]

use anyhow::Result;
use chrono::Utc;
use serde::Serialize;
use sqlx::Row;

use crate::db::DbPool;

/// Simple role enum for multi-parent RBAC.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ParentRole {
    Admin,
    Viewer,
}

impl ParentRole {
    pub fn from_is_admin(is_admin: bool) -> Self {
        if is_admin { Self::Admin } else { Self::Viewer }
    }

    pub fn can_modify(self) -> bool {
        matches!(self, Self::Admin)
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct AuditEntry {
    pub id: i64,
    pub actor: String,
    pub action: String,
    pub target: String,
    pub details: String,
    pub created_at: i64,
}

pub async fn ensure_table(pool: &DbPool) -> Result<()> {
    sqlx::query(
        "CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT '',
            details TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        )",
    )
    .execute(pool)
    .await?;
    Ok(())
}

pub async fn record(pool: &DbPool, actor: &str, action: &str, target: &str, details: &str) -> Result<()> {
    let now = Utc::now().timestamp();
    sqlx::query(
        "INSERT INTO audit_events (actor, action, target, details, created_at) VALUES (?1, ?2, ?3, ?4, ?5)",
    )
    .bind(actor)
    .bind(action)
    .bind(target)
    .bind(details)
    .bind(now)
    .execute(pool)
    .await?;
    Ok(())
}

pub async fn list_recent(pool: &DbPool, limit: i64) -> Result<Vec<AuditEntry>> {
    let rows = sqlx::query(
        "SELECT id, actor, action, target, details, created_at FROM audit_events ORDER BY id DESC LIMIT ?1",
    )
    .bind(limit.clamp(1, 500))
    .fetch_all(pool)
    .await?;
    rows.into_iter()
        .map(|r| {
            Ok(AuditEntry {
                id: r.try_get("id")?,
                actor: r.try_get("actor")?,
                action: r.try_get("action")?,
                target: r.try_get("target")?,
                details: r.try_get("details")?,
                created_at: r.try_get("created_at")?,
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::ParentRole;

    #[test]
    fn rbac_role_permissions() {
        assert!(ParentRole::from_is_admin(true).can_modify());
        assert!(!ParentRole::from_is_admin(false).can_modify());
    }
}
