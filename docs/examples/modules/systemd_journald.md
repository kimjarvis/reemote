# Module examples: systemd_journald

Scripts under `examples/modules/systemd_journald/` demonstrate the four facts and
five operations of the
[`systemd_journald`](../../modules/systemd_journald.md) module. They connect to
real hosts. **Host prerequisite:** systemd-journald (`journalctl`,
`systemd-analyze`) ships in the baseline `systemd` package on Ubuntu and RedHat,
so there is no supporting software to install or uninstall. The standalone,
non-rendered `provision_systemd_journald.py` program is still the directory's
provisioning boundary: it requires `--inventory`/`-i` (a path to an existing
inventory file, help `"inventory file"`, with no default) and `--present`/`-p`
(`True` provisions, `False` uninstalls and restores the host), and both
directions are explicit no-ops that contact no host. Run it before the examples:

    uv run python examples/modules/systemd_journald/provision_systemd_journald.py --inventory inventory.json --present True

`--present False` reports the same no-op teardown: removing `systemd` would take
the init system with it. The example scripts assume systemd-journald is already
present, do not call the provisioning action, and only import utility functions
(`inventory_parser`, `SUPPORTED_FAMILIES`) from the helper. Every script reads
the inventory file named by `--inventory` (e.g. `inventory.json`) and validates
it up front with `validate_inventory`, and guards on `is_supported` against
`SUPPORTED_FAMILIES`, admitting only the Ubuntu and RedHat families; hosts in
other families (the OpenRC Alpine host, which has no systemd-journald) are
skipped and never connected. The offline pytest suite imports the scripts and
builds their requests but never opens those connections.

The read-only `systemd_journald_facts.py` keeps the Ubuntu and RedHat hosts from
the inventory file, gathers the effective configuration, disk usage, storage
mode and verification status, prints the skipped hosts on a visible line, and
prints the results as JSON.

## Gathering facts

The fact example materializes the hosts from the inventory file, filters them
with `is_supported`, gathers all four facts, closes every connection in a
`finally` block, and never connects the skipped hosts.

::: systemd_journald_facts
    options:
      members: []

## Managing a drop-in

`systemd_journald.config` compares the complete rendered drop-in with the file on
the host. The example snapshots the existing `99-reemote.conf` and
`98-reemote-no-restart.conf` (content and metadata), whether
`/etc/systemd/journald.conf.d` exists, and whether `systemd-journald` is running
before deploying, and writes the default drop-in twice to show apply-phase
idempotence: the first request writes and restarts journald, while the second
reads the installed content back and is a no-op. A third request uses a custom
`dropin_name` (`98-reemote-no-restart.conf`) with `restarted=False`, so it
installs that drop-in without restarting journald. A non-regular path, an
existing drop-in that cannot be read, or a service state other than
`active`/`inactive` fails the snapshot with an error instead of being treated as
absent or not running. It prints a dry-run plan followed by the real apply log
(`--check` stops after the plan) and is self-restoring: a cleanup deploy in
`finally` restores each captured drop-in byte for byte with its original mode
and owner or removes each example drop-in with `present=False` when it was
absent before, removes the drop-in directory only when the example created it,
and restores journald's original running state -- restarting only when a
restored drop-in actually differs from the snapshot and journald was running --
even after a failed apply, so the host is left as found.

::: systemd_journald_config
    options:
      members: []

## Enabling persistent storage

`systemd_journald.persistent` reconciles the persistent directory metadata and a
dedicated `Storage=persistent` drop-in, then restarts and flushes when needed. The
example snapshots the dedicated `99-reemote-persistent.conf`, whether
`/etc/systemd/journald.conf.d` exists, `/var/log/journal`, and whether
`systemd-journald` is running before deploying, then enables persistence twice
to show convergence. A non-regular or unreadable managed path, or a service state
other than `active`/`inactive`, fails the snapshot with an error instead of being
treated as absent or not running. It prints a dry-run plan followed by the real
apply log (`--check` stops after the plan) and is self-restoring: a cleanup
deploy in `finally` restores the drop-in first, stops journald when the restored
configuration or `/var/log/journal` metadata actually changed, then restores a
pre-existing `/var/log/journal` directory's metadata or removes `/var/log/journal`
only when it was absent before (so pre-existing journals are never deleted),
removes the drop-in directory only when the example created it, and finally
starts journald back to its original running state (leaving it stopped when it
was originally inactive) so the restored configuration is loaded after the
directory is back in place -- even after a failed apply, so the shared host is
left as found.

::: systemd_journald_persistent
    options:
      members: []

## Disabling persistent storage

`systemd_journald.persistent(enabled=False)` switches the dedicated drop-in to
`Storage=volatile`, restarts journald when that configuration changes, and removes
`/var/log/journal`. The disable example requests that state twice to show
convergence: the second request is a no-op once the drop-in, effective storage
mode and absent directory agree. It prints a dry-run plan followed by the real
apply log (`--check` stops after the plan). Disabling persistence deletes every
archived journal under `/var/log/journal` and is irreversible, so the example is
deliberately separate from the self-restoring enable example and runs no cleanup
deploy; review the plan before applying.

::: systemd_journald_persistent_disable
    options:
      members: []

## Vacuuming archived journals

`systemd_journald.vacuum` uses `JournaldDiskUsage` to skip a size-based vacuum when
usage is already below the requested ceiling, while age and file-count limits are
stateless and always run. The example issues one request per limit: a 500 MiB
size ceiling, a 14-day age limit and a 20-file limit. It prints a dry-run plan
followed by the real apply log (`--check` stops after the plan). Vacuuming
deletes archived journal files and is irreversible, so the example runs no
cleanup deploy; review the plan before applying.

::: systemd_journald_vacuum
    options:
      members: []

## Rotating active journals

`systemd_journald.rotate` is deliberately stateless: every request runs
`journalctl --rotate` and reports a change. The example stops after the dry plan
with `--check`; rotation has no inverse, so it runs no cleanup deploy.

::: systemd_journald_rotate
    options:
      members: []

## Flushing runtime journals

`systemd_journald.flush` is also deliberately stateless and runs
`journalctl --flush` on every request. The example stops after the dry plan with
`--check`; flushing has no inverse, so it runs no cleanup deploy.

::: systemd_journald_flush
    options:
      members: []
