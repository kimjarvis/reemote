# Examples

<!---

Runnable showcase scripts living in `examples/` — *usage* demonstrations
through the public API only, never part of the library. The tree is split in
three: `examples/modules/<namespace>/` holds one script per fact or operation
of a library module (currently `pip`, `postgresql`, `quadlet`, `ruff`, `rustup`,
`step_ca`, `sysctl`, `sysctl_d`, `systemd_journald`, `systemd_networkd`, `tailscale`, `ufw` and `wireguard`),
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
| `examples/modules/quadlet/` | [Module examples: quadlet](examples/modules/quadlet.md) |
| `examples/modules/ruff/` | [Module examples: ruff](examples/modules/ruff.md) |
| `examples/modules/rustup/` | [Module examples: rustup](examples/modules/rustup.md) |
| `examples/modules/step_ca/` | [Module examples: step_ca](examples/modules/step_ca.md) |
| `examples/modules/sysctl/` | [Module examples: sysctl](examples/modules/sysctl.md) |
| `examples/modules/sysctl_d/` | [Module examples: sysctl_d](examples/modules/sysctl_d.md) |
| `examples/modules/systemd_journald/` | [Module examples: systemd_journald](examples/modules/systemd_journald.md) |
| `examples/modules/systemd_networkd/` | [Module examples: systemd_networkd](examples/modules/systemd_networkd.md) |
| `examples/modules/tailscale/` | [Module examples: tailscale](examples/modules/tailscale.md) |
| `examples/modules/ufw/` | [Module examples: ufw](examples/modules/ufw.md) |
| `examples/modules/wireguard/` | [Module examples: WireGuard](examples/modules/wireguard.md) |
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
    [`systemd_journald`](examples/modules/systemd_journald.md),
    [`sysctl_d`](examples/modules/sysctl_d.md) and the
    [action](examples/core/actions.md) demonstrations) take
    the inventory file named by `--inventory` (e.g. `inventory.json`) instead.
    The default guard for the shared-inventory scripts
    is `is_redhat` (`host.family == "RedHat"`), keeping every
    gather and request on the RedHat-family hosts and
    skipping hosts in other families with a visible reason. The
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
    `rustup` examples carry no family guard at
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
    the `quadlet` examples support the two systemd families — `Ubuntu` and
    `RedHat` — and rely on their standalone `provision_quadlet.py --inventory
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
    key material), the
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
    new image (the dry run included).

Each real-host script also owns its *error reporting*, because the library is
CLI-free and only raises: `main` catches the typed errors a run can produce —
[`HostConnectionError`][reemote.hosts.HostConnectionError] for a host that
cannot be reached, [`PrivilegeError`][reemote.hosts.PrivilegeError] for a
rejected elevation, [`CommandError`][reemote.hosts.CommandError] for a command
that exits non-zero — including its
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] subclass when the
command is not installed on the host — plus
[`OperationError`][reemote.core.OperationError] when an operation's
prerequisites are not met (a `server.timezone` request on a non-systemd host),
[`WaitTimeoutError`][reemote.commands.WaitTimeoutError]
in the `server` wait operations and [`InventoryError`][reemote.hosts.InventoryError]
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