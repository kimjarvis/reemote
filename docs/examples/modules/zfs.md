# Module examples: zfs

Scripts under `examples/modules/zfs/` demonstrate the five read-only facts and
four mutating operations of the [`zfs`](../../modules/zfs.md) module. They connect
to real hosts. **Host prerequisite:** the supporting software is provisioned
separately by the standalone, non-rendered `provision_zfs.py` program, which
requires `--inventory`/`-i` (a path to an existing inventory file, help
`"inventory file"`, with no default) and `--present`/`-p` (`True` provisions,
`False` uninstalls and restores the host). `--present True` installs the tools
(the `zfs` RPM from the zfsonlinux `zfs-kmod` repository on RedHat,
`zfsutils-linux` on Ubuntu), loads the `zfs` kernel module and creates a
loopback-backed `tank` pool where none exists, every step idempotent so a
converged host sends nothing. Run it before the examples:

    uv run python examples/modules/zfs/provision_zfs.py --inventory inventory.json --present True

The example scripts assume OpenZFS is already present, do not call the
provisioning action, and only import utility functions (`inventory_parser`,
`SUPPORTED_FAMILIES`, `blocked_hosts`, `drop_blocked`) from it. Every script
reads the inventory file named by `--inventory` (e.g. `inventory.json`) and
validates it up front with `validate_inventory`, and guards on `is_supported`
against `SUPPORTED_FAMILIES`, admitting only the Ubuntu and RedHat families;
the Alpine host, whose demo kernel ships no ZFS module, is skipped and never
connected. Because the prebuilt `kmod-zfs` carries no `kernel-core` pin, the
read-only capability probe `blocked_hosts` asks each RedHat host whether its
running kernel can load the module; a host that cannot is dropped by
`drop_blocked`, named on a `== Skipped ... ==` line of its own — the two CentOS
Stream 9 demo hosts hit this. Each fact script gathers across the guarded hosts,
closes every connection in `finally`, and prints each host's result as JSON. The
operation scripts print a dry-run plan followed by a real apply log (`--check`
stops after the plan) and undo their own changes: a cleanup deploy destroys the
datasets, snapshots, clones or volumes they created, even after a failed apply,
so the shared `tank` pool is left as found.

## Managing datasets

[`zfs.dataset`][reemote.modules.zfs.zfs.dataset] creates a missing dataset,
updates only differing properties and destroys it with `present=False`. The
example uses recursive creation and tuple-pair properties, and its cleanup
destroys the dataset again.

::: zfs_dataset
    options:
      members: []

## Cloning snapshots

[`zfs.dataset`][reemote.modules.zfs.zfs.dataset] and
[`zfs.filesystem`][reemote.modules.zfs.zfs.filesystem] accept `origin` to create a
clone when the destination is absent. The example ensures a source dataset and
snapshot before cloning it, so all three requests converge on the second run;
its cleanup destroys the clone, then the snapshot, then the source dataset.

::: zfs_clone
    options:
      members: []

## Managing filesystems

[`zfs.filesystem`][reemote.modules.zfs.zfs.filesystem] applies the dataset
behavior without volume-creation options, creating parents or destroying
children when `recursive=True`.

::: zfs_filesystem
    options:
      members: []

## Managing volumes

[`zfs.volume`][reemote.modules.zfs.zfs.volume] creates a sparse volume with
`size="1G"`. Its size is creation-only; later runs update properties without
resizing an existing volume.

::: zfs_volume
    options:
      members: []

## Managing snapshots

[`zfs.snapshot`][reemote.modules.zfs.zfs.snapshot] creates a missing snapshot
with `zfs snap`, updates differing properties and removes it with
`present=False`. Set `recursive=True` to snapshot child datasets. The example
ensures its source dataset before snapshotting it, so it is self-contained on a
freshly provisioned pool, and its cleanup destroys the snapshot and then the
source dataset.

::: zfs_snapshot
    options:
      members: []

## Pool properties

`ZfsPools` runs `zpool get -H all` and returns pool names mapped to their raw
property values.

::: zfs_zfs_pools
    options:
      members: []

## Dataset properties

`ZfsDatasets` runs `zfs get -H all` and returns every dataset, snapshot and
volume with its raw property values.

::: zfs_zfs_datasets
    options:
      members: []

## Filesystems

`ZfsFilesystems` projects `ZfsDatasets` to entries whose `type` is
`filesystem`.

::: zfs_zfs_filesystems
    options:
      members: []

## Snapshots

`ZfsSnapshots` projects `ZfsDatasets` to entries whose `type` is `snapshot`.

::: zfs_zfs_snapshots
    options:
      members: []

## Volumes

`ZfsVolumes` projects `ZfsDatasets` to entries whose `type` is `volume`.

::: zfs_zfs_volumes
    options:
      members: []

## Removing OpenZFS: the boundary teardown

`provision_zfs.py --inventory inventory.json --present False` is provisioning's
mirror, and the order of its one guarded `Shell` action matters: destroy the
online `tank` pool, detach every loopback attachment of the backing image,
delete the image, and only *then* try `modprobe -r zfs`. The whole chain runs
under `set -e`, and OpenZFS is entitled to refuse that unload — destroy the last
pool and the module can keep a baseline reference for as long as its own
`z_taskq` threads exist, which no wait drains and no dependency the examples
created explains. Unloading first would let that benign refusal hide the two
things the sweep really allocated: a `/dev/loop` device and a 256 MiB root-owned
`/var/tmp/reemote-zfs.img` left behind with the host below its pre-provision
state in every other respect. So the storage halves always run and the unload is
*reported* rather than fatal — the action prints `MODULE HELD refcnt=<n>` and
the teardown answers `== Held (zfs module retained, no pools left): <host> (refcnt=<n>) ==`
and still exits `0`. Then the packages, keyed by family like the installs they
reverse: Ubuntu purges `zfsutils-linux`, RedHat removes the `zfs` meta with the
`zfs-release` RPM that carried its repository and the `epel-release` the repo
step installed first, and a never-provisioned host walks the same guards and
changes nothing.

    uv run python examples/modules/zfs/provision_zfs.py --inventory inventory.json --present False
