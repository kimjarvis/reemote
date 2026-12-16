# Module examples: buildx

Scripts under `examples/modules/buildx/` show the Docker Buildx facts and
operations in the [`buildx`](../../modules/buildx.md) module against real
hosts. All three reemote families are supported — `Ubuntu`, `RedHat` and
`Alpine` — and every script picks its escalation tool from the host's static
family: `sudo` on Ubuntu and RedHat and passwordless `doas` on Alpine. The
module drives the Docker CLI and its Buildx plugin but installs neither, so the
examples share one standalone provisioning program.

`provision_buildx.py` is the prerequisite and teardown program; it is not
rendered as an example. It takes a required `--inventory` / `-i` path (help
`inventory file`, no default) and a required `--present` / `-p` boolean
(`True` provisions, `False` uninstalls and restores):

```bash
uv run python examples/modules/buildx/provision_buildx.py --inventory inventory.json --present True
uv run python examples/modules/buildx/provision_buildx.py --inventory inventory.json --present False
```

`--present True` installs the Docker engine and the Buildx CLI plugin per
family — the archive's `docker.io` and `docker-buildx` packages with
`apt.packages` on Ubuntu, the vendor CE set (`docker-ce`, `docker-ce-cli`,
`containerd.io`, `docker-buildx-plugin`) over a `dnf.repo` channel on RedHat,
and `docker` plus `docker-cli-buildx` with `apk.packages` on Alpine — and
starts and enables the Docker daemon with the family's init system
(`systemd.service` on Ubuntu and RedHat; on Alpine `openrc.service` starts
after a minimal `/etc/docker/daemon.json` disables iptables and the bridge and
selects the `vfs` storage driver, because the demo Alpine kernels carry no
overlay or netfilter modules). Before writing the Alpine config it snapshots
any pre-existing `/etc/docker/daemon.json`, and it records whether
`/var/lib/docker` already existed. `--present False` reverses the packages,
repository file and daemon, restores a pre-existing Alpine daemon config (or
removes the helper-written one), and removes `/var/lib/docker` only when it did
not exist before provisioning. Every operation request is fact-gated, with the
snapshot files written once per provisioning cycle and removed on deprovision,
so a second run in either direction is a no-op, and hosts of any other family
are skipped with a visible reason.

The example scripts assume Docker and Buildx are already present: they never
provision or uninstall the supporting software, and only import utility
functions such as `inventory_parser` and `privilege_kwargs` from the helper.
Each reads the inventory file named by `--inventory` (for example
`inventory.json`), validates it up front with `validate_inventory`, and prints
results in inventory order. The fact examples make no host changes. The
operation examples plan a dry run first and then apply it, take `--check` to
stop after the plan, and undo their own changes in a `finally` restore pass
(removing temporary builders, staged build contexts and configs, exported cache
directories, loaded image tags, the temporary BuildKit driver image when the
example pulled it, and restoring the snapshotted active builder when one was
recorded). When no active builder was recorded (`None`), there is no name to
reselect and the restore pass leaves Buildx's post-removal selection alone. The
pytest suite never runs these scripts against the network.

## Availability

`BuildxAvailable` reports whether `docker buildx version` produced a version;
a Docker CLI without the plugin returns `False`, while a missing `docker`
binary raises `CommandNotFoundError`.

::: buildx_available
    options:
      members: []

## Builders

`BuildxBuilders` parses `docker buildx ls --no-trunc` into a dictionary keyed by
builder name, carrying each builder's driver, aggregate status, node platforms,
first endpoint and selected flag.

::: buildx_builders
    options:
      members: []

## Active builder

`BuildxActiveBuilder` returns the builder marked with `*`, or `None` when no
builder is selected. The selection examples snapshot it before changing
anything and select the original builder again in their restore pass when the
snapshot named one.

::: buildx_active_builder
    options:
      members: []

## Cache disk usage

`BuildxDiskUsage` preserves the unit strings from the `Total`, `Reclaimable`,
`Shared` and `Private` rows of `docker buildx du`.

::: buildx_disk_usage
    options:
      members: []

## Reconciling a builder

[`buildx.builder`][reemote.modules.buildx.buildx.builder] creates an absent
builder, removes it with `present=False`, and recreates it on driver/platform
drift or with `force=True`. The example stages a BuildKit config file, creates
the example builder with `bootstrap=False` and `use=False` (covering the
create-time `driver`, `driver_opts` and `config` options), then bootstraps and
selects it, repeats the matching request as a no-op, shows the platform-drift
and forced recreate paths, repeats the converged platform set as a no-op, and
ends with builder removal; its restore pass cleans up regardless.

::: buildx_builder
    options:
      members: []

## Selecting a builder

[`buildx.use`][reemote.modules.buildx.buildx.use] selects a builder only when
it is not already active. The example creates an unselected temporary builder,
selects it, and repeats the selection to show both the changing and idempotent
branches, restoring the original selection afterwards.

::: buildx_use
    options:
      members: []

## Pruning cache

[`buildx.prune`][reemote.modules.buildx.buildx.prune] is stateless and always
yields a non-interactive prune command. To avoid pruning a host's existing
cache, the example creates and selects an isolated temporary builder, runs a
full-option prune against it (`builder`, `all=True`, `keep_storage` rendered as
`--max-used-space`, and `filters`), then runs a default prune against the
active builder, and removes the temporary builder and any BuildKit driver image
it pulled in its restore pass.

::: buildx_prune
    options:
      members: []

## Building images

[`buildx.build`][reemote.modules.buildx.buildx.build] covers context paths,
tags, Dockerfiles, build arguments, labels, targets, platforms, network mode,
local cache import/export, secrets, pull, no-cache, force, builder selection,
load and a custom `build_cmd` prefix (`--progress=plain`). The example stages a
self-contained context (Dockerfile, payload and secret file) under `/tmp`,
creates a temporary builder without selecting it, runs a full-option loaded
build, repeats it to show the `_DockerImageTags` idempotence no-op, forces a
rebuild from the exported local cache, and runs an untagged `no_cache` build
that never consults the tag fact. Its restore pass removes the builder, the
staged tree, the loaded image tags and the temporary BuildKit driver image when
the example pulled it. `push=True` needs a registry to push to and is
deliberately not exercised live (it is covered by the module unit tests).

::: buildx_build
    options:
      members: []
