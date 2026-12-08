# Module examples: fluent_bit

Scripts under `examples/modules/fluent_bit/` cover the four facts and four
operations of the [`fluent_bit`](../../modules/fluent_bit.md) module. Fact
examples gather over real SSH connections, close every host in `finally`, and
print results in inventory order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

Every example reads the shared `inventory.json` in the current working directory and
validates it before any host is materialized, and every example guards its hosts with
`is_fluent_bit_host` -- the `Ubuntu` and `RedHat` families only. `Alpine` is excluded on
capability, not convenience: the `apk` indexes answer `No matching packages found` for
`fluent-bit` (enabling `testing` is not a route to it) and the vendor ships no Alpine
package, so the examples would have nothing to install there. Operation requests carry
`when=is_fluent_bit_host` and render as skips on ineligible hosts; the read-only fact
gathers filter the host list before the fan-out, naming skipped hosts on a
`== Skipped (when guard is_fluent_bit_host): ... ==` line and never connecting them.
Package installation requires repositories that
provide `fluent-bit`; the `configure` and `service` examples first await
`provision_fluent_bit` from the sibling `provision_fluent_bit.py` -- which installs
the `fluent-bit` package per family through `fluent_bit.install`, leading with the
EPEL `epel-release` package on Enterprise Linux where the base repositories carry
none, and writing the vendor's own APT repository on Ubuntu -- no Ubuntu archive
carries `fluent-bit`, and the vendor tree is keyed by release codename, so that
half opens with a `server.LinuxDistribution` barrier and runs under `run_waves` --
so the dry-run validator runs against a real binary and there is a real
service unit to reconcile -- the EPEL RPM's `/usr/bin/fluent-bit` on Enterprise
Linux, and the vendor deb's `/opt/fluent-bit/bin/fluent-bit` on Ubuntu, which that
deb installs off `PATH` at exactly the fallback location the module probes.
Elevated operation requests use
`sudo=True`. The pytest suite never runs these scripts against the network.

## Version

[`FluentBitVersion`][reemote.modules.fluent_bit.fluent_bit.FluentBitVersion]
returns the installed version, or `None` when Fluent Bit is absent.

::: fluent_bit_version
    options:
      members: []

## Configuration check

[`FluentBitConfigCheck`][reemote.modules.fluent_bit.fluent_bit.FluentBitConfigCheck]
dry-runs a configuration and returns validity plus diagnostics.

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
reads storage metrics from Fluent Bit's local monitoring endpoint.

::: fluent_bit_buffer_stats
    options:
      members: []

## Install

[`fluent_bit.install`][reemote.modules.fluent_bit.fluent_bit.install]
installs or removes the distribution package through apt, dnf or apk -- the library
covers all three managers, though this directory's examples run it on Ubuntu and
RedHat hosts only.

::: fluent_bit_install
    options:
      members: []

## Configure

[`fluent_bit.configure`][reemote.modules.fluent_bit.fluent_bit.configure]
deploys and validates the main configuration and optional parser/plugin files.

::: fluent_bit_configure
    options:
      members: []

## Pipeline includes

[`fluent_bit.pipeline_include`][reemote.modules.fluent_bit.fluent_bit.pipeline_include]
installs or removes one classic-format pipeline fragment.

::: fluent_bit_pipeline_include
    options:
      members: []

## Service

[`fluent_bit.service`][reemote.modules.fluent_bit.fluent_bit.service]
ensures the systemd or OpenRC service runtime and boot state.

::: fluent_bit_service
    options:
      members: []
