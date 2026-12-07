# Module examples: Fail2ban

Scripts under `examples/modules/fail2ban/` demonstrate the three facts and three
operations of the [`fail2ban`](../../modules/fail2ban.md) module. They read and
validate `inventory.json`, connect for real, and provision what the module
deliberately leaves out: every script awaits the sibling `provision_fail2ban.py`
before it gathers or deploys. Review the inventory and dry-run plan before
applying; the offline pytest suite never connects to these hosts.

The provisioning helper (`provision_fail2ban.py`) is not rendered here — it is the
shared prerequisite step the scripts below await, not a per-fact or per-operation
demonstration. The module only speaks `fail2ban-client` and drops the baseline's
`requires_command` gating, so a host without it raises `CommandNotFoundError`
instead of inventing an empty jail list, and the AlmaLinux 10 host issue #107 was
swept against had no such binary at all. Installing the tool is the first half of
the answer: five of the six scripts below address the `sshd` jail by name and
upstream `jail.conf` ships every jail disabled, so the helper also enables that
jail and brings the service up. It dispatches per family from the inventory's
`family` key — the `fail2ban` deb through `apt.packages` on Ubuntu, whose package
carries its own `jail.d/defaults-debian.conf` selecting the nftables action and the
`sshd` jail, and the `fail2ban` and `fail2ban-firewalld` RPM pair through
`dnf.packages` on the RedHat hosts, where a leading `epel-release` request
enables the repository first — both demo EL hosts arrived without it enabled,
and one `dnf` transaction cannot see a repository file another transaction of
the same run writes — and the subpackage is what redirects the default `banaction`
from an `iptables` binary Enterprise Linux no longer carries to the firewalld that
does run. The jail fragment is installed with `files.install` rather than `files.put`,
because `/etc/fail2ban` is root-owned and a transfer rides unprivileged scp, and
the unit rides a deploy of its own because a deploy's facts are gathered before
any of its commands run. A third pass then reloads the policy only on the hosts
whose fragment changed — the two-run handler idiom of
[handlers](../../handlers.md) — so a converged host plans no change and sends no
`fail2ban-client` command. Every request is elevated and idempotent.

`Alpine` has no entry in that table, for a reason in the requests rather than the
repositories: this suite elevates with `sudo` and manages a systemd unit, while the
Alpine demo host has no `sudo` (its escalator is `doas`) and runs OpenRC. Every
operation request therefore carries `when=is_ubuntu_or_redhat`, and the inventory
examples — `gather_fact` takes no `when` parameter — filter their host list with
the same predicate, so an Alpine host is never contacted and its steps render
`[skipped: when guard is_ubuntu_or_redhat]`.

Review the plan before running: the ban, unban and reload requests change real
runtime state on every supported host.

The read-only scripts `fail2ban_jails.py`,
`fail2ban_banned_ips.py`, and `fail2ban_jail_status.py` gather
one fact per host with elevation and print JSON.

## Banning an address

[`fail2ban.ensure_ip_banned`][reemote.modules.fail2ban.fail2ban.ensure_ip_banned]
reads the current banned list and changes state only when `192.0.2.1` is absent.
The example requests the same state twice to demonstrate apply-phase idempotence.

::: ensure_ip_banned
    options:
      members: []

## Unbanning an address

[`fail2ban.ensure_ip_unbanned`][reemote.modules.fail2ban.fail2ban.ensure_ip_unbanned]
reads the current banned list and changes state only when `192.0.2.1` is present.
The example requests the same state twice to demonstrate apply-phase idempotence.

::: ensure_ip_unbanned
    options:
      members: []

## Reloading configuration

[`fail2ban.reload_config`][reemote.modules.fail2ban.fail2ban.reload_config] is
stateless and always runs. The example reloads only the `sshd` jail; omit `jail`
to reload every jail.

::: reload_config
    options:
      members: []
