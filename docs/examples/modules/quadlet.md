# Module examples: quadlet

Scripts under `examples/modules/quadlet/` cover the five facts and five operations of the
[`quadlet`](../../modules/quadlet.md) module. Every example reads the shared
`inventory.json` in the current working directory and validates it before any host
is materialized. Fact examples gather over the real transport, close every
connection in `finally`, and print the structured result in inventory order.
Operation examples build a branch-free `deploy` generator, print a dry-run plan,
then apply it and print the log.

The suite is scoped to the families that boot systemd, and every example in the
directory says so. Quadlet *is* a systemd generator: the source directory is
`/etc/containers/systemd`, a write chains a `daemon-reload`, the generated units
are reconciled with `systemctl`, and the rootless half needs a
`loginctl enable-linger` that an OpenRC host has no equivalent of. `quadlet_unit.py`,
`quadlet_service.py`, `quadlet_directory.py`, `quadlet_prune.py` and
`quadlet_validate.py` therefore carry `when=is_systemd_host` (`host.family` in
`Ubuntu` or `RedHat`), and the five fact examples —
`quadlet_quadlet_generated_units.py`, `quadlet_user_linger_enabled.py`,
`quadlet_quadlet_generator_path.py`, `quadlet_quadlet_units.py` and
`quadlet_quadlet_lint.py` — filter their host list instead, since `gather_fact`
takes no guard. An Alpine slot thus reports a skip line rather than
`systemctl: not found`, `loginctl: not found`, or an empty listing for a
generator that host will never run. `provision_quadlet.py` and
`deprovision_quadlet.py` scope themselves to the same families, so no `admin`
account is created on a host that cannot linger it. The Quadlet generator is not part of
systemd either: the `podman` package carries it — Quadlet has been vendored upstream
since the 4.4 release — and no demo host is handed over with Podman installed. So the
helper installs it too, and the five generator-dependent examples run it first.
Without it `quadlet_validate.py` refuses the deploy with "no Quadlet generator found",
`QuadletGeneratorPath` answers `None` everywhere, `QuadletLint` returns an empty list
because there is nothing to complain, and the service example starts a unit that was
never generated. The
file- and daemon-writing operations need root for the
rootful directory (`/etc/containers/systemd`), so those requests are flagged
`sudo=True`; pass `user_mode=True` (and a `~/.config/containers/systemd` path) for
rootless units. **Host prerequisites:** the helper exposes two halves separately, so
each script provisions only what it drives. The five examples above that act through the
generator — `quadlet_validate.py`, `quadlet_unit.py`, `quadlet_service.py`,
`quadlet_quadlet_generator_path.py` and `quadlet_quadlet_lint.py` — await
`provision_generator`, which installs `podman` through each family's own package manager
(`apt.packages`/`dnf.packages`, elevated, one `run` per family, idempotent on the
installed-packages fact). The two scripts that operate on a named rootless principal —
`quadlet_directory.py` (writes
`/home/admin/.config/containers/systemd`) and `quadlet_user_linger_enabled.py`
(asks `loginctl show-user admin`) — await `provision_quadlet`, which creates the `admin` user with its home and
enables its linger, so the directory has a parent and owner and the linger query
addresses a real account; the directory example then attaches
`privilege={"sudo_user": "admin"}` and flags its request `sudo=True`, so the driver
runs the `mkdir`/`chown` as `sudo -u admin` into that user's home. The three examples
that touch only the source tree — `quadlet_quadlet_units.py`,
`quadlet_quadlet_generated_units.py` and `quadlet_prune.py` — never run the generator,
so they install nothing; on a host with no generated source the first two correctly
report an empty listing and `not-found` records. `deprovision_quadlet.py` reverses the
account half and deliberately keeps `podman`, which the `podman` and `buildx` example
suites share — but it does retire the two rootful sources the examples write
(`nginx.container` from `quadlet_unit.py`, `web.container` from `quadlet_service.py`),
one level past the file. Each source now goes in three fact-gated steps: stop and
disable the generated `.service` (`quadlet.service`, which skips the disable for a
generator unit that is not enableable), force-remove the `systemd-` container that unit
started (`podman.container` with `present=False`), and only then delete the source
(`quadlet.unit` with `present=False`), whose `daemon-reload` retires the generated unit
for good. Deleting the file alone was not enough — a `daemon-reload` unloads the
generator's output but never stops a running service, so the emitted `web.service`
stayed `active` with its container still publishing `8080:80` (issue #125 finding 22).
Keeping the sources would also be unsafe once the runtime is installed: a leftover
`nginx.container` generates an `nginx.service` that shadows the distro nginx package
unit the Ubuntu demo hosts carry. The rootless leftovers need no separate pass, since
removing the account takes its home and with it `~/.config/containers/systemd`. The
pytest suite never runs them against the network.

## Generator support

`QuadletGeneratorPath` locates the Quadlet systemd generator binary, or `None`
when the host has no Quadlet support. The gather runs on the systemd families only
(`is_systemd_host`), and the script awaits `provision_generator` first, so the fleet
read reports where a generator genuinely is rather than answering `None` everywhere.

::: quadlet_quadlet_generator_path
    options:
      members: []

## Source units

`QuadletUnits` lists the Quadlet source files in a generator directory as a
`{name: {type, mtime}}` mapping. The gather runs on the systemd families only
(`is_systemd_host`).

::: quadlet_quadlet_units
    options:
      members: []

## Generated units

`QuadletGeneratedUnits` reports the load/active/boot state of the systemd units
generated from the Quadlet sources. The gather runs on the systemd families only
(`is_systemd_host`). It is a plain `systemctl show`, so it installs nothing: on a host
that has no such source, the honest answer is a `not-found` record.

::: quadlet_quadlet_generated_units
    options:
      members: []

## Linting

`QuadletLint` runs the generator in a throwaway output directory and collects its
dry-run diagnostics. The gather runs on the systemd families only
(`is_systemd_host`), since an OpenRC host has no generator to dry-run. The script
installs the runtime through `provision_generator` first, so an empty list means the
sources generated cleanly rather than that no generator was found. The gather is
flagged `sudo=True`: the generator also scans the `/run/containers/systemd`
runtime root, whose parent is root-only on the RedHat family, so an unprivileged
run reports `open /run/containers/systemd: permission denied` lines as if they
were Quadlet diagnostics (issue #117).

::: quadlet_quadlet_lint
    options:
      members: []

## Rootless lingering

`UserLingerEnabled` checks whether a user's systemd `--user` manager survives
logout, so a rootless Quadlet service keeps running. The script provisions the
`admin` account and turns its linger on through `provision_quadlet` first, so the
check addresses a real user, and gathers on the systemd families only
(`is_systemd_host`), since `loginctl` does not exist on OpenRC.

::: quadlet_user_linger_enabled
    options:
      members: []

## Writing a unit

[`quadlet.unit`][reemote.modules.quadlet.quadlet.unit] renders the desired
`[Section]`/`Key=Value` body, writes it only when it differs from what is on
disk, and chains a `daemon-reload` so the generator re-runs; a repeat deploy
converges to a no-op. The reload makes the request systemd-only, so it carries
`when=is_systemd_host`. `provision_generator` installs Podman first, since a reload
with no generator writes a source file that nothing ever reads.

::: quadlet_unit
    options:
      members: []

## Managing the source directory

[`quadlet.directory`][reemote.modules.quadlet.quadlet.directory] ensures the
Quadlet source directory exists with the requested mode and ownership, and
removes it with `present=False`. `quadlet_directory.py` writes `admin`'s rootless
`~/.config/containers/systemd`, so it awaits `provision_quadlet` to create that
user and home first and runs the deploy elevated as `sudo -u admin` (the request
carries `sudo=True` alongside the `sudo_user` privilege section). The tree only
has a reader under systemd's per-user manager, so the request is guarded
`when=is_systemd_host` like the rest of the suite.

::: quadlet_directory
    options:
      members: []

## Validating before reload

[`quadlet.validate`][reemote.modules.quadlet.quadlet.validate] dry-runs the
generator against the sources so broken Quadlet syntax fails cleanly before
systemd is reloaded. The gate protects a `daemon-reload`, so the request is
guarded `when=is_systemd_host` like the rest of the suite, and it carries
`sudo=True` for the same reason the lint gather does: reading the root-only
`/run/containers` runtime root as the login user would make a `strict` gate fail
a tree that is actually clean (issue #117). The script awaits
`provision_generator` before the deploy, since the operation raises `OperationError`
when the host has no generator to dry-run; that error is caught and printed as a line.

::: quadlet_validate
    options:
      members: []

## Managing a generated service

[`quadlet.service`][reemote.modules.quadlet.quadlet.service] derives the
generated systemd unit name from a source name (`web.container` → `web.service`,
`db.pod` → `db-pod.service`) and issues only the differing `systemctl` verbs.
Both of the script's requests carry `when=is_systemd_host`, so an OpenRC Alpine
host plans a skip rather than a `systemctl` call. The unit it starts only exists once
the generator has run, so the script awaits `provision_generator` to install Podman
before the deploy.

::: quadlet_service
    options:
      members: []

## Pruning stale units

[`quadlet.prune`][reemote.modules.quadlet.quadlet.prune] removes the source files
not named in `keep_units` in sorted order, then reloads the daemon once — a
`systemctl` call, hence the `when=is_systemd_host` guard.

::: quadlet_prune
    options:
      members: []
