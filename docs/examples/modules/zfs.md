# Module examples: zfs

Scripts under `examples/modules/zfs/` demonstrate the five read-only facts and
four mutating operations of the [`zfs`](../../modules/zfs.md) module. They connect
to real hosts: install ZFS and load its kernel module first, and edit
`inventory.json` to target only hosts with an existing pool. Each fact script
validates the inventory before connecting, gathers across it without a family
guard, closes every connection in `finally`, and prints each host's result as
JSON. The operation scripts print a dry-run plan followed by a real apply log;
their apply phase creates, updates or destroys datasets, snapshots or volumes,
so review the plan before running them.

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
`present=False`. Set `recursive=True` to snapshot child datasets.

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
