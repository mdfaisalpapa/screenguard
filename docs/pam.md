# Linux graphical login control

ScreenGuard can check a local account before a graphical desktop opens.
Linux-PAM runs the optional module in the account phase. The module never
asks for a password. It returns PAM_PERM_DENIED for a blocked account and
PAM_IGNORE otherwise, leaving the distribution's other checks in effect.

## Choose the scope

In the web UI, open the computer, select a profile and a mode for the local
account, then save the link. This choice applies only to this UID on this
computer. Existing links default to supervised.

| Mode | Login check | Session, app and web controls |
|---|---|---|
| Supervised | Yes, when PAM is enabled | Yes |
| Supervised without PAM | Skipped | Yes, including immediate re-lock |
| Fully exempt | Skipped | No new tracking or enforcement |
| Unmanaged (no profile) | Skipped | None |

A full exemption keeps the profile link and previous usage records. It does
not unlock an already locked desktop. Users can unlock it normally.
Changes reach online agents by config push and offline agents on reconnect.
Update the server, web UI and agent together before relying on these options.

## Set local exceptions

Use the standard root-owned /etc/screenguard/agent.toml and protect it from
non-root writes. Append this section after all top-level settings. Replace the
example names with real local accounts. Never assume UID 1000 is an admin.

```toml
[pam]
enabled = true
fail_open = true
exempt_users = ["maintenance"]
exempt_groups = []
exempt_uids = []
fully_exempt_users = ["rescue-admin"]
fully_exempt_groups = []
fully_exempt_uids = []
```

UID 0 is always exempt. Local full exemptions override all server controls even
when PAM is disabled. The exempt_* keys only skip PAM. Names and groups use
/etc/passwd and /etc/group, including primary and supplementary groups.
Restart the agent after editing the config or group membership. PAM reads the
standard path directly, independent of any agent environment overrides.

The module asks the root agent over /var/lib/screenguard/pam.sock. The agent
uses its SQLite cache for parental locks, allowed hours, daily quotas and
adjustments. While online it also checks the profile's total across computers
for signed-out users. Offline decisions can only reflect the last synchronized
data and this machine's usage. There is no network request during login.

With fail_open enabled (the default), an unavailable agent or a timeout lets
other PAM checks proceed. With fail_open disabled, an outage can deny **all**
local accounts except root and local exemptions, including unmanaged users
and server exemptions. Keep a local recovery account. Missing or invalid
module configuration skips the check. The agent must run as root and the
service calling PAM must be able to access the root-only socket.

## Install on a test machine

Build on the target Linux distribution with its native toolchain. Use the
updated agent from this branch. The standard installer does not activate PAM.

```sh
cargo build --release -p agent -p pam_screenguard
sudo install -D -o root -g root -m 0755 target/release/libpam_screenguard.so /usr/local/lib/security/pam_screenguard.so
sudo install -o root -g root -m 0755 target/release/agent /usr/local/bin/screenguard-agent
sudo systemctl restart screenguard-agent
sudo test -S /var/lib/screenguard/pam.sock
```

Keep a root console open. Identify the actual account stack used by the display
manager, for example gdm-password, sddm or lightdm. Back up that service's file
outside /etc/pam.d. Add this line before the first account rule or include that
can short-circuit the account phase. Preserve every existing rule.

```text
account requisite /usr/local/lib/security/pam_screenguard.so
```

Avoid common-account, system-auth, sudo, login and sshd. Auto-login, fingerprint
and screen lockers may use separate services or skip the account phase. Check
the distribution's policies for SELinux or AppArmor if the module cannot load.
The agent also checks graphical session creation and reported unlock events
through logind. This fallback can only react after a session has started.

Before logging out, use pamtester if available, substituting the actual
service and users. Test the recovery account first, then a blocked child,
then a child with extra time. Confirm that a valid password alone cannot open
a blocked desktop. Repeat offline and after a reboot.

```sh
sudo pamtester gdm-password rescue-admin acct_mgmt
sudo pamtester gdm-password child acct_mgmt
```

## Roll back

Remove the added account line from each affected service **before** deleting
the module or uninstalling ScreenGuard. Verify the recovery login again, set
enabled to false and restart the agent. Remove local full exemptions separately
if desired.
