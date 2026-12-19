# Module examples: lxd

Scripts under `examples/modules/lxd/` — one per fact or operation of
the [`lxd`](../../modules/lxd.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

Every script reads the inventory file named by the required `-i`/`--inventory`
argument (for example `--inventory inventory.json`, validated up front with
`validate_inventory`) and guards on the `"Ubuntu"` and `"RedHat"` families —
`is_supported`, the composition of the `is_ubuntu` and `is_redhat` halves, on
every operation request and as the host-list filter before each `gather_fact`
fan-out — targeting the demo hosts `ubuntu`, `web1` and `web2`; the Alpine demo
host fails the guard and is never connected. The operation requests ride
under `sudo=True`, so the `lxc` client talks to the daemon socket as root
— no password travels through operation arguments, plans or logs. The
fact-gathering scripts read as the login user, who needs access to the
daemon socket (member of the `lxd` group) for the reads to succeed —
provisioning adds that membership.

The provisioning helper (`provision_lxd.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions LXD, and
`--present False` (also `-p=False`) uninstalls it and restores the hosts'
pre-provision state. The scripts below assume LXD is already present on their
hosts and do not provision it themselves; they only import utility functions
such as `inventory_parser()` from the helper.

The read-only fact-gathering examples (`lxd_lxd_containers.py` reading
`LxdContainers`, `lxd_lxd_image_aliases.py` reading `LxdImageAliases`,
`lxd_lxd_images.py` reading `LxdImages`, `lxd_lxd_instance_config.py`
reading `LxdInstanceConfig`, `lxd_lxd_instance_snapshots.py` reading
`LxdInstanceSnapshots`, `lxd_lxd_instance_state.py` reading
`LxdInstanceState`, `lxd_lxd_instances.py` reading `LxdInstances`,
`lxd_lxd_networks.py` reading `LxdNetworks`, `lxd_lxd_operations.py`
reading `LxdOperations`, `lxd_lxd_profiles.py` reading `LxdProfiles`,
`lxd_lxd_project_config.py` reading `LxdProjectConfig`,
`lxd_lxd_projects.py` reading `LxdProjects`, `lxd_lxd_server_info.py`
reading `LxdServerInfo`, `lxd_lxd_server_resources.py` reading
`LxdServerResources`, `lxd_lxd_storage_pools.py` reading
`LxdStoragePools`, and `lxd_lxd_storage_volumes.py` reading
`LxdStorageVolumes`, each over `gather_fact`) are not rendered here —
they read a single fact, and the facts themselves are documented on the
[`lxd` module page](../../modules/lxd.md). The per-instance reads target
an instance named `web1` (the LXD instance the `lxd_instance.py` example
bootstraps and removes, not the `web1` demo host — create it with the
instance operation examples while inspecting the fact), the project read
targets `default`, and the volume read targets the `fast` pool
(`lxd_storage_pool.py` bootstraps and removes it); a missing target reads
as `None`/`[]` rather than failing the gather.

**Host provisioning.** Run `provision_lxd.py --inventory inventory.json
--present True` first: LXD is not set up out of the box on either family —
Ubuntu ships it as a snap rather than a default install, and Enterprise Linux
carries no `lxd` RPM at all — so the helper installs the `lxd` snap (pinned to
the `6/stable` channel) with `snap.package` and runs `lxd init --auto` on both
families. The RedHat half needs more, because EPEL is the only source of LXD
there: a `dnf.packages` install of `epel-release` and then `snapd`, then one
elevated `Shell` action that enables `snapd.service`/`snapd.socket` (both ship
disabled), links `/snap` to `/var/lib/snapd/snap`, and drops
`/usr/sbin/lxc`/`/usr/sbin/lxd` exec wrappers. The wrappers are what lets
the scripts keep flagging `sudo=True`: Enterprise Linux sudo has
`secure_path = /sbin:/bin:/usr/sbin:/usr/bin`, which carries `/usr/bin/snap`
but not the snaps' own bin directory, so a bare `sudo lxc` would die with
`command not found` — and a symlink is not enough, because the snap
dispatcher keys on the invoked name. Every step is idempotent — the installs
gated on the `SnapPackage` and installed-packages facts, the bring-up on its
own guards, the init on the daemon's own already-configured checks — so the
examples run even on a host where LXD was never installed, and a re-run
leaves an initialized daemon untouched. Provisioning covers socket access for
the unprivileged fact reads too: `usermod -aG lxd "$SUDO_USER"` (an elevated
`Shell` action, since the group database is no module namespace) adds the
login user to the group the snap creates, and every run opens a fresh SSH
session that picks the membership up; the operations themselves ride
`sudo=True` and need no group membership. `--present False` reverses the
stack: it removes the login user from the `lxd` group, uninstalls the `lxd`
snap, and on RedHat stops and disables the snapd units, removes `snapd` and
`epel-release`, then deletes the `/snap` symlink and `/usr/sbin` wrappers. The
steps are family-scoped — `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` — and
the helper groups the inventory by `family` before contacting anything, so an
Alpine host is never materialized or connected. The sixteen fact scripts are
read-only gathers that take `--inventory` only; each of the fourteen operation
scripts takes `--check` to stop after the dry plan (with no host changes) and
undoes its own artifacts in a `finally` cleanup deploy — `lxd_operation.py`
waits and creates nothing, `lxd_image_alias.py` probes the cached image
read-only under `--check`, and the instance-dependent examples bootstrap and
remove `web1` or the `fast` pool. Name your own machines in the file passed to
`--inventory` (e.g. `inventory.json`) to run against them.

## Managing a container (baseline parity)

The container operation: `lxd.container` mirrors the baseline's
`lxd.container` — same `id`/`present`/`image` options, same
[`LxdContainers`][reemote.modules.lxd.lxd.LxdContainers] fact read, same
`lxc launch <image> <id> < /dev/null` create shell and the same
stop-then-delete sequence for a running container (the stop is forced,
`lxc stop <id> --force`, so a container whose init ignores the
shutdown signal cannot hang cleanup). Upstream's documented
limitation stands for THIS operation: it does not check an existing
container's base image — `lxd.instance` below is the comprehensive
successor. The script yields the same create request twice — the second
is a guaranteed no-op in the apply phase, because the first launch is
visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). It takes `--check` to
stop after the dry plan and removes `container1` (`present=False`) in a
`finally` cleanup deploy.

::: lxd_container
    options:
      members: []

## Managing an instance

The instance operation: `lxd.instance` is the reemote-original
successor to `lxd.container`. It reads
[`LxdInstances`][reemote.modules.lxd.lxd.LxdInstances] to decide: an
absent instance yields one `lxc launch` carrying the type
(container/VM), profiles, config, devices and the ephemeral flag; an
existing one is reconciled NON-DESTRUCTIVELY — profiles assigned,
drifted config keys set, drifted devices removed and re-added. Base-image
drift is resolved through
[`LxdImages`][reemote.modules.lxd.lxd.LxdImages] and REPORTED in the
reason only, never recreated (destructive recreation stays an explicit
`present=False` choice); a container/VM type mismatch raises
[`OperationError`][reemote.core.OperationError]. The script yields the
same create request twice — the second is a guaranteed no-op in the
apply phase, because the first launch is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both
plan as changes). It takes `--check` to stop after the dry plan and removes
`web1` (`present=False`) in a `finally` cleanup deploy; a running instance
is force-stopped (`lxc stop web1 --force`) first so a wedged instance cannot
hang cleanup.

::: lxd_instance
    options:
      members: []

## Driving an instance's lifecycle state

The state operation: `lxd.instance_state` drives
started/stopped/frozen idempotently against
[`LxdInstanceState`][reemote.modules.lxd.lxd.LxdInstanceState] — the
CLI verb is yielded only when the status differs from the target.
`restarted` and `unfrozen` are STATELESS actions that always yield (a
restart is an action, not a desired state). The instance must already
exist — a missing one raises
[`OperationError`][reemote.core.OperationError] in prepare, so the script
bootstraps `web1` (`lxd.instance`) before the guarded stop and removes it
again in a `finally` cleanup deploy; `--check` probes that setup read-only and
stops after the plan. The script yields the same stop request
twice: on a running instance the second is a guaranteed no-op in the
apply phase, because the first stop is visible to it through the fresh
per-step fact cache; on an already-stopped instance both plan as no-ops.

::: lxd_instance_state
    options:
      members: []

## Updating an instance's configuration

The config operation: `lxd.instance_config` is the dedicated
reconciliation half of `lxd.instance` for an instance that must already
exist. It reads
[`LxdInstanceConfig`][reemote.modules.lxd.lxd.LxdInstanceConfig] and
compares desired keys against the instance's OWN config — an inherited
profile value is not an own key, so setting it IS a change; drifted
devices are removed and re-added, and a `profiles` tuple is assigned
wholesale when it differs (`None` leaves the current list alone). Config
keys are only SET, never unset. A missing instance raises
[`OperationError`][reemote.core.OperationError] in prepare, so the script
bootstraps `web1` (`lxd.instance`) before the guarded configuration and removes
it again in a `finally` cleanup deploy; `--check` probes that setup read-only
and stops after the plan. The script yields the same set request
twice — the second is a guaranteed no-op in the apply phase, because the
first set is visible to it through the fresh per-step fact cache (in the
prepare phase, where nothing is sent, both plan as changes).

::: lxd_instance_config
    options:
      members: []

## Managing an instance snapshot

The snapshot operation: `lxd.instance_snapshot` reads
[`LxdInstanceSnapshots`][reemote.modules.lxd.lxd.LxdInstanceSnapshots]:
an absent snapshot is created (`stateful=True` includes the runtime
state), an unwanted one deleted through the `instance/snapshot` name
form. `restore=True` is STATELESS and always yields `lxc restore` — stop
the instance first for a non-stateful restore. The instance must already
exist (the CLI fails the snapshot at apply time otherwise), so the script
bootstraps `web1` (`lxd.instance`) before the guarded snapshot and a `finally`
cleanup deploy removes `snap0` and then `web1`; `--check` probes that setup
read-only and stops after the plan. The script yields the same create request
twice — the second is a guaranteed no-op in the apply phase, because the
first snapshot is visible to it through the fresh per-step fact cache
(in the prepare phase, where nothing is sent, both plan as changes).

::: lxd_instance_snapshot
    options:
      members: []

## Copying an instance

The copy operation: `lxd.instance_copy` copies an instance to a new
name, locally or to another configured remote. On the SAME daemon it is
idempotent on the DESTINATION's existence — an existing destination is a
no-op (no refresh semantics; delete it first to re-copy). A CROSS-REMOTE
copy cannot read the destination's fact through this host's CLI scope,
so it is STATELESS and always yields; the CLI itself fails if the
destination name is taken. `instance_only=True` drops the snapshots,
`stateless=True` drops the runtime state. The source must already exist
(the CLI fails the copy at apply time otherwise), so the script bootstraps
`web1` (`lxd.instance`) before the guarded copy and a `finally` cleanup deploy
removes `web1-copy` and then `web1`; `--check` probes that setup read-only and
stops after the plan. The script yields the same local copy request
twice — the second is a guaranteed no-op in the apply phase, because the
first copy's destination is visible to it through the fresh per-step
fact cache (in the prepare phase, where nothing is sent, both plan as
changes).

::: lxd_instance_copy
    options:
      members: []

## Caching an image

The image operation: `lxd.image` reads
[`LxdImages`][reemote.modules.lxd.lxd.LxdImages]: an image already
cached by fingerprint OR alias is a no-op; an absent one is copied from
`source` (e.g. `ubuntu:24.04` — the CLI waits on the asynchronous
download natively), adding `--alias` when the reference is an alias
rather than a fingerprint. `present=False` deletes by the given
reference. The script yields the same cache request twice — the second
is a guaranteed no-op in the apply phase, because the first copy is
visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). It takes `--check` to
stop after the dry plan and removes the cached image (`present=False`) in a
`finally` cleanup deploy.

::: lxd_image
    options:
      members: []

## Managing an image alias

The alias operation: `lxd.image_alias` reads
[`LxdImageAliases`][reemote.modules.lxd.lxd.LxdImageAliases]: an alias
already targeting the desired fingerprint is a no-op; one targeting a
DIFFERENT fingerprint is deleted and recreated (the CLI has no
alias-repoint verb). `present=False` removes the alias only — the image
itself stays cached. The daemon rejects an unknown fingerprint, so the
script reads a real one with the gather → snapshot → factory split
(`two_deploy_split.py`'s shape): run 1 caches `ubuntu/24.04` with
`lxd.image`, `gather_fact` freezes each eligible host's `LxdImages`
fingerprint between the runs, and a factory closing over that frozen
dict builds the alias deploy once for both phases. It yields the same
create request twice — the second is a guaranteed no-op in the apply
phase, because the first alias is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both
plan as changes). It takes `--check` to probe the cached image read-only and
stop after the dry plan, and a `finally` cleanup deploy removes the
`ubuntu-noble` alias and then the cached image (`present=False`).

::: lxd_image_alias
    options:
      members: []

## Managing a project

The project operation: `lxd.project` reads
[`LxdProjects`][reemote.modules.lxd.lxd.LxdProjects] for existence and
[`LxdProjectConfig`][reemote.modules.lxd.lxd.LxdProjectConfig] for
config drift: an absent project is created with its `-c` config flags,
an existing one gets per-key sets (features and limits are mutable after
creation). `present=False` deletes the project — the CLI fails while it
is still in use, and the `default` project cannot be deleted. The script
yields the same create request twice — the second is a guaranteed no-op
in the apply phase, because the first create is visible to it through
the fresh per-step fact cache (in the prepare phase, where nothing is
sent, both plan as changes). It takes `--check` to stop after the dry plan and
removes the `apps` project (`present=False`) in a `finally` cleanup deploy.

::: lxd_project
    options:
      members: []

## Managing a profile

The profile operation: `lxd.profile` reads
[`LxdProfiles`][reemote.modules.lxd.lxd.LxdProfiles]: an absent profile
is created empty, then the requested config keys and devices are
attached; an existing one gets only the drifted entries set or
re-attached. `present=False` deletes the profile. The script yields the
same create request twice — the second is a guaranteed no-op in the
apply phase, because the first create and its config/device sets are
visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). It takes `--check` to
stop after the dry plan and removes the `web` profile (`present=False`) in a
`finally` cleanup deploy.

::: lxd_profile
    options:
      members: []

## Managing a network

The network operation: `lxd.network` reads
[`LxdNetworks`][reemote.modules.lxd.lxd.LxdNetworks]: an absent network
is created with its `--type` and creation-time config, an existing one
gets per-key config sets. A type mismatch raises
[`OperationError`][reemote.core.OperationError] (LXD cannot change a
network's type), and an UNMANAGED interface (a host NIC LXD merely knows
about) raises rather than being adopted or deleted. `present=False`
deletes the managed network. The script yields the same bridge create
request twice — the second is a guaranteed no-op in the apply phase,
because the first create is visible to it through the fresh per-step
fact cache (in the prepare phase, where nothing is sent, both plan as
changes). It takes `--check` to stop after the dry plan and removes `lxdbr1`
(`present=False`) in a `finally` cleanup deploy.

::: lxd_network
    options:
      members: []

## Managing a storage pool

The pool operation: `lxd.storage_pool` reads
[`LxdStoragePools`][reemote.modules.lxd.lxd.LxdStoragePools]: an absent
pool is created with its driver and creation-time config, an existing
one gets per-key config sets. A driver mismatch raises
[`OperationError`][reemote.core.OperationError] (LXD cannot change a
pool's driver). `present=False` deletes the pool — the CLI fails while
volumes still live there. Pools are server-wide: no project option. The
script yields the same `dir` pool create request twice — the second is a
guaranteed no-op in the apply phase, because the first create is visible
to it through the fresh per-step fact cache (in the prepare phase, where
nothing is sent, both plan as changes). It takes `--check` to stop after the
dry plan and removes the `fast` pool (`present=False`) in a `finally` cleanup
deploy.

::: lxd_storage_pool
    options:
      members: []

## Managing a storage volume

The volume operation: `lxd.storage_volume` reads
[`LxdStorageVolumes`][reemote.modules.lxd.lxd.LxdStorageVolumes] and is
idempotent on EXISTENCE: an absent custom volume is created with its
config; an existing one is left alone — config is creation-only. Only
CUSTOM volumes are managed: a name collision with an instance/image
volume raises [`OperationError`][reemote.core.OperationError].
`present=False` deletes the custom volume (the CLI fails while it is
still attached). The pool must already exist, so the script bootstraps the
`fast` pool (`lxd.storage_pool`) before the guarded volume create; a `finally`
cleanup deploy removes the `data` volume and then the `fast` pool, and
`--check` probes that setup read-only and stops after the plan. The script
yields the same create request twice — the second is a guaranteed no-op in the
apply phase, because the first create is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both plan as
changes).

::: lxd_storage_volume
    options:
      members: []

## Waiting on a background operation

The operation primitive: `lxd.operation` is the lower-level handle for
out-of-band mutations (image downloads, migrations started elsewhere).
The cancel half is idempotent against
[`LxdOperations`][reemote.modules.lxd.lxd.LxdOperations] — a registered
id yields `lxc operation delete`, an already-pruned one is a no-op. The
wait half is STATELESS and always yields (a wait is an action, not a
desired state): it polls until the id disappears from the operation
list, and an already-finished operation succeeds on the first poll. The
script's `OPERATION_ID` constant is a placeholder: replace it with a
background operation's UUID (inspect the list with
`lxd_lxd_operations.py` first) — or leave it, since waiting on an id
that is no longer registered succeeds at once. Both yielded requests
wait; neither is a no-op, because a wait always runs. The script takes
`--check` to stop after the dry plan; it waits on an operation id and creates
nothing, so there is nothing to undo.

::: lxd_operation
    options:
      members: []