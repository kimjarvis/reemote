# lxd module

The `lxd` module manages LXD containers, virtual machines, images, profiles,
networks, projects and storage through the `lxc` CLI, and reads server information
and resource state. It does not install LXD or manage the `lxd` daemon's service;
compose package-manager and [`systemd`](systemd.md) operations for those tasks.

::: reemote.modules.lxd.lxd
    options:
      show_root_heading: false
      members:
        - LxdContainer
        - LxdContainers
        - LxdImage
        - LxdImageAlias
        - LxdImageAliases
        - LxdImages
        - LxdInstance
        - LxdInstanceConfig
        - LxdInstanceSnapshots
        - LxdInstanceState
        - LxdInstanceStateData
        - LxdInstances
        - LxdNetwork
        - LxdNetworks
        - LxdOperation
        - LxdOperations
        - LxdProfile
        - LxdProfiles
        - LxdProject
        - LxdProjectConfig
        - LxdProjects
        - LxdServerInfo
        - LxdServerInfoData
        - LxdServerResources
        - LxdServerResourcesData
        - LxdSnapshot
        - LxdStoragePool
        - LxdStoragePools
        - LxdStorageVolume
        - LxdStorageVolumes
        - container
        - image
        - image_alias
        - instance
        - instance_config
        - instance_copy
        - instance_snapshot
        - instance_state
        - network
        - operation
        - profile
        - project
        - storage_pool
        - storage_volume




<!---

`reemote.modules.lxd.lxd` combines the LXD facts and operations in a
single source, extending the baseline's one-fact/one-operation `lxd` namespace
(`lxd.LxdContainers` / `lxd.container`) toward complete control over and
visibility into the LXD daemon. Every fact and operation runs through the
`lxc` client on the target host (`--format json` listings, `lxc query`
REST reads), so the daemon's asynchronous mutations (launch, state
changes, copies, image downloads) are waited on by the CLI itself — no
REST polling is modelled in the library. Collections are project-scoped
through an explicit `project` option (default `"default"`), and a
`remote` option addresses any remote configured in the host's `lxc
remote` list; the parity pair (`LxdContainers` / `container`) keeps
upstream's unscoped shells.

## Facts

A fact is an asynchronous, queryable resource — never yielded by a
generator — implemented as a `process` coroutine returning the raw value
(over asyncssh in the real implementation). Read facts through
[`FactCache.get`][reemote.core.FactCache.get]. The server-wide facts
(`LxdServerInfo`, `LxdServerResources`, `LxdProjects`, `LxdProjectConfig`,
`LxdStoragePools`, `LxdOperations`) take only `remote`; the
project-scoped listings (`LxdImages`, `LxdImageAliases`, `LxdInstances`,
`LxdNetworks`, `LxdProfiles`, `LxdStorageVolumes`) and the per-instance
reads (`LxdInstanceConfig`, `LxdInstanceState`, `LxdInstanceSnapshots`)
also take `project`.

`LxdContainers` mirrors the baseline's `lxd.LxdContainers` verbatim: the same
`lxc list --format json --fast` command and the same passed-through
entries, with empty output hardened to `[]` instead of upstream's
assert-on-one-line crash.

The fifteen reemote-original facts answer the visibility gaps the baseline
leaves: `LxdServerInfo` (the REST `/1.0` daemon metadata and the
`api_extensions` capability list a deploy can branch on before using
extension-dependent features), `LxdServerResources`
(CPU/memory/GPU/storage/network hardware from the REST resources
document via `lxc query`), `LxdProjects` and `LxdProjectConfig`
(project listings and one project's configuration document),
`LxdInstances` (the FULL `lxc list` — config, devices, profiles and the
`volatile.base_image` fingerprint, VMs alongside containers),
`LxdInstanceConfig` (the REST instance document via `lxc query`: own
plus profile-inherited configuration), `LxdInstanceState` (runtime status,
PID, memory and network from the REST state resource via `lxc query`),
`LxdInstanceSnapshots` (the snapshots array projected from the
recursive REST instance document via `lxc query`), `LxdImages` and
`LxdImageAliases` (the image store
and its alias-to-fingerprint mappings), `LxdNetworks` (managed and
unmanaged networks), `LxdProfiles` (profiles with config and devices),
`LxdStoragePools` and `LxdStorageVolumes` (pools and their custom plus
instance-managed volumes), and `LxdOperations` (the background operations
currently registered on the daemon). The guarded single-target reads
(`2>/dev/null || true`) report a missing instance, project or pool as
`None`/`[]` rather than failing the deploy.

## Operations

An operation is an async generator: it reads facts through
[`FactCache.get`][reemote.core.FactCache.get], decides whether a change
is needed, records `ctx.changed`/`ctx.reason`, and yields one typed
command descriptor per mutation — never touching the host itself. Reach
operations through the namespace (`lxd.instance`), not the top-level
package.

`lxd.container` keeps the baseline's name and options, mirrors the
`LxdContainers` fact read and the `lxc launch` shell, and keeps the
stop-then-delete sequence for a running container with a forced stop
(`lxc stop <id> --force`) so a wedged container cannot hang cleanup —
plus its documented limitation of not checking an existing container's
base image.

The thirteen reemote-original operations close the control gaps:
`lxd.instance` is the comprehensive successor — create containers or VMs
with profiles/config/devices/ephemeral, reconcile an existing instance
NON-DESTRUCTIVELY (assign profiles, set drifted config keys, remove and
re-add drifted devices), and REPORT base-image drift in the reason only
(the developer-approved decision: a mismatch never recreates the
instance; a container/VM type mismatch raises
[`OperationError`][reemote.core.OperationError]). `present=False`
force-stops a running instance (`lxc stop <instance> --force`) before
deleting it, so a wedged instance cannot hang cleanup.
`lxd.instance_state` drives started/stopped/frozen idempotently against
`LxdInstanceState` (restarted/unfrozen are stateless actions that always
yield), `lxd.instance_config` reconciles an existing instance's own
config/devices/profiles, `lxd.instance_snapshot` creates/deletes
snapshots and restores statelessly, `lxd.instance_copy` copies locally
(idempotent on the destination's existence) or cross-remote (stateless).
`lxd.image` caches an image from a source remote or deletes it by
fingerprint/alias, `lxd.image_alias` points an alias at a fingerprint
(repointing deletes and recreates — the CLI has no repoint verb).
`lxd.project`, `lxd.network`, `lxd.storage_pool` and `lxd.storage_volume`
manage their resources idempotently (creation-time config, then per-key
drift sets; immutable type/driver changes raise `OperationError`, an
unmanaged network interface is never adopted or deleted, and only CUSTOM
volumes are managed). `lxd.profile` creates a profile then sets/attaches
the requested config and devices, reconciling only the drifted entries.
`lxd.operation` is the lower-level primitive for out-of-band mutations:
cancel a registered background operation and/or wait for its id to
disappear from `LxdOperations` (the wait always yields — a wait is an
action, not a desired state).

## Example

The supporting software is installed and removed by a standalone
`provision_lxd.py --inventory inventory.json --present True` (or
`--present False` to uninstall it): it installs the same `lxd` snap
(pinned to `6/stable`) on Ubuntu and RedHat — Enterprise Linux carries no
`lxd` RPM, so the RedHat half installs EPEL's `epel-release` and `snapd`
first, enables the snapd units, and adds the `/snap` symlink and
`/usr/sbin` wrappers — runs `lxd init --auto`, and adds the login user to
the `lxd` group; Alpine (`SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`) is
skipped before anything connects. The examples assume LXD is already
present, only import utility functions from the helper, and read the
inventory file named by their required `--inventory` argument (validated
up front with `validate_inventory`).

The read-only fact-gathering scripts `lxd_lxd_containers.py`,
`lxd_lxd_image_aliases.py`, `lxd_lxd_images.py`,
`lxd_lxd_instance_config.py`, `lxd_lxd_instance_snapshots.py`,
`lxd_lxd_instance_state.py`, `lxd_lxd_instances.py`,
`lxd_lxd_networks.py`, `lxd_lxd_operations.py`, `lxd_lxd_profiles.py`,
`lxd_lxd_project_config.py`, `lxd_lxd_projects.py`,
`lxd_lxd_server_info.py`, `lxd_lxd_server_resources.py`,
`lxd_lxd_storage_pools.py` and `lxd_lxd_storage_volumes.py` under
[`examples/modules/lxd/`](../examples/modules/lxd.md) gather the sixteen
facts respectively across an inventory with
[`gather_fact`][reemote.drivers.gather_fact] and print each host's
result as JSON.

The operation scripts (`lxd_container.py`, `lxd_image.py`,
`lxd_image_alias.py`, `lxd_instance.py`, `lxd_instance_config.py`,
`lxd_instance_copy.py`, `lxd_instance_snapshot.py`,
`lxd_instance_state.py`, `lxd_network.py`, `lxd_operation.py`,
`lxd_profile.py`, `lxd_project.py`, `lxd_storage_pool.py`,
`lxd_storage_volume.py`) under the same directory drive each operation
through the two-phase [`run`][reemote.drivers.run] — a dry-run plan then
a real apply — over an inventory, yielding the same request twice so the
second is a guaranteed apply-phase no-op where the operation is
idempotent. Each takes `--check` to stop after the dry plan with no host
changes and removes its own artifacts in a `finally` cleanup deploy: the
instance-dependent examples (`lxd_instance_state.py`,
`lxd_instance_config.py`, `lxd_instance_snapshot.py`,
`lxd_instance_copy.py` and `lxd_storage_volume.py`) bootstrap and remove
`web1` or the `fast` pool (probing that setup read-only under `--check`),
`lxd_operation.py` is stateless and creates nothing, `lxd_image_alias.py`
probes its cached image read-only under `--check`, and the remaining
examples remove the resource they created.

--->
