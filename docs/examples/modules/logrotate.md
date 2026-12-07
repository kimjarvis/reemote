# Module examples: logrotate

Scripts under `examples/modules/logrotate/` — one per fact or operation of the
[`logrotate`](../../modules/logrotate.md) module. They read `inventory.json`,
close fact-gather connections in `finally`, and print a dry-run plan before
applying operations. They connect for real: review the
[Examples overview](../../examples.md) before running them.

The fact scripts are read-only. The rule script installs a real drop-in for
`/var/log/myapp/*.log`; create the application's log directory and service
first. The rotation script forces real rotation and updates logrotate state, so
run it only where that is intended. The timer script is systemd-only: each of its
requests carries `when=is_systemd_host` (`host.family` in `Ubuntu` or `RedHat`),
so the Alpine hosts — which boot OpenRC and rotate through a cron job the `openrc`
module covers — plan and log as skipped instead of failing the apply with
`doas: systemctl: command not found`. The remaining mutating examples use sudo on
ordinary hosts and passwordless doas on Alpine. Because the module never installs
its tool, each script first awaits the shared `provision_logrotate.py`, which
installs the family's own `logrotate` package — the deb, the RPM or the apk —
from stock repositories.

## Installed version, rules and state

`logrotate_version.py` gathers `LogrotateVersion`; `logrotate_config.py` gathers
`LogrotateConfig`; and `logrotate_status.py` gathers `LogrotateStatus`. Missing
binaries or state files produce empty or `None` values rather than failing the
gather.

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

`logrotate_rule.py` requests the same typed rule twice, demonstrating that the
first apply spools, validates and installs it while the second is a no-op. The
staged validation checks the exact bytes before the elevated install: it runs
`logrotate -d` on a root-owned copy of the spool, because an elevated
`logrotate` refuses to validate a login-user-owned config file — recent
versions ignore such files wholesale and exit non-zero.

::: logrotate_rule
    options:
      members: []

## Validation and forced rotation

`logrotate_validate.py` runs a debug dry run without changing logs or state.
`logrotate_rotate.py` forces rotation with verbose output and is intentionally
non-idempotent.

::: logrotate_validate
    options:
      members: []

::: logrotate_rotate
    options:
      members: []

## Scheduler

`logrotate_service.py` requests the same timer state twice to demonstrate
apply-phase convergence of both the running and enabled flags, on the systemd
families only: the requests carry `when=is_systemd_host`, so an OpenRC Alpine
host is skipped rather than started.

::: logrotate_service
    options:
      members: []
