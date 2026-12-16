# Module examples: podman

Scripts under `examples/modules/podman/` cover the nine facts and eight operations of the
[`podman`](../../modules/podman.md) module. Every example reads the inventory file named by
`--inventory` (for example `inventory.json`) and validates it up front with
`validate_inventory` before any host is connected. Fact examples gather over the real
transport, close every connection in `finally`, and print the raw JSON result in inventory
order. Operation examples build a branch-free `deploy` generator, print a dry-run plan,
then apply it and print the log; `--check` (`-c`) stops after the plan and makes no host
changes.

The directory's standalone prerequisite and teardown program is
`provision_podman_runtime.py`. It takes a required `--inventory` (`-i`, help
`"inventory file"`, no default) and a required boolean `--present` (`-p`, `True` to
provision, `False` to uninstall and restore). `--present True` installs the family's own
`podman` package plus the Docker Compose v2 provider `podman.compose` needs -- the
`podman` and `docker-compose-v2` debs with `apt.packages(... no_recommends=True)` on
Ubuntu (keeping `docker-compose-v2`'s recommended `docker.io` engine out of the
transaction), the `podman` and `docker-compose-plugin` RPMs with `dnf.packages` on
RedHat after `dnf.repo` adds the Docker CE Enterprise Linux channel (id `reemote-podman-docker-ce`),
and the `podman`, `nftables` and `docker-cli-compose` apks with `apk.packages` on
Alpine, where requests escalate through passwordless `doas`. The module always emits
`podman compose --project-directory ...`, which Docker Compose v2 accepts and
`podman-compose` rejects. Both providers connect to rootful Podman over
`/run/podman/podman.sock`, so the helper starts and enables the `podman.socket` systemd
unit on Ubuntu and RedHat and the `podman` OpenRC service on Alpine. On Alpine it also
writes `/etc/containers/containers.conf.d/reemote-podman-nftables.conf` with
`[network] firewall_driver = "nftables"` because netavark otherwise looks for the absent
`iptables` binary. It makes sure Podman has a usable storage driver (loading the
`overlay` kernel module or falling back to `vfs` under an isolated graph root when the
running kernel cannot load the module), and seeds the two `/srv` demo contexts the build
and compose examples document as pre-existing. `--present False` reverses those steps:
it removes only the seeded contexts and the Alpine firewall drop-in, stops and disables
the API socket/service, restores any saved storage configuration, removes isolated vfs
roots, removes the package set (and the RedHat repository), cleans Podman's runtime
storage and unloads the module again.

Recommended installation method for each family:

- **RedHat (supported and strongly recommended):** Podman is developed by Red Hat and
  shipped in AppStream for RHEL 8 and newer. Run `sudo dnf update -y` and
  `sudo dnf install -y podman` (verify that the AppStream repository is enabled if
  `podman` is unavailable). For the Compose example, add Docker's Enterprise Linux
  channel and install `docker-compose-plugin`, then `sudo systemctl enable --now
  podman.socket`.
- **Ubuntu (supported, with caveats):** the official archive carries `podman` from
  20.10 onward; run `sudo apt-get update` and `sudo apt-get -y install podman`. Some LTS
  releases carry older Podman versions unless a newer release or a third-party
  repository is used: Ubuntu 22.04 ships Podman 3.4, which has no `podman compose`
  subcommand, rejects `-d` on `podman volume create`, returns uppercase `Name` keys in
  `podman network ls --format=json`, and lacks `podman quadlet list --format=json`;
  Ubuntu 24.04 ships Podman 4.9, which also lacks `quadlet list --format=json`. For the
  Compose example install `docker-compose-v2` with
  `sudo apt-get -y --no-install-recommends install docker-compose-v2` and
  `sudo systemctl enable --now podman.socket`.
- **Alpine (supported for general/lightweight use, with extra setup):** enable the
  `community` repository in `/etc/apk/repositories`, then run `sudo apk update` and
  `sudo apk add podman nftables` (and `docker-cli-compose` for the Compose example),
  then `sudo rc-update add cgroups` and `sudo rc-service cgroups start` (use passwordless
  `doas` on the sudo-less demo images). Alpine runs OpenRC instead of systemd, so
  Quadlet facts cannot work there (`podman quadlet list --format=json` requires systemd);
  select the nftables firewall driver with the `containers.conf.d` drop-in above and
  start the OpenRC `podman` service for the Compose example. Rootless mode additionally
  needs subordinate UID/GID mappings in `/etc/subuid` and `/etc/subgid`, the `tun`
  module, `/dev/fuse` and shared mount propagation.

The examples assume Podman is already present and do not call the provisioner; they only
import utility functions such as `inventory_parser`, `privilege_kwargs` and
`gather_podman_fact` from it. Requests escalate with the family's own tool -- `sudo` on
Ubuntu and RedHat, passwordless `doas` on Alpine, which ships no `sudo` at all -- for
rootful Podman; drop that for rootless Podman owned by the inventory user. Each example
undoes its own host changes in a `finally` restore pass after a real apply, never under
`--check`; pruning is irreversible and documents why it has no restore pass. The pytest
suite never runs these examples against the network.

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
ID, or `None` when the command yields no object. The example is self-contained: it creates
a stopped `reemote-inspect` container, gathers the fact for both that container and a
missing name, then removes the container and its image again.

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
digest, or `None` when the command yields no object. The example pulls
`alpine:3.20`, gathers the fact for both that image and a missing reference, then removes
the image again.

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

`PodmanQuadlets` returns the quadlet listing (Podman 5.6.0 or newer and a systemd host, so Alpine's OpenRC image is not supported).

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
requested state. The example exercises create, a repeat no-op, stop, a repeat
stop, start again, a forced recreate, remove and a repeat removal, then removes
the image in its restore pass.

::: podman_container
    options:
      members: []

## Images

[`podman.image`][reemote.modules.podman.podman.image] pulls or removes an image.
Non-latest tags and digests are pulled only when absent; latest and untagged
images refresh on every run. The example pulls, repeats the no-op, forces a
refresh, removes and repeats the absent no-op.

::: podman_image
    options:
      members: []

## Builds

[`podman.build`][reemote.modules.podman.podman.build] builds a context and tags
the result. Supplying tags makes it idempotent unless `force=True`. The example
builds with two tags, an explicit Containerfile, build arguments, labels and
`pull=True`, repeats the no-op, then forces a no-cache rebuild at a new version
before its restore pass removes the tags and base image.

::: podman_build
    options:
      members: []

## Volumes

[`podman.volume`][reemote.modules.podman.podman.volume] creates or removes a
named volume without reconfiguring an existing one. The example creates it with
the local driver and a label, repeats the no-op, then removes and repeats the
absent no-op.

::: podman_volume
    options:
      members: []

## Networks

[`podman.network`][reemote.modules.podman.podman.network] creates or removes a
network using Podman-supported driver and IPAM options. The example creates a
bridge with a fixed subnet, gateway and label, repeats the no-op, then removes
and repeats the absent no-op.

::: podman_network
    options:
      members: []

## Pruning

[`podman.prune`][reemote.modules.podman.podman.prune] is stateless and runs a
non-interactive system prune on every deployment. The example runs the default
prune and a label-filtered prune that matches nothing it owns; the destructive
`all` and `volumes` options are intentionally left disabled and pruning has no
restore pass.

::: podman_prune
    options:
      members: []

## Compose

[`podman.compose`][reemote.modules.podman.podman.compose] always invokes Compose;
the CLI decides which services, if any, need changing. The example brings the
seeded project up, repeats up, runs down with volume removal, repeats down, and
removes the pulled image in its restore pass.

::: podman_compose
    options:
      members: []

## Container commands

[`podman.container_exec`][reemote.modules.podman.podman.container_exec] always
runs a shell command or explicit argv inside an existing running container. The
self-contained example creates a running Alpine container, exercises argv,
shell, environment, workdir, user and detached commands, then removes the
container and its image.

::: podman_container_exec
    options:
      members: []
