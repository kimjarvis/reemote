# WireGuard module

The `wireguard` module manages WireGuard VPN interfaces through the standard
`wg`, `wg-quick` and systemd tooling, with read-only facts and idempotent
operations for installation, keys, configuration, peers and service state. It
targets WireGuard only; installation, key, configuration and peer-sync
operations cover Ubuntu, RedHat and Alpine, while service facts and service
reconciliation use systemd.
OpenRC hosts manage their init system separately — the Alpine examples layer
reemote's `openrc` and `files` operations (a `/etc/init.d/wg-quick.wg0` symlink
to the init script supplied by `wireguard-tools-openrc`, plus `openrc.service`)
alongside the module's systemd `manage_service` on Ubuntu and RedHat.

Interface configuration uses the base64 private key required by `wg-quick`,
not a filename. `configure_interface` uploads a secret-free template, validates
and inserts the existing `<key_dir>/<interface>.key` **on the target**, then
atomically installs the configuration as `root:root` mode `0600`. Run
`ensure_keypair` first. Missing or invalid keys leave the previous configuration
untouched; existing filename-based configurations are repaired on the next apply.
Private keys are absent from uploads, plans and logs. Spool directories must be
owned by the SSH login user with mode `0700`; unsafe existing directories and
symlinks are rejected before upload. The explicit `WireguardConfig` fact returns
raw secret-bearing text; do not print its value.

<!---

A typical deploy ensures the tools and keypair first, writes the complete
interface configuration, synchronizes peer-only changes when the interface is
already active, and then reconciles `wg-quick@<interface>.service`:

```python
from reemote import WireguardPeerConfig, op, wireguard


def deploy(host):
    yield op(wireguard.install_wireguard, ip_forward=True, sudo=True)
    yield op(wireguard.ensure_keypair, interface="wg0", sudo=True)
    yield op(
        wireguard.configure_interface,
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(WireguardPeerConfig(
            public_key="PEER_PUBLIC_KEY",
            allowed_ips=("10.0.0.2/32",),
            endpoint="203.0.113.10:51820",
            persistent_keepalive=25,
        ),),
        sudo=True,
    )
    yield op(wireguard.sync_peers, interface="wg0", sudo=True)
    yield op(wireguard.manage_service, interface="wg0", sudo=True)
```

`ensure_keypair` treats the private-key file as authoritative. It validates an
existing file and reconciles `root:root` ownership and mode `0600` without rotating
it. If an interface has a live public key but its private-key file is absent, the
operation fails rather than generating an unrelated key. New keys are generated
under `umask 077` and published with an atomic, no-replace hard link, so a
concurrently created key is never overwritten. Custom key directories containing
spaces are quoted correctly.

`configure_interface` compares a deterministic template with the current file
masked on the target, checking that its inline private key matches the separate
key file. On drift it spools only the template with an unprivileged SCP transfer,
then inserts the validated key in a private temporary file on the target and
atomically installs it as `root:root` with mode `0600`. Configuration contents
and private keys are not rendered in plans or logs. Matching content with
incorrect ownership or mode is repaired without rewriting the file. Passing
`present=False` removes only the configuration and preserves the private key.

`sync_peers` is intentionally narrower than a restart: it runs only when the
interface is active, the configuration exists and the configurable peer fields
differ from the live peer table. It applies the stripped configuration with
`wg syncconf`, preserving existing tunnels. Address, listen-port and MTU changes
still require a `wg-quick@<interface>.service` restart.

The `wg-quick strip` output is spooled to a hidden `.<interface>.sync.XXXXXX`
file beside the configuration instead of `$TMPDIR`. Ubuntu confines the `wg`
binary with an AppArmor profile that denies it the world temp directories even
at `fsuid 0`, so a `/tmp` spool makes `syncconf` fail with a bare `fopen:
Permission denied` that no amount of escalation can answer. Anchoring the spool
in the configuration directory also matches how `ensure_keypair` and
`configure_interface` place their own temporary files, and the name carries no
`.conf` suffix, so `wg-quick` never picks the spool up as an interface.

`sync_peers` forwards the request's `sudo`/`su`/`doas` flags to the live interface
and peer facts. Configurations containing `PresharedKey` are rejected explicitly:
`wg show dump` redacts that secret, so reemote cannot verify PSK-only drift
safely. For hostname endpoints, which `wg dump` reports as resolved numeric
addresses, a root-owned checksum under `/var/lib/reemote/wireguard` records the
last successfully applied configuration. This prevents perpetual synchronization
while still detecting endpoint and other peer changes.

`WireguardServiceState.enabled` means persistently enabled at boot;
`enabled-runtime` is reported separately in `enablement` and is promoted with
`systemctl enable` when persistent enablement is requested.

`install_wireguard` selects apt-get, dnf or apk on the target and optionally
enables IPv4 forwarding in the running kernel. Service facts and operations use
systemd; OpenRC users can still use the installation, key, configuration and
peer-sync operations but must manage their init system separately.

--->

::: reemote.modules.wireguard.wireguard
    options:
      show_root_heading: false
      members:
        - WireguardInterfaces
        - WireguardPublicKey
        - WireguardPeers
        - WireguardPeerInfo
        - WireguardServiceState
        - WireguardConfig
        - WireguardPeerConfig
        - install_wireguard
        - ensure_keypair
        - configure_interface
        - sync_peers
        - manage_service
