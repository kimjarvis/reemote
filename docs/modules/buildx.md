# buildx module

The `buildx` module reads Docker Buildx builder and cache state and manages
builder instances, builder selection, cache pruning and image builds. It requires
an installed Docker CLI with the Buildx plugin; it does not install either Docker
or Buildx, and it does not manage the Docker daemon.

## Facts

::: reemote.modules.buildx.buildx
    options:
      show_root_heading: false
      members:
        - BuildxAvailable
        - BuildxBuilders
        - BuildxBuilder
        - BuildxActiveBuilder
        - BuildxDiskUsage
        - BuildxDiskUsageInfo

`BuildxAvailable` reports whether `docker buildx version` produced a version.
A missing Docker executable raises `CommandNotFoundError`; a Docker CLI without
the Buildx plugin returns `False`.

`BuildxBuilders` parses `docker buildx ls --no-trunc` into a dictionary keyed by
builder name. Each [`BuildxBuilder`][reemote.modules.buildx.buildx.BuildxBuilder]
entry contains the driver, aggregate status, node platforms, first endpoint and
selected state. The parser handles both current and legacy table headings and
aggregates indented node rows into their parent builder.

`BuildxActiveBuilder` returns the builder marked with `*`, or `None` when no
builder is selected. `BuildxDiskUsage` preserves the unit strings from the
`Shared`, `Private`, `Reclaimable` and `Total` rows of `docker buildx du`.

## Operations

::: reemote.modules.buildx.buildx
    options:
      show_root_heading: false
      members:
        - builder
        - use
        - prune
        - build

[`buildx.builder`][reemote.modules.buildx.buildx.builder] reconciles a named
builder. It creates an absent builder, removes it when `present=False`, and
recreates it when `force=True` or its driver/platforms drift from the request.
`bootstrap=True` starts a newly created or inactive builder, and `use=True`
selects it after reconciliation. `driver_opts` and `config` are create-time
options, so changing them does not recreate an otherwise matching builder unless
`force=True` is supplied.

[`buildx.use`][reemote.modules.buildx.buildx.use] selects a builder only when it is
not already active. [`buildx.prune`][reemote.modules.buildx.buildx.prune] is
stateless and always invokes a non-interactive prune. Its `keep_storage` option
maps to Buildx's `--max-used-space` flag; use `BuildxDiskUsage` in a separate fact
gather when a deployment needs threshold-driven pruning.

[`buildx.build`][reemote.modules.buildx.buildx] defaults to `docker buildx build`
and supports platforms, tags, build arguments, labels, targets, cache import and
export, secrets, builder selection, and push/load output. When tags and
`load=True` are supplied, it skips only if every tag already exists locally and
`force=False`. Push-only and cache-only builds are never skipped based on local
tags. Supplying no tags deliberately builds on every run.

List and mapping arguments use tuples so operation requests remain hashable.
Fact-backed operations read through the request's resolved `sudo`, `su` or `doas`
identity, keeping idempotence checks aligned with the mutation. Rootful Docker
normally needs `sudo=True`; rootless Docker must run as the inventory user without
elevation.
