# Module examples: systemd_journald

Scripts under `examples/modules/systemd_journald/` demonstrate the four facts and
five operations of the
[`systemd_journald`](../../modules/systemd_journald.md) module. Each script reads the
shared `inventory.json` in the current working directory, validates it before any
host is materialized, and connects for real when run directly; the operation
examples carry a `when=is_systemd` guard so non-systemd (Alpine) hosts skip the
request cleanly. The offline pytest suite imports the scripts and builds their
requests but never opens those connections. Review every dry-run plan before
applying.

The read-only `systemd_journald_facts.py` gathers the effective configuration,
disk usage, storage mode and verification status and prints them as JSON.

## Gathering facts

The fact example materializes the hosts from `inventory.json`, gathers all four facts, and
closes every host connection in a `finally` block.

::: systemd_journald_facts
    options:
      members: []

## Managing a drop-in

`systemd_journald.config` compares the complete rendered drop-in with the file on
the host. The example requests it twice to show apply-phase idempotence: the first
request writes and restarts journald, while the second reads the installed content
back and is a no-op.

::: systemd_journald_config
    options:
      members: []

## Enabling persistent storage

`systemd_journald.persistent` reconciles the persistent directory metadata and a
dedicated `Storage=persistent` drop-in, then restarts and flushes when needed. The
example enables it twice to show convergence.

::: systemd_journald_persistent
    options:
      members: []

## Vacuuming archived journals

`systemd_journald.vacuum` uses `JournaldDiskUsage` to skip a size-based vacuum when
usage is already below the requested ceiling. The example sets a 500 MiB limit.

::: systemd_journald_vacuum
    options:
      members: []

## Rotating active journals

`systemd_journald.rotate` is deliberately stateless: every request runs
`journalctl --rotate` and reports a change.

::: systemd_journald_rotate
    options:
      members: []

## Flushing runtime journals

`systemd_journald.flush` is also deliberately stateless and runs
`journalctl --flush` on every request.

::: systemd_journald_flush
    options:
      members: []
