# Module examples: lxc

Scripts under `examples/modules/lxc/` cover the seven facts and five operations
of the [`lxc`](../../modules/lxc.md) module. Every script reads the inventory
file named by `--inventory` (for example `inventory.json`), validates it up
front with `validate_inventory`, and gathers over the real transport; the fact
examples close every connection in `finally` and print the result in inventory
order. The operation examples build a branch-free `deploy` generator, print a
dry-run plan, and then apply it and print the log.

Classic LXC is not installed out of the box, so the scripts share a standalone
provisioning helper rather than calling it themselves. Run it first:

```bash
uv run python examples/modules/lxc/provision_lxc.py --inventory inventory.json --present True
```

`--present True` installs the liblxc tools — the `lxc` and `lxc-templates` debs
on Ubuntu, or the EPEL RPM pair plus the `dnsmasq` that serves the bridge's DHCP
on RedHat — brings up the `lxc-net` service and the `lxcbr0` bridge the default
container config names, and creates and starts the shared `web-01` fixture the
examples work on. `--present False` destroys `web-01` and its snapshots, stops
and disables `lxc-net`, and removes the packages again (purge on Ubuntu, remove
with EPEL on RedHat).

The helper knows the `"Ubuntu"` and `"RedHat"` families only
(`SUPPORTED_FAMILIES`), so each script carries the matching `is_lxc_host` guard
and the `alpine` host is skipped — that demo kernel ships no `bridge` module for
a container to start into. Within those families the helper asks the booted
kernel first: a read-only `modprobe iptable_nat && modprobe xt_MASQUERADE`
answers whether `lxc-net` can program the bridge at all, and a host that says
no — the EL10 altarch `_v2` kernel ships no `xt_*` module — is set aside before
a package is sent, every script reporting it through `drop_blocked` as
`== Skipped (host): reason ==`. Elevated requests use `sudo=True`; replace that
with the appropriate inventory privilege when using `su` or `doas`.

The examples assume the helper has run and only import utility functions and
constants from it (`SUPPORTED_FAMILIES`, `blocked_hosts`, `drop_blocked`,
`inventory_parser`). Each operation example undoes its own host changes in a
cleanup pass in `finally` — removing the demo configuration from `web-01`,
leaving or returning it to a running container, and deleting any snapshot the
example created — and `--check` stops after the dry plan, before anything is
applied or cleaned up. The read-only fact examples take no `--check` switch and
have no cleanup pass. The pytest suite imports the scripts but never runs them
against the network.

## Container listing

`LxcContainers` returns each container's state, IPv4 address and autostart flag.

::: lxc_lxc_containers
    options:
      members: []

## Container information

`LxcContainerInfo` returns normalized `lxc-info` output for `web-01`, or `None`
when the container is absent.

::: lxc_lxc_container_info
    options:
      members: []

## Creation templates

`LxcTemplates` lists locally installed templates.

::: lxc_lxc_templates
    options:
      members: []

## Configured container directory

`LxcConfigPath` reads `lxc.lxcpath` rather than assuming `/var/lib/lxc`.

::: lxc_lxc_config_path
    options:
      members: []

## Effective container configuration

`LxcConfig` returns the effective `lxc.*` options for `web-01`.

::: lxc_lxc_config
    options:
      members: []

## Raw container configuration

`LxcConfigFile` preserves the raw config text and distinguishes an absent file
from an empty one. The example resolves each host's configured LXC path first.

::: lxc_lxc_config_file
    options:
      members: []

## Snapshot listing

`LxcSnapshots` lists snapshots of `web-01`.

::: lxc_lxc_snapshots
    options:
      members: []

## Container lifecycle and configuration

[`lxc.container`][reemote.modules.lxc.lxc.container] creates `web-01`, applies
`lxc.environment=REEMOTE_DEMO=A`, and starts it. The script yields the request
twice so the second is an apply-phase no-op, and its cleanup pass removes the
demo configuration and ensures `web-01` is running again.

::: lxc_container
    options:
      members: []

## Lifecycle state

[`lxc.state`][reemote.modules.lxc.lxc.state] stops the existing `web-01`
container. The repeated request demonstrates idempotence, and the cleanup pass
starts `web-01` again.

::: lxc_state
    options:
      members: []

## Configuration reconciliation

[`lxc.config`][reemote.modules.lxc.lxc.config] reconciles one config entry while
preserving every unrelated line. The repeated request becomes a no-op after the
first install, and the cleanup pass removes the managed entry again.

::: lxc_config
    options:
      members: []

## Commands inside a container

[`lxc.attach`][reemote.modules.lxc.lxc.attach] is stateless and runs a shell
command inside the existing running `web-01` container. The script makes no host
changes, so it takes no `--check` switch and has no cleanup pass.

::: lxc_attach
    options:
      members: []

## Snapshots

[`lxc.snapshot`][reemote.modules.lxc.lxc.snapshot] creates an automatically
named snapshot. Creation is stateless; deletion with an explicit name is the
idempotent direction. The deploy stops `web-01` first, because a
directory-backed container has no copy-on-write storage to point a snapshot at:
`lxc-snapshot` makes a copy-clone and refuses a running original. The cleanup
wave reads the generated snapshot name from the host, deletes the snapshot(s),
and starts `web-01` again.

::: lxc_snapshot
    options:
      members: []
