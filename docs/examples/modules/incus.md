# Module examples: incus

Scripts under `examples/modules/incus/` demonstrate the four read-only facts and
four mutating operations of the [`incus`](../../modules/incus.md) module. They
connect to real hosts, read the inventory file named by `--inventory` (for
example `inventory.json`), validate it up front with `validate_inventory`, and
assume Incus is already provisioned on the supported families (`Ubuntu`,
`RedHat` and `Alpine`).

The directory's standalone, non-rendered prerequisite and teardown program is
`provision_incus.py`. It takes a required `-i`/`--inventory` file path (help
`inventory file`, no default) and a required boolean `-p`/`--present` (`True`
provisions, `False` uninstalls Incus and the state it created). `--present True`
installs the `incus` daemon and the `incus-client` CLI for the family — the
deb, the Copr `neelc/incus` RPM Enterprise Linux needs because no EL repository
and no EPEL carries one — written per EL major, since the Copr publishes its
EL9 build in an `epel-9` chroot and its EL10 build in `rhel+epel-10`, and with
`skip_if_unavailable` so an unreachable chroot cannot poison every `dnf`
transaction on the host — or the apk pair with `incus-openrc` — starts the
family's own unit in a second deploy, runs `incus admin init --minimal` only
where the probe finds an unseeded daemon, repairs a half-seeded `default`
profile, appends the login user to the admin group so the facts can reach the
admin socket and gives `root` a subordinate-ID range. Within that coverage
Ubuntu is provisioned per release, the way Enterprise Linux is per EL major:
the archive carries the debs only from 24.04, so a pre-noble host is written the
`zabbly-incus-stable` repository the Incus project documents for those releases
— one URI, the host's own codename as the suite, the vendor's armored key at a
`signed_by` URL, cache refreshed by the same request — before the identical
install runs. `--present False` revokes the admin group grant, stops and disables
the family's unit, removes the Incus packages and repository and cleans the local
Incus state, while leaving unrelated host state alone: the shared `epel-release`
package stays installed and a pre-existing `root` subordinate-ID range is
preserved. The helper runs on its own, for
example:

```bash
uv run python examples/modules/incus/provision_incus.py --inventory inventory.json --present True
uv run python examples/modules/incus/provision_incus.py --inventory inventory.json --present False
```

Add `--reboot-if-needed` to the provisioning command when an Alpine host's
running kernel cannot load its bridge module even though another installed
kernel module tree carries it, for example after an `apk` upgrade of
`linux-virt` without a reboot:

```bash
uv run python examples/modules/incus/provision_incus.py --inventory inventory.json --present True --reboot-if-needed
```

The reboot is capability-gated and valid only with `--present True`. It first
regenerates the installed kernel's initramfs explicitly with `mkinitfs
<release>` (bare `mkinitfs` targets the running kernel), records the boot ID,
reboots the host, waits for SSH and a changed boot ID, and then loads
`modprobe bridge` before initializing Incus. A host whose bridge already works,
or whose kernel cannot gain bridge support by rebooting, is left untouched.

The examples themselves never provision or uninstall Incus; they only import
utility functions (`inventory_parser`, `bridge_blocked`, `drop_blocked`) from
the helper and undo their own changes. See the [Examples overview](../../examples.md)
for the shared connection warning and error-reporting contract.

The fact scripts gather across the inventory without elevation, gather each fact
both without a project flag and with `project="default"` to exercise the
`--project` flag, close every connection in `finally`, and print each host's raw
name-keyed records as JSON. The operation scripts elevate with the family's own
tool (`sudo` on Ubuntu and RedHat, `doas` on Alpine, whose demo image ships no
sudo at all), print a dry-run plan followed by a real apply log, support
`--check` to stop after the dry plan, and exercise the creation, reconciliation
and no-op paths through repeated requests with an explicit default project. Each
operation script is self-restoring: after a real apply its `finally` pass
deletes the pool, network, profile or instances it created through an elevated
`Shell` action, because the module has no delete operation; `--check` makes no
host changes. Before applying, the network and profile examples drop hosts
whose kernel cannot create bridge devices, printing a `== Skipped` line for
them; `--check` stops at the dry plan before that privileged probe. Review
every plan before applying: the examples create or update storage pools,
networks, profiles and instances.

## Gathering instances

[`IncusInstances`][reemote.modules.incus.incus.IncusInstances] lists containers
and virtual machines with their status, type, profiles, own configuration and
expanded configuration, gathered both without a project flag and with
`project="default"`.

::: incus_incus_instances
    options:
      members: []

## Gathering storage pools

[`IncusStoragePools`][reemote.modules.incus.incus.IncusStoragePools] lists pool
drivers, status, configuration and the resources using each pool, gathered both
without a project flag and with `project="default"`.

::: incus_incus_storage_pools
    options:
      members: []

## Gathering networks

[`IncusNetworks`][reemote.modules.incus.incus.IncusNetworks] lists managed and
unmanaged networks with their type, configuration and connected resources,
gathered both without a project flag and with `project="default"`.

::: incus_incus_networks
    options:
      members: []

## Gathering profiles

[`IncusProfiles`][reemote.modules.incus.incus.IncusProfiles] lists profile
configuration, devices and the instances applying each profile, gathered both
without a project flag and with `project="default"`.

::: incus_incus_profiles
    options:
      members: []

## Ensuring a storage pool

[`incus.ensure_storage_pool`][reemote.modules.incus.incus.ensure_storage_pool]
creates a missing `dir` pool with a creation-only source and reconciles the
mutable `rsync.compression` key on an existing pool, exercising creation,
reconciliation with `project="default"` and repeated no-op requests. A differing
source raises `OperationError` instead of emitting an invalid mutation.

::: incus_ensure_storage_pool
    options:
      members: []

## Ensuring a network

[`incus.ensure_network`][reemote.modules.incus.incus.ensure_network] creates a
bridge with a documentation subnet and NAT, then reconciles drifted requested
keys with `project="default"` and repeats the request to show convergence. Choose
a non-overlapping subnet before applying.

::: incus_ensure_network
    options:
      members: []

## Ensuring a profile

[`incus.ensure_profile`][reemote.modules.incus.incus.ensure_profile] creates a
profile, applies tuple-pair config and adds a NIC whose `type` is rendered as
Incus's positional device-type argument, then reconciles the CPU limit and a
NIC property with `project="default"` before repeating the request.

::: incus_ensure_profile
    options:
      members: []

## Ensuring an instance

[`incus.ensure_instance`][reemote.modules.incus.incus.ensure_instance] launches
a running Debian container with the `default` profile and a CPU limit, stops it,
reconciles its config while stopped under the explicit default project, starts
it again, and creates a second instance stopped through the `incus init` branch.
Setting `running=False` creates a missing instance already stopped. Existing
instances reconcile config and power state without recreating them for image,
type or profile drift.

::: incus_ensure_instance
    options:
      members: []
