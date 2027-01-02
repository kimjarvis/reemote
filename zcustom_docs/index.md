# reemote API reference

Preview reference for the modules under `src/reemote/modules/`. This page tree is shared
by `zcustom.toml` (User) and `zcustom_dev.toml` (Developer); the TOML options select
which symbols and docstring notes each build renders.

Developer-only pages (`<mod>/descriptors.md` and `<mod>/internals.md`) are
excluded from the User build and reachable in the Developer sidebar navigation.

## Core

Core package documentation in this preview:

- [Actions](actions.md)
- [Commands](commands.md)
- [Core](core.md)
- [Drivers](drivers.md)
- [Exceptions](exceptions.md)
- [Handlers](handlers.md)
- [Hosts](hosts.md)
- [Role Variables](rolevars.md)
- [Stages](stages.md)

## Connectors

Transport connector configuration and reference:

- [docker](connectors/docker.md)
- [ssh](connectors/ssh.md)

## Modules

Browse the modules:

- [`apk` operations](apk/operations.md), [`apk` facts](apk/facts.md)
- [`apt` operations](apt/operations.md), [`apt` facts](apt/facts.md)
- [`buildx` operations](buildx/operations.md), [`buildx` facts](buildx/facts.md)
- [`caddy` operations](caddy/operations.md), [`caddy` facts](caddy/facts.md)
- [`cargo` operations](cargo/operations.md), [`cargo` facts](cargo/facts.md)
- [`core` operations](core/operations.md), [`core` facts](core/facts.md)
- [`crontab` operations](crontab/operations.md), [`crontab` facts](crontab/facts.md)
- [`crowdsec` operations](crowdsec/operations.md), [`crowdsec` facts](crowdsec/facts.md)
- [`dnf` operations](dnf/operations.md), [`dnf` facts](dnf/facts.md)
- [`docker_compose_v2` operations](docker_compose_v2/operations.md), [`docker_compose_v2` facts](docker_compose_v2/facts.md)
- [`fail2ban` operations](fail2ban/operations.md), [`fail2ban` facts](fail2ban/facts.md)
- [`files` operations](files/operations.md), [`files` facts](files/facts.md)
- [`firewalld` operations](firewalld/operations.md), [`firewalld` facts](firewalld/facts.md)
- [`flatpak` operations](flatpak/operations.md), [`flatpak` facts](flatpak/facts.md)
- [`fluent_bit` operations](fluent_bit/operations.md), [`fluent_bit` facts](fluent_bit/facts.md)
- [`gem` operations](gem/operations.md), [`gem` facts](gem/facts.md)
- [`git` operations](git/operations.md), [`git` facts](git/facts.md)
- [`go` operations](go/operations.md), [`go` facts](go/facts.md)
- [`gpg` operations](gpg/operations.md), [`gpg` facts](gpg/facts.md)
- [`hardware` operations](hardware/operations.md), [`hardware` facts](hardware/facts.md)
- [`incus` operations](incus/operations.md), [`incus` facts](incus/facts.md)
- [`iptables` operations](iptables/operations.md), [`iptables` facts](iptables/facts.md)
- [`logrotate` operations](logrotate/operations.md), [`logrotate` facts](logrotate/facts.md)
- [`lxc` operations](lxc/operations.md), [`lxc` facts](lxc/facts.md)
- [`lxd` operations](lxd/operations.md), [`lxd` facts](lxd/facts.md)
- [`mysql` operations](mysql/operations.md), [`mysql` facts](mysql/facts.md)
- [`netplan` operations](netplan/operations.md), [`netplan` facts](netplan/facts.md)
- [`nftables` operations](nftables/operations.md), [`nftables` facts](nftables/facts.md)
- [`npm` operations](npm/operations.md), [`npm` facts](npm/facts.md)
- [`openrc` operations](openrc/operations.md), [`openrc` facts](openrc/facts.md)
- [`pam_u2f` operations](pam_u2f/operations.md), [`pam_u2f` facts](pam_u2f/facts.md)
- [`pip` operations](pip/operations.md), [`pip` facts](pip/facts.md)
- [`pnpm` operations](pnpm/operations.md), [`pnpm` facts](pnpm/facts.md)
- [`podman` operations](podman/operations.md), [`podman` facts](podman/facts.md)
- [`postgresql` operations](postgresql/operations.md), [`postgresql` facts](postgresql/facts.md)
- [`qm` operations](qm/operations.md), [`qm` facts](qm/facts.md)
- [`quadlet` operations](quadlet/operations.md), [`quadlet` facts](quadlet/facts.md)
- [`ruff` operations](ruff/operations.md), [`ruff` facts](ruff/facts.md)
- [`rustup` operations](rustup/operations.md), [`rustup` facts](rustup/facts.md)
- [`selinux` operations](selinux/operations.md), [`selinux` facts](selinux/facts.md)
- [`server` operations](server/operations.md), [`server` facts](server/facts.md)
- [`snap` operations](snap/operations.md), [`snap` facts](snap/facts.md)
- [`step_ca` operations](step_ca/operations.md), [`step_ca` facts](step_ca/facts.md)
- [`sysctl` operations](sysctl/operations.md), [`sysctl` facts](sysctl/facts.md)
- [`sysctl_d` operations](sysctl_d/operations.md), [`sysctl_d` facts](sysctl_d/facts.md)
- [`systemd` operations](systemd/operations.md), [`systemd` facts](systemd/facts.md)
- [`systemd_journald` operations](systemd_journald/operations.md), [`systemd_journald` facts](systemd_journald/facts.md)
- [`systemd_networkd` operations](systemd_networkd/operations.md), [`systemd_networkd` facts](systemd_networkd/facts.md)
- [`tailscale` operations](tailscale/operations.md), [`tailscale` facts](tailscale/facts.md)
- [`ufw` operations](ufw/operations.md), [`ufw` facts](ufw/facts.md)
- [`uv` operations](uv/operations.md), [`uv` facts](uv/facts.md)
- [`wireguard` operations](wireguard/operations.md), [`wireguard` facts](wireguard/facts.md)
- [`zfs` operations](zfs/operations.md), [`zfs` facts](zfs/facts.md)
