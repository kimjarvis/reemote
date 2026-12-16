# Module examples: snap

Scripts under `examples/modules/snap/` — one per fact and one per operation
of the [`snap`](../../modules/snap.md) module, for the `Ubuntu` and `RedHat`
families. See the [Examples overview](../../examples.md) for the shared
"connects for real" warning and the error-reporting contract every script
follows.

The provisioning helper (`provision_snap.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact
demonstration. It is run separately from the examples with a required
inventory file (`--inventory`, `-i`, help "inventory file", no default) and a
boolean desired state (`--present`, `-p`): `--present True` (also `-p=True`)
provisions snapd on the RedHat hosts, and `--present False` (also `-p=False`)
removes only the packages, units and markers this helper installed plus the
`/snap` symlink on marked hosts when it is a link — a host that already
carried `snapd` keeps its existing package, unit state and symlink, and a host
that already carried `epel-release` keeps that package. The scripts below assume
snapd is already present on their hosts and do not provision it themselves;
they only import utility functions such as `inventory_parser()` and
`SUPPORTED_FAMILIES` from the helper, and each example undoes its own changes.

The supported families are `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`, and
the recommended installation method differs by family:

* **Ubuntu** — primary and default for Canonical's snap ecosystem, and the
  demo Ubuntu hosts ship `snapd`, its service and its socket in the base
  image. A minimal image that lacks it takes the vendor command
  `sudo apt update && sudo apt install snapd` (then log out and back in, or
  reboot, so `/snap/bin` joins `PATH`, and confirm with `snap version`). The
  helper deliberately has no Ubuntu entry, so `--present False` never purges
  base-image software it did not install.
* **RedHat** — supported through EPEL, where `snapd` is packaged rather than
  in the base repositories, which makes snap situational on Enterprise Linux
  compared with native `dnf`/`rpm` packages or OCI/Podman containers.
  A `DnfPackages` preflight detects missing packages (`epel-release` counts as
  present when any installed package name starts with `epel-release`, covering
  AlmaLinux 10's `epel-release-almalinux-altarch`; `snapd` must be installed
  by name). For each missing package `--present True` writes its marker file
  (`/var/lib/reemote-snap-epel` or `/var/lib/reemote-snap-snapd`) through
  `files.install` immediately before installing the package with an idempotent
  `dnf.packages` request — `epel-release` before `snapd` — so a failed marker
  write prevents the install while an interrupted install stays owned for
  teardown. After the deploy it runs one elevated `Shell` action
  (`systemctl enable --now snapd snapd.socket` and a guarded
  `ln -s /var/lib/snapd/snap /snap`, the two things the RPM leaves to the
  operator) only on hosts where the helper installed `snapd`; a host that
  already carried `snapd` keeps its existing unit state and symlink.
  `--present False` preflights both marker files with the `File` fact: only a
  host with the snapd marker gets `systemd.service` stop/disable requests for
  `snapd.socket` and `snapd`, the `dnf.packages` removal of `snapd` and its
  marker, and the guarded removal of the `/snap` symlink when it is a link; only
  a host with the EPEL marker gets `epel-release` and its marker removed.
  A host that already carried `snapd` keeps its existing package, unit state and
  symlink, and a host that already carried `epel-release` keeps that package;
  both directions are idempotent.
* **Alpine** — not supported at all: `snapd` requires systemd and glibc while
  Alpine uses OpenRC and musl. The Alpine hosts are never contacted or
  provisioned, and the examples' `is_ubuntu_or_redhat` guard skips them. The
  module deliberately drops the baseline's `requires_command` gating, so a
  bare `snap` fact read on a host without the client answers an empty value
  rather than raising — `SnapPackage` reads `None`, `SnapPackages` reads `[]`
  and `SnapOptions` reads `{}` — while an elevated `snap` operation that runs
  the client fails with `command not found`.

The read-only fact-gathering examples (`snap_snap_package.py` reading
`SnapPackage` for `snapd`, `lxd` and `hello-world` — on Ubuntu `snapd` is an
installed snap reporting its identity, while on RedHat the EPEL `snapd` is
RPM-managed so `snap info snapd` reports `None`; `lxd` is a conditionally
installed snap and `hello-world` an absent one; `snap_snap_packages.py`
reading the whole `SnapPackages` name list; and `snap_snap_options.py` reading
`SnapOptions` for the per-snap `lxd` namespace, the `snapd` namespace — Ubuntu's
installed `snapd` snap with no configuration and the RedHat RPM-managed client
also reading `{}` — and snapd's global `system` namespace, exercising the
access-denied escalation retry) are not rendered here — they read a single
fact, and the facts themselves are documented on the
[`snap` module page](../../modules/snap.md). They assume the supporting
software is provisioned (run `provision_snap.py --inventory inventory.json
--present True` first), read the inventory file named by `--inventory` (for
example `--inventory inventory.json`, validated up front with
`validate_inventory`), guard the gather to the `Ubuntu` and `RedHat` families
with `is_ubuntu_or_redhat` (the `Alpine` hosts are never contacted), make no
host changes and have no `--check` switch or cleanup.

## Installing, re-channeling, removing and classic-installing snaps

The `snap.package` operation: it installs, removes (`present=False`) or
re-channels snaps by name, reading the
[`SnapPackage`][reemote.modules.snap.snap.SnapPackage] fact once per requested
name — `None` reads as not installed (`present=True` installs it,
`present=False` on an absent name is a no-op), while an installed snap tracked
on a different `channel` yields a `snap refresh --channel=` switch (snap has
no separate `switch` verb) and one already on the requested channel is a
no-op, so re-running converges. `channel` defaults to `latest/stable` and
`classic=True` adds snap's `--classic` confinement flag to installs only. The
baseline's `requires_command` gating on `snap` is deliberately dropped,
matching the fact. The script assumes snapd is already provisioned (run
`provision_snap.py --inventory inventory.json --present True` first) and reads
its targets from the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`).
It walks every direction of the operation on small store snaps:
`hello-world` is installed on its default `latest/stable` channel, the install
request is repeated (a guaranteed no-op in the apply phase through the fresh
per-step fact cache), switched to `latest/edge` with a `refresh --channel=`
request that is repeated, and removed with that removal repeated; `micro` is
installed with `classic=True` and then removed. The install-then-remove pairs
make the example self-restoring on hosts that did not already carry either
snap: a pre-existing `hello-world` is still switched to `latest/edge` and
removed, and a pre-existing `micro` is removed, because the example does not
snapshot those two snaps. Because installing a snap can pull a base snap
(`bare`, `core`, `core18`, `core20`, `core22`, `core24`, `core26`) that
`snap remove` leaves behind, `main()` snapshots the installed names with
`SnapPackages` before the deploy, and a cleanup deploy in a `finally` removes
the example snaps plus any base snap the example introduced while leaving
pre-existing base snaps alone and prints the cleanup log — a cleanup failure
does not mask a main failure and exits non-zero after a successful run.
Installing, refreshing and removing snaps write system state, so every request
is flagged `sudo=True` and carries `when=is_ubuntu_or_redhat`, so on the
Alpine hosts neither the commands nor the fact behind them run and plan and
log render `[skipped: when guard is_ubuntu_or_redhat]`. `--check` stops after
the dry plan without changing any host or running cleanup.

::: snap_package
    options:
      members: []

## Configuring snap options and snapd's system namespace

The `snap.options` operation: it reads
[`SnapOptions`][reemote.modules.snap.snap.SnapOptions] for each requested
namespace and emits `snap set -s` only when a value is missing or different.
String storage keeps JSON-looking values such as `true`, `false`, and `null`
unchanged. Bare `key=value` entries apply to every requested namespace, while
`snap:key=value` scopes an entry to one snap. The virtual `system` namespace
configures snapd itself, including its proxy settings, and needs no package
install; fact reads use `snap get -d` and retry snapd's access-denied response
with the host-selected escalation tool, so an already-configured host
converges. Configuration writes are elevated. The script assumes snapd is
already provisioned (run `provision_snap.py --inventory inventory.json
--present True` first) and reads its targets from the inventory file named by
`--inventory` (for example `--inventory inventory.json`, validated up front
with `validate_inventory`). Its deploy yields two requests and repeats both:
the `lxd` request uses bare `daemon.user.group=lxd`, while the proxy request
names two namespaces (`packages=(SNAP, "system")`) and scopes both assignments
with the `system:` prefix, so only snapd's namespace receives them; the
repeated requests are no-ops during apply because the first write is visible
through the next step's fresh fact cache. The two are guarded differently:
`system` is snapd's own namespace, so the proxy request carries only
`is_ubuntu_or_redhat`, while the `lxd` request also carries `has_lxd` —
`snap set -s lxd …` on a host with snapd but no `lxd` snap answers
`error: snap "lxd" not found`. `has_lxd` reads a `SnapPackage` presence
snapshot that `main()` gathers control-side before either deploy runs, so a
host without the snap renders `[skipped: when guard has_lxd]` instead of
failing the row. `main()` snapshots each host's `SnapOptions` for the `system`
and `lxd` namespaces before either deploy runs, and the example is
self-restoring: a cleanup deploy in a `finally` writes those captured values
back — a pre-existing value is restored verbatim, while a key that was absent
before the run is written with the empty value, snapd's unset form, rendered
`snap set -s system 'proxy.http=' 'proxy.https='` — restoring snapd's system
proxy first and then the `lxd` option with the same presence guard. Restoring
rather than blindly clearing matters because `system` is snapd-wide: a
placeholder URL left in place makes every later store transaction on the host
fail with `proxyconnect tcp: … no such host` — including the directory's own
next row and the `uv` and `ruff` provisioners, which install a snap — and a
host that already configured `daemon.user.group` keeps its value. The
placeholder is therefore an RFC 2606 reserved name (`snap-proxy.invalid`) rather
than one that could be mistaken for a live proxy, and the cleanup request
converges on the restored values. The cleanup deploy's log is printed. A
cleanup failure does not mask a main failure and exits non-zero after a
successful run. `--check` stops after the dry plan without changing any host or
running cleanup.

::: snap_options
    options:
      members: []
