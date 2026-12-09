# Module examples: incus

Scripts under `examples/modules/incus/` demonstrate the four read-only facts and
four mutating operations of the [`incus`](../../modules/incus.md) module. They
connect to real hosts and provision Incus first: each script awaits
`provision_incus` from the sibling `provision_incus.py`, which installs the
`incus` daemon and the `incus-client` CLI for the family — the deb, the Copr
`neelc/incus` RPM Enterprise Linux needs because no EL repository and no EPEL
carries one — written per EL major, since the Copr publishes its EL9 build in an
`epel-9` chroot and its EL10 build in `rhel+epel-10`, and with
`skip_if_unavailable` so an unreachable chroot cannot poison every `dnf`
transaction on the host — or the apk pair with `incus-openrc` — starts the
family's own unit in a second deploy, runs `incus admin init --minimal` only where
the probe finds an unseeded daemon, and appends the login user to the admin group so
the facts can reach the admin socket. All three demo families are covered, so no
family guard filters the inventory and every host is contacted. Within that
coverage Ubuntu is provisioned per release, the way Enterprise Linux is per EL
major: the archive carries the debs only from 24.04, so a pre-noble host is
written the `zabbly-incus-stable` repository the Incus project documents for
those releases — one URI, the host's own codename as the suite, the vendor's
armored key at a `signed_by` URL, cache refreshed by the same request — before
the identical install runs. The helper also
runs on its own with `uv run python examples/modules/incus/provision_incus.py`.
See the [Examples overview](../../examples.md) for the shared connection warning
and error-reporting contract.

The fact scripts gather across the inventory without elevation, close every
connection in `finally`, and print each host's raw name-keyed records as JSON.
The operation scripts elevate with the family's own tool (`sudo` on Ubuntu and
RedHat, `doas` on Alpine, whose demo image ships no sudo at all), print a
dry-run plan followed by a real apply log, and yield each request twice so the
second becomes a no-op after the first is applied. Review every plan before
applying: the examples create or update storage pools, networks, profiles and
instances.

## Gathering instances

[`IncusInstances`][reemote.modules.incus.incus.IncusInstances] lists containers
and virtual machines with their status, type, profiles, own configuration and
expanded configuration.

::: incus_incus_instances
    options:
      members: []

## Gathering storage pools

[`IncusStoragePools`][reemote.modules.incus.incus.IncusStoragePools] lists pool
drivers, status, configuration and the resources using each pool.

::: incus_incus_storage_pools
    options:
      members: []

## Gathering networks

[`IncusNetworks`][reemote.modules.incus.incus.IncusNetworks] lists managed and
unmanaged networks with their type, configuration and connected resources.

::: incus_incus_networks
    options:
      members: []

## Gathering profiles

[`IncusProfiles`][reemote.modules.incus.incus.IncusProfiles] lists profile
configuration, devices and the instances applying each profile.

::: incus_incus_profiles
    options:
      members: []

## Ensuring a storage pool

[`incus.ensure_storage_pool`][reemote.modules.incus.incus.ensure_storage_pool]
creates a missing `dir` pool with a creation-only source and reconciles the
mutable `rsync.compression` key on an existing pool. A differing source raises
`OperationError` instead of emitting an invalid mutation.

::: incus_ensure_storage_pool
    options:
      members: []

## Ensuring a network

[`incus.ensure_network`][reemote.modules.incus.incus.ensure_network] creates a
bridge with a documentation subnet and NAT, then reconciles drifted requested
keys. Choose a non-overlapping subnet before applying.

::: incus_ensure_network
    options:
      members: []

## Ensuring a profile

[`incus.ensure_profile`][reemote.modules.incus.incus.ensure_profile] creates a
profile, applies tuple-pair config and adds a NIC whose `type` is rendered as
Incus's positional device-type argument.

::: incus_ensure_profile
    options:
      members: []

## Ensuring an instance

[`incus.ensure_instance`][reemote.modules.incus.incus.ensure_instance] launches
a running Debian container with the `default` profile and a CPU limit. Setting
`running=False` uses `incus init` to create a missing instance already stopped.
Existing instances reconcile config and power state without recreating them for
image, type or profile drift.

::: incus_ensure_instance
    options:
      members: []
