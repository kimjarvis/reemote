# Module examples: WireGuard

Scripts under `examples/modules/wireguard/` cover every public WireGuard fact
and operation. See the [WireGuard module reference](../../modules/wireguard.md)
for the API and the [Examples overview](../../examples.md) for the shared
"connects for real" warning and error-reporting contract.

The provisioning helper (`provision_wireguard.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions
WireGuard, and `--present False` (also `-p=False`) uninstalls it. The scripts
below assume WireGuard is already present on their hosts and do not provision
it themselves; they only import utility functions such as `inventory_parser()`
and `privilege_kwargs()` from the helper.

When provisioning, the helper installs only the user-space tools on all three
reemote families: standard kernels have included WireGuard since Linux 5.6, so
no separate kernel module package is needed. Ubuntu installs `wireguard` and
`wireguard-tools` through `apt.packages` under `sudo`; RedHat enables EPEL with
a leading `epel-release` request and then installs `wireguard-tools` through
`dnf.packages` under `sudo`; Alpine installs `wireguard-tools` (the `wg` and
`wg-quick` commands) plus `wireguard-tools-openrc` (available since Alpine
3.20, providing the `/etc/init.d/wg-quick` service script) through
`apk.packages` under passwordless `doas`. Every request is fact-gated, so a
converged host plans no change. The example configurations carry no firewall
rules, so `iptables`/`nftables` and the `wireguard-go` userspace fallback for
restricted kernels are left to your own tunnels. When deprovisioning
(`--present False`), the helper reverses the same installs, removing
`wireguard-tools` before `epel-release` on RedHat. The helper is responsible
only for the supporting software, not for undoing every change made by the
examples.

Every example reads and validates the inventory file named by `--inventory`
(for example `--inventory inventory.json`) with `validate_inventory` and
targets all three families. Examples that need privileged access escalate with
`sudo` on Ubuntu and RedHat and passwordless `doas` on Alpine. The dry-then-apply
operation examples accept
`--check`, which stops after the printed dry plan before any host change. Each
example snapshots the pre-run host state and restores it in a `finally` pass
after a real apply: it removes only artifacts it created, restores backed-up
files and service state (including transient `enabled-runtime` systemd
enablement and a dynamically started OpenRC service), and never uninstalls the
provisioned tools. Edit the inventory file before running any script.

## Gathering facts

The five fact scripts are read-only and make no host changes. They gather
active interfaces, the local public key, live peers, service state and raw
configuration text across all three families. The interface, public-key, peer
and configuration scripts elevate with each family's tool; the service-state
script reads its facts unprivileged. `WireguardServiceState` on Ubuntu and
RedHat reads the systemd `wg-quick@wg0.service` unit; on Alpine the
service-state script layers the
`OpenrcServices` and `OpenrcEnabled` facts for the `wg-quick.wg0` service in
the `default` runlevel (supplied by the provisioner's
`wireguard-tools-openrc` package). `WireguardPublicKey` prints `null` when no
key is available. `WireguardConfig` returns secret-bearing raw text; its
example prints only `present` and `empty` booleans, never the configuration or
private key.

::: wireguard_interfaces
    options:
      members: []

::: wireguard_public_key
    options:
      members: []

::: wireguard_peers
    options:
      members: []

::: wireguard_service_state
    options:
      members: []

::: wireguard_config
    options:
      members: []

## Installing WireGuard

`wireguard.install_wireguard` selects the target's package manager (`apt-get`,
`dnf` or `apk`) and enables IPv4 forwarding only when requested and currently
disabled. The script snapshots tool presence and the current
`net.ipv4.ip_forward` value, runs a dry plan followed by the real apply, and
accepts `--check` to stop after the plan. The apply runs two passes: first
`install_wireguard(ip_forward=False)` installs missing tools without touching
IPv4 forwarding, then `install_wireguard(ip_forward=True)` enables forwarding,
exercising both forwarding branches. Its restore pass removes the packages
only on hosts where the tools were originally absent and restores IPv4
forwarding at runtime without editing the persistent sysctl configuration.

::: wireguard_install
    options:
      members: []

## Preserving or creating a keypair

`wireguard.ensure_keypair` checks the private-key file itself and generates a
key only when that file is absent and no live interface identity would be lost.
The generated key is installed through a temporary file with mode `0600`; an
existing valid keypair is never replaced. The script covers all three
families, snapshots whether the key and `/etc/wireguard` existed, accepts
`--check`, and in its restore pass removes the key and directory only where the
example created them; metadata reconciliation on a pre-existing key is not
reverted.

::: wireguard_keypair
    options:
      members: []

## Rendering interface configuration

`wireguard.configure_interface` compares deterministic template text and the
current key identity, then uploads only a secret-free template on drift. The
elevated installer validates and inserts the target's existing base64 private
key, atomically publishing a `root:root`/`0600` configuration. A failed key read
or validation preserves the previous file. The example covers all three
families, ensures a keypair first, accepts `--check`, and in its restore pass
restores a backed-up `wg0.conf` or removes the configuration it created. Replace
its peer public key, endpoint and addresses before applying it.

::: wireguard_configure
    options:
      members: []

## Synchronizing peers without a restart

`wireguard.sync_peers` runs only for an active interface with an existing
configuration and peer drift. It applies `wg syncconf` from `wg-quick strip`
output, leaving the tunnel up; interface-level changes still need a service
restart. The script covers all three families, building a `wg0` fixture through
`wireguard.manage_service` on Ubuntu and RedHat or the `wg-quick.wg0` OpenRC
service and `/etc/init.d/wg-quick.wg0` symlink on Alpine, then writes peer B
over peer A in `wg0.conf` and applies the sync twice to show convergence.
`--check` probes the setup with a dry bootstrap plan and stops without creating
backups or mutating a host. Its restore pass converges the service state,
restores or removes the Alpine link, configuration and peer-sync marker,
re-syncs the live peer table from the restored configuration when `wg0` was
already running with a configuration, and removes an example-created
key/directories, leaving provisioned tools installed. A host whose `wg0` was
already running without a `wg0.conf` cannot have its live peer table
reconstructed once the example-created configuration is removed.

::: wireguard_sync_peers
    options:
      members: []

## Managing the service

On Ubuntu and RedHat, `wireguard.manage_service` reconciles the active and
enabled axes of `wg-quick@wg0.service`. Start precedes enable, matching the
systemd module's ordering. `restarted=True` restarts an active interface and
starts an inactive one; combining it with `running=False` is rejected. After
starting and enabling the unit, the script runs a second dry-plan and apply
pass with `manage_service(restarted=True)` on the active unit to exercise the
restart branch. A host that was already active without a `wg0.conf` skips that
restart pass so its live interface is left untouched. On Alpine, where the
module's service operation is systemd-only, the example layers `files.link` for
`/etc/init.d/wg-quick.wg0` and `openrc.service` for `wg-quick.wg0` in the
`default` runlevel. The script ensures the keypair and a minimal `wg0.conf`
fixture, accepts `--check`, and backs up a pre-existing configuration through a
temporary file and atomic rename. A leftover backup or temporary backup file
from an interrupted run stops the script before it makes any changes instead of
being overwritten, and empty backups are rejected. In its restore pass it
restores the captured
service runtime and boot state (including transient `enabled-runtime` systemd
enablement), the Alpine link, the backed-up configuration, and removes a key
and directory only when they were originally absent. On Ubuntu and RedHat, when
the service was originally active with a pre-existing configuration, the
restore pass restarts it after copying the backup back so the kernel reloads
the original configuration without changing boot enablement. Backup restore and
reload are isolated per host, so one host's command, transport or escalation
failure does not skip another host's reload or later cleanup. A missing or
empty backup is reported as a restore failure rather than silently leaving the
configuration in place or triggering a reload. Each restore stage is attempted
independently and any failures are aggregated after the pass, so one failed
step does not skip later cleanup.

::: wireguard_manage_service
    options:
      members: []
