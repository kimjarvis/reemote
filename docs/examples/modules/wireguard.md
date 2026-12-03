# Module examples: WireGuard

Scripts under `examples/modules/wireguard/` cover every public WireGuard fact
and operation. See the [WireGuard module reference](../../modules/wireguard.md)
for the API and the [Examples overview](../../examples.md) for the shared
"connects for real" warning and error-reporting contract.

The examples read and validate the project-root `inventory.json` and guard on
`is_systemd_host` (`host.family` is `Ubuntu` or `RedHat`). The guard keeps the
systemd `wg-quick@` examples off Alpine; the underlying installation operation
also supports apk. Edit the inventory before running any script.

## Gathering facts

The five fact scripts are read-only. They gather interfaces, the local public
key, live peers, service state and raw configuration text without changing the
host. `WireguardPublicKey` prints `null` when no key is available.
`WireguardConfig` returns secret-bearing raw text; its example prints only
`present` and `empty` booleans, never the configuration or private key.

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

`wireguard.install_wireguard` selects the target's package manager and enables
IPv4 forwarding only when requested and currently disabled. The script runs a
dry plan followed by the real apply.

::: wireguard_install
    options:
      members: []

## Preserving or creating a keypair

`wireguard.ensure_keypair` checks the private-key file itself and generates a
key only when that file is absent and no live interface identity would be lost.
The generated key is installed through a temporary file with mode `0600`; an
existing valid keypair is never replaced.

::: wireguard_keypair
    options:
      members: []

## Rendering interface configuration

`wireguard.configure_interface` compares deterministic template text and the
current key identity, then uploads only a secret-free template on drift. The
elevated installer validates and inserts the target's existing base64 private
key, atomically publishing a `root:root`/`0600` configuration. A failed key read
or validation preserves the previous file. The example installs the tools and
ensures a keypair first. Replace its peer public key, endpoint and addresses
before applying it.

::: wireguard_configure
    options:
      members: []

## Synchronizing peers without a restart

`wireguard.sync_peers` runs only for an active interface with an existing
configuration and peer drift. It applies `wg syncconf` from `wg-quick strip`
output, leaving the tunnel up. Interface-level changes still need a service
restart.

::: wireguard_sync_peers
    options:
      members: []

## Managing the systemd unit

`wireguard.manage_service` reconciles the active and enabled axes of
`wg-quick@wg0.service`. Start precedes enable, matching the systemd module's
ordering. `restarted=True` restarts an active interface and starts an inactive
one; combining it with `running=False` is rejected.

::: wireguard_manage_service
    options:
      members: []
