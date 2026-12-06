# Module examples: quadlet

Scripts under `examples/modules/quadlet/` cover the five facts and five operations of the
[`quadlet`](../../modules/quadlet.md) module. Every example reads the shared
`inventory.json` in the current working directory and validates it before any host
is materialized. Fact examples gather over the real transport, close every
connection in `finally`, and print the structured result in inventory order.
Operation examples build a branch-free `deploy` generator, print a dry-run plan,
then apply it and print the log.

The suite is scoped to the families that boot systemd. Quadlet *is* a systemd
generator: the source directory is `/etc/containers/systemd`, a write chains a
`daemon-reload`, the generated units are reconciled with `systemctl`, and the
rootless half needs a `loginctl enable-linger` that an OpenRC host has no
equivalent of. Every mutating example therefore guards on `is_systemd_host`
(`host.family` in `Ubuntu` or `RedHat`) — `quadlet_unit.py`, `quadlet_service.py`,
`quadlet_directory.py` and `quadlet_prune.py` through `when=`, and
`quadlet_quadlet_generated_units.py` and `quadlet_user_linger_enabled.py` by
filtering the host list, since `gather_fact` takes no guard — so the Alpine hosts
are reported as skipped instead of failing with `systemctl: not found` or
`loginctl: not found`. `provision_quadlet.py` and `deprovision_quadlet.py` scope
themselves to the same families, so no `admin` account is created on a host that
cannot linger it. The three read-only facts carry no guard: `QuadletGeneratorPath`,
`QuadletUnits` and `QuadletLint` answer `None`, `{}` and `[]` on a host with
neither generator nor source directory, which is the useful fleet answer
anywhere. The other host-side requirement is Podman 5.6.0 or newer with the
Quadlet generator installed — `quadlet_validate.py` fails with "no Quadlet
generator found" where it is missing, and the service example needs `podman` to
run the unit it starts. The file- and daemon-writing operations need root for the
rootful directory (`/etc/containers/systemd`), so those requests are flagged
`sudo=True`; pass `user_mode=True` (and a `~/.config/containers/systemd` path) for
rootless units. **Host prerequisite:** the two scripts that
operate on a named rootless principal — `quadlet_directory.py` (writes
`/home/admin/.config/containers/systemd`) and `quadlet_user_linger_enabled.py`
(asks `loginctl show-user admin`) — first await `provision_quadlet` from the
sibling `provision_quadlet.py`, which creates the `admin` user with its home and
enables its linger, so the directory has a parent and owner and the linger query
addresses a real account; the directory example then attaches
`privilege={"sudo_user": "admin"}` and flags its request `sudo=True`, so the driver
runs the `mkdir`/`chown` as `sudo -u admin` into that user's home. The
pytest suite never runs them against the network.

## Generator support

`QuadletGeneratorPath` locates the Quadlet systemd generator binary, or `None`
when the host has no Quadlet support.

::: quadlet_quadlet_generator_path
    options:
      members: []

## Source units

`QuadletUnits` lists the Quadlet source files in a generator directory as a
`{name: {type, mtime}}` mapping.

::: quadlet_quadlet_units
    options:
      members: []

## Generated units

`QuadletGeneratedUnits` reports the load/active/boot state of the systemd units
generated from the Quadlet sources. The gather runs on the systemd families only
(`is_systemd_host`).

::: quadlet_quadlet_generated_units
    options:
      members: []

## Linting

`QuadletLint` runs the generator in a throwaway output directory and collects its
dry-run diagnostics. An absent generator reports nothing, so the example needs no
family guard.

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
`when=is_systemd_host`.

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
systemd is reloaded.

::: quadlet_validate
    options:
      members: []

## Managing a generated service

[`quadlet.service`][reemote.modules.quadlet.quadlet.service] derives the
generated systemd unit name from a source name (`web.container` → `web.service`,
`db.pod` → `db-pod.service`) and issues only the differing `systemctl` verbs.
Both of the script's requests carry `when=is_systemd_host`, so an OpenRC Alpine
host plans a skip rather than a `systemctl` call.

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
