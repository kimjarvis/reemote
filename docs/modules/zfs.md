# zfs module

The `zfs` module reads ZFS pools, datasets, filesystems, snapshots and volumes,
and manages datasets, snapshots, volumes, clones and their properties. Pools
themselves are read-only here — it does not create or destroy pools or install
ZFS; compose package-manager operations for the software and manage pool layout
separately.

::: reemote.modules.zfs.zfs
    options:
      show_root_heading: false
      members:
        - ZfsDatasets
        - ZfsFilesystems
        - ZfsPools
        - ZfsSnapshots
        - ZfsVolumes
        - dataset
        - filesystem
        - snapshot
        - volume


<!---

`reemote.modules.zfs.zfs` ports pyinfra's five ZFS facts and four ZFS
operations. `ZfsPools` runs
`zpool get -H all`; `ZfsDatasets` runs `zfs get -H all`. Both return a sorted
object-name -> property -> raw-string mapping. Each tab-separated row carries
`name`, `property`, `value` and `source`; the source is ignored, and a later
row for the same object/property wins. Blank and malformed rows are skipped,
so the parsers remain total where pyinfra's strict four-column unpack raises.

`ZfsFilesystems`, `ZfsSnapshots` and `ZfsVolumes` are projections of
`ZfsDatasets` selected by the `type` property. They compose the dataset fact,
issue one shell, and share its `zfs_datasets` simulated seam. The pool fact has
its own `zfs_pools` seam; every seam returns fresh nested dictionaries.

Pyinfra's `requires_command` gates are deliberately dropped: a missing `zfs`
or `zpool` exits 127 and raises `CommandNotFoundError`. The dataset fact's
additional kernel-module precondition is also dropped, leaving the ZFS tool to
report an unavailable module directly.

`dataset`, `snapshot`, `volume` and `filesystem` compare those facts before
yielding a frozen command descriptor. A missing object is created with `zfs
create` or `zfs snap`; `dataset` and `filesystem` also accept `origin` to create
a clone with `zfs clone` when the destination is absent. Clones inherit
properties from the destination parent unless explicitly overridden. An existing
object updates only explicitly requested writable properties whose normalized values
differ; and `present=False` destroys an existing object with `zfs destroy`. A
request already in its desired state yields nothing. `recursive` creates parent
datasets or destroys child datasets; for snapshots it controls `zfs snap -r`.
`destroy_dependents=True` independently selects `zfs destroy -R`, removing clones
that depend on the destroyed hierarchy. The creation-only `sparse` and
`volume_size` options, and `recursive` on creation, are deliberately ignored for
an existing object, matching pyinfra: changing a declared volume size does not
resize it.

Properties are supplied as a mapping or a tuple of `(key, value)` pairs, then
merged with pyinfra's shorthand keyword form. Boolean values render as ZFS `on`
and `off`. Size properties such as `quota`, `recordsize`, `refquota`,
`refreservation`, `reservation`, `special_small_blocks`, `volblocksize` and
`volsize` compare as byte counts, so `1G`, `1024M` and `1073741824` are equivalent.
Create-only properties (`casesensitivity`, `encryption`, `keyformat`,
`normalization`, `pbkdf2iters`, `utf8only` and `volblocksize`) are never sent to
`zfs set` on an existing object. A differing value follows
`create_only_mismatch`: `fail` raises `ValueError` by default, `warn` emits a
`UserWarning` and leaves it unchanged, and `ignore` leaves it unchanged silently.
One-shot iterators are rejected because prepare and apply must see the same
property values. This deliberately differs from reemote's usual absorbed-
`**kwargs` convention: here every leftover keyword is a ZFS property and
overrides the matching mapping entry. The merged properties are stored as tuple
pairs so operation requests and descriptors stay hashable across prepare and
apply. The `volume` and `filesystem` helpers share the dataset path, with and
without volume-creation options respectively. All four operations mutate pool
state and must be requested with `sudo=True`. They share the
`ZfsDatasets`/`ZfsSnapshots` simulated seams used by the tests.

--->
