# Module examples: Fail2ban

Scripts under `examples/modules/fail2ban/` demonstrate the three facts and three
operations of the [`fail2ban`](../../modules/fail2ban.md) module. They read and
validate `inventory.json`, connect for real, and assume fail2ban is installed,
the `sshd` jail is configured, and its service is running. Review the inventory
and dry-run plan before applying; the offline pytest suite never connects to
these hosts.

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
