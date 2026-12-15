# logrotate module

The `logrotate` module reads the installed version, parsed rotation rules and
last-rotation state, and manages validated drop-ins, forced rotation and the
systemd timer. It does not install distribution packages or manage non-systemd
schedulers, so compose it with package modules, [crontab](crontab.md),
[openrc](openrc.md) or [server](server.md) where needed.

<!---

## Facts

`LogrotateVersion` returns the installed release string or `None` when the
binary is absent. `LogrotateConfig` reads `/etc/logrotate.conf` and every regular
file directly under `/etc/logrotate.d` in one round trip. Each `LogrotateRule`
records its source, path patterns, common directives, scripts and any unknown
directives preserved verbatim. Global defaults are not inherited into individual
rules; the fact reports the directives written in each block.

`LogrotateStatus` parses `/var/lib/logrotate/status`, skips the version header
and malformed rows, and normalizes date-only and older timestamp spellings to
ISO-like text.

## Operations

`rule` renders one complete drop-in from typed arguments. `paths` and `create`
are tuples so operation requests remain hashable. The operation compares the
whole desired text with the current file, spools changed content to a
destination-derived `/tmp` directory created or verified as login-user-owned
mode `0700`, optionally runs `logrotate -d` against those exact bytes, and
installs the file as `root:root` mode `0644`. Validation failure
stops before the destination changes. `present=False` removes only the managed
drop-in.

`validate` always runs `logrotate -d` against a configuration file and is
intentionally stateless. `rotate` always runs `logrotate -vf`, optionally with
an explicit state file, and is intentionally non-idempotent. `service` converges
the running and boot-enabled state of `logrotate.timer`; it is systemd-only.

All mutating requests need root, normally through `sudo=True` (or the
inventory's `su`/`doas` equivalent). The spool transfer itself is unprivileged.
The module does not install `logrotate`; use the appropriate package operation
first when the binary is absent.

## Examples

The scripts under [`examples/modules/logrotate/`](../examples/modules/logrotate.md)
gather every fact and exercise every operation. They read the inventory file
named by `--inventory` (for example `inventory.json`), validate it up front,
print a dry-run plan before applying operations, select sudo or doas from the
host family, and assume the package is provisioned: run the standalone
`provision_logrotate.py --inventory inventory.json --present True` first (and
`--present False` afterwards to uninstall it). The operation examples take
`--check` to stop after the plan, and every mutating example except forced
rotation restores its own changes — the timer example snapshots each systemd
host's prior `logrotate.timer` running and enabled state (failing closed on an
ambiguous state) and restores it afterwards. The forced-rotation example
changes real log files and state; run
it only where immediate rotation is intended.

-->

::: reemote.modules.logrotate.logrotate
    options:
      show_root_heading: false
      members:
        - LogrotateVersion
        - LogrotateConfig
        - LogrotateRule
        - LogrotateStatus
        - LogrotateStatusEntry
        - rule
        - validate
        - rotate
        - service
