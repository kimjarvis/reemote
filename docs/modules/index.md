<!---

# Modules

reemote's facts and operations are grouped into self-contained
*module namespaces*, each shipped under `reemote.modules.<name>` and
imported into a deploy by that name — `from reemote import apt, files,
systemd`. A namespace keeps its own facts, operations, typed entry shapes
and command descriptors together, so `apt.packages` reads `apt.AptPackages`
and never crosses into another namespace.

Each per-module page renders the API surface with mkdocstrings. Class-style
names (`AptPackages`) are facts; lower-case functions (`packages`) are
operations; typed entry shapes describe returned data, not extra commands.

## Package managers

| Module | Purpose |
| --- | --- |
| [apk](apk.md) | Alpine `apk` — packages, holds, world, repositories, virtual groups, autoremove |
| [apt](apt.md) | Debian/Ubuntu `apt` — packages, sources, keys, PPAs, `.deb` files, holds, upgrades |
| [dnf](dnf.md) | Fedora/RHEL `dnf` — packages, modules, groups, repositories, GPG keys, `.rpm` files |
| [pip](pip.md) | Python `pip` — packages, requirements files, virtualenvs via the stdlib `venv` module or the `virtualenv` tool |
| [uv](uv.md) | Python `uv` — the installation record, packages of the environment `uv pip list` resolves, installed tools and their entrypoints, interpreters present on the host and the downloadable catalogue, newest-exact interpreter upgrades |
| [npm](npm.md) | Node.js `npm` — global and project packages, prefixes, `package.json` manifests |
| [pnpm](pnpm.md) | Node.js `pnpm` — global and project dependency trees, lockfile freshness and client version |
| [ruff](ruff.md) | Ruff Python linter/formatter — version and path, JSON diagnostics, formatting diffs, installation, TOML configuration, fixes and lint gates |
| [gem](gem.md) | RubyGems `gem` — installed and remote version facts, newest-exact upgrades, version pins, repositories/local artifacts, native-build controls and installation-directory overrides |
| [go](go.md) | Go `go install` binaries — import paths and module versions from the go bin directory |
| [cargo](cargo.md) | Rust `cargo install` crates — crate names and versions from cargo's global install listing |
| [rustup](rustup.md) | Rust `rustup` toolchains — default/channel per toolchain, installed target triples and components |
| [flatpak](flatpak.md) | Flatpak applications |
| [snap](snap.md) | Ubuntu `snap` packages |

## Files and version control

| Module | Purpose |
| --- | --- |
| [files](files.md) | Files, directories, links, copies/moves, block edits, put/get transfers, install-from-content, root-owned transform edits, section-scoped INI option edits, htpasswd entry management, URL downloads, control-side content fetches, extended attributes |
| [git](git.md) | Git working copies — clone/pull, config, worktrees |

## Services

| Module | Purpose |
| --- | --- |
| [openrc](openrc.md) | Alpine/Gentoo OpenRC services, runlevels, config |
| [caddy](caddy.md) | Caddy version, Caddyfile validation and service state; Debian package, validated configuration and systemd lifecycle |
| [systemd](systemd.md) | systemd units — services, timers, drop-ins, sysusers, tmpfiles, mask/preset |
| [systemd_journald](systemd_journald.md) | systemd-journald — effective configuration, storage mode, disk usage, verification, drop-ins, persistence and journalctl maintenance |
| [wireguard](wireguard.md) | WireGuard interfaces — live facts, key preservation, `0600` wg-quick configuration, peer sync and systemd service management |

## Firewalls

| Module | Purpose |
| --- | --- |
| [firewalld](firewalld.md) | firewalld zones, services, ports, rich rules, ipsets, masquerade, panic mode |
| [iptables](iptables.md) | iptables/ip6tables chains, rules, policies, save/restore; ipset sets |
| [nftables](nftables.md) | Native nftables JSON facts; tables, chains, sets, rules and atomic ruleset loading |
| [ufw](ufw.md) | Ubuntu UFW — rules, state, logging, default policy, applications |

## Networking

| Module | Purpose |
| --- | --- |
| [systemd_networkd](systemd_networkd.md) | systemd-networkd `.network`/`.netdev`/`.link` unit files, `networkctl` link state and the manager configuration |
| [tailscale](tailscale.md) | Tailscale daemon/node facts, authentication, connection state, runtime preferences and forwarding |

## System configuration

| Module | Purpose |
| --- | --- |
| [hardware](hardware.md) | CPU, DMI/SMBIOS, block devices, disk stats, network interfaces, IPv4/IPv6 addresses, memory, swap state |
| [logrotate](logrotate.md) | Log rotation facts, validated drop-in rules, forced rotation and systemd timer management |
| [netplan](netplan.md) | Ubuntu netplan — merged configuration text, renderer and drop-in listing, `0600` YAML drop-in writes with `netplan generate` validation, removal and (self-rolling-back) apply |
| [selinux](selinux.md) | SELinux mode and kernel boot parameters, booleans, file contexts, logins, ports, users, modules, permissive domains |
| [server](server.md) | Users, groups, hostname, mounts, fstab entries, timezone, kernel modules, locale, `/etc/hosts`, authorized_keys, processes, ports; shell/script/wait operations |
| [sysctl](sysctl.md) | Kernel parameters — sysctl settings and drop-in `.conf` files |
| [sysctl_d](sysctl_d.md) | Linux `sysctl.d` — drop-in listing and parsing, live kernel values, whole-file/keyed edits, reloads and allowlist pruning |
| [crontab](crontab.md) | Scheduled cron entries — user crontabs and structured `/etc/cron.d` management |
| [zfs](zfs.md) | ZFS storage pools, datasets, filesystems, snapshots and volumes — raw properties from `zpool get`/`zfs get` |

## Security and keys

| Module | Purpose |
| --- | --- |
| [crowdsec](crowdsec.md) | CrowdSec `cscli` inventory — decisions, bouncers, machines, Hub collections/upgrades and acquisition configuration |
| [fail2ban](fail2ban.md) | Fail2ban jails, banned IPs and jail status; idempotent runtime ban/unban and configuration reload |
| [gpg](gpg.md) | GPG keys and keyrings — import/export, trust, generation, deletion, verification |
| [step_ca](step_ca.md) | Smallstep `step-ca` — installed versions, initialization/configuration and certificate facts, pinned binaries, service accounts, systemd and provisioners |
| [pam_u2f](pam_u2f.md) | pam-u2f — installation, global configuration, centralized FIDO2/U2F mappings and PAM service rules |

## Databases

| Module | Purpose |
| --- | --- |
| [mysql](mysql.md) | MySQL/MariaDB users, databases, tables, indexes, privileges, roles, replication, plugins, dump/load |
| [postgresql](postgresql.md) | PostgreSQL roles, databases, schemas, extensions, tables, indexes, privileges, publications/subscriptions, dump/load |

## Containers

| Module | Purpose |
| --- | --- |
| [buildx](buildx.md) | Docker Buildx builders, selected builder and cache usage — builder lifecycle, selection, pruning and image builds |
| [docker_compose_v2](docker_compose_v2.md) | Docker Compose projects, rendered configuration, versions, stack lifecycle, pull/build, one-off service commands and readiness waits |
| [incus](incus.md) | Incus instances, storage pools, networks and profiles — raw JSON facts and non-destructive reconciliation |
| [lxc](lxc.md) | Classic LXC containers — listing, runtime info, templates, effective/raw configuration, lifecycle, config reconciliation, attach and snapshots |
| [lxd](lxd.md) | LXD instances, images, profiles, projects, networks, storage pools/volumes, snapshots, operations |
| [podman](podman.md) | Podman system information, containers, images, volumes, pods, quadlets and networks — raw JSON facts |
| [qm](qm.md) | Proxmox VE guests through the node's own `qm`/`pvesh` — inventory, status, config and snapshot facts; creation, cloning, power state, config keys, drive sizing and snapshot rollback |
| [quadlet](quadlet.md) | Podman Quadlet systemd-generator units (`.container`/`.volume`/`.network`/`.pod`/`.kube`/`.image`/`.build`) — source files, generated units, lint, and lifecycle |

## Monitoring

| Module | Purpose |
| --- | --- |
| [fluent_bit](fluent_bit.md) | Fluent Bit version, configuration validation, compiled plugins and buffer statistics; distribution package, classic pipeline configuration/includes and systemd/OpenRC service management |
| [zabbix](zabbix.md) | Zabbix server API (control-side JSON-RPC) — host groups, monitored hosts and interfaces, host macros |

--->