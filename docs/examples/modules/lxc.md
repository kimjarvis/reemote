# Module examples: lxc

Scripts under `examples/modules/lxc/` cover the seven facts and five operations
of the [`lxc`](../../modules/lxc.md) module. Fact examples read the shared
`inventory.json`, gather over the real transport, close every connection in
`finally`, and print the result in inventory order. Operation examples build a
branch-free `deploy` generator, print a dry-run plan, then apply it and print
the log.

These examples carry no family guard and do not provision LXC: target only hosts
where classic LXC is installed, configured and usable. Elevated requests use
`sudo=True`; replace that with the appropriate inventory privilege when using
`su` or `doas`. The pytest suite imports the scripts but never runs them against
the network.

## Container listing

`LxcContainers` returns each container's state, IPv4 address and autostart flag.

::: lxc_lxc_containers
    options:
      members: []

## Container information

`LxcContainerInfo` returns normalized `lxc-info` output for `web1`, or `None`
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

`LxcConfig` returns the effective `lxc.*` options for `web1`.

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

`LxcSnapshots` lists snapshots of `web1`.

::: lxc_lxc_snapshots
    options:
      members: []

## Container lifecycle and configuration

[`lxc.container`][reemote.modules.lxc.lxc.container] creates `web-01`, applies
`lxc.env.1=A=B`, and starts it. The script yields the request twice so the
second is an apply-phase no-op.

::: lxc_container
    options:
      members: []

## Lifecycle state

[`lxc.state`][reemote.modules.lxc.lxc.state] stops the existing `web-01`
container. The repeated request demonstrates idempotence.

::: lxc_state
    options:
      members: []

## Configuration reconciliation

[`lxc.config`][reemote.modules.lxc.lxc.config] reconciles one config entry while
preserving every unrelated line. The repeated request becomes a no-op after the
first install.

::: lxc_config
    options:
      members: []

## Commands inside a container

[`lxc.attach`][reemote.modules.lxc.lxc.attach] is stateless and runs a shell
command inside the existing running `web-01` container.

::: lxc_attach
    options:
      members: []

## Snapshots

[`lxc.snapshot`][reemote.modules.lxc.lxc.snapshot] creates an automatically
named snapshot. Creation is stateless; deletion with an explicit name is the
idempotent direction.

::: lxc_snapshot
    options:
      members: []
