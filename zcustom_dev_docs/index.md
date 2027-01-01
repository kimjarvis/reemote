# reemote developer reference

Developer documentation for the modules under `src/reemote/modules/`.

This build differs from the user documentation (`zcustom.toml`):

- it includes private helpers and internal plumbing methods such as `parse`,
  `process`, `command`, `shell` and `transfer`;
- it renders every exported command descriptor, not just the operations and
  fact classes;
- `Implementation details` docstring notes (hidden on the user site) render
  inline here, and every rendered symbol includes its full source code.

Browse the modules above:

- [`apk` operations](apk/operations.md), [`apk` facts](apk/facts.md), [`apk` internals](apk/internals.md)
- [`apt` operations](apt/operations.md), [`apt` facts](apt/facts.md), [`apt` internals](apt/internals.md)
- [`buildx` operations](buildx/operations.md), [`buildx` facts](buildx/facts.md), [`buildx` internals](buildx/internals.md)
- [`caddy` operations](caddy/operations.md), [`caddy` facts](caddy/facts.md), [`caddy` internals](caddy/internals.md)
- [`cargo` operations](cargo/operations.md), [`cargo` facts](cargo/facts.md), [`cargo` internals](cargo/internals.md)
- [`core` operations](core/operations.md), [`core` facts](core/facts.md), [`core` internals](core/internals.md)
- [`crontab` operations](crontab/operations.md), [`crontab` facts](crontab/facts.md), [`crontab` internals](crontab/internals.md)
- [`crowdsec` operations](crowdsec/operations.md), [`crowdsec` facts](crowdsec/facts.md), [`crowdsec` internals](crowdsec/internals.md)
- [`dnf` operations](dnf/operations.md), [`dnf` facts](dnf/facts.md), [`dnf` internals](dnf/internals.md)
- [`docker_compose_v2` operations](docker_compose_v2/operations.md), [`docker_compose_v2` facts](docker_compose_v2/facts.md), [`docker_compose_v2` internals](docker_compose_v2/internals.md)
- [`fail2ban` operations](fail2ban/operations.md), [`fail2ban` facts](fail2ban/facts.md), [`fail2ban` internals](fail2ban/internals.md)
- [`files` operations](files/operations.md), [`files` facts](files/facts.md), [`files` internals](files/internals.md)
- [`firewalld` operations](firewalld/operations.md), [`firewalld` facts](firewalld/facts.md), [`firewalld` internals](firewalld/internals.md)
- [`flatpak` operations](flatpak/operations.md), [`flatpak` facts](flatpak/facts.md), [`flatpak` internals](flatpak/internals.md)
- [`fluent_bit` operations](fluent_bit/operations.md), [`fluent_bit` facts](fluent_bit/facts.md), [`fluent_bit` internals](fluent_bit/internals.md)
- [`gem` operations](gem/operations.md), [`gem` facts](gem/facts.md), [`gem` internals](gem/internals.md)
- [`git` operations](git/operations.md), [`git` facts](git/facts.md), [`git` internals](git/internals.md)
- [`go` operations](go/operations.md), [`go` facts](go/facts.md), [`go` internals](go/internals.md)
- [`gpg` operations](gpg/operations.md), [`gpg` facts](gpg/facts.md), [`gpg` internals](gpg/internals.md)
- [`hardware` operations](hardware/operations.md), [`hardware` facts](hardware/facts.md), [`hardware` internals](hardware/internals.md)
- [`incus` operations](incus/operations.md), [`incus` facts](incus/facts.md), [`incus` internals](incus/internals.md)
- [`iptables` operations](iptables/operations.md), [`iptables` facts](iptables/facts.md), [`iptables` internals](iptables/internals.md)
- [`logrotate` operations](logrotate/operations.md), [`logrotate` facts](logrotate/facts.md), [`logrotate` internals](logrotate/internals.md)
- [`lxc` operations](lxc/operations.md), [`lxc` facts](lxc/facts.md), [`lxc` internals](lxc/internals.md)
- [`lxd` operations](lxd/operations.md), [`lxd` facts](lxd/facts.md), [`lxd` internals](lxd/internals.md)
- [`mysql` operations](mysql/operations.md), [`mysql` facts](mysql/facts.md), [`mysql` internals](mysql/internals.md)
- [`netplan` operations](netplan/operations.md), [`netplan` facts](netplan/facts.md), [`netplan` internals](netplan/internals.md)
- [`nftables` operations](nftables/operations.md), [`nftables` facts](nftables/facts.md), [`nftables` internals](nftables/internals.md)
- [`npm` operations](npm/operations.md), [`npm` facts](npm/facts.md), [`npm` internals](npm/internals.md)
- [`openrc` operations](openrc/operations.md), [`openrc` facts](openrc/facts.md), [`openrc` internals](openrc/internals.md)
- [`pam_u2f` operations](pam_u2f/operations.md), [`pam_u2f` facts](pam_u2f/facts.md), [`pam_u2f` internals](pam_u2f/internals.md)
- [`pip` operations](pip/operations.md), [`pip` facts](pip/facts.md), [`pip` internals](pip/internals.md)
- [`pnpm` operations](pnpm/operations.md), [`pnpm` facts](pnpm/facts.md), [`pnpm` internals](pnpm/internals.md)
- [`podman` operations](podman/operations.md), [`podman` facts](podman/facts.md), [`podman` internals](podman/internals.md)
- [`postgresql` operations](postgresql/operations.md), [`postgresql` facts](postgresql/facts.md), [`postgresql` internals](postgresql/internals.md)
- [`qm` operations](qm/operations.md), [`qm` facts](qm/facts.md), [`qm` internals](qm/internals.md)
- [`quadlet` operations](quadlet/operations.md), [`quadlet` facts](quadlet/facts.md), [`quadlet` internals](quadlet/internals.md)
- [`ruff` operations](ruff/operations.md), [`ruff` facts](ruff/facts.md), [`ruff` internals](ruff/internals.md)
- [`rustup` operations](rustup/operations.md), [`rustup` facts](rustup/facts.md), [`rustup` internals](rustup/internals.md)
- [`selinux` operations](selinux/operations.md), [`selinux` facts](selinux/facts.md), [`selinux` internals](selinux/internals.md)
- [`server` operations](server/operations.md), [`server` facts](server/facts.md), [`server` internals](server/internals.md)
- [`snap` operations](snap/operations.md), [`snap` facts](snap/facts.md), [`snap` internals](snap/internals.md)
- [`step_ca` operations](step_ca/operations.md), [`step_ca` facts](step_ca/facts.md), [`step_ca` internals](step_ca/internals.md)
- [`sysctl` operations](sysctl/operations.md), [`sysctl` facts](sysctl/facts.md), [`sysctl` internals](sysctl/internals.md)
- [`sysctl_d` operations](sysctl_d/operations.md), [`sysctl_d` facts](sysctl_d/facts.md), [`sysctl_d` internals](sysctl_d/internals.md)
- [`systemd` operations](systemd/operations.md), [`systemd` facts](systemd/facts.md), [`systemd` internals](systemd/internals.md)
- [`systemd_journald` operations](systemd_journald/operations.md), [`systemd_journald` facts](systemd_journald/facts.md), [`systemd_journald` internals](systemd_journald/internals.md)
- [`systemd_networkd` operations](systemd_networkd/operations.md), [`systemd_networkd` facts](systemd_networkd/facts.md), [`systemd_networkd` internals](systemd_networkd/internals.md)
- [`tailscale` operations](tailscale/operations.md), [`tailscale` facts](tailscale/facts.md), [`tailscale` internals](tailscale/internals.md)
- [`ufw` operations](ufw/operations.md), [`ufw` facts](ufw/facts.md), [`ufw` internals](ufw/internals.md)
- [`uv` operations](uv/operations.md), [`uv` facts](uv/facts.md), [`uv` internals](uv/internals.md)
- [`wireguard` operations](wireguard/operations.md), [`wireguard` facts](wireguard/facts.md), [`wireguard` internals](wireguard/internals.md)
- [`zfs` operations](zfs/operations.md), [`zfs` facts](zfs/facts.md), [`zfs` internals](zfs/internals.md)
