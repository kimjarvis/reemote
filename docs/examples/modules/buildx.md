# Module examples: buildx

Scripts under `examples/modules/buildx/` show the container-image build workflow
the [`buildx`](../../modules/buildx.md) module drives with Docker Buildx, but run
through reemote's [`podman`](../../modules/podman.md) module instead. Enterprise
Linux (the AlmaLinux 10 host in the shared `inventory.json`) ships no `docker` or
`buildx` package, so the Docker Buildx CLI the examples used to invoke was absent
and every fact read exited 127 with `CommandNotFoundError`. Podman is the EL-native
runtime, so the examples now install it and build images with it.

Each script reads `inventory.json` from the current working directory, validates it
and filters to the `Ubuntu` and `RedHat` families this suite supports; with no host
of either family it prints a notice and exits 0 rather than failing. Every example
awaits the shared `provision_podman` helper first, which installs the `podman`
package idempotently per family (`apt.packages` on Ubuntu, `dnf.packages` on
RedHat, both elevated with `sudo`). Fact examples then gather over the real
transport, close every connection in `finally`, and print the raw JSON result in
inventory order; operation examples build a branch-free `deploy` generator, print a
dry-run plan, then apply it and print the log. Rootful Podman uses `sudo=True`; omit
it for rootless Podman. The pytest suite never runs these scripts against the
network.

## System information

`PodmanSystemInfo` returns `podman system info --format=json` unchanged -- the
Podman stand-in for the old Buildx availability probe.

::: buildx_available
    options:
      members: []

## Images

`PodmanImages` returns every local image, taking the place of listing the builders
Docker Buildx would have created.

::: buildx_builders
    options:
      members: []

## Containers

`PodmanPs` returns every container, including stopped ones, where the old example
read the currently active Buildx builder.

::: buildx_active_builder
    options:
      members: []

## Volumes

`PodmanVolumes` returns every named volume, the storage view that replaced Buildx's
cache disk usage.

::: buildx_disk_usage
    options:
      members: []

## Pulling the base image

[`podman.image`][reemote.modules.podman.podman.image] pulls a pinned base image.
Because Podman is daemonless there is no Buildx builder to create, so this is the
step that actually feeds a build.

::: buildx_builder
    options:
      members: []

## Image builds

[`podman.build`][reemote.modules.podman.podman.build] builds a context and tags the
result; supplying tags makes it idempotent unless `force=True`. The example
provisions its own `/tmp/reemote-build` context (`files.directory` plus an
unprivileged `files.put` of a `Containerfile`) before building.

::: buildx_build
    options:
      members: []

## Running the image

[`podman.container`][reemote.modules.podman.podman.container] creates and starts the
named container from the built image, standing in for the old `buildx.use` selection.

::: buildx_use
    options:
      members: []

## Pruning

[`podman.prune`][reemote.modules.podman.podman.prune] is stateless and runs a
non-interactive `podman system prune -f` on every deployment, reclaiming what the
Buildx cache prune used to.

::: buildx_prune
    options:
      members: []
