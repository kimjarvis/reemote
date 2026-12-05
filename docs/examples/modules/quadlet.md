# Module examples: quadlet

Scripts under `examples/modules/quadlet/` cover the five facts and five operations of the
[`quadlet`](../../modules/quadlet.md) module. Every example reads the shared
`inventory.json` in the current working directory and validates it before any host
is materialized. Fact examples gather over the real transport, close every
connection in `finally`, and print the structured result in inventory order.
Operation examples build a branch-free `deploy` generator, print a dry-run plan,
then apply it and print the log.

These examples carry no family guard: target only hosts where Podman and the
Quadlet generator are installed and usable by the inventory user. The file- and
daemon-writing operations need root for the rootful directory
(`/etc/containers/systemd`), so those requests are flagged `sudo=True`; pass
`user_mode=True` (and a `~/.config/containers/systemd` path) for rootless units.
Quadlet needs Podman 5.6.0 or newer. **Host prerequisite:** the two scripts that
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
generated from the Quadlet sources.

::: quadlet_quadlet_generated_units
    options:
      members: []

## Linting

`QuadletLint` runs the generator in a throwaway output directory and collects its
dry-run diagnostics.

::: quadlet_quadlet_lint
    options:
      members: []

## Rootless lingering

`UserLingerEnabled` checks whether a user's systemd `--user` manager survives
logout, so a rootless Quadlet service keeps running. The script provisions the
`admin` account and turns its linger on through `provision_quadlet` first, so the
check addresses a real user.

::: quadlet_user_linger_enabled
    options:
      members: []

## Writing a unit

[`quadlet.unit`][reemote.modules.quadlet.quadlet.unit] renders the desired
`[Section]`/`Key=Value` body, writes it only when it differs from what is on
disk, and chains a `daemon-reload` so the generator re-runs; a repeat deploy
converges to a no-op.

::: quadlet_unit
    options:
      members: []

## Managing the source directory

[`quadlet.directory`][reemote.modules.quadlet.quadlet.directory] ensures the
Quadlet source directory exists with the requested mode and ownership, and
removes it with `present=False`. The example writes `admin`'s rootless
`~/.config/containers/systemd`, so it awaits `provision_quadlet` to create that
user and home first and runs the deploy elevated as `sudo -u admin` (the request
carries `sudo=True` alongside the `sudo_user` privilege section).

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

::: quadlet_service
    options:
      members: []

## Pruning stale units

[`quadlet.prune`][reemote.modules.quadlet.quadlet.prune] removes the source files
not named in `keep_units` in sorted order, then reloads the daemon once.

::: quadlet_prune
    options:
      members: []
