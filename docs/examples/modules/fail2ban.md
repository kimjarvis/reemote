# Module examples: Fail2ban

Scripts under `examples/modules/fail2ban/` demonstrate the three facts and three
operations of the [`fail2ban`](../../modules/fail2ban.md) module. They parse and
validate the inventory file named by `--inventory` (e.g. `inventory.json`),
connect for real, and assume the supporting software is already provisioned:
run the standalone `provision_fail2ban.py` before the examples. Review the
inventory and dry-run plan before applying; the offline pytest suite never
connects to these hosts.

The provisioning helper (`provision_fail2ban.py`) is not rendered here — it is
the standalone prerequisite and teardown program the scripts below assume, not
a per-fact or per-operation demonstration. It takes a required `--inventory`
(`-i`) path to an existing file (help `"inventory file"`, no default) and a
required boolean `--present` (`-p`): `--present True` installs the supporting
software and `--present False` uninstalls fail2ban and returns the hosts to
their pre-provision fail2ban state (the shared `epel-release` repository
package stays). The examples assume fail2ban is present, only import utility
functions from this helper (`inventory_parser`, `privilege_kwargs` and the
supported-family list), and never call its provisioning action.

The module only speaks `fail2ban-client` and drops the baseline's
`requires_command` gating, so a host without it raises `CommandNotFoundError`
instead of inventing an empty jail list, and the AlmaLinux 10 host issue #107 was
swept against had no such binary at all. Installing the tool is the first half of
the answer: five of the six scripts below address the `sshd` jail by name and
upstream `jail.conf` ships every jail disabled, so the helper also enables that
jail and brings the service up. It dispatches per family from the inventory's
`family` key across the three supported families in `SUPPORTED_FAMILIES`:

- **Ubuntu** — the `fail2ban` deb through `apt.packages`, whose package carries
  its own `jail.d/defaults-debian.conf` selecting the nftables action and the
  `sshd` jail.
- **RedHat** — the `fail2ban` and `fail2ban-firewalld` RPM pair through
  `dnf.packages`, where a leading `epel-release` request enables the repository
  first — both demo EL hosts arrived without it enabled, and one `dnf`
  transaction cannot see a repository file another transaction of the same run
  writes — and the subpackage is what redirects the default `banaction` from an
  `iptables` binary Enterprise Linux no longer carries to the firewalld that
  does run.
- **Alpine** — the `fail2ban` apk through `apk.packages` from Alpine's main
  repository, which pulls `fail2ban-openrc` (the init script `openrc.service`
  manages) and iptables with it. Its fragment also sets `backend = polling`:
  Alpine 3.25's package ships a `paths-debian.conf` selecting the systemd
  backend, which cannot load on a systemd-less OpenRC host whose package already
  points `sshd` at `/var/log/messages`.

The package install is the first pass; the jail fragment is written in a
second pass with `files.install` rather than `files.put`, because
`/etc/fail2ban` is root-owned and a transfer rides unprivileged scp; the service
rides a third pass, its own deploy because a deploy's facts are gathered before
any of its commands run: `systemd.service` on Ubuntu and RedHat,
`openrc.service` on Alpine. A fourth pass then reloads the policy only on the
hosts whose fragment changed — the two-run handler idiom of
[handlers](../../handlers.md) — so a converged host plans no change and sends no
`fail2ban-client` command. Every request elevates with the family's own tool —
`sudo` on Ubuntu and RedHat, passwordless `doas` on Alpine — is idempotent, and
uses the family's own package manager and init system.

`provision_fail2ban.py --inventory inventory.json --present False` reverses the
same steps: stop and disable the service through `systemd.service` or
`openrc.service`, remove the suite's own `jail.d` fragment with
`files.file(present=False)`, then remove the family's packages — the Ubuntu deb
purged through `apt.packages`, the whole Enterprise Linux fail2ban package set
(`fail2ban`, `fail2ban-server`, `fail2ban-sendmail`, `fail2ban-selinux` and
`fail2ban-firewalld`) through `dnf.packages` with
`--setopt=clean_requirements_on_remove=False` so dependency cleanup cannot
abort the transaction, and the Alpine apk through `apk.packages(present=False)`.
The shared `epel-release` repository package is left in place.

The examples guard on `is_supported`, the three families fail2ban serves, and
use the same per-family escalation through `privilege_kwargs(host.family)`. The
inventory fact scripts — `gather_fact` takes no `when` parameter — filter their
host list with the same predicate, so an unsupported host is never contacted.

The operation examples run a dry plan and then apply it; `--check` stops after
the plan and makes no host changes. They also undo their own runtime changes in
a cleanup pass driven from a `finally`: the ban example unbans only the address
it added, and the unban example restores the pre-demo ban state it captured.

Review the plan before running: the ban, unban and reload requests change real
runtime state on every supported host.

The read-only scripts `fail2ban_jails.py`, `fail2ban_banned_ips.py`, and
`fail2ban_jail_status.py` gather one fact per host with elevation and print JSON.

## Banning an address

[`fail2ban.ensure_ip_banned`][reemote.modules.fail2ban.fail2ban.ensure_ip_banned]
reads the current banned list and changes state only when `192.0.2.1` is absent.
The example requests the same state twice to demonstrate apply-phase idempotence,
then its restore pass removes the ban again on hosts that did not already carry
it. Run it with `--inventory inventory.json` (add `--check` to stop after the
plan).

::: ensure_ip_banned
    options:
      members: []

## Unbanning an address

[`fail2ban.ensure_ip_unbanned`][reemote.modules.fail2ban.fail2ban.ensure_ip_unbanned]
reads the current banned list and changes state only when `192.0.2.1` is present.
The example seeds a ban first so the first unban does real work, requests the
same unban twice to demonstrate apply-phase idempotence, and then its restore
pass puts each host back in the ban state captured before the demo. Run it with
`--inventory inventory.json` (add `--check` to stop after the plan).

::: ensure_ip_unbanned
    options:
      members: []

## Reloading configuration

[`fail2ban.reload_config`][reemote.modules.fail2ban.fail2ban.reload_config] is
stateless and always runs. The example reloads the `sshd` jail and then reloads
every jail by omitting `jail`; reloading changes no persistent host state, so
there is no undo pass. Run it with `--inventory inventory.json` (add `--check`
to stop after the plan).

::: reload_config
    options:
      members: []
