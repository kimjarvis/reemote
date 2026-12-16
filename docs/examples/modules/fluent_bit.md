
Scripts under `examples/modules/fluent_bit/` cover the four facts and four
operations of the [`fluent_bit`](../../modules/fluent_bit.md) module. Fact
examples gather over real SSH connections, close every host in `finally`, and
print results in inventory order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

## Inventory and host guard

Every example takes a required `-i` / `--inventory` path (help `inventory file`,
no default) to the inventory file (for example `inventory.json`), reads it, and
validates it up front with `validate_inventory` before any host is materialized.
It prints `== Inventory loaded from <path> ==` and the host list.

Every example guards its hosts with `is_fluent_bit_host` over the
`SUPPORTED_FAMILIES` tuple imported from the sibling provisioning script --
`Ubuntu` and `RedHat` only. Fluent Bit's installation manual lists Ubuntu LTS
releases and the Red Hat family (RHEL/CentOS Stream, alongside AlmaLinux and
Rocky Linux) as the officially supported Linux package targets. Alpine is not
officially supported: it uses musl libc rather than glibc, the vendor publishes
no Alpine package lane, and only a community `fluent-bit` package in Alpine's
`edge/testing` repository exists, so it is not recommended as a production
target. Operation requests carry `when=is_fluent_bit_host` and render as skips
on ineligible hosts; the read-only fact gathers filter the host list before the
fan-out, naming skipped hosts on a
`== Skipped (when guard is_fluent_bit_host): ... ==` line and never connecting
them.

## Provisioning and teardown

`examples/modules/fluent_bit/provision_fluent_bit.py` is the standalone,
non-rendered prerequisite and teardown program for the directory's supporting
software. It is not an example and is not rendered on this page. It takes the
required `-i` / `--inventory` path (help `inventory file`, no default) and a
required `-p` / `--present` boolean (`True` provisions Fluent Bit; `False`
uninstalls the package and removes the vendor repository and keyring it added,
leaving apt package conffiles and EPEL in place). Run it before the examples:

```bash
uv run python examples/modules/fluent_bit/provision_fluent_bit.py --inventory inventory.json --present True
```

and afterwards to remove the supporting software:

```bash
uv run python examples/modules/fluent_bit/provision_fluent_bit.py --inventory inventory.json --present False
```

Provisioning installs the `fluent-bit` package and the repositories it needs.
On Ubuntu it opens with a `server.LinuxDistribution` barrier, runs under
`run_waves`, and writes the vendor's codename-keyed APT repository with
`apt.sources_file` (which also installs the signed keyring) before
`fluent_bit.install`; no Ubuntu archive carries `fluent-bit`. On RedHat it
installs the EPEL `epel-release` package first because the base repositories
carry no `fluent-bit`, then calls `fluent_bit.install`. Both supported families
escalate through `sudo=True` and own a systemd unit. Alpine is skipped entirely,
matching the examples' guard.

Deprovisioning stops and disables the `fluent-bit` service while the package
still owns the unit, removes the package with `fluent_bit.install present=False`,
and then removes the Ubuntu vendor repository and its keyring with
`apt.sources_file present=False`. The RedHat EPEL release package is left in
place because it is the distribution's repository configuration, not this
directory's payload, and Ubuntu's `apt-get remove` leaves the package's
conffiles behind. Every request is fact-gated and idempotent.

The examples assume Fluent Bit is present on their hosts and do not call the
provisioning action; they only import utility functions and constants such as
`inventory_parser` and `SUPPORTED_FAMILIES` from `provision_fluent_bit.py`.
Each operation example snapshots the state it touches before deploying and
restores it in a `finally` cleanup deploy after the apply run -- even after a
failed apply -- so a run leaves the shared host as found. A cleanup failure does
not mask the main failure and exits non-zero only when the apply succeeded.
Operation examples accept `-c` / `--check` (help `Check, dry run`), which runs the
dry plan and then stops without changing any host; the read-only fact examples
have no such switch. Elevated operation requests use `sudo=True`. The pytest
suite never runs these scripts against the network.

## Version

[`FluentBitVersion`][reemote.modules.fluent_bit.fluent_bit.FluentBitVersion]
returns the installed version, or `None` when Fluent Bit is absent.

::: fluent_bit_version
    options:
      members: []

## Configuration check

[`FluentBitConfigCheck`][reemote.modules.fluent_bit.fluent_bit.FluentBitConfigCheck]
dry-runs a configuration and returns validity plus diagnostics. The example
gathers the default `/etc/fluent-bit/fluent-bit.conf` path and a missing custom
`path` so both a valid result and an invalid result with diagnostics are
printed.

::: fluent_bit_config_check
    options:
      members: []

## Plugins

[`FluentBitPlugins`][reemote.modules.fluent_bit.fluent_bit.FluentBitPlugins]
lists compiled plugins as sorted, qualified names.

::: fluent_bit_plugins
    options:
      members: []

## Buffer statistics

[`FluentBitBufferStats`][reemote.modules.fluent_bit.fluent_bit.FluentBitBufferStats]
reads storage metrics from Fluent Bit's local monitoring endpoint. The example
gathers the default endpoint and a custom `address`/`port` pair that is not
listening, showing the empty-dictionary fallback.

::: fluent_bit_buffer_stats
    options:
      members: []

## Install

[`fluent_bit.install`][reemote.modules.fluent_bit.fluent_bit.install]
installs or removes the distribution package through apt, dnf or apk. The
example exercises ensure-present, no-op repeat, remove, no-op repeat, reinstall,
and no-op repeat. On Ubuntu the reinstall pins the exact version captured from
the host's `AptPackages` fact; on RedHat it uses the repository default because
dnf does not accept the module's apt-style `fluent-bit=<version>` spec. It
snapshots the package presence and version and the service state, and restores
them after the apply run.

::: fluent_bit_install
    options:
      members: []

## Configure

[`fluent_bit.configure`][reemote.modules.fluent_bit.fluent_bit.configure]
deploys and validates the main configuration and optional parser/plugin files.
The example installs the main configuration with its `parsers.conf` and
`plugins.conf` siblings, repeats the request as a no-op, and writes an extra
configuration with `restart_on_change=False`, a custom mode and owner so the
service is not restarted. It snapshots the managed files and the service running
state, and restores them after the apply run.

::: fluent_bit_configure
    options:
      members: []

## Pipeline includes

[`fluent_bit.pipeline_include`][reemote.modules.fluent_bit.fluent_bit.pipeline_include]
installs or removes one classic-format pipeline fragment. The example installs
the include, repeats the request as a no-op, removes it with `present=False`,
and repeats the removal as a no-op. It snapshots the include file and whether
its `/etc/fluent-bit/conf.d` directory existed, and restores them after the apply
run.

::: fluent_bit_pipeline_include
    options:
      members: []

## Service

[`fluent_bit.service`][reemote.modules.fluent_bit.fluent_bit.service]
ensures the systemd or OpenRC service runtime and boot state. The example
enables and starts the service, repeats the request as a no-op, requests an
explicit restart of the running service, stops and disables it, and repeats the
stop/disable request as a no-op. It snapshots the service running and enable
state, and restores it after the apply run.

::: fluent_bit_service
    options:
      members: []
