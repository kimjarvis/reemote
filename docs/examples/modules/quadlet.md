# Module examples: quadlet

Scripts under `examples/modules/quadlet/` cover the five facts and five
operations of the [`quadlet`](../../modules/quadlet.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_quadlet.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions Podman,
the Quadlet generator it carries, and the rootless `admin` principal, while
`--present False` (also `-p=False`) reverses that installation (removing the
account, the package and Podman's runtime storage). The scripts below assume the
supporting software is already present on their hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()`,
`privilege_kwargs()`, `run_as_kwargs()`, `is_systemd_entry()` and the read-only
`gather_generator_paths()` from the helper. Each host-changing example
(`quadlet_unit.py`, `quadlet_service.py`, `quadlet_directory.py` and
`quadlet_prune.py`) undoes its own artifacts — the unit files and directories it
writes, the service it starts, the container and image it creates — in its own
`finally` cleanup pass; the fact scripts are read-only and `quadlet_validate.py`
is stateless.

`--present True` installs the family's own `podman` package through its package
manager (`apt.packages` on Ubuntu, `dnf.packages` on RedHat, both elevated and
idempotent on the installed-packages fact), creates `admin` with its home
through `server.user` (`shell="/bin/bash"`, `create_home=True`), enables its
lingering with an elevated `loginctl enable-linger admin`, and then reads
`QuadletGeneratorPath` back and reports the located generator per host (and any
host whose installed podman carries none). The generator is not a separate
package: it ships inside `podman` from the 4.4 release. Recommended installation
per supported family is therefore `sudo apt update && sudo apt install -y
podman` on Ubuntu — checking `podman --version` first, because older LTS
repositories can ship Podman before 4.4 (Ubuntu 22.04 pools 3.4.4, which
installs cleanly and carries no generator at all) — and `sudo dnf install -y
podman` on RedHat (RHEL 9.1+ and RHEL 10, where it is Red Hat's recommended way
to run Podman containers under systemd). `--present False` disables lingering
while the account still exists, deletes `admin` with `remove_home=True` (taking
its home and any rootless units with it), runs each family's package removal
(`apt.packages` with `present=False, purge=True` on Ubuntu, `dnf.packages` with
`present=False` on RedHat), and cleans Podman's runtime storage
(`/var/lib/containers`), which package removal leaves behind. Both directions are
idempotent. Teardown deletes Podman state on the host: it does not restore a
pre-existing Podman installation or pre-existing containers and images.

The supported families are `Ubuntu` and `RedHat` (`SUPPORTED_FAMILIES`);
`Alpine` is not supported because it boots OpenRC rather than systemd, and
Quadlet *is* a systemd generator: the source directory is
`/etc/containers/systemd`, a write chains a `daemon-reload`, the generated units
are reconciled with `systemctl`, and the rootless half needs a `loginctl
enable-linger` an OpenRC host has no equivalent of. Both the provisioning
helper and every example scope themselves to the two systemd families, so an
Alpine slot reports a skip line rather than `systemctl: not found`,
`loginctl: not found`, or an empty listing for a generator that host will never
run. On Alpine, manage Podman container startup with OpenRC service scripts in
`/etc/init.d` (`podman-openrc` / `rc-update`) instead.

The five deploy scripts — `quadlet_unit.py`, `quadlet_service.py`,
`quadlet_directory.py`, `quadlet_prune.py` and `quadlet_validate.py` — guard
their requests (`quadlet_unit.py`, `quadlet_directory.py` and `quadlet_prune.py`
with `when=is_systemd_host`; `quadlet_service.py` and `quadlet_validate.py` with
a generator-aware predicate that also includes `is_systemd_host`), and the five
fact scripts — `quadlet_quadlet_generated_units.py`,
`quadlet_user_linger_enabled.py`, `quadlet_quadlet_generator_path.py`,
`quadlet_quadlet_units.py` and `quadlet_quadlet_lint.py` — filter their host
list instead, since `gather_fact` takes no guard. The file- and daemon-writing
operations need root for the rootful directory (`/etc/containers/systemd`), so
those requests are flagged with the family's escalator (`sudo=True` on Ubuntu
and RedHat); pass `user_mode=True` (and a `~/.config/containers/systemd` path)
for rootless units. The generator-dependent scripts — the
`quadlet_quadlet_lint.py` fact and the `quadlet_service.py` and
`quadlet_validate.py` deploys — additionally gate on the `{host: path}` mapping
read back by `gather_generator_paths()`, so one distribution that pools a
pre-4.4 Podman is reported as skipped instead of answering a vacuous empty lint
or aborting the row for the hosts that carry a generator.

## Generator support

`QuadletGeneratorPath` locates the Quadlet systemd generator binary, or `None`
when the host has no Quadlet support. The gather runs on the systemd families
only (`is_systemd_host`), assumes Podman is already provisioned (run
`provision_quadlet.py --inventory inventory.json --present True` first), and
reports the located path as a real answer rather than `None` everywhere — while
a host whose distribution ships a pre-4.4 Podman honestly answers `None`.

::: quadlet_quadlet_generator_path
    options:
      members: []

## Source units

`QuadletUnits` lists the Quadlet source files in a generator directory as a
`{name: {type, mtime}}` mapping; a missing directory reads as `{}`. The script
gathers twice — once with the fact's default rootful path
(`/etc/containers/systemd`) and once with the `admin` user's rootless path
(`/home/admin/.config/containers/systemd`) — exercising the default argument and
an explicit path. The gather runs on the systemd families only
(`is_systemd_host`), assumes the `admin` principal is already provisioned, and
installs nothing itself.

::: quadlet_quadlet_units
    options:
      members: []

## Generated units

`QuadletGeneratedUnits` reports the load/active/boot state of the systemd units
generated from the Quadlet sources. The script asks for a service, a
pod-generated service and a volume unit — `web.service`, `db-pod.service` and
`cache.volume` — so a name that was never generated comes back as a `not-found`
record. The gather runs on the systemd families only (`is_systemd_host`). It is
a plain `systemctl show`, so it installs nothing: on a host that has no such
source, the honest answer is a `not-found` record.

::: quadlet_quadlet_generated_units
    options:
      members: []

## Linting

`QuadletLint` runs the generator in a throwaway output directory and collects
its dry-run diagnostics. The gather runs on the systemd families only
(`is_systemd_host`), since an OpenRC host has no generator to dry-run. It also
reads the generator back with `gather_generator_paths()` before gathering and
filters its host list to systemd hosts that carry one, so a host whose
distribution pools a pre-4.4 Podman (Ubuntu 22.04's 3.4.4) is reported as
skipped rather than returning a vacuous empty list; on the hosts that do carry
a generator, an empty list means the sources generated cleanly. The gather is
flagged with the family's escalator (`sudo=True` on both supported families):
the generator also scans the `/run/containers/systemd` runtime root, whose parent
is root-only on the RedHat family, so an unprivileged run reports `open
/run/containers/systemd: permission denied` lines as if they were Quadlet
diagnostics (issue #117).

::: quadlet_quadlet_lint
    options:
      members: []

## Rootless lingering

`UserLingerEnabled` checks whether a user's systemd `--user` manager survives
logout, so a rootless Quadlet service keeps running. The script assumes the
`admin` account is already provisioned with its lingering enabled (run
`provision_quadlet.py --inventory inventory.json --present True` first), so the
check addresses a real user, and gathers on the systemd families only
(`is_systemd_host`), since `loginctl` does not exist on OpenRC. It queries both
`admin` (enabled) and `root` (normally disabled), exercising the true and false
answers; the check itself is unprivileged.

::: quadlet_user_linger_enabled
    options:
      members: []

## Writing a unit

[`quadlet.unit`][reemote.modules.quadlet.quadlet.unit] renders the desired
`[Section]`/`Key=Value` body, writes it only when it differs from what is on
disk, and chains a `daemon-reload` so the generator re-runs; a repeat deploy
converges to a no-op. The reload makes the request systemd-only, so it carries
`when=is_systemd_host`. The script exercises every branch: it installs
`nginx.container` with a repeated `Environment` key (rendering one
`Environment=` line per tuple entry), repeats the install as a no-op, updates
the content and repeats the update as a no-op, installs a second
`extra.container` with `daemon_reload=False` and repeats that install, removes
`extra.container` with `daemon_reload=False` and repeats the removal as a no-op,
then removes `nginx.container` with the default `daemon_reload=True` and repeats
that removal as a no-op. The `finally` cleanup removes both sources again so the
shared host is left as found. The unit never runs here, so nothing binds a
socket, but the source still names a mapping: `nginx.container` publishes
loopback `19080`, because `8080` is crowdsec's Local API port on every family
and `18080`/`18081` belong to the podman article, and `extra.container`
publishes `19082`. `--check` stops after printing the dry plan and makes no host
changes.

::: quadlet_unit
    options:
      members: []

## Managing the source directory

[`quadlet.directory`][reemote.modules.quadlet.quadlet.directory] ensures the
Quadlet source directory exists with the requested mode and ownership, and
removes it with `present=False`. `quadlet_directory.py` assumes the `admin`
principal is already provisioned and writes `admin`'s rootless
`/home/admin/.config/containers/systemd`; it runs the deploy elevated as
`sudo -u admin` (each inventory entry gets the family's run-as privilege section
paired with the request's `sudo=True`), and the operation reads the directory's
current state through the same escalated identity because `admin`'s home may
not be traversable by the login user (its mode is distro-dependent), so an
unprivileged probe can report the directory absent and a repeat would never
converge. The deploy exercises the create branch,
the repeat no-op, a mode change from `0755` to `0700` and its no-op repeat, a
change back to `0755`, removal with `present=False`, and a repeated removal
no-op; the `finally` cleanup removes the directory again if it was left behind.
The tree only has a reader under systemd's per-user manager, so the request is
guarded `when=is_systemd_host` like the rest of the suite. `--check` stops after
printing the dry plan and makes no host changes.

::: quadlet_directory
    options:
      members: []

## Validating before reload

[`quadlet.validate`][reemote.modules.quadlet.quadlet.validate] dry-runs the
generator against the sources so broken Quadlet syntax fails cleanly before
systemd is reloaded. The gate protects a `daemon-reload`, so the request is
guarded `when=is_systemd_host` like the rest of the suite, and it carries the
family's escalator (`sudo=True` on both supported families) for the same reason
the lint gather does: reading the root-only `/run/containers` runtime root as
the login user would make a `strict` gate fail a tree that is actually clean
(issue #117). The script exercises both branches — `strict=True` followed by
`strict=False` — and is stateless, so it needs no cleanup pass. It reads the
generator back with `gather_generator_paths()` before the deploy and gates the
requests on that mapping as well as on the family, so a podman old enough to
lack the generator (Ubuntu 22.04's 3.4.4) is planned as skipped instead of
refusing the row; an `OperationError` (no generator installed) is caught by
`main` and aborts the run with a single `ERROR:` line and exit status 1,
though `can_lint` already plans such hosts as skipped. `--check` stops after printing the dry plan and
makes no host changes.

::: quadlet_validate
    options:
      members: []

## Managing a generated service

[`quadlet.service`][reemote.modules.quadlet.quadlet.service] derives the
generated systemd unit name from a source name (`web.container` → `web.service`,
`db.pod` → `db-pod.service`) and issues only the differing `systemctl` verbs.
The deploy exercises the lifecycle end to end: it installs `web.container`,
starts it, repeats the start as a no-op, restarts it, stops it with
`enabled=False` and repeats the stop as a no-op, then starts it again. The
`finally` cleanup stops the generated service, removes the `systemd-web`
container and the pulled `nginx:alpine` image, and removes the unit source
(whose `daemon-reload` retires the generated unit). Every deploy and cleanup
request carries a `when` guard for the systemd families and the hosts
`gather_generator_paths()` found a generator on, so an OpenRC Alpine host and an
Ubuntu 22.04 host whose podman 3.4.4 predates Quadlet both plan a skip — and
cleanup leaves their pre-existing state untouched — rather than failing the run.
The published port is loopback `19081`, distinct from the `19080`/`19082` of
`quadlet_unit.py` and the crowdsec/podman ports. `enabled` is left at `None` and
the source carries an `[Install]`/`WantedBy=multi-user.target` table instead,
because systemd treats a generator's output as transient and refuses
`systemctl enable` on it — `Failed to enable unit: Unit
/run/systemd/generator/web.service is transient or generated` — which is also
why `QuadletGeneratedUnits` answers `generated` for the boot state and
`enabled=False` emits no disable verb for it. Podman's Quadlet documentation is
explicit that enabling is unsupported and that the generator applies the
source's `[Install]` section during generation the way `systemctl enable` would.
`--check` stops after printing the dry plan and makes no host changes, including
no cleanup.

::: quadlet_service
    options:
      members: []

## Pruning stale units

[`quadlet.prune`][reemote.modules.quadlet.quadlet.prune] removes the source files
not named in `keep_units` in sorted order, then reloads the daemon once — a
`systemctl` call, hence the `when=is_systemd_host` guard. To keep the shared
host's own units safe, the script works in a dedicated isolated directory under
the rootful source root (`/etc/containers/systemd/reemote-prune-demo`) instead
of pruning `/etc/containers/systemd` itself. It creates that directory, seeds a
kept `keep.container` plus two stale sources of different suffix types
(`.container` and `.volume`), prunes with `daemon_reload=True` and repeats the
prune as a no-op, seeds one more stale `.network` source, prunes with
`daemon_reload=False` and repeats that prune as a no-op. The seeded sources are
never started, and the `finally` cleanup prunes the remaining seeded sources
with a `daemon-reload` before removing the dedicated directory. `--check` stops
after printing the dry plan and makes no host changes.

::: quadlet_prune
    options:
      members: []
