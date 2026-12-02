# Module examples: buildx

Scripts under `examples/modules/buildx/` cover the four facts and four operations
of the [`buildx`](../../modules/buildx.md) module. Fact examples read the shared
`inventory.json`, gather over real SSH connections, close every host in `finally`,
and print results in inventory order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

These examples do not install Docker or Buildx. Target only hosts where both are
installed and usable by the inventory user. The builder, prune and use examples
expect a `multiarch` builder; the build example expects its context under
`/srv/reemote-build`. Elevated examples use `sudo=True`; remove that flag for
rootless Docker. The pytest suite never runs these scripts against the network.

## Buildx availability

[`BuildxAvailable`][reemote.modules.buildx.buildx.BuildxAvailable] reports whether
the Docker CLI can run the Buildx plugin.

::: buildx_available
    options:
      members: []

## Builders

[`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] returns builder
metadata keyed by name, including aggregate node status and platforms.

::: buildx_builders
    options:
      members: []

## Active builder

[`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder] returns
the selected builder name, or `None` when none is selected.

::: buildx_active_builder
    options:
      members: []

## Cache disk usage

[`BuildxDiskUsage`][reemote.modules.buildx.buildx.BuildxDiskUsage] returns Buildx's
cache totals with their original unit strings.

::: buildx_disk_usage
    options:
      members: []

## Builder lifecycle

[`buildx.builder`][reemote.modules.buildx.buildx.builder] creates, recreates,
bootstraps and selects a builder only when its state differs from the request.

::: buildx_builder
    options:
      members: []

## Builder selection

[`buildx.use`][reemote.modules.buildx.buildx.use] runs `docker buildx use` only
when another builder is active.

::: buildx_use
    options:
      members: []

## Cache pruning

[`buildx.prune`][reemote.modules.buildx.buildx.prune] always runs a non-interactive
prune, with optional builder, filter and retained-storage controls.

::: buildx_prune
    options:
      members: []

## Image builds

[`buildx.build`][reemote.modules.buildx.buildx] builds with `docker buildx build`
and skips a tagged build only when every requested local tag already exists.

::: buildx_build
    options:
      members: []
