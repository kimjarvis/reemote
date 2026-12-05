# Module examples: podman

Scripts under `examples/modules/podman/` cover the nine facts and eight operations of the
[`podman`](../../modules/podman.md) module. Every example reads the shared
`inventory.json` in the current working directory and validates it before any host
is materialized. Fact examples gather over the real transport, close every
connection in `finally`, and print the raw JSON result in inventory order.
Operation examples build a branch-free `deploy` generator, print a dry-run plan,
then apply it and print the log.

These examples carry no family guard: target only hosts where Podman is
installed and usable by the inventory user. Rootful operation examples use
`sudo=True`; omit it for rootless Podman. The pytest suite never runs them
against the network.

## System information

`PodmanSystemInfo` returns `podman system info --format=json` unchanged.

::: podman_podman_system_info
    options:
      members: []

## Containers

`PodmanPs` returns every container, including stopped containers.

::: podman_podman_ps
    options:
      members: []

## Container inspection

`PodmanContainerInspect` returns the raw inspect object for one container name or
ID, or `None` when the command yields no object.

::: podman_podman_container_inspect
    options:
      members: []

## Images

`PodmanImages` returns every local image.

::: podman_podman_images
    options:
      members: []

## Image inspection

`PodmanImageInspect` returns the raw inspect object for one image name, ID or
digest, or `None` when the command yields no object.

::: podman_podman_image_inspect
    options:
      members: []

## Volumes

`PodmanVolumes` returns every named volume.

::: podman_podman_volumes
    options:
      members: []

## Pods

`PodmanPods` returns every pod.

::: podman_podman_pods
    options:
      members: []

## Quadlets

`PodmanQuadlets` returns the quadlet listing (Podman 5.6.0 or newer).

::: podman_podman_quadlets
    options:
      members: []

## Networks

`PodmanNetworks` returns every network.

::: podman_podman_networks
    options:
      members: []

## Container lifecycle

[`podman.container`][reemote.modules.podman.podman.container] creates, removes,
starts or stops a container and re-runs without changes once it reaches the
requested state.

::: podman_container
    options:
      members: []

## Images

[`podman.image`][reemote.modules.podman.podman.image] pulls or removes an image.
Non-latest tags and digests are pulled only when absent; latest and untagged
images refresh on every run.

::: podman_image
    options:
      members: []

## Builds

[`podman.build`][reemote.modules.podman.podman.build] builds a context and tags
the result. Supplying tags makes it idempotent unless `force=True`.

::: podman_build
    options:
      members: []

## Volumes

[`podman.volume`][reemote.modules.podman.podman.volume] creates or removes a
named volume without reconfiguring an existing one.

::: podman_volume
    options:
      members: []

## Networks

[`podman.network`][reemote.modules.podman.podman.network] creates or removes a
network using Podman-supported driver and IPAM options.

::: podman_network
    options:
      members: []

## Pruning

[`podman.prune`][reemote.modules.podman.podman.prune] is stateless and runs a
non-interactive system prune on every deployment.

::: podman_prune
    options:
      members: []

## Compose

[`podman.compose`][reemote.modules.podman.podman.compose] always invokes Compose;
the CLI decides which services, if any, need changing.

::: podman_compose
    options:
      members: []

## Container commands

[`podman.container_exec`][reemote.modules.podman.podman.container_exec] always
runs a shell command or explicit argv inside an existing running container.

::: podman_container_exec
    options:
      members: []
