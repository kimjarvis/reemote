# buildx module

The `buildx` module reads Docker Buildx builder, selection and cache state and
manages builder instances, builder selection, cache pruning and image builds.
It requires an installed Docker CLI with the Buildx plugin on the target host;
it does not install Docker or Buildx and does not manage the Docker daemon.
Compose [`docker_compose_v2`](docker_compose_v2.md) to run multi-service stacks
from those images, or [`podman`](podman.md) for Podman-based builds. Rootful
Docker normally needs `sudo=True` (or `su=True`/`doas=True`) on requests and
fact reads, while rootless Docker must run unelevated as the inventory user so
both the fact reads and the builds use the same Docker identity.

::: reemote.modules.buildx.buildx
    options:
      show_root_heading: false
      members:
        - BuildxActiveBuilder
        - BuildxAvailable
        - BuildxBuilder
        - BuildxBuilders
        - BuildxDiskUsage
        - BuildxDiskUsageInfo
        - build
        - builder
        - prune
        - use
