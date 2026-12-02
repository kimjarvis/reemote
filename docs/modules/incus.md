# incus module

The `incus` module reads Incus instances, storage pools, networks and profiles,
and reconciles those resources through the `incus` CLI. It does not install
Incus, initialize the daemon or manage its service; target hosts must already
have a working Incus installation and an inventory user permitted to access it.

Facts return name-keyed mappings of raw JSON records. They accept an optional
`project`, preserve all fields emitted by Incus and treat empty or malformed
JSON as an empty mapping. A missing `incus` executable raises
`CommandNotFoundError`.

Operations compare requested config keys against those facts and yield commands
only for drift. They never delete unrequested config keys or devices, and they do
not attempt destructive changes to an existing resource's driver, network type,
image, container/VM type or profiles. Collection arguments are hashable tuples:
`config=(("key", "value"), ...)` and, for profile devices,
`devices=(("device", (("type", "nic"), ("network", "incusbr0"))),)`.
Request mutations with `sudo=True` when the inventory user cannot manage Incus
directly. A storage pool's `source` is creation-only: a mismatch on an existing
pool raises `OperationError` rather than emitting an invalid `incus storage set`
command. Missing instances with `running=False` are created directly with
`incus init`, without starting and then stopping them.

::: reemote.modules.incus.incus
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - IncusInstances
        - IncusInstance
        - IncusStoragePools
        - IncusStoragePool
        - IncusNetworks
        - IncusNetwork
        - IncusProfiles
        - IncusProfile
        - ensure_storage_pool
        - ensure_network
        - ensure_profile
        - ensure_instance
