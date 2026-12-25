# Examples

<!---

Runnable showcase scripts living in `examples/` — *usage* demonstrations
through the public API only, never part of the library. The tree is split in
three: `examples/modules/<namespace>/` holds one script per fact or operation
of a library module (currently `apk`, `apt`, `buildx`, `caddy`, `cargo`, `crontab`, `crowdsec`, `dnf`, `docker_compose_v2`, `fail2ban`, `files`, `firewalld`,
`flatpak`, `fluent_bit`, `gem`, `git`, `go`, `gpg`, `hardware`, `incus`, `iptables`, `logrotate`, `lxc`, `lxd`, `mysql`, `netplan`, `nftables`, `npm`,
`openrc`, `pip`, `pnpm`, `podman`, `postgresql`, `quadlet`, `ruff`, `rustup`, `selinux`,
`server`, `snap`, `step_ca`, `sysctl`, `sysctl_d`, `systemd`, `systemd_journald`, `systemd_networkd`, `tailscale`, `ufw`, `uv`, `wireguard` and `zfs`), plus the cross-module `dnf_put_get`
health-check scenario under `files/`,
`examples/core/actions/` holds [action](actions.md) demonstrations (bespoke shell,
staged scripts, connection waits), and
`examples/core/<topic>/` holds scenario scripts — `composition/`,
`connectors/`, `environment/` and `privilege/` — that cross module boundaries.
Each explanation
on the pages below is the example module's **own docstring**, rendered with
mkdocstrings, so the script stays the single source of truth: update the
docstring and the page follows.

The documentation mirrors that directory layout — one page per examples
sub-directory. Pick a page from the navigation, or start from this table:

| Examples directory | Documentation page |
| --- | --- |
| `examples/modules/apk/` | [Module examples: apk](examples/modules/apk.md) |
| `examples/modules/apt/` | [Module examples: apt](examples/modules/apt.md) |
| `examples/modules/buildx/` | [Module examples: buildx](examples/modules/buildx.md) |
| `examples/modules/caddy/` | [Module examples: caddy](examples/modules/caddy.md) |
| `examples/modules/cargo/` | [Module examples: cargo](examples/modules/cargo.md) |
| `examples/modules/crontab/` | [Module examples: crontab](examples/modules/crontab.md) |
| `examples/modules/crowdsec/` | [Module examples: crowdsec](examples/modules/crowdsec.md) |
| `examples/modules/dnf/` | [Module examples: dnf](examples/modules/dnf.md) |
| `examples/modules/docker_compose_v2/` | [Module examples: docker_compose_v2](examples/modules/docker_compose_v2.md) |
| `examples/modules/fail2ban/` | [Module examples: fail2ban](examples/modules/fail2ban.md) |
| `examples/modules/files/` | [Module examples: files](examples/modules/files.md) |
| `examples/modules/firewalld/` | [Module examples: firewalld](examples/modules/firewalld.md) |
| `examples/modules/flatpak/` | [Module examples: flatpak](examples/modules/flatpak.md) |
| `examples/modules/fluent_bit/` | [Module examples: fluent_bit](examples/modules/fluent_bit.md) |
| `examples/modules/gem/` | [Module examples: gem](examples/modules/gem.md) |
| `examples/modules/git/` | [Module examples: git](examples/modules/git.md) |
| `examples/modules/go/` | [Module examples: go](examples/modules/go.md) |
| `examples/modules/gpg/` | [Module examples: gpg](examples/modules/gpg.md) |
| `examples/modules/hardware/` | [Module examples: hardware](examples/modules/hardware.md) |
| `examples/modules/incus/` | [Module examples: incus](examples/modules/incus.md) |
| `examples/modules/iptables/` | [Module examples: iptables](examples/modules/iptables.md) |
| `examples/modules/logrotate/` | [Module examples: logrotate](examples/modules/logrotate.md) |
| `examples/modules/lxc/` | [Module examples: lxc](examples/modules/lxc.md) |
| `examples/modules/nftables/` | [Module examples: nftables](examples/modules/nftables.md) |
| `examples/modules/lxd/` | [Module examples: lxd](examples/modules/lxd.md) |
| `examples/modules/mysql/` | [Module examples: mysql](examples/modules/mysql.md) |
| `examples/modules/netplan/` | [Module examples: netplan](examples/modules/netplan.md) |
| `examples/modules/npm/` | [Module examples: npm](examples/modules/npm.md) |
| `examples/modules/openrc/` | [Module examples: openrc](examples/modules/openrc.md) |
| `examples/modules/pip/` | [Module examples: pip](examples/modules/pip.md) |
| `examples/modules/pnpm/` | [Module examples: pnpm](examples/modules/pnpm.md) |
| `examples/modules/podman/` | [Module examples: podman](examples/modules/podman.md) |
| `examples/modules/postgresql/` | [Module examples: postgresql](examples/modules/postgresql.md) |
| `examples/modules/quadlet/` | [Module examples: quadlet](examples/modules/quadlet.md) |
| `examples/modules/ruff/` | [Module examples: ruff](examples/modules/ruff.md) |
| `examples/modules/rustup/` | [Module examples: rustup](examples/modules/rustup.md) |
| `examples/modules/selinux/` | [Module examples: selinux](examples/modules/selinux.md) |
| `examples/modules/server/` | [Module examples: server](examples/modules/server.md) |
| `examples/modules/snap/` | [Module examples: snap](examples/modules/snap.md) |
| `examples/modules/step_ca/` | [Module examples: step_ca](examples/modules/step_ca.md) |
| `examples/modules/sysctl/` | [Module examples: sysctl](examples/modules/sysctl.md) |
| `examples/modules/sysctl_d/` | [Module examples: sysctl_d](examples/modules/sysctl_d.md) |
| `examples/modules/systemd/` | [Module examples: systemd](examples/modules/systemd.md) |
| `examples/modules/systemd_journald/` | [Module examples: systemd_journald](examples/modules/systemd_journald.md) |
| `examples/modules/systemd_networkd/` | [Module examples: systemd_networkd](examples/modules/systemd_networkd.md) |
| `examples/modules/tailscale/` | [Module examples: tailscale](examples/modules/tailscale.md) |
| `examples/modules/ufw/` | [Module examples: ufw](examples/modules/ufw.md) |
| `examples/modules/uv/` | [Module examples: uv](examples/modules/uv.md) |
| `examples/modules/wireguard/` | [Module examples: WireGuard](examples/modules/wireguard.md) |
| `examples/modules/zfs/` | [Module examples: zfs](examples/modules/zfs.md) |
| `examples/core/actions/` | [Action examples](examples/core/actions.md) |
| `examples/core/privilege/` | [Privilege demonstrations](examples/core/privilege.md) |
| `examples/core/composition/` | [Composing deploys](examples/core/composition.md) |
| `examples/core/connectors/` | [Connector demonstrations](examples/core/connectors.md) |
| `examples/core/environment/` | [Task environments](examples/core/environment.md) |
| `examples/core/waves/` | [Wave demonstrations](examples/core/waves.md) |

!!! warning "The operation examples connect for real"

    Every script on these pages uses the *default* `Host.from_inventory`
    factory and an inventory of real machines. Examples that read the shared
    `inventory.json` parse it from the current working directory and validate it
    up front with `validate_inventory`; examples revised to the `--inventory`
    convention (such as the
    [`apt`](examples/modules/apt.md),
    [`crowdsec`](examples/modules/crowdsec.md),
    [`fail2ban`](examples/modules/fail2ban.md),
    [`files`](examples/modules/files.md),
    [`git`](examples/modules/git.md),
    [`pip`](examples/modules/pip.md),
    [`systemd`](examples/modules/systemd.md),
    [`systemd_journald`](examples/modules/systemd_journald.md),
    [`sysctl_d`](examples/modules/sysctl_d.md) and the
    [action](examples/core/actions.md) demonstrations) take
    the inventory file named by `--inventory` (e.g. `inventory.json`) instead.
    The default guard for the shared-inventory scripts
    is `is_redhat` (`host.family == "RedHat"`), keeping every
    gather and request on the RedHat-family hosts and
    skipping hosts in other families with a visible reason. The
    [`files`](examples/modules/files.md) module carries no guard at all: apart
    from its cross-module
    `dnf_put_get` scenario (which keeps its `is_redhat` guard and removes the
    `tree` package and uploaded motd it created), every
    gather and request there is family-neutral, and the elevated ones
    spread the host family's escalation tool (`sudo` on Ubuntu and RedHat,
    passwordless `doas` on Alpine, which ships no sudo) — so those scripts
    contact every host in the inventory named by `--inventory`, and plan and
    log show a real command or a "no change" in every lockstep slot instead
    of a skipped line. Every `files` script takes `--inventory` (validated up
    front with `validate_inventory`), the dry-then-apply scripts also take
    `--check` to stop after the plan, each example undoes its own host changes
    in a cleanup pass, and the standalone
    `provision_files.py --inventory inventory.json --present True`/`False`
    installs or removes the supporting `curl` on the Ubuntu and Alpine hosts
    (RedHat ships it with `rpm` and is left as found; the base `tar` is left
    alone; the examples only import its `inventory_parser()` utility). The
    [`sysctl`](examples/modules/sysctl.md) examples carry no family guard at all
    for the same reason — `sysctl` is a universal Linux interface (`procps`/`procps-ng`
    on Ubuntu and RedHat, BusyBox's own `sysctl` applet on Alpine): the three fact
    gathers (`Sysctl`, `SysctlFile`, `SysctlFiles`) run unguarded on every host, and
    the two operation examples (`sysctl.setting`, `sysctl.conf`) apply everywhere with
    the family's escalator (`sudo=not doas, doas=doas`). The
    [`sysctl_d`](examples/modules/sysctl_d.md) examples guard on `is_supported`
    and support only Ubuntu and RedHat, from `SUPPORTED_FAMILIES` in their
    standalone `provision_sysctl_d.py`: `sysctl` ships in the baseline
    `procps`/`procps-ng` package on both families, so `--inventory inventory.json
    --present True` and `--present False` are explicit no-ops that contact no
    host, and the Alpine host is skipped and never connected. The examples read
    the inventory file named by `--inventory` (for example `inventory.json`,
    validated up front with `validate_inventory`), assume `sysctl` is present and
    only import utility functions from the helper. The fact scripts filter their
    host list through `is_supported`; the drop-in fact examples also exercise
    non-default inputs (`SysctlDropInFiles` on both `/etc/sysctl.d` and
    `/run/sysctl.d`, and `SysctlDropInConfig` on both an example path and an
    absent path returning `{}`). The operation examples (`setting`, `file`,
    `reload`, `prune`) carry `when=is_supported`, flag `sudo=True`, support
    `--check` to stop after the dry plan, and restore their own host changes in a
    `finally` cleanup deploy — restoring snapshotted drop-in content and metadata
    and live kernel values, or removing an example drop-in, and removing the
    example pruning directory. They also cover the removal and reload branches:
    a non-default file `mode` with `present=False, apply=True` (and an explicit
    `busybox=False` procps reload), `setting(present=False)` and `apply=False`,
    scoped plus whole-system `reload`, and `prune(apply=True)` followed by a
    converged repeat. Those whole-system reload paths run the stateless, strict
    `sysctl --system`; they may reapply unrelated host configuration and fail on
    a broken drop-in elsewhere on the host. The [`sysctl`](examples/modules/sysctl.md)
    directory still ships its `deprovision_sysctl.py` teardown that removes what
    the examples wrote and replays the host's own configuration. The
    [`apk` examples](examples/modules/apk.md) guard on `is_alpine`
    instead (each run targets every Alpine host and skips the other families;
    the reversible examples undo their own host changes — the package, virtual
    and hold examples restore the pre-run state from read-only snapshots and
    repeat the restoration in a `finally`, while `apk_repository.py` pins its
    community line to the release each Alpine host's own `ApkRepositories`
    snapshot names and takes that line back in a `finally`, rather than
    writing the CDN's `latest-stable` alias — an alias in a fixed-release
    host's file makes apk prefer a newer candidate for a shared package name,
    one requiring a soname no configured repository provides, and the failure
    surfaces hundreds of scripts later in some other directory's `apk add`;
    `apk_upgrade.py` and `apk_autoremove.py` are irreversible and make no
    cleanup pass, though the clean demo hosts make autoremove a no-op; the
    directory's standalone `provision_apk.py --inventory inventory.json
    --present True`/`False` is an explicit no-op because `apk` ships with
    Alpine, every script takes `--inventory`, and the dry-then-apply scripts
    also take `--check`), the
    [`openrc` examples](examples/modules/openrc.md) guard on `is_alpine` too
    (each run targets every Alpine host and skips the other families; the six
    read-only fact scripts cover `OpenrcStatus`, `OpenrcEnabled`,
    `OpenrcServices`, `OpenrcRunlevels`, `OpenrcVersion` and
    `OpenrcConfigFile`, gathering both `default` and `boot` runlevels for the
    runlevel-taking facts, reading `/etc/rc.conf`, `/etc/conf.d/crond` and an
    absent path for the config-file fact, and running an unguarded capability
    probe for the version fact; the five operation scripts cover
    `openrc.service`, `openrc.runlevel`, `openrc.custom_runlevel`,
    `openrc.config` and the composed `openrc.ensure` example, with the changing
    requests repeated to show idempotence and each operation example restoring
    its own host changes in a `finally` cleanup from a read-only snapshot —
    service and runlevel state, only example-created runlevels, config-file
    content and metadata, and the example's `nginx` install — so the hosts come
    back as the sweep found them; the directory's standalone `provision_openrc.py
    --inventory inventory.json --present True`/`False` is an explicit no-op
    because OpenRC ships with Alpine, every script takes `--inventory`, and the
    dry-then-apply scripts also take `--check`), the
    [`dnf` examples](examples/modules/dnf.md) on `is_redhat` (RedHat only, from
    `SUPPORTED_FAMILIES = ("RedHat",)`; their standalone `provision_dnf.py
    --inventory inventory.json --present True`/`False` is an explicit no-op
    because `dnf` and `rpm` ship with the family, every script takes
    `--inventory`, the dry-then-apply scripts also take `--check`, and each
    example undoes its own host changes — except `dnf_update.py`, whose
    whole-system upgrade is irreversible), the
    [`apt` examples](examples/modules/apt.md) on `is_ubuntu` (the inventory
    file holds hosts in the `Ubuntu` family alongside hosts in other families,
    so each run targets the Ubuntu hosts and skips every other one; the
    directory's standalone `provision_apt.py --inventory inventory.json
    --present True` installs the `software-properties-common` supporting
    package and `--present False` uninstalls it, every example supports
    `--inventory` and dry-then-apply examples support `--check`, and the
    reversible examples undo their own host changes — `apt_packages.py`,
    `apt_mark.py` and `apt_deb.py` snapshot the pre-run state so they never
    remove a package or release a hold that was already present, while
    `apt_update.py`, `apt_upgrade.py`, `apt_dist_upgrade.py`,
    `apt_auto_remove.py`, `apt_clean.py`, `apt_autoclean.py` and
    `apt_fix_broken.py` change package or cache state without a restore, and
    `apt_build_dep.py` leaves its installed build dependencies behind), the
    [`netplan` examples](examples/modules/netplan.md) on `is_netplan_host`
    (Ubuntu only, from `SUPPORTED_FAMILIES = ("Ubuntu",)` in their standalone
    `provision_netplan.py`: netplan is Ubuntu's own network configuration
    generator — Reemote previously ran it on RedHat through EPEL, but that
    support was dropped — and Alpine has no netplan package at all, so every
    non-Ubuntu host is skipped with a visible reason). The helper's `--inventory
    inventory.json --present True` ensures the base-image `netplan.io` deb through
    `apt.packages` (idempotent, planning no change on a stock host), and
    `--present False` is an explicit no-op that leaves the base-image package
    installed. The examples read the inventory file named by `--inventory`,
    assume netplan is present and only import utility functions from the helper;
    each dry-then-apply script carries `--check` to stop after the dry plan and
    removes the drop-in it staged in a `finally` cleanup deploy while the facts
    elevate themselves because the netplan files are `0600` root-owned, and
    `netplan_apply.py` asks for the `netplan try` rollback window and runs a
    resolver self-check over `getent hosts pypi.org` in a `finally` against a
    pre-apply baseline, giving a host that regressed one `netplan generate &&
    networkctl reload` and re-probing to repair the known `netplan try` revert
    fault (the generated `.network` file can come back owned `root:root`,
    unreadable by networkd), exiting non-zero if a regression persists after a
    successful apply while a host already nameless before the apply is left
    untouched and only warned about — applying network changes can sever the
    SSH session, so review the plan and prefer an out-of-band console for the
    first run), the
    [`wireguard` examples](examples/modules/wireguard.md) carry no family guard
    at all (their standalone `provision_wireguard.py` installs the user-space
    tools on every host — `wireguard` and `wireguard-tools` through
    `apt.packages` on Ubuntu, `epel-release` then `wireguard-tools` through
    `dnf.packages` on RedHat, and `wireguard-tools` plus
    `wireguard-tools-openrc` through `apk.packages` on Alpine, since standard
    kernels already carry the WireGuard module — the fact and operation
    examples target all three families, the service examples use
    `wireguard.manage_service` on the systemd hosts and layer `files.link` plus
    `openrc.service` for Alpine's `wg-quick.wg0` service, and every example
    snapshots and restores its own host changes), the
    [`flatpak` examples](examples/modules/flatpak.md) and the
    [`snap` examples](examples/modules/snap.md) on `is_ubuntu_or_redhat`
    (Ubuntu and RedHat: the flatpak helper
    `provision_flatpak.py --inventory inventory.json --present True` installs
    the family's own `flatpak` package — the deb through `apt.packages`, the
    CentOS Stream 9 AppStream RPM through `dnf.packages` — and adds the
    `flathub` remote on both, while `--present False` removes the remote and
    uninstalls the package; the flatpak examples read the inventory file named
    by `--inventory`, assume flatpak is present, only import utility functions
    from the helper, cover the three facts and both operations, undo their own
    application installs and take `--check` on the operation scripts, and the
    snap helper `provision_snap.py --inventory inventory.json --present True`
    preflights the RedHat hosts with `DnfPackages` and, for each missing package,
    writes its ownership marker through `files.install`
    (`/var/lib/reemote-snap-epel`, `/var/lib/reemote-snap-snapd`) immediately
    before installing `epel-release` or `snapd` with `dnf.packages`, then runs
    one elevated `Shell` action enabling `snapd`/`snapd.socket` and creating the
    `/snap` symlink only on hosts where the helper installed `snapd`, while
    `--present False` preflights those markers with `File`, stops and disables
    the units, removes `snapd`/`epel-release` and the markers only where this
    helper installed them, and unlinks `/snap` only on marked hosts when it is a
    symlink — a host that already carried `snapd` keeps its existing package,
    unit state and symlink, and a host that already carried `epel-release`
    keeps that package; Ubuntu is the primary/default snap platform and ships
    snapd in its base image, so the helper has no Ubuntu entry, and Alpine is
    unsupported — snapd needs systemd and glibc — so the `alpine` hosts are
    skipped and never contacted; the snap examples read the inventory file
    named by `--inventory`, assume snapd is present, only import utility
    functions from the helper, cover the three facts and both operations, remove
    the example snaps and the base snaps the example introduced (a pre-existing
    `hello-world` or `micro` is not preserved) and restore the snap options they
    changed from a pre-run `SnapOptions` snapshot, and both operation scripts
    take `--check`), the
    [`crowdsec` examples](examples/modules/crowdsec.md) on `is_supported`
    (Ubuntu and RedHat, from `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` in
    their standalone `provision_crowdsec.py`: no demo distribution carries a
    stable `crowdsec` package — Alpine has it only in `edge/testing`, whose
    build needs newer `abseil`/`re2` sonames Alpine 3.22 cannot resolve — so
    the `alpine` hosts are skipped and never contacted). The standalone
    helper's `--inventory inventory.json --present True` adds the vendor's
    packagecloud repository — the deb through `apt.sources_file`, whose URL
    `signed_by` installs the armored key as the keyring the file references,
    and the RPM through `dnf.repo`, whose `gpgkey` names the metadata key plus
    both package keys and whose baseurl is the `rpm_any` tree because CrowdSec
    publishes no EL10 directory — installs the engine, then enables and starts
    the unit in a second deploy; `--present False` stops and disables it and
    removes the packages, repository and keyring. The examples take
    `--inventory`, the dry-then-apply scripts also take `--check`, and each
    reversible example snapshots and restores its own host changes
    (`hub_upgrade` is irreversible), the
    [`pip` examples](examples/modules/pip.md) on `is_ubuntu_or_redhat`
    (Ubuntu and RedHat, from `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` in
    their standalone `provision_pip.py`). The helper's `--inventory
    inventory.json --present True` installs `python3-venv` and
    `python3-virtualenv` through `apt.packages` on Ubuntu and, on RedHat, runs
    a `DnfPackages` preflight to install `epel-release` plus a
    `/var/lib/reemote-pip-epel` marker only when no installed package name
    starts with `epel-release` — AlmaLinux 10 altarch preinstalls
    `epel-release-almalinux-altarch` and has no `epel-release` candidate — then
    installs `python3-pip-wheel` and `python3-virtualenv` through `dnf.packages`
    with `enable_repos=("crb",)`; `--present False` purges the Ubuntu deb pair
    and removes the RedHat `python3-virtualenv` RPM plus only the
    marker-recorded EPEL release, keeping `python3-pip-wheel` even when the
    helper installed it and leaving any pre-existing EPEL in place. The
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`, validated up front with `validate_inventory`), assume
    the virtualenv tooling is present and only import utility functions from
    the helper. The read-only
    `pip_pip_packages.py` fact script bootstraps a disposable `/tmp` venv,
    gathers `PipPackages` before and after seeding `six==1.16.0`, cleans up in a
    `finally` deploy and has no `--check`; `pip_packages.py` bootstraps a
    disposable `/tmp` venv and staged requirements file, covers pinned,
    wildcard, range/exclusion and compatible-release PEP 508 requirements,
    `extra_install_args`, `forcereinstall`, `latest`, version-aware constrained
    and unpinned removal, and requirements install/removal, and cleans up in a
    `finally` deploy; `pip_venv.py` and `pip_virtualenv.py` create, converge
    with `python=None`, exercise the `site_packages` and `always_copy` flags
    and remove their `/tmp` trees, cleaning up again in a `finally` deploy. The
    dry-then-apply scripts support `--check` to stop after the plan (with
    `pip_packages.py` probing the setup read-only and reporting hosts missing
    it), and every request carries `when=is_ubuntu_or_redhat`, so the `alpine`
    hosts are skipped and never contacted), the `npm`
    examples on `is_ubuntu_or_redhat` (their standalone
    `provision_npm.py --inventory inventory.json --present True` installs
    Node.js and npm on the Ubuntu and RedHat hosts — the `nodejs` deb through
    `apt.packages` on Ubuntu, then a `command -v npm` probe that adds the
    separate `npm` deb only where the runtime build lacks the client, and the
    `nodejs`/`npm` RPM pair through `dnf.packages` on the RedHat hosts —
    while `--present False` purges the Ubuntu union and removes the RPM pair,
    and `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` knows no Alpine entry, so
    the `alpine` hosts are skipped. The examples read the inventory file named by
    `--inventory` (for example `inventory.json`, validated up front with
    `validate_inventory`), assume npm is present, only import utility functions
    from the helper and undo their own changes: the read-only fact scripts
    gather `NpmPackages` and `NpmOutdated` across the default global tree, an
    absent project directory, an absent relocated prefix and an explicit
    `executable`/`registry` pair, and `npm_packages.py` exercises the operation
    globally, with `latest=True`, via `package_json` and `ci=True`, in the
    project scope and in a relocated prefix with `prefix`, `unsafe_perm`,
    `executable`, `registry`, `ignore_scripts` and `production`, bootstrapping
    its `/tmp` setup and staging its manifest before the run, cleaning up in a
    `finally` deploy, and supporting `--check` to probe the setup read-only and
    stop after the dry plan), the `pnpm` examples carry no family guard at
    all (their standalone `provision_pnpm.py --inventory inventory.json
    --present True` installs pnpm with the official standalone installer on
    every host — Ubuntu, RedHat and Alpine alike, with no Node.js or npm
    prerequisite — after each family ensures its `libatomic` prerequisite
    through its own package manager: `libatomic1` with `apt.packages` and
    `sudo` on Ubuntu, `libatomic` with `dnf.packages` and `sudo` on RedHat,
    and `libatomic` with `apk.packages` and passwordless `doas` on Alpine. It
    stages `https://get.pnpm.io/install.sh` with `files.download`, runs it
    unprivileged with `PNPM_NO_MODIFY_PATH=1` into `~/.local/share/pnpm` only
    when the client shim is missing, points pnpm's `global-bin-dir` at
    `~/.local/bin`, and links the client into `/usr/local/bin/pnpm` with the
    family's escalator; `--present False` reverses that installation by
    deleting the `global-bin-dir` setting, the pnpm tree, its caches and the
    staged installer, unlinking `/usr/local/bin/pnpm` only when `readlink`
    shows this user's client, and removing the RedHat `libatomic` RPM while
    leaving Ubuntu's and Alpine's pre-existing base packages alone). The
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`, validated up front with `validate_inventory`), assume
    pnpm is present, only import utility functions from the helper and undo
    their own changes: the fact scripts gather `PnpmPackages`,
    `PnpmOutdated` (staging a disposable manifest pinning an outdated
    dependency), `PnpmModulesUpToDate` (staging synced and stale disposable
    projects so every host answers both true and false) and `PnpmVersion`,
    while `pnpm_packages_op.py` exercises the global install of a pinned and
    an unpinned package, apply-phase repeats, `latest=True`, version-aware
    removal, and directory-scoped `dev=True` install/remove on a bootstrap
    project; `pnpm_install.py`, `pnpm_update.py` and `pnpm_run.py` stage their
    own `/tmp` projects (covering the install options and repeat, the update
    and repeat, and `pnpm.run`'s tuple and string `args` with both
    `if_present` values), each dry-then-apply script takes `--check` to probe
    the setup read-only and stop after the plan, and every script that stages a
    disposable project cleans it up in a `finally` cleanup deploy, so the
    deploy, gather and cleanup run on all three families), the
    [`mysql` examples](examples/modules/mysql.md) on `is_mysql_host`
    (Ubuntu and RedHat, from `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` in
    their standalone `provision_mysql.py`: `--inventory inventory.json --present
    True` installs and starts the server — the `mysql-server` and `mysql-client`
    debs with `mysql.service` on Ubuntu; `mysql-server` on EL9 or
    `mysql8.4-server` on EL10 (with its client) plus `mysqld.service` on RedHat —
    loading the `auth_socket` plugin where absent, while `--present False` stops
    and disables the service and removes the installed packages — so the `alpine`
    host is skipped). The examples read the inventory file named by `--inventory`
    (for example `inventory.json`, validated up front with `validate_inventory`),
    assume the server is present, only import utility functions from the helper
    and undo their own changes: the nine plain fact scripts are read-only with no
    `--check` or cleanup, the four fixture-reading facts bootstrap the `shop`
    database/`orders` table or the `shop_app@localhost` account before the gather
    and drop them in a `finally` cleanup deploy, and the fourteen operation/wave
    scripts take `--check` to stop after the dry plan and undo their own
    artifacts in a `finally` cleanup deploy (or inline drops; `mysql_plugin.py`
    leaves the `auth_socket` plugin in place as supporting server capability)
    while leaving the provisioned server behind), the
    [`postgresql` examples](examples/modules/postgresql.md) on `is_postgresql_host`
    (all three families, from `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")`
    in their standalone `provision_postgresql.py`: `--inventory inventory.json
    --present True` installs and starts the server — the `postgresql` and
    `postgresql-contrib` debs with `postgresql.service` on Ubuntu; `postgresql-server`
    and `postgresql-contrib` from the `postgresql` module stream on EL9 or the base
    packages on EL10, `postgresql-setup --initdb` where the cluster is uninitialized,
    and `postgresql.service` on RedHat; and `postgresql17` plus
    `postgresql17-contrib` with the OpenRC `postgresql` service added to the default
    runlevel on Alpine — while `--present False` stops and disables the service and
    removes the packages, configuration, data and runtime directories the install
    created, resetting the EL9 module stream). The examples read the inventory file
    named by `--inventory` (for example `inventory.json`, validated up front with
    `validate_inventory`), assume the server is present, only import utility
    functions from the helper (`inventory_parser`, `escalation` and
    `attach_postgresql_privilege`), and attach
    `privilege = {"sudo_user": "postgres"}` on Ubuntu/RedHat or
    `{"doas_user": "postgres"}` on Alpine so operations escalate with
    `sudo -u postgres` or `doas -n -u postgres` and fact reads retry elevated as
    `postgres`. The fifteen read-only fact scripts gather their facts and print JSON
    with no `--check` or cleanup; the fourteen operation scripts take `--check` to
    stop after the dry plan and undo their own artifacts in a `finally` cleanup
    deploy (with `present=False` operations or cleanup SQL) while leaving the
    provisioned server behind), the
    [`lxd` examples](examples/modules/lxd.md) on `is_supported` (Ubuntu and
    RedHat, from `SUPPORTED_FAMILIES`): their standalone `provision_lxd.py
    --inventory inventory.json --present True` installs the same `lxd` snap
    (pinned to `6/stable`) on both families, runs `lxd init --auto` and adds the
    login user to the `lxd` group — Enterprise Linux carries no `lxd` RPM, so
    the RedHat hosts first install `epel-release` and `snapd` from EPEL, enable
    the snapd units, link `/snap` and add the `/usr/sbin/lxc` and `/usr/sbin/lxd`
    wrappers — while `--present False` un-sets the group, removes the snap and
    tears the RedHat snapd stack back down; the `alpine` host is skipped. The
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`, validated up front with `validate_inventory`), assume LXD
    is present, only import utility functions from the helper and undo their own
    changes: the sixteen read-only fact scripts have no `--check` or cleanup, the
    fourteen operation scripts take `--check` to stop after the dry plan and
    remove their own artifacts in a `finally` cleanup deploy — the
    instance-dependent examples bootstrap and remove the `web1` instance or the
    `fast` pool, probing that setup read-only under `--check` — and
    `lxd_operation.py` is stateless), the
    `gem` examples carry no family guard at
    all (their standalone `provision_gem.py --inventory inventory.json
    --present True` installs the family's own RubyGems package on every host —
    `ruby-rubygems` through `apt.packages` on Ubuntu, `rubygems` through
    `dnf.packages` on RedHat, and `ruby` through `apk.packages` on Alpine, which
    folds RubyGems into the interpreter package — each with that family's
    escalator, `sudo` on Ubuntu and RedHat and passwordless `doas` on Alpine,
    and `--present False` reverses it; the examples assume RubyGems is present,
    only import utility functions from the helper and undo their own changes:
    the read-only fact scripts gather `GemPackages`, `GemRemoteVersions`,
    `GemUserInstallDir` and `GemHome` — the last both unprivileged and as root —
    and `gem_packages.py` installs, upgrades and removes gems across the system,
    user and relocated scopes with a `finally` cleanup deploy and a `--check`
    switch, so the deploy and the gather run on all three families),
    the `go` examples carry no family guard at
    all (their standalone `provision_go.py --inventory inventory.json --present
    True` installs the family's own Go toolchain package — `golang-go` through
    `apt.packages` on Ubuntu, `golang` through `dnf.packages` on RedHat, `go`
    through `apk.packages` on Alpine — each with that family's escalator, `sudo`
    on Ubuntu and RedHat and passwordless `doas` on Alpine, and `--present
    False` reverses it by purging the deb, removing the RPM or deleting the apk;
    the examples assume go is present, only import utility functions from the
    helper, undo their own changes and leave the supporting toolchain installed
    — the deploy scripts carry `--check` (the reversible ones a `finally` cleanup
    deploy) while the gather scripts stay read-only, so the deploy and the gather
    run on all three families),
    the `git` examples carry no family guard at all (their standalone
    `provision_git.py --inventory inventory.json --present True` installs the
    `git` package on every host — `apt.packages` under `sudo=True` on Ubuntu,
    `dnf.packages` under `sudo=True` on RedHat, and `apk.packages` under
    `doas=True` on the sudo-less Alpine host — and `--present False` reverses it
    by purging the deb, removing the RPM or deleting the apk, each idempotent on
    its family's installed-packages fact; the module drops `requires_command`
    gating, so a missing `git` exits 127 and raises `CommandNotFoundError` when a
    probe reaches it unmasked — the repo-scoped facts guard on their directory
    first (a missing directory short-circuits to the fact's empty answer), and
    `GitBranch`, `GitConfig`'s repo-local read, `GitIsRepo`, `GitRemoteUrl`,
    `GitStatus`, `GitSubmodule`, `GitTag` and `GitTrackingBranch` let exit 127
    reach `run_shell`. `GitHeadDetached` (an `if` compound), `GitLocalCommit`
    (trailing `|| true`), `GitRemoteBranchCommit` (pipeline into `head -n1`) and
    `GitConfig`'s global/system reads (`|| true`) tolerate missing git as
    `None`/`[]`, and `GitSshKeyConfigured` probes `ssh` rather than `git`). The
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`, validated up front with `validate_inventory`), assume git
    is present and only import utility functions from the helper. The read-only
    fact scripts gather `GitBranch`, `GitConfig`, `GitHeadDetached`, `GitIsRepo`,
    `GitLocalCommit`, `GitRemoteBranchCommit`, `GitRemoteUrl`,
    `GitSshKeyConfigured`, `GitStatus`, `GitSubmodule`, `GitTag` and
    `GitTrackingBranch`, with `git_git_config.py` reading global, system and
    repository scopes, `git_git_local_commit.py` the default and explicit refs,
    `git_git_remote_branch_commit.py` the remote HEAD and explicit branch,
    `git_git_remote_url.py` the fetch and push URLs, and
    `git_git_ssh_key_configured.py` the default and explicit `user`/`timeout`
    probes. The operation scripts — `git_config.py`, `git_repo.py`,
    `git_repo_local_update.py` and `git_worktree.py` — cover the
    repository-local config branches,
    clone/switch/reconcile/pull/submodule branches, the `clone=False`,
    `update=False` guarded checkout with local branch switches, and the worktree
    add/no-op/not-linked/pull/skip-pull/detached branches; each supports
    `--check` to stop after the dry plan and removes the temporary repositories
    and worktrees it creates under `/tmp` in a `finally` cleanup deploy, so the
    deploy, gather and cleanup run on all three families),
    the `hardware` examples carry no family guard at all (their standalone
    `provision_hardware.py --inventory inventory.json --present True` installs
    the family's own `util-linux` and `procps`/`procps-ng` packages — `lscpu`,
    `lsblk`, `vmstat` and a `--show`-capable `swapon` are missing from Alpine's
    BusyBox image — and `--present False` reverses it, though its shipped
    default is a clean no-op because both packages are core-image-owned; the
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`, validated up front with `validate_inventory`), assume the
    tools are present, only import utility functions from the helper and, being
    read-only fact gathers, undo nothing, so every gather runs on all three
    families),
    the `cargo` examples carry no family guard at
    all (their standalone `provision_cargo.py --inventory inventory.json --present True`
    installs the family's own cargo package — the `rustup` deb on Ubuntu
    24.04+, the plain `cargo` deb on older Ubuntu, the `cargo` RPM or the
    `cargo` apk — plus the C compiler `cargo install` links through, on every
    host, and `--present False` reverses it; the examples assume cargo is
    present, only import utility functions from the helper and undo their own
    changes, the deploy scripts carry `--check`, and the gather scripts stay
    read-only, so the deploy and the gather run on all three families),
    the `crontab` examples carry no family guard at all (their standalone
    `provision_crontab.py --inventory inventory.json --present True` installs
    the family's cron package — `cron` through `apt.packages` on Ubuntu,
    `cronie` through `dnf.packages` on RedHat, and `busybox-suid` through
    `apk.packages` on Alpine — and starts and enables the daemon in a second
    deploy — the systemd `cron` unit on Ubuntu, the systemd `crond` unit on
    RedHat, and the OpenRC `crond` service on Alpine — while `--present False`
    stops and disables the service and removes the package; every request is
    fact-gated, with `sudo` on Ubuntu and RedHat and passwordless `doas` on
    Alpine. The examples read the inventory file named by `--inventory` (for
    example `inventory.json`, validated up front with `validate_inventory`),
    assume cron is present and only import utility functions from the helper;
    each operation example undoes its own changes in a `finally` cleanup deploy
    — `crontab_crontab.py` removes the user entries it created (removing the
    last entry leaves an empty table) and `crontab_cron_file.py` removes its
    `/etc/cron.d` entries and files, then re-checks with `CronFiles` that no
    non-hidden regular cron files remain before removing the directory itself
    (recursively, so hidden entries, subdirectories, or files created after the
    re-check are not protected) only where `/etc/cron.d` was absent before the
    run — and carries `--check` to stop
    after the dry plan, while the read-only fact scripts have no `--check`
    switch),
    the `rustup` examples carry no family guard at
    all (their standalone `provision_rustup.py --inventory inventory.json
    --present True` installs the rustup toolchain manager on every host: the
    `rustup` deb through `apt.packages` on Ubuntu 24.04+, upstream's own static
    installer at `/usr/local/bin/rustup` on Enterprise Linux and older Ubuntu
    (no rustup RPM or jammy deb exists; downloaded with `curl`, falling back to
    `wget` where curl is absent), the `rustup` apk plus the
    `rustup-init` symlink — the package's only binary — on Alpine, and the
    unprivileged `rustup set auto-self-update disable` on Ubuntu and RedHat;
    `--present False` purges or deletes the package, removes the guarded binary
    and deletes the user's `~/.rustup` tree; the examples read the inventory
    named by `--inventory` (for example `inventory.json`, validated up front
    with `validate_inventory`), assume rustup is present and only import
    utility functions from the helper; the deploy scripts carry `--check` and
    undo their own changes — removing the nightly toolchain, the ARM target or
    `rust-src` they add, with a `finally` cleanup deploy — leaving a minimal
    `stable` default baseline, while the fact gathers stay read-only, so the
    deploy and the gather run on all three families),
    the `ruff` examples carry no family guard at all (their standalone
    `provision_ruff.py --inventory inventory.json --present True` installs `uv`
    on every host — the `astral-uv` snap on Ubuntu and RedHat, where Enterprise
    Linux first installs EPEL's `snapd` RPM, enables its units and adds the
    guarded `/usr/sbin/uv` wrapper and `/snap` symlink, and the `uv` apk on
    Alpine — then installs a pinned Ruff through
    `ruff.installed(version="0.17.2", installer="uv")` and links
    `~/.local/share/uv/tools/ruff/bin/ruff` into `/usr/local/bin/ruff` where the
    non-login SSH PATH lacks `~/.local/bin`, so the version and path facts and
    the lint, format and fix operations run against a real binary instead of
    exiting 127; `--present False` removes Ruff while `uv` and the link still
    resolve, then the guarded symlink, the uv user-data trees and each family's
    uv carrier — leaving Ubuntu's image-owned snapd in place — and every step is
    guarded so an already clean host is a no-op); the examples read the inventory
    named by `--inventory` (for example `inventory.json`, validated up front
    with `validate_inventory`), assume Ruff is present, only import utility
    functions from the helper, stage their own disposable `/tmp` demo projects and
    remove them in a `finally` cleanup deploy (and `ruff_installed.py` restores the
    pinned Ruff in its cleanup), and carry `--check` to stop after the dry plan on
    the five dry-then-apply scripts (`ruff_installed.py`, `ruff_config.py`,
    `ruff_fix.py`, `ruff_format.py`, `ruff_check.py`), while the read-only fact
    scripts have no `--check` switch; recommended installations are Astral's
    standalone installer or `uv`/`pipx`/`pip` on all three families — there is no
    official apt or dnf Ruff package — with snap or a third-party apt repository
    as Ubuntu alternatives, snap on RedHat where snapd is enabled, and
    `apk add ruff` from Alpine's `community` repository),
    the `uv` examples carry no family guard at
    all (their provisioning helper downloads Astral's official standalone
    installer with `files.download`, runs it unprivileged into `~/.local/bin`,
    and links `uv`/`uvx` into `/usr/local/bin` where the non-login SSH PATH
    lacks that directory, so it provisions every host without a family-specific
    package manager; the module deliberately drops pyinfra's
    `requires_command` gating, so a host without uv exits 127 and raises
    `CommandNotFoundError` rather than answering an empty listing),
    the [`fail2ban` examples](examples/modules/fail2ban.md) guard on
    `is_supported` (Ubuntu, RedHat and Alpine, from `SUPPORTED_FAMILIES`): their
    standalone `provision_fail2ban.py --inventory inventory.json --present True`
    installs the family's own fail2ban package — the `fail2ban` deb through
    `apt.packages` on Ubuntu, the `fail2ban` and `fail2ban-firewalld` pair through
    `dnf.packages` after enabling `epel-release` on RedHat because fail2ban's
    default banaction needs an `iptables` binary Enterprise Linux no longer
    ships, and the `fail2ban` apk through `apk.packages` on Alpine, which pulls
    `fail2ban-openrc` and iptables — writes a `jail.d` fragment enabling the
    `sshd` jail with `files.install`, starts and enables the service in a deploy
    of its own through `systemd.service` on Ubuntu and RedHat or `openrc.service`
    on Alpine, and reloads only the hosts whose fragment it changed; every
    request elevates with the family's tool (`sudo` or passwordless `doas`), and
    `--present False` removes the service state, jail fragment and fail2ban
    packages (including the Enterprise Linux subpackages; the shared
    `epel-release` repository package stays). The examples assume fail2ban is
    present, only import utility functions from the helper, parse the inventory
    named by `--inventory`, stop after the dry plan on `--check`, and undo their
    own runtime changes (the reload example is stateless); the operation examples
    apply real runtime bans and reloads after the dry plan, so review the plan
    before running them),
    the [`zfs` examples](examples/modules/zfs.md) on `is_supported` (Ubuntu and
    RedHat, from `SUPPORTED_FAMILIES`: their standalone `provision_zfs.py
    --inventory inventory.json --present True` installs OpenZFS — the `zfs` RPM
    from the zfsonlinux `zfs-kmod` repository Enterprise Linux needs because no
    EL repo or EPEL carries one, or the `zfsutils-linux` deb — loads the `zfs`
    kernel module, and creates the loopback-backed `tank` pool the scripts
    address, so the `alpine` host is skipped: its demo kernel ships no ZFS
    module. The helper also probes each RedHat host before it installs, because
    the prebuilt `kmod-zfs` carries no `kernel-core` pin: where the running
    kernel does not provide the symbols that module needs, it skips the host
    with the reason it gave and installs nothing on it, and the examples re-run
    that read-only probe (`blocked_hosts`) and skip the host through
    `drop_blocked` — the two CentOS Stream 9 demo hosts are skipped this way.
    `provision_zfs.py --present False` tears the pool and package set back down,
    releasing the loopback device and its backing image *before* attempting
    `modprobe -r zfs`, because OpenZFS keeps a taskq reference after the last
    pool is destroyed and a fatal unload would strand 256 MiB of sweep state
    behind a benign refusal; a module the kernel kept is printed as
    `== Held (...) ==` on an otherwise clean exit. The examples assume OpenZFS is
    present and only import utility functions from the helper; each operation
    example undoes the dataset, snapshot, clone or volume it created and
    supports `--check` to stop after the dry plan, so review the plan before
    running them),
    the `podman` examples support all three families — `Ubuntu`, `RedHat` and
    `Alpine` — and rely on their standalone `provision_podman_runtime.py
    --inventory inventory.json --present True` prerequisite/teardown helper: it
    installs the family's own `podman` package plus the Docker Compose v2
    provider `podman.compose` needs — the `podman` and `docker-compose-v2` debs
    with `apt.packages(... no_recommends=True)` on Ubuntu (keeping the
    recommended `docker.io` engine out), the `podman` and
    `docker-compose-plugin` RPMs with `dnf.packages` on RedHat after `dnf.repo`
    adds the Docker CE Enterprise Linux channel, and the `podman`, `nftables`
    and `docker-cli-compose` apks with `apk.packages` on Alpine, escalating
    through passwordless `doas`. The module always emits `podman compose
    --project-directory ...`, which Docker Compose v2 accepts and
    `podman-compose` rejects; both providers talk to rootful Podman over
    `/run/podman/podman.sock`, so the helper starts and enables the
    `podman.socket` systemd unit on Ubuntu and RedHat and the `podman` OpenRC
    service on Alpine, and on Alpine writes a `containers.conf.d` drop-in
    selecting `firewall_driver = "nftables"` for netavark. It loads the
    `overlay` kernel module when absent or falls back to `vfs` under an
    isolated graph root when the running kernel cannot load the module, and
    seeds the two `/srv` demo contexts the build and compose examples document
    as pre-existing, while `--present False` removes only the seeded contexts
    and the Alpine drop-in, stops the API socket/service, restores any saved
    storage configuration, removes isolated vfs roots, removes the package set
    (and the RedHat repository), cleans Podman's runtime storage and unloads
    the module again. RedHat's recommended install is `sudo dnf update -y` then
    `sudo dnf install -y podman` from AppStream (supported and strongly
    recommended), Ubuntu's is `sudo apt-get update` then `sudo apt-get -y
    install podman` from official repositories (supported with caveats: 22.04
    ships Podman 3.4 without `podman compose`, `-d` on volume create, lowercase
    network names or Quadlet facts, and 24.04 ships Podman 4.9 without Quadlet
    `--format`; install `docker-compose-v2` with `--no-install-recommends` and
    enable `podman.socket` for the Compose example), and Alpine's is enabling
    the `community` repository and running `sudo apk add podman nftables` (plus
    `docker-cli-compose` for Compose) with `sudo rc-update add cgroups` and
    `sudo rc-service cgroups start` (supported with extra setup: OpenRC instead
    of systemd, nftables/cgroups v2, the nftables drop-in, the OpenRC `podman`
    service for Compose, and the systemd requirement that leaves Quadlet facts
    unsupported; rootless mode needs `subuid`/`subgid`, `tun`, `/dev/fuse` and
    shared mounts). The examples read
    the inventory file named by `--inventory` (for example `inventory.json`),
    validate it up front with `validate_inventory`, assume Podman is present,
    only import utility functions from the helper and undo their own changes in
    a `finally` pass — the inspection examples create or pull their own subject
    and remove it again, the operation examples remove the containers, images,
    tags, volumes and networks they create and the compose example brings its
    project down — with `--check` stopping after the dry plan on the operation
    examples; pruning is irreversible and says so. Rootful requests escalate
    with `sudo` on Ubuntu and RedHat or passwordless `doas` on Alpine, and
    quadlets need Podman 5.6.0 or newer on a systemd host. The operation
    examples apply for real after the dry plan, so review the plan before
    running them), the
    `quadlet` examples support the two systemd families — `Ubuntu` and `RedHat`
    — and rely on their standalone `provision_quadlet.py --inventory
    inventory.json --present True` prerequisite/teardown helper, whose
    `--present False` reverses that installation — disabling linger, deleting
    `admin` and its home, removing `podman` and clearing Podman's runtime storage
    (`/var/lib/containers`) — without restoring a pre-existing Podman
    installation or its containers and images. Quadlet *is* a systemd
    generator (the source directory, the chained `daemon-reload`, `systemctl`
    reconciliation and rootless `loginctl` linger), so OpenRC Alpine is
    unsupported and skipped with a visible reason; use OpenRC service scripts
    (`podman-openrc`/`rc-update`) there instead. The helper installs the
    family's `podman` package (which ships the generator from Podman 4.4+)
    through `apt.packages` on Ubuntu or `dnf.packages` on RedHat — the
    recommended `sudo apt update && sudo apt install -y podman` (checking
    `podman --version` first, as Ubuntu 22.04's 3.4.4 has no generator) and
    `sudo dnf install -y podman` (RHEL 9.1+/10) — creates the rootless `admin`
    account with its home and enables its linger, and reads the generator back
    per host; `--present False` disables linger, removes the account and the
    package and cleans Podman's runtime storage (`/var/lib/containers`). The
    examples read the inventory file named by `--inventory` (for example
    `inventory.json`), validate it up front with `validate_inventory`, assume
    Podman and `admin` are present, and only import utility functions from the
    helper; the host-changing examples (`quadlet_unit.py`, `quadlet_service.py`,
    `quadlet_directory.py` and `quadlet_prune.py`) undo their own changes —
    units, directories, the generated service, container and image — in a
    `finally` pass while the fact scripts are read-only and `quadlet_validate.py`
    is stateless, with `--check` stopping after the dry plan on the operation
    examples; the generator-dependent scripts (`quadlet_quadlet_lint.py`,
    `quadlet_service.py` and `quadlet_validate.py`) gate on the generator
    mapping so a host with a pre-4.4 Podman is skipped. Both generator dry-runs
    are elevated — `quadlet_quadlet_lint.py` gathers with the family's escalator and
    `quadlet_validate.py` flags its gate the same way — because the generator
    also walks the `/run/containers/systemd` runtime root, whose parent is
    root-only on RedHat: an unprivileged read answers six `open
    /run/containers/systemd: permission denied` records on every RedHat host and
    none on Ubuntu, so a `strict` gate fails a tree that is actually clean (issue
    #117). The operation examples apply for real after the dry plan, so review
    the plan before running them), the
    `incus` examples support all three families — `Ubuntu`, `RedHat` and
    `Alpine` — and rely on their standalone `provision_incus.py --inventory
    inventory.json --present True` prerequisite/teardown helper, whose optional
    `--reboot-if-needed` flag capability-gates an Alpine kernel recovery:
    only a host whose bridge probe fails while another installed kernel
    module tree carries `bridge.ko*` gets its installed-kernel initramfs
    regenerated with `mkinitfs <release>`, is rebooted, waited on for SSH and
    a new boot ID, and has `modprobe bridge` loaded before initialization;
    the helper installs
    the `incus` daemon and the `incus-client` CLI for each family — the deb,
    the Zabbly repository on pre-noble Ubuntu, the Copr `neelc/incus` RPM
    Enterprise Linux needs because no EL repository and no EPEL carries one
    (its repository file is written per EL major — `epel-9` for EL9,
    `rhel+epel-10` for EL10, since that is how the Copr names its chroots —
    and sets `skip_if_unavailable`, so a missing chroot cannot poison the
    host's other `dnf` transactions), or the apk pair with `incus-openrc` —
    starts the family's own unit in a second deploy, seeds a daemon the probe
    finds unseeded with `incus admin init --minimal`, repairs a half-seeded
    default profile, appends the login user to the admin group and gives root
    a subordinate-ID range, while `--present False` reverses the packages,
    repository, service and local state. The examples read the inventory file
    named by `--inventory` (for example `inventory.json`), validate it up
    front with `validate_inventory`, assume Incus is present, only import
    utility functions from the helper and undo their own changes — deleting
    the pool, network, profile and instances they create through elevated
    `Shell` actions — with `--check` stopping after the dry plan on the
    operation examples; the network and profile scripts also skip hosts whose
    kernel refuses bridge devices. The operation examples create, reconcile and
    repeat their requests for real after the dry plan, so review the plan
    before running them), and the
    `logrotate` examples run on all three families and rely on their shared
    standalone `provision_logrotate.py --inventory inventory.json --present
    True` helper, which installs the family's own `logrotate` package — the
    standard choice on Ubuntu (often pre-installed; `apt.packages` with
    `sudo=True`) and RedHat (`dnf.packages` with `sudo=True`), and available
    though conditional on minimal Alpine images (`apk.packages` with `doas=True`)
    — from stock repositories. The package provides the `/etc/logrotate.conf`
    the validate and rotate scripts read and, on the Ubuntu and RedHat
    families, the `logrotate.timer` the service script reconciles; `--present
    False` uninstalls it again (purge on Ubuntu, remove on RedHat and Alpine).
    The examples read the inventory file named by `--inventory` (for example
    `inventory.json`), validate it up front with `validate_inventory`, assume
    logrotate is present, only import utility functions from the helper and undo
    their own changes — repeating each rule request for convergence, exercising
    validated and `validate=False` drop-ins plus `present=False` removal,
    removing both drop-ins in cleanup, and snapshotting and restoring the
    timer's running and enabled state (failing closed on an ambiguous state) —
    with `--check` stopping after the dry plan on the operation examples. The
    systemd-only timer script is the sole family-guarded example: its requests
    carry `when=is_systemd_host` (`Ubuntu` and `RedHat`, the families whose
    logrotate schedule is a systemd timer; OpenRC Alpine rotates through cron,
    so its snapshot skips Alpine and its slot logs a skipped line). They still
    create no application log files, so target hosts where the demo logs exist
    and review the plan before forcing rotation,
    the
    [`lxc` examples](examples/modules/lxc.md) on `is_lxc_host` (Ubuntu and
    RedHat, from `SUPPORTED_FAMILIES`: their standalone `provision_lxc.py
    --inventory inventory.json --present True` installs the liblxc tools — the
    `lxc` and `lxc-templates` debs on Ubuntu, or the EPEL RPM pair plus the
    `dnsmasq` that serves the bridge's DHCP on RedHat — brings up the `lxc-net`
    service and its `lxcbr0` bridge the default container config names, and
    creates and starts the shared `web-01` fixture the scripts operate on, while
    `--present False` destroys `web-01` and its snapshots, stops and disables
    `lxc-net` and removes the packages again; the `alpine` host is skipped
    because its demo kernel ships no `bridge` module for a container to start
    into. Within the two families a read-only `modprobe iptable_nat && modprobe
    xt_MASQUERADE` runs before any install, so an EL10 altarch kernel that cannot
    carry the bridge is set aside through `blocked_hosts`/`drop_blocked` and
    printed as skipped rather than failing every step after it. The examples read
    the inventory file named by `--inventory` (for example `inventory.json`),
    validate it up front with `validate_inventory`, assume LXC and `web-01` are
    present, only import utility functions and constants from the helper and undo
    their own changes — removing the demo `lxc.environment` entry from `web-01`,
    keeping or returning it to running, and deleting the snapshots the snapshot
    example creates — with `--check` stopping after the dry plan on the operation
    examples. Container operations apply for real after the dry pass, so review
    the plan before running them),
    the
    `docker_compose_v2` examples support all three families — `Ubuntu`, `RedHat`
    and `Alpine` — and share the standalone `provision_docker_compose_v2.py
    --inventory inventory.json --present True` prerequisite/teardown helper: it
    installs the Docker engine, Compose v2 plugin and Buildx plugin per family
    (the archive's `docker.io`, `docker-compose-v2` and `docker-buildx` with
    `apt.packages` on Ubuntu; the vendor CE set including
    `docker-compose-plugin` and `docker-buildx-plugin` over a `dnf.repo` channel
    on RedHat; `docker`, `docker-cli-compose` and `docker-cli-buildx` with
    `apk.packages` on Alpine), starts the daemon with the family's init system
    (on Alpine after a minimal `/etc/docker/daemon.json` disables iptables and
    the bridge and selects `vfs`, snapshotting any pre-existing config), and
    seeds the `/srv/app` demo project the examples document as pre-existing —
    `compose.yaml` with the host-networked `web` and `worker` services, the
    `compose.prod.yaml` overlay, the `compose.build.yaml` overlay with
    `Dockerfile.demo`, and the `manage.py` stub — writing only files that are
    still absent. `--present False` takes the demo project down, removes only
    seeded files, reverses the packages, repository file and daemon (restoring
    a pre-existing Alpine daemon config) and removes Docker storage only when it
    did not exist before; hosts of any other family are skipped with a visible
    reason. The examples read the inventory file named by `--inventory` (for
    example `inventory.json`), validate it up front, assume Docker and Compose
    are present, pick `sudo` on Ubuntu and RedHat or passwordless `doas` on
    Alpine, only import utility functions from the helper and undo their own
    changes — bringing the project down and removing the locally built
    `app-builder` image plus any pulled demo base images that were absent before
    the example ran — with `--check` stopping after the dry plan on the
    operation examples. The operation examples apply for real after the dry
    plan, so review the plan before running them), the
    `step_ca` examples support all three families — `Ubuntu`, `RedHat` and
    `Alpine` — and share the standalone `provision_step_ca.py --inventory
    inventory.json --present True` prerequisite/teardown helper: `--present
    True` installs `curl` where the base image lacks it (Ubuntu with
    `apt.packages`, Alpine with `apk.packages`; RedHat already ships `curl`)
    and then the pinned Smallstep release assets — the `step` CLI and the
    `step-ca` binary, digest-verified into `/usr/local/bin` through the
    module's own `install_binaries` operation — on every family, because the
    binaries are family-independent, while `--present False` unlinks the two
    binaries and removes `curl` again on Ubuntu and Alpine. The examples read
    the inventory file named by `--inventory` (for example `inventory.json`),
    validate it up front with `validate_inventory`, assume the binaries are
    present, pick `sudo` on Ubuntu and RedHat or passwordless `doas` on Alpine,
    only import utility functions from the helper and restore their own host
    changes after a real apply with `--check` stopping after the dry plan (the
    `step_ca_install_binaries.py` demo leaves the digest-pinned supporting
    binaries, whose lifecycle `--present False` owns). Only
    `step_ca_configure_service.py` carries a family guard: its hardened unit is
    a systemd artifact, so its requests guard on `is_systemd_host` (Ubuntu and
    RedHat, so the OpenRC `alpine` hosts are skipped). The service account, the
    CA directories and an initialized PKI are deliberately not provisioned —
    each is an example's own subject and its restore pass removes what it
    created — while the examples stage a throwaway demo CA password file with
    `files.install` and remove it with the disposable CA tree (a real
    deployment provisions the password from a secret manager), so target only
    dedicated hosts and review the plan before initialization creates real CA
    key material, and the
    `buildx` examples support all three families — `Ubuntu`, `RedHat` and
    `Alpine` — and rely on their standalone `provision_buildx.py --inventory
    inventory.json --present True` helper: it installs the Docker engine and the
    Buildx CLI plugin per family (the archive's `docker.io` and `docker-buildx`
    with `apt.packages` on Ubuntu, the vendor CE set over a `dnf.repo` channel
    on RedHat, and `docker` plus `docker-cli-buildx` with `apk.packages` on
    Alpine) and starts the Docker daemon with the family's init system (on
    Alpine after a minimal `/etc/docker/daemon.json` disables iptables and the
    bridge and selects the `vfs` storage driver, because the demo Alpine kernels
    carry no overlay or netfilter modules). It snapshots a pre-existing Alpine
    daemon config and whether `/var/lib/docker` existed before provisioning;
    `--present False` reverses the packages, repository file and daemon,
    restores a pre-existing Alpine daemon config (or removes the helper-written
    one), removes `/var/lib/docker` only when it did not exist before, and hosts
    of any other family are skipped with a visible reason. The examples read the
    inventory file named by `--inventory` (for example `inventory.json`),
    validate it up front with `validate_inventory`, assume Docker and Buildx are
    present, only import utility functions from the helper and undo their own
    changes — temporary builders, staged build contexts and configs, exported
    cache directories, loaded image tags, the temporary BuildKit driver image
    when the example pulled it, and the snapshotted active builder when one was
    recorded — with `--check` stopping after the dry plan on the operation
    examples. The operation examples apply for real after the dry plan, so
    review the plan before running them), and the
    `fluent_bit` examples guard their hosts with `is_fluent_bit_host` — the
    `Ubuntu` and `RedHat` families only (from `SUPPORTED_FAMILIES`), the two
    officially supported Fluent Bit Linux package targets, since Alpine is not
    officially supported (musl libc, only a community `edge/testing` package and
    no vendor package lane) — and read the inventory file named by `--inventory`
    (for example `inventory.json`, validated up front with `validate_inventory`):
    their standalone `provision_fluent_bit.py --inventory inventory.json --present
    True` installs the `fluent-bit` package — leading with `epel-release` on
    Enterprise Linux, where the base repositories carry none, and writing the
    vendor's codename-keyed APT repository on Ubuntu, whose archives carry no
    `fluent-bit` at all — so the dry-run validator and the service unit resolve
    against a real engine (the EPEL RPM's `/usr/bin/fluent-bit` on Enterprise
    Linux, the vendor deb's `/opt/fluent-bit/bin/fluent-bit` on Ubuntu) rather
    than a binary that is nowhere, while `--present False` stops and disables the
    unit, removes the package and removes the Ubuntu vendor repository and
    keyring (leaving EPEL in place). The examples assume Fluent Bit is present,
    only import utility functions and constants from the helper, and undo their
    own changes — snapshotting and restoring the configured files and service
    state, the package test cycle with its captured apt version on Ubuntu and
    repository default on RedHat plus service state, the
    pipeline include and its directory, and the service running/enable state —
    with `--check` stopping after the dry plan on the operation examples; the
    read-only fact examples filter their host list through the same guard and
    never connect an Alpine host. The operation examples apply for
    real after the dry plan, so review the plan before running them), the
    `tailscale` examples carry no family guard at all (their standalone
    `provision_tailscale.py` stages Tailscale's official Linux install script
    with `files.download` and runs it elevated under `sudo` only where the
    client is missing on Ubuntu and RedHat, then enables and starts systemd's
    `tailscaled` in a second deploy, while Alpine installs the `tailscale` and
    `tailscale-openrc` packages with `apk.packages` and starts the `tailscale`
    OpenRC service under `doas`; `--present False` reverses the packages,
    repository files, daemon and local state, and the examples read the
    inventory file named by `--inventory` (for example `inventory.json`),
    assume Tailscale is present, only import utility functions from the helper
    and undo their own changes — except `tailscale_ensure_authenticated.py`,
    whose tailnet enrollment is irreversible — with `--check` stopping after the
    dry plan. Authenticating a node is deliberately not provisioned — that stays
    the `tailscale_ensure_authenticated.py` example's own job with its
    `TAILSCALE_AUTH_KEY`), the
    [`systemd_networkd` examples](examples/modules/systemd_networkd.md) on
    `is_supported` / `runs_networkd` (Ubuntu only, from `SUPPORTED_FAMILIES =
    ("Ubuntu",)` in their standalone `provision_systemd_networkd.py`: Ubuntu's
    `systemd` package ships `networkctl`, so both `--present True` and
    `--present False` are explicit no-ops that contact no host, while Alpine's
    OpenRC image has no `networkctl` and Enterprise Linux renders networking with
    NetworkManager and ships the separate daemon stopped; the read-only fact
    scripts filter their host list through `is_supported` and the operation
    scripts carry `when=runs_networkd`, taken from the same tuple, so every
    non-Ubuntu host is skipped with a visible reason. The examples read the
    inventory file named by `--inventory` (for example `inventory.json`,
    validated up front with `validate_inventory`), assume `networkctl` is present,
    only import utility functions from the helper and undo their own changes —
    removing the `.network` and `.link` units they wrote (the `.link` unit also
    shows the no-reload kind), deleting the temporary dummy link `rndummy0` that
    the link-state example creates to exercise both `up=True` and `up=False`,
    plus the daemon state — with `--check` stopping after the dry plan (the
    link-state `--check` reports an absent dummy instead of planning when the
    link does not exist yet);
    `systemd_networkd_reconfigure_links.py` is deliberately stateless and leaves
    no persistent change to undo, and `systemd_networkd_reload.py` restores the
    daemon state it changed), the
    [`systemd_journald` examples](examples/modules/systemd_journald.md) on
    `is_supported` (Ubuntu and RedHat, from `SUPPORTED_FAMILIES`: their
    standalone `provision_systemd_journald.py --inventory inventory.json
    --present True` is an explicit no-op because systemd-journald ships in the
    baseline `systemd` package on both families, and `--present False` leaves
    that package installed; the OpenRC `alpine` host has no systemd-journald, so
    it is skipped and never connected. The examples read the inventory file named
    by `--inventory`, validate it up front, assume systemd-journald is present and
    only import utility functions from the helper; the operation examples support
    `--check` to stop after the dry plan while the read-only facts script has no
    such switch. The `config` example writes the default drop-in twice and a
    custom-named drop-in with `restarted=False`; the `config` and `persistent`
    enable examples snapshot pre-existing drop-in state (and `/var/log/journal`
    for `persistent`) before applying and restore it in a cleanup pass --
    restoring pre-existing content and metadata, removing only what the example
    itself created, and never deleting pre-existing journals. The `vacuum`
    example exercises size, time and file-count limits, while
    `persistent_disable` (`enabled=False`, which deletes `/var/log/journal`),
    `vacuum`, `rotate` and `flush` are irreversible maintenance actions), the
    [`systemd` examples](examples/modules/systemd.md) on `is_supported` (Ubuntu
    and RedHat, from `SUPPORTED_FAMILIES`: their standalone
    `provision_systemd.py --inventory inventory.json --present True` is an
    explicit no-op because Ubuntu and RedHat ship systemd as the baseline init
    system, and `--present False` leaves that init system installed; the OpenRC
    `alpine` host has no systemd, so it is skipped by `is_supported` in the
    operation deploys and filtered out of the fact scripts' host list, and never
    connected). The examples read the inventory file named by `--inventory`,
    validate it up front, assume systemd is present and only import utility
    functions from the helper; the operation examples support `--check` to stop
    after the dry plan while the read-only fact scripts have no such switch. The
    three facts without a dedicated read-only script — `SystemdServiceState`,
    `SystemdServiceEnabled` and `SystemdNeedDaemonReload` — are gathered directly
    by the service and daemon-reload examples, and the scripts exercise the
    scope and option flags identified in the coverage audit. Each
    operation example undoes its own changes in a `finally` cleanup deploy —
    `service` stops and disables the unit it started and enabled and restores
    the snapshotted global all-users enablement, `preset` restores the unit's
    and the recorded global units' snapshotted enable/disable state with
    `systemd.service(running=None)` (and `global_scope=True` for the global
    units), `dropin`, `tmpfiles`, `sysusers` and `timer` remove their `/etc`
    config again (`dropin` also removes its all-users drop-in, `tmpfiles` also
    deletes the `/run/myapp` directory it created, `sysusers` the `myapp` user
    and group, and `timer` both its system timer file and its all-users
    timer), and `mask` unmasks its web server and scoped dummy units again —
    while `daemon_reload` and `reset_failed` leave no file or service residue of
    their own, `reset_failed` being an irreversible maintenance action, and the
    `server` examples on the
    [server page](examples/modules/server.md) carry no family guard at all
    (their standalone `provision_server.py --inventory inventory.json --present
    True` installs the supporting software the examples assume — the family's
    own owner of `lsb_release`, its French locale data and its `curl`, `kmod`,
    the web server itself (`httpd` on RedHat, `nginx` on Ubuntu and Alpine) and
    the mount-example storage, and records the delta in a per-host marker so
    `--present False` reverses only what provisioning added — while every script picks its escalator, init
    system and distro-spelled names (package, kernel module, daemon and unit,
    filesystem type, locale, login shell) from the static `host.family`);
    every example reads its inventory via `--inventory`, supports `--check` for
    the dry plan where it applies, and undoes its own host changes in a `finally`
    cleanup deploy, so every host in the inventory is contacted by every script
    and no slot logs a skipped line. The
    [`composition` demonstrations](examples/core/composition.md)
    (which take their manager, escalator and init system from the static
    `host.family` — `dnf`/`apt`/`apk`, `sudo` versus `doas`, `systemd.service`
    versus `openrc.service` — so all three families do real work in every
    scenario and the guard that remains is a stable `is_supported` predicate
    over those families), the
    [`privilege` demonstrations](examples/core/privilege.md)
    (built on the standalone `provision_privilege.py --inventory inventory.json
    --present True` bracket, which installs sudo on the Alpine hosts whose image
    omits the binary — the login-user passwordless rule every single-flag demo
    elevates under is cloud-init's own, present on all three families, while
    the chained demo's middle `sudo` runs as root and gets the stock root
    grant back from a `sudoers.d` drop-in on Alpine — doas and its grant on
    Ubuntu, and the password-carrying `reemote_su_demo` account everywhere, with
    `--present False` removing exactly that again — the sudo one running on
    every family, the doas one guarded on `supports_doas`
    because no Enterprise Linux repository carries the package, the su one
    elevating to that account on every family and contrasting `su` with
    `sudo -u` under a non-root `sudo_user`, and `privilege_combined.py`
    chaining `sudo` around `su` and adding `doas` as the outermost link where a
    doas exists — each attaching its `privilege` section, a plain-text password
    for sudo, su and the combined chain and only a run-as user for doas, to the
    loaded entries it elevates on) and
    the [`action` examples](examples/core/actions.md) (which run on every family:
    the POSIX ones carry no guard at all, and the family-specific ones pick the
    tool each host has — sudo or doas, dnf, apt or apk — instead of filtering
    the host list) follow the same convention — so running one opens
    real asyncssh connections: first read-only for the `dry=True` plan,
    then executing the apply phase. Edit the inventory (or keep only the
    dry run) to point at your own machines before executing them. The
    pytest suite never touches the network: it injects the test
    framework's `SimulatedHost` via `run`'s `host_factory`.

    The one exception is
    [`composed_family_tag_roles`](examples/core/composition.md#family-and-tag-roles-from-inventory-data),
    which does the same injection — it runs entirely in memory against
    `SimulatedHost`, so it opens no connection and needs no real hosts. The
    [`environment_apt_proxy`](examples/core/environment.md#installing-a-package-through-a-proxy)
    demonstration does too, for the same reason: its point is the rendered
    command text, which the in-memory path produces unchanged. Its directory
    also holds
    [`environment_family_env`](examples/core/environment.md#setting-one-environment-for-every-familys-package-manager),
    a real-transport demonstration that hands one environment to every
    family's package manager over SSH. Every
    [`wave` demonstration](examples/core/waves.md) used to run in
    memory the same way; they now drive the real inventory hosts over SSH
    like the rest of the corpus — each installs its own demo packages
    (`nginx` or `jq`) with the family's own manager, escalator and init
    system, a cleanup deploy in a `finally` undoes every change it made, and
    the directory's `provision_waves.py` brackets the sweep as a read-only
    preflight and residue check (`--present True` before the examples,
    `--present False` after; the examples need no supporting software).

    The [`action_in_deploy_guard`](examples/core/actions.md#the-in-deploy-guard)
    example also opens no connection, though it uses the default factory and a
    real-looking inventory: the in-deploy guard fires during prepare, before
    any fact is gathered, so it runs offline and treats the
    `ActionInDeployError` as the expected outcome. An inventory with no host at
    all falls back to one throwaway entry, because the guard aborts before the
    host is ever reached. The
    [`action_wait_for_connection`](examples/core/actions.md#waiting-for-connections-after-a-reboot)
    example reads no inventory at all: waiting for a reboot would take down a
    shared demo host, so it stands in a `Host` subclass whose `connect` loses a
    fixed number of tries and then succeeds, and the fatal
    `ConnectionTimeoutError` it also shows comes from a stand-in that never
    returns. Both are in `tests/core/test_examples.py`'s offline roster.

    The [`docker_files`](examples/core/connectors.md) connector
    demonstration also needs no SSH host, but it is *not* in-memory: it
    keeps its own inline inventory of local containers instead of reading
    the shared `inventory.json`, and starts a real local container, so it
    needs a `docker` (or `podman`) CLI
    with a reachable daemon on the control machine, and each run commits a
    new image (the dry run included). The
    [`uv_packages_venv`](examples/modules/uv.md#managing-one-virtualenv-in-a-single-wave-run)
    script is an SSH example rather than a container one: it reads
    `--inventory`, drives its `uv.packages(venv=...)` demo through `run_waves`,
    and skips the dry pass, because planning the scoped `Packages` read before
    `uv.venv` has applied would fail on the venv that no earlier step has
    created yet.

Each real-host script also owns its *error reporting*, because the library is
CLI-free and only raises: `main` catches the typed errors a run can produce —
[`HostConnectionError`][reemote.hosts.HostConnectionError] for a host that
cannot be reached, [`PrivilegeError`][reemote.hosts.PrivilegeError] for a
rejected elevation, [`CommandError`][reemote.hosts.CommandError] for a command
that exits non-zero — including its
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] subclass when the
command is not installed on the host — plus
[`OperationError`][reemote.core.OperationError] when an operation's
prerequisites are not met (the timezone example on a non-systemd host),
[`WaitTimeoutError`][reemote.commands.WaitTimeoutError]
in the polling example and [`InventoryError`][reemote.hosts.InventoryError]
(together with Python's own `OSError`/`json.JSONDecodeError` for the file
itself) in every JSON-inventory SSH example — they all read their inventory from
a JSON file — prints the
message on stderr and exits non-zero. The
message already names the host and, for a failed command, the credential-free
command text and its stderr, so a failing run reports the reason instead of a
Python traceback.

The [action](actions.md) examples follow the same contract with one difference:
a bespoke command's own non-zero exit is **data in the
[`Result`][reemote.actions.Result]**, not a raised `CommandError` — only
library-level failures (`HostConnectionError`, `PrivilegeError`,
`ConnectionTimeoutError`) raise. The in-deploy guard example catches
[`ActionInDeployError`][reemote.actions.ActionInDeployError] as its *expected*
outcome and exits zero, and the connection-wait example likewise treats the
[`ConnectionTimeoutError`][reemote.actions.ConnectionTimeoutError] of a host that
never comes back as its expected demonstration — on a stand-in, since that
script contacts no real host at all.

--->