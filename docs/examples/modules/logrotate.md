# Module examples: logrotate

Scripts under `examples/modules/logrotate/` — one per fact and one per operation
of the [`logrotate`](../../modules/logrotate.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_logrotate.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) installs the
family's own `logrotate` package, and `--present False` (also `-p=False`)
uninstalls it and returns the hosts to their previous state. The scripts below
assume logrotate is already present on their hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()`
from the helper.

When provisioning, the helper drives each family's package manager through the
matching package operation — `apt.packages` with `sudo=True` on Ubuntu,
`dnf.packages` with `sudo=True` on RedHat and `apk.packages` with `doas=True`
on the sudo-less Alpine image — from stock repositories, so no vendor
repository step is needed. These mirror the recommended installation for each
family, with logrotate the standard choice on Ubuntu and RedHat and available
but conditional on minimal Alpine images (services logging to stdout/stderr may
not need local rotation at all):

```bash
sudo apt update && sudo apt install -y logrotate    # Ubuntu, often pre-installed
sudo dnf install -y logrotate                       # RedHat
doas apk update && doas apk add logrotate           # Alpine
```

The package brings the `logrotate` binary, the main `/etc/logrotate.conf` the
validate and rotate examples read, and on systemd families the
`logrotate.timer` unit the service example reconciles. Each install is
idempotent on the family's installed-packages fact, so a host that already
carries logrotate plans no change. On deprovisioning, `apt.packages` removes
with `present=False` and `purge=True`, while `dnf.packages` and `apk.packages`
remove with `present=False`; each removal is idempotent too, and hosts of an
unknown family are left alone entirely.

Each example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`) and
closes fact-gather connections in `finally`. The three fact scripts are
read-only; the operation examples print a dry-run plan before applying
operations. The operation examples also take `--check`, which stops after the
plan without changing any host or running cleanup. Every mutating example
except forced rotation undoes its own changes in a cleanup deploy run from a
`finally` block. Writes use `sudo` on Ubuntu and RedHat and passwordless `doas`
on Alpine.

## Installed version, rules and state

`logrotate_version.py` gathers `LogrotateVersion`; `logrotate_config.py` gathers
`LogrotateConfig`; and `logrotate_status.py` gathers `LogrotateStatus`. Missing
binaries or state files produce empty or `None` values rather than failing the
gather, though the scripts assume the package is provisioned so the version and
config reads report real values. `LogrotateStatus` reads
`/var/lib/logrotate/status` without elevation, so on hosts where that file is
root-only — including the demo fleet — the state mapping is empty; where the
file is readable it reports last-rotation timestamps normalized to ISO-like
text.

::: logrotate_version
    options:
      members: []

::: logrotate_config
    options:
      members: []

::: logrotate_status
    options:
      members: []

## Managing a rule

`logrotate_rule.py` installs `myapp` drop-in rules, repeating each request to
show apply-phase convergence. The first rule carries the full option set — two
path patterns, daily rotation, 14 archives, compression with delayed
compression, `missingok`, `notifempty`, a `create` tuple of mode/owner/group,
`sharedscripts`, `prerotate` and `postrotate` — while a second
`/etc/logrotate.d/myapp-raw` rule passes `validate=False` with the opposite
boolean options to exercise the unvalidated install path. That second rule is
removed with `present=False` and the removal repeated as a no-op, and the
cleanup deploy removes both drop-ins again so the shared host is left as found.
The staged validation checks the exact bytes before the elevated install: it
runs `logrotate -d` on a root-owned copy of the spool, because an elevated
`logrotate` refuses to validate a login-user-owned config file — recent
versions ignore such files wholesale and exit non-zero. The target log paths
are only configuration patterns; the rules are validated and installed, never
triggered, so no application logs need to exist.

::: logrotate_rule
    options:
      members: []

## Validation and forced rotation

`logrotate_validate.py` runs debug dry runs without changing logs or state: it
first relies on the operation's default `/etc/logrotate.conf` and then names
that file explicitly twice, showing the operation is stateless and never
short-circuits a repeated request. `logrotate_rotate.py` forces rotation with
verbose output and is intentionally non-idempotent; unlike the other mutating
examples it is irreversible and has no cleanup pass, so use `--check` to
preview the plan safely.

::: logrotate_validate
    options:
      members: []

::: logrotate_rotate
    options:
      members: []

## Scheduler

`logrotate_service.py` reconciles the running and enabled state of
`logrotate.timer` in both directions: before planning it snapshots each
systemd host's prior timer running and enabled state (a running state other
than `active`/`inactive` or an enabled state other than `enabled`/`disabled`
fails closed), then it requests `running=True, enabled=True`
twice to show start/enable convergence, then `running=False, enabled=False`
twice to exercise the stop/disable branch and its no-op repeat, and its cleanup
deploy restores the captured state so a host whose timer was stopped or
disabled before the example comes back that way. The operation is systemd only:
every request carries `when=is_systemd_host` (`host.family` in `Ubuntu` or
`RedHat`), so the Alpine hosts — which boot OpenRC and rotate through a cron
job the `openrc`/`crontab` modules cover — are filtered out of the snapshot,
and appear in the plan and log as skipped instead of failing with
`doas: systemctl: command not found`.

::: logrotate_service
    options:
      members: []
