//! Local accounts only, matching the agent's /etc/passwd discovery.
use serde::Deserialize;
use std::collections::HashSet;

pub const SOCKET: &str = "/var/lib/screenguard/pam.sock";

#[derive(Debug, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct PamPolicy {
    pub enabled: bool,
    pub fail_open: Option<bool>,
    pub exempt_users: Vec<String>,
    pub exempt_groups: Vec<String>,
    pub exempt_uids: Vec<u32>,
    pub fully_exempt_users: Vec<String>,
    pub fully_exempt_groups: Vec<String>,
    pub fully_exempt_uids: Vec<u32>,
}

impl PamPolicy {
    pub fn exemptions(&self, full: bool) -> std::io::Result<HashSet<u32>> {
        let (users, groups, ids) = if full {
            (
                &self.fully_exempt_users,
                &self.fully_exempt_groups,
                &self.fully_exempt_uids,
            )
        } else {
            (&self.exempt_users, &self.exempt_groups, &self.exempt_uids)
        };
        let mut exempt = HashSet::from([0]);
        exempt.extend(ids);
        if !users.is_empty() || !groups.is_empty() {
            let passwd = std::fs::read_to_string("/etc/passwd")?;
            let group = std::fs::read_to_string("/etc/group")?;
            exempt.extend(members(&passwd, &group, users, groups));
        }
        Ok(exempt)
    }
}

fn members(passwd: &str, groups: &str, names: &[String], roles: &[String]) -> Vec<u32> {
    passwd
        .lines()
        .filter_map(|line| {
            let mut fields = line.split(':');
            let name = fields.next()?;
            let uid = fields.nth(1)?.parse().ok()?;
            let gid = fields.next()?;
            let included = names.iter().any(|n| n == name)
                || groups.lines().any(|g| {
                    let f: Vec<_> = g.split(':').collect();
                    f.len() == 4
                        && roles.iter().any(|r| r == f[0])
                        && (gid == f[2] || f[3].split(',').any(|member| member == name))
                });
            included.then_some(uid)
        })
        .collect()
}

#[test]
fn local_exemptions_match_exact_names_and_both_group_types() {
    let accounts = "a:x:10:42:\nb:x:11:1:\nbob:x:12:1:\nc:x:13:1:";
    assert_eq!(
        members(
            accounts,
            "parents:x:42:b",
            &["c".into()],
            &["parents".into()]
        ),
        [10, 11, 13]
    );
}
