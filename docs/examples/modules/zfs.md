# Module examples: zfs

Scripts under `examples/modules/zfs/` demonstrate the five read-only facts and
four mutating operations of the [`zfs`](../../modules/zfs.md) module. They connect
to real hosts. **Host prerequisite:** each script provisions OpenZFS itself before
its own logic — it awaits `provision_zfs` from the sibling `provision_zfs.py`,
which installs the tools (the `zfs` RPM from the zfsonlinux `zfs-kmod` repository
on RedHat, `zfsutils-linux` on Ubuntu), loads the `zfs` kernel module and creates
a loopback-backed `tank` pool where none exists, every step idempotent so a
converged host sends nothing. Each script also guards on `is_supported`, admitting
only the Ubuntu and RedHat families the helper provisions; the Alpine host, whose
demo kernel ships no ZFS module, is skipped and never connected. Because the
prebuilt `kmod-zfs` carries no `kernel-core` pin, the helper probes each RedHat
host before installing: a kernel that does not provide the symbols that module
needs is dropped by `drop_blocked`, named on a `== Skipped ... ==` line of its own
and left with nothing installed. Each fact script
validates the inventory, provisions, gathers across the guarded hosts, closes every
connection in `finally`, and prints each host's result as JSON. The operation
scripts print a dry-run plan followed by a real apply log; their apply phase
creates, updates or destroys datasets, snapshots or volumes, so review the plan
before running them.

## Managing datasets

[`zfs.dataset`][reemote.modules.zfs.zfs.dataset] creates a missing dataset,
updates only differing properties and destroys it with `present=False`. The
example uses recursive creation and tuple-pair properties.

::: zfs_dataset
    options:
      members: []

## Cloning snapshots

[`zfs.dataset`][reemote.modules.zfs.zfs.dataset] and
[`zfs.filesystem`][reemote.modules.zfs.zfs.filesystem] accept `origin` to create a
clone when the destination is absent. The example ensures a source dataset and
snapshot before cloning it, so all three requests converge on the second run.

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
freshly provisioned pool.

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

`deprovision_zfs.py` is that provisioning's mirror, and the order of its one
guarded `Shell` action matters: destroy the online `tank` pool, detach every
loopback attachment of the backing image, delete the image, and only *then* try
`modprobe -r zfs`. The whole chain runs under `set -e`, and OpenZFS is entitled
to refuse that unload — destroy the last pool and the module can keep a baseline
reference for as long as its own `z_taskq` threads exist, which no wait drains
and no dependency the examples created explains. Unloading first would let that
benign refusal hide the two things the sweep really allocated: a `/dev/loop`
device and a 256 MiB root-owned `/var/tmp/reemote-zfs.img` left behind with the
host below its pre-provision state in every other respect. So the storage
halves always run and the unload is *reported* rather than fatal — the action
prints `MODULE HELD refcnt=<n>` and the teardown answers
`== Held (zfs module retained, no pools left): <host> ==` and still exits `0`.
Then the packages, keyed by family like the installs they reverse: Ubuntu purges
`zfsutils-linux`, RedHat removes the `zfs` meta with the `zfs-release` RPM that
carried its repository and the `epel-release` the repo step installed first, and
a never-provisioned host walks the same guards and changes nothing.
