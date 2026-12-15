# Examples

<!---

Runnable showcase scripts living in `examples/` — *usage* demonstrations
through the public API only, never part of the library. The tree is split in
three: `examples/modules/<namespace>/` holds one script per fact or operation
of a library module (currently `apk`, `apt`, `buildx`, `caddy`, `cargo`, `crowdsec`, `dnf`, `docker_compose_v2`, `fail2ban`, `files`, `firewalld`,
`flatpak`, `fluent_bit`, `gem`, `git`, `go`, `gpg`, `hardware`, `incus`, `iptables`, `logrotate`, `lxc`, `lxd`, `mysql`, `netplan`, `nftables`, `npm`,
`openrc`, `pip`, `pnpm`, `podman`, `postgresql`, `quadlet`, `ruff`, `rustup`, `selinux`,
`server`, `snap`, `step_ca`, `sysctl`, `sysctl_d`, `systemd`, `systemd_journald`, `tailscale`, `ufw`, `uv`, `wireguard`, `zabbix` and `zfs`), plus the cross-module `dnf_put_get`
health-check scenario under `files/`,
`examples/actions/` holds [action](actions.md) demonstrations (bespoke shell,
staged scripts, connection waits), and
`examples/demonstrations/<topic>/` holds scenario scripts — `composition/`,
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
| `examples/modules/tailscale/` | [Module examples: tailscale](examples/modules/tailscale.md) |
| `examples/modules/ufw/` | [Module examples: ufw](examples/modules/ufw.md) |
| `examples/modules/uv/` | [Module examples: uv](examples/modules/uv.md) |
| `examples/modules/wireguard/` | [Module examples: WireGuard](examples/modules/wireguard.md) |
| `examples/modules/zabbix/` | [Module examples: zabbix](examples/modules/zabbix.md) |
| `examples/modules/zfs/` | [Module examples: zfs](examples/modules/zfs.md) |
| `examples/actions/` | [Action examples](examples/actions.md) |
| `examples/demonstrations/privilege/` | [Privilege demonstrations](examples/demonstrations/privilege.md) |
| `examples/demonstrations/composition/` | [Composing deploys](examples/demonstrations/composition.md) |
| `examples/demonstrations/connectors/` | [Connector demonstrations](examples/demonstrations/connectors.md) |
| `examples/demonstrations/environment/` | [Task environments](examples/demonstrations/environment.md) |
| `examples/demonstrations/waves/` | [Wave demonstrations](examples/demonstrations/waves.md) |

!!! warning "The operation examples connect for real"

    Every script on these pages uses the *default* `Host.from_inventory`
    factory and an inventory of real machines. Most read from the shared
    `inventory.json` in the current working directory (each script parses it
    and validates it up front with `validate_inventory`); the
    [`systemd_journald` examples](examples/modules/systemd_journald.md) carry an
    inline inventory instead. The default guard for the shared-inventory scripts
    is `is_redhat` (`host.family == "RedHat"`), keeping every
    gather and request on the two RedHat hosts (`web1`, `web2`) and
    skipping hosts in other families with a visible reason. The
    [`files`](examples/modules/files.md) module carries no guard at all: apart
    from its cross-module
    `dnf_put_get` scenario (which keeps its `is_redhat` guard), every
    gather and request there is family-neutral, and the elevated ones
    spread the host family's escalation tool (`sudo` on Ubuntu and RedHat,
    passwordless `doas` on Alpine, which ships no sudo) — so those scripts
    touch all four hosts, and plan and log show a real command or a
    "no change" in every lockstep slot instead of a skipped line. The
    [`sysctl`](examples/modules/sysctl.md) examples carry no family guard at all
    for the same reason — `sysctl` is a universal Linux interface (`procps`/`procps-ng`
    on Ubuntu and RedHat, BusyBox's own `sysctl` applet on Alpine): the three fact
    gathers (`Sysctl`, `SysctlFile`, `SysctlFiles`) run unguarded on every host, and
    the two operation examples (`sysctl.setting`, `sysctl.conf`) apply everywhere with
    the family's escalator (`sudo=not doas, doas=doas`). The
    [`sysctl_d`](examples/modules/sysctl_d.md) examples carry no family guard either:
    its three fact gathers and its four operation examples (`setting`, `file`,
    `reload`, `prune`) run on every family, since the whole-system reload that follows
    a removal — the only thing that used to exclude Alpine, because BusyBox's `sysctl`
    applet has no `sysctl --system` — is now probed per host and rendered as a
    `sysctl -p` walk of the same precedence where the applet is BusyBox's. Each of the
    two directories ships a teardown (`deprovision_sysctl.py`,
    `deprovision_sysctl_d.py`) that removes what the examples wrote and replays the
    host's own configuration. The
    [`apk` examples](examples/modules/apk.md) and the
    [`openrc` examples](examples/modules/openrc.md) guard on `is_alpine`
    instead (the single `alpine` host; `apk_repository.py` pins its community
    line to the release each Alpine host's own `ApkRepositories` snapshot
    names and takes that line back before it exits, rather than writing the
    CDN's `latest-stable` alias — an alias in a fixed-release host's file makes
    apk prefer a newer candidate for a shared package name, one requiring a
    soname no configured repository provides, and the failure surfaces hundreds
    of scripts later in some other directory's `apk add` — and the directory's
    `deprovision_apk.py` strips any leftover alias line a versioned line
    already covers), the
    [`apt` examples](examples/modules/apt.md) on `is_ubuntu` (the single
    `ubuntu` host), the
    [`netplan` examples](examples/modules/netplan.md) on `is_netplan_host`
    (Ubuntu and RedHat: netplan is Ubuntu's own network configuration generator
    and Enterprise Linux carries it as an EPEL RPM, so each script first awaits a
    `provision_netplan.py` helper that installs the `netplan.io` deb on Ubuntu and
    the EPEL `netplan` RPM on RedHat behind a leading `epel-release` request, and
    no Alpine host is contacted because the `apk` indexes answer `No matching
    packages found` for `netplan`; the
    facts elevate themselves because its files are `0600` root-owned, and the
    write/apply pair is exercised
    offline because applying network changes can sever the SSH session running
    the deploy), the
    [`wireguard` examples](examples/modules/wireguard.md) on `is_systemd_host`
    (Ubuntu and RedHat, whose wg-quick unit is managed by systemd), the
    [`flatpak` examples](examples/modules/flatpak.md) and the
    [`snap` examples](examples/modules/snap.md) on `is_ubuntu_or_redhat`
    (Ubuntu and RedHat: the flatpak helper installs the family's own `flatpak`
    package — the deb through `apt.packages`, the CentOS Stream 9 AppStream RPM
    through `dnf.packages` — and adds the `flathub` remote on both, while the
    snap helper installs and enables the EPEL `snapd` RPM on the RedHat hosts
    because Ubuntu ships snapd, so the `alpine` host is skipped), the
    [`crowdsec` examples](examples/modules/crowdsec.md) on `is_ubuntu_or_redhat`
    too (no distribution in the demo inventory carries a `crowdsec` package, so
    their shared helper adds the vendor's packagecloud repository — the deb
    through `apt.sources_file`, whose URL `signed_by` installs the armored key as
    the keyring the file references, and the RPM through `dnf.repo`, whose
    baseurl is the `rpm_any` tree because CrowdSec publishes no EL10 directory —
    installs the engine, then enables and starts the unit in a second deploy,
    and knows no Alpine entry, where CrowdSec ships only in `testing`, so the
    `alpine` host is skipped), the
    `pip` examples carry no family guard at all (their
    provisioning helper installs the family's own `ensurepip` wheel package —
    `python3-venv`, `python3-pip-wheel` or `python3` — and creates the example
    venv on every host, so the deploy runs on all three families), the `npm`
    examples on `is_ubuntu_or_redhat` (their provisioning helper puts `npm` on
    the PATH of each of those three hosts — the `nodejs` deb through
    `apt.packages` on Ubuntu, the `nodejs`/`npm` RPM pair through `dnf.packages`
    on `web1` and `web2` — and knows no Alpine entry,
    so the `alpine` host is skipped), the `pnpm` examples use the same guard
    (their shared helper first provisions Node.js and npm, installs pnpm
    globally through `npm.packages`, drops an `/usr/sbin/pnpm` wrapper on the
    hosts whose sudo `secure_path` cannot see npm's global bin directory, points
    pnpm's global bin directory at a `PATH` entry the login user owns, and stages
    the `/opt/demo-pnpm-app` project its `package.json` describes, so the
    `alpine` host is skipped; its `deprovision_pnpm.py` teardown reads
    `Which("npm")` before the two steps that ride the client, since
    `npm.packages` shells `npm ls -g` — a host that never received npm, because
    the release gate excludes 22.04 from provisioning or a bring-up failed, then
    converges as a no-op instead of aborting the teardown at exit 127), the
    [`mysql` examples](examples/modules/mysql.md) on `is_mysql_host` (Ubuntu and
    RedHat: their provisioning helper installs the distro `mysql-server`
    package and brings the daemon up — `mysql` on Ubuntu, `mysqld` on RedHat —
    then ensures the `shop` fixture schema, so the `alpine` host is skipped), the
    [`lxd` examples](examples/modules/lxd.md) on `is_supported` (Ubuntu and
    RedHat: their provisioning helper installs the same `lxd` snap on both —
    Enterprise Linux carries no `lxd` RPM, so the RedHat hosts get `snapd` from
    EPEL and the snap's `/usr/sbin` wrappers first — runs `lxd init --auto` and
    adds the login user to the `lxd` group, so the `alpine` host is skipped), the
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
    all (their provisioning helper installs the family's own Go toolchain
    package — `golang-go`, `golang` or `go` — on every host, so the deploy and
    the gather run on all three families),
    the `hardware` examples carry no family guard at
    all (four of the thirteen await a provisioning helper that installs the
    family's own `util-linux` and `procps`/`procps-ng` packages — `lscpu`,
    `lsblk`, `vmstat` and a `--show`-capable `swapon` are missing from Alpine's
    BusyBox image — so every gather runs on all three families),
    the `cargo` examples carry no family guard at
    all (their standalone `provision_cargo.py --inventory inventory.json --present True`
    installs the family's own cargo package — the `rustup` deb on Ubuntu
    24.04+, the plain `cargo` deb on older Ubuntu, the `cargo` RPM or the
    `cargo` apk — plus the C compiler `cargo install` links through, on every
    host, and `--present False` reverses it; the examples assume cargo is
    present, only import utility functions from the helper and undo their own
    changes, the deploy scripts carry `--check`, and the gather scripts stay
    read-only, so the deploy and the gather run on all three families),
    the `rustup` examples carry no family guard at
    all (their provisioning helper puts `rustup` in place on every host: the
    `rustup` deb on Ubuntu, the `rustup` apk — whose only binary is
    `rustup-init`, so it is symlinked into `/usr/local/bin/rustup` — on Alpine,
    and upstream's own static installer on Enterprise Linux, which carries no
    rustup RPM in any repository, so the deploy and the gather run on all three
    families),
    the `ruff` examples carry no family guard at all (their provisioning helper
    installs uv on every host exactly as the `uv` examples do, then Ruff through
    `uv tool install`, so the version and path facts and the lint, format and fix
    operations run against a real binary instead of exiting 127; the helper also
    seeds two demo trees under the login home — a clean `$HOME/src/reemote_demo.py`
    (so `ruff check` over `src` passes while `ruff format` has a real rewrite) and a
    fixable `$HOME/src_demo/fixable.py` (so `ruff fix` and `ruff_check_issues` carry
    real `F401`/`I001` findings) — because Ruff's default rules already flag the
    isort `I` group, and `ruff_config.py` needs neither tool — it
    writes only a TOML file through `files.install`),
    the `uv` examples carry no family guard at
    all (their provisioning helper downloads Astral's official standalone
    installer with `files.download`, runs it unprivileged into `~/.local/bin`,
    and links `uv`/`uvx` into `/usr/local/bin` where the non-login SSH PATH
    lacks that directory, so it provisions every host without a family-specific
    package manager; the module deliberately drops pyinfra's
    `requires_command` gating, so a host without uv exits 127 and raises
    `CommandNotFoundError` rather than answering an empty listing),
    the [`fail2ban` examples](examples/modules/fail2ban.md) guard on
    `is_ubuntu_or_redhat` (their shared helper installs the family's own fail2ban
    package — the `fail2ban` deb through `apt.packages`, and on RedHat the
    `fail2ban` and `fail2ban-firewalld` pair through `dnf.packages`, since EPEL is
    already enabled there while fail2ban's default banaction needs an `iptables`
    binary Enterprise Linux no longer ships — writes a `jail.d` fragment enabling
    the `sshd` jail, starts and enables the unit in a deploy of its own, and
    reloads only the hosts whose fragment it changed, so the `alpine` host is
    skipped; the operation examples apply real runtime bans and reloads after the
    dry plan, so review the plan before running them),
    the [`zfs` examples](examples/modules/zfs.md) on `is_supported` (Ubuntu and
    RedHat: their shared `provision_zfs.py` installs OpenZFS — the `zfs` RPM from
    the zfsonlinux `zfs-kmod` repository Enterprise Linux needs because no EL
    repo or EPEL carries one, or the `zfsutils-linux` deb — loads the `zfs` kernel
    module, and creates the loopback-backed `tank` pool the scripts address, so the
    `alpine` host is skipped: its demo kernel ships no ZFS module. The helper also
    probes each RedHat host before it installs, because the prebuilt `kmod-zfs`
    carries no `kernel-core` pin: where the running kernel does not provide the
    symbols that module needs, `drop_blocked` skips the host with the reason it
    gave and installs nothing on it — the two CentOS Stream 9 demo hosts are
    skipped this way. Its `deprovision_zfs.py` teardown releases the loopback
    device and its backing image *before* attempting `modprobe -r zfs`, because
    OpenZFS keeps a taskq reference after the last pool is destroyed and a fatal
    unload would strand 256 MiB of sweep state behind a benign refusal; a module
    the kernel kept is printed as `== Held (...) ==` on an otherwise clean exit.
    The operation
    examples apply for real after the dry plan and mutate datasets, snapshots or
    volumes, so review the plan before running them),
    the `podman` examples carry no family guard at all (their sibling
    `provision_podman_runtime.py` installs the family's own `podman` package —
    the deb, the RPM or the apk, with Alpine's sudo-less image escalating
    through passwordless `doas` — and seeds the two `/srv` demo contexts the
    build and compose examples document as pre-existing, so the deploys and
    gathers run on all three families; quadlets need Podman 5.6.0 or newer).
    The operation examples apply for
    real after the dry plan, so review the plan before running them), the
    `quadlet` examples on `is_systemd_host` (Ubuntu and RedHat: Quadlet *is* a
    systemd generator, so writing a unit chains a `systemctl daemon-reload`, the
    generated units are reconciled with `systemctl`, and the rootless principal
    needs a `loginctl enable-linger` that an OpenRC host has no equivalent of — the
    five deploy scripts guard their requests, the five fact scripts filter their
    host list, and the shared `provision_quadlet.py`/`deprovision_quadlet.py`
    helpers scope themselves to the same families, so the `alpine` host is skipped
    and no `admin` account is created on it. The read-only facts are guarded too:
    `QuadletGeneratorPath`, `QuadletUnits` and `QuadletLint` would otherwise answer
    `None`, `{}` or `[]` on a host that has no generator to run. The generator is not
    a systemd artifact either — the `podman` package carries it (Quadlet has been
    vendored upstream since the 4.4 release) and no demo host is handed over with it —
    so `provision_quadlet.py` also exposes `provision_generator`, which installs
    `podman` through each family's own package manager, and the five examples that act
    through the generator (`quadlet_validate.py`, `quadlet_unit.py`,
    `quadlet_service.py`, `quadlet_quadlet_generator_path.py` and
    `quadlet_quadlet_lint.py`) await it before their own deploy; the teardown reverses
    the account half and keeps the runtime, but clears the rootful sources the examples
    wrote, since with Podman installed a leftover `nginx.container` generates an
    `nginx.service` that shadows the distro nginx unit. Both generator dry-runs are
    elevated — `quadlet_quadlet_lint.py` gathers with `sudo=True` and
    `quadlet_validate.py` flags its gate `sudo=True` — because the generator also
    walks the `/run/containers/systemd` runtime root, whose parent is root-only on
    RedHat: an unprivileged read answers six
    `open /run/containers/systemd: permission denied` records on every RedHat host
    and none on Ubuntu, so a `strict` gate fails a tree that is actually clean
    (issue #117). The operation
    examples apply for real after the dry plan, so review the plan before running them), the
    `incus` examples carry no family guard at all (their shared
    `provision_incus.py` installs the `incus` daemon and the `incus-client` CLI
    for each family — the deb, the Copr `neelc/incus` RPM Enterprise Linux needs
    because no EL repository and no EPEL carries one (its repository file is
    written per EL major — `epel-9` for EL9, `rhel+epel-10` for EL10, since that
    is how the Copr names its chroots — and sets `skip_if_unavailable`, so a
    missing chroot cannot poison the host's other `dnf` transactions), or the apk
    pair with `incus-openrc` — starts the family's own unit in a second deploy,
    seeds a daemon the probe finds unseeded with `incus admin init --minimal`, and
    appends the login user to the admin group, so all three families run and no slot
    logs a skipped line. Their operation examples create or update pools, networks,
    profiles and instances for real after the dry plan, so review the plan before
    running them), and the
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
    RedHat: their shared `provision_lxc.py` installs the liblxc tools — the
    `lxc`/`lxc-templates` deb, or the EPEL RPM pair plus the `dnsmasq` that serves
    the bridge's DHCP — brings up the `lxcbr0` bridge the default container
    config names, and creates and starts the `web-01` the scripts operate on, so
    the `alpine` host is skipped: its demo kernel ships no `bridge` module for a
    container to start into. Within the two families a read-only
    `modprobe iptable_nat && modprobe xt_MASQUERADE` runs before any install, so
    an EL10 altarch kernel that cannot carry the bridge is set aside and printed
    as skipped rather than failing every step after it. Container operations
    apply for real after the dry pass, so review the plan before running them),
    the
    `docker_compose_v2` examples guard on `SUPPORTED_FAMILIES` —
    `Ubuntu` and `RedHat` (their sibling `provision_docker_compose_v2.py` installs the
    family's Docker engine and Compose plugin — the archive's `docker.io` and
    `docker-compose-v2` pair on Ubuntu, the vendor CE set on RedHat — enables the `docker`
    unit, and seeds the `/srv/app` compose project — `compose.yaml`, its
    `compose.prod.yaml` overlay and the `manage.py` stub — that the examples
    document as pre-existing; every other host is skipped with a visible
    reason). The helper is itself family-keyed: its RedHat arm writes the vendor CE stable
    channel with `dnf.repo` under the example's own
    repository id (not the vendor `docker-ce-stable`, which the docker role's
    downloaded repo file already declares — the article suite drives that role
    directly, its `provision_docker_compose_v2.py`/`deprovision_docker_compose_v2.py`
    pair installing and handing back the vendor set over both families, and the
    two designs coexist on one host without declaring the channel twice) plus
    the CE package set, gated behind
    a read-only `modprobe xt_addrtype` capability probe
    that sets aside an EL10 altarch kernel before any package is sent — which
    every consumer script now forwards through `drop_blocked` instead of
    failing on the missing binary — and whose
    teardown `deprovision_docker_compose_v2.py` mirrors table for table. The
    operation examples apply for real after the
    dry plan, so review the plan before running them), the
    `step_ca` examples carry no family guard except
    `step_ca_configure_service.py`, whose hardened unit is a systemd artifact and
    therefore guards on `is_systemd_host` (Ubuntu and RedHat, so the `alpine`
    host is skipped), and they self-provision through their shared
    `provision_step_ca.py`, which installs the pinned Smallstep release assets —
    the `step` CLI and the `step-ca` binary, digest-verified into `/usr/local/bin`
    through the module's own `install_binaries` operation — on every family,
    because the binaries are family-independent (the operation downloads with
    `curl`, which the stock Alpine image lacks, so the Alpine branch of the
    helper prepends one idempotent `apk` install of it); every example except the
    installation demo itself awaits it first, so that demo still shows the
    install as its subject. The service account, the CA directories and an
    initialized PKI are deliberately not provisioned — each is another
    example's own subject — and the CA password file stays out of band, so
    target only dedicated hosts and review the plan before initialization
    creates real CA key material, and the
    `buildx` examples also carry no family guard and do not provision Docker or
    Buildx: target only hosts where both are installed and usable by the inventory
    user. The operation examples apply for real after the dry plan, so review the
    plan before running them), and the
    `fluent_bit` examples guard their hosts with `is_fluent_bit_host` — the
    `Ubuntu` and `RedHat` families only, since no `apk` index carries the
    `fluent-bit` package and the vendor ships no Alpine build — and read the shared
    `inventory.json`: the `configure` and `service` examples await a
    `provision_fluent_bit.py` helper that installs the `fluent-bit` package —
    leading with `epel-release` on Enterprise Linux, where the base repositories
    carry none, and writing the vendor's codename-keyed APT repository on Ubuntu,
    whose archives carry no `fluent-bit` at all — so the dry-run validator and the
    service unit resolve against a real engine (the EPEL RPM's `/usr/bin/fluent-bit`
    on Enterprise Linux, the vendor deb's `/opt/fluent-bit/bin/fluent-bit` on
    Ubuntu) rather than a binary that is nowhere; the read-only fact examples
    filter their host list through the same guard and never connect an Alpine
    host. The operation examples apply for
    real after the dry plan, so review the plan before running them), the
    `tailscale` examples carry no family guard at all (their shared
    `provision_tailscale.py` installs the family's own `tailscale` package — on
    Ubuntu and RedHat from the vendor repository, whose apt suite is the Ubuntu
    release codename and whose RPM baseurl is the enterprise Linux major, both
    read from the `LinuxDistribution` fact, while Alpine takes it from the
    community repository — and enables and starts the daemon in a second
    deploy: `tailscaled` under systemd, the package-named `tailscale` script
    under Alpine's OpenRC and `doas`. Authenticating a node is deliberately not
    provisioned — that stays the `tailscale_ensure_authenticated.py` example's
    own job with its `TAILSCALE_AUTH_KEY`), and the
    `server` examples on the
    [server page](examples/modules/server.md) carry no family guard at all
    (their shared `provision_server.py` installs whatever each script reads or
    manages — the family's own owner of `lsb_release`, its French locale data
    and its `curl`, and the web server itself: `httpd` on RedHat, `nginx` on
    Ubuntu and Alpine — while every script picks its escalator, init system and
    distro-spelled names (package, kernel module, daemon and unit, filesystem
    type, locale, login shell) from the static `host.family`, so all four hosts
    are contacted by every script and no slot logs a skipped line). The
    [`composition` demonstrations](examples/demonstrations/composition.md)
    (which take their manager, escalator and init system from the static
    `host.family` — `dnf`/`apt`/`apk`, `sudo` versus `doas`, `systemd.service`
    versus `openrc.service` — so all three families do real work in every
    scenario and the guard that remains is a stable `is_supported` predicate
    over those families), the
    [`privilege` demonstrations](examples/demonstrations/privilege.md)
    (the sudo one running on every family, after its `provision_privilege.py`
    installs sudo on the Alpine hosts whose image omits the binary — the
    passwordless rule it elevates under is cloud-init's own, present on all three
    families — the doas one guarded on `supports_doas`
    because no Enterprise Linux repository carries the package, and the su one
    still RedHat-only because `su` authenticates the target account's own
    password — each attaching its `privilege` section, a plain-text password for
    sudo and su and only a run-as user for doas, to the loaded entries it
    elevates on) and
    the [`action` examples](examples/actions.md) (which run on every family:
    the POSIX ones carry no guard at all, and the family-specific ones pick the
    tool each host has — sudo or doas, dnf, apt or apk — instead of filtering
    the host list) follow the same convention — so running one opens
    real asyncssh connections: first read-only for the `dry=True` plan,
    then executing the apply phase. Edit the inventory (or keep only the
    dry run) to point at your own machines before executing them. The
    pytest suite never touches the network: it injects the test
    framework's `SimulatedHost` via `run`'s `host_factory`.

    The one exception is
    [`composed_family_tag_roles`](examples/demonstrations/composition.md#family-and-tag-roles-from-inventory-data),
    which does the same injection — it runs entirely in memory against
    `SimulatedHost`, so it opens no connection and needs no real hosts. The
    [`environment_apt_proxy`](examples/demonstrations/environment.md#installing-a-package-through-a-proxy)
    demonstration does too, for the same reason: its point is the rendered
    command text, which the in-memory path produces unchanged. Every
    [`wave` demonstration](examples/demonstrations/waves.md) runs entirely in
    memory as well — each injects `SimulatedHost` via `run_waves`'s
    `host_factory`, so its barriers are parked and answered without a
    connection.

    The [`action_in_deploy_guard`](examples/actions.md#the-in-deploy-guard)
    example also opens no connection, though it uses the default factory and a
    real-looking inventory: the in-deploy guard fires during prepare, before
    any fact is gathered, so it runs offline and treats the
    `ActionInDeployError` as the expected outcome. An inventory with no host at
    all falls back to one throwaway entry, because the guard aborts before the
    host is ever reached. The
    [`action_wait_for_connection`](examples/actions.md#waiting-for-connections-after-a-reboot)
    example reads no inventory at all: waiting for a reboot would take down a
    shared demo host, so it stands in a `Host` subclass whose `connect` loses a
    fixed number of tries and then succeeds, and the fatal
    `ConnectionTimeoutError` it also shows comes from a stand-in that never
    returns. Both are in `tests/test_examples.py`'s offline roster.

    The [`docker_files`](examples/demonstrations/connectors.md) connector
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