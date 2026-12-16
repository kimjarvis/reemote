# Module examples: caddy

Scripts under `examples/modules/caddy/` — one per fact and one per operation of
the [`caddy`](../../modules/caddy.md) module, plus an end-to-end Ubuntu
deployment script. See the [Examples overview](../../examples.md) for the shared
"connects for real" warning and the error-reporting contract every script
follows.

The provisioning helper (`provision_caddy.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions Caddy
and `--present False` (also `-p=False`) uninstalls it. The scripts below assume
Caddy is already present on their hosts and do not provision it themselves; they
only import utility functions such as `inventory_parser()` and
`privilege_kwargs()` and, for the deploy script, the shared Cloudsmith artifact
constants from the helper.

When provisioning, the helper installs the `caddy` binary on the three supported
families (`SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")`), mirroring the
vendors' documented install steps. Package-fact preflights run before deploying,
so the library's intentionally non-idempotent `update=True` index refresh is
passed only when Caddy is absent. On Ubuntu the helper gathers
`LinuxDistribution` first: releases 24.04 (noble) and newer install `caddy`
straight from the archive through `caddy.packages`, while older releases such as
22.04 (jammy), whose archives carry no `caddy`, first get Caddy's official
Cloudsmith repository through the `apt.key` + `apt.repo` pair and then install
through `caddy.packages`. On RedHat the deploy installs the EPEL `epel-release`
package with `dnf.packages` and then installs Caddy with `caddy.packages`,
because the package lives in EPEL rather than the base repositories; when the
preflight found EPEL absent it writes a host marker
(`/var/lib/reemote-caddy-epel`) so teardown can remove only the EPEL this
helper added. It then starts and enables `caddy.service` because the package
installs the unit without starting it. Alpine ships Caddy in its community
repository, so the helper installs the `caddy` apk through `apk.packages`
directly — `caddy.packages` rejects Alpine. Every request is fact-gated, uses
the family's escalation tool (`sudo` on Ubuntu and RedHat, `doas` on the
sudo-less Alpine image), and a converged host plans no change.

When deprovisioning (`--present False`), the helper stops and disables the
systemd `caddy` unit on Ubuntu and RedHat while the package still owns the unit
file, removes the `caddy` package through each family's package manager
(`caddy.packages(present=False)` on Ubuntu and RedHat, `apk.packages` on
Alpine), and on Ubuntu removes the Cloudsmith repository line and signing
keyring with fact-gated removals (a clean no-op on an archive-install host that
never had them). On RedHat it removes `epel-release` and the marker only when
the marker exists, leaving a pre-existing EPEL repository in place. The helper
is responsible only for the supporting software,
not for undoing every change made by the examples. Every example undoes its own
artifacts — generated Caddyfiles, staged validation files, package removals and
service state changes — through a cleanup deploy, and each dry-then-apply script
supports `--check` (`-c`) to stop after the dry plan without making any host
change.

Every example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`), validates it up front with `validate_inventory`,
and reports pre-flight errors with `ERROR: ...` on stderr. The fact examples
gather read-only state over SSH and close every connection. The operation
examples print a dry-run plan before the apply log.

The Caddy module drives the `caddy` executable, so every script assumes the
standalone `provision_caddy.py --inventory inventory.json --present True` has
run first. Ubuntu and RedHat allow passwordless `sudo`, while a stock Alpine
image ships only a passwordless `doas`, so the scripts spread the helper's
`privilege_kwargs(host.family)` on their elevated requests. The fact and
operation scripts that call `systemctl` — `caddy.service`, `CaddyServiceState`
and `CaddyServiceEnabled` — are systemd-bound: Alpine boots OpenRC, where
`systemctl` is absent, so those scripts filter to `host.family` in `Ubuntu` or
`RedHat` and print the skipped hosts with a visible reason instead of raising
`CommandNotFoundError: command not found ... systemctl`.

## Caddy version

The fact example for `CaddyVersion`: the script gathers the fact concurrently on
every inventory host and prints the installed version in inventory order (or
`None` when the executable is absent, which the fact treats as a normal absent
answer rather than an error). It is read-only and makes no host changes, so it
needs no cleanup. Ubuntu, RedHat and Alpine are all contacted.

::: caddy_version
    options:
      members: []

## Caddyfile contents and validated installation

The operation example for [`caddy.config`](../../modules/caddy.md): it exercises
every parameter of the operation. The default `/etc/caddy/Caddyfile` is
validated, installed with its default metadata and reloaded on the systemd
families; a custom path (`/etc/caddy/reemote-example.Caddyfile`) is installed
with an explicit `mode="0640"`, `user="root"`, `group="caddy"`, `validate=True`
and `reload=False`, and requested a second time to show convergence; a third
path is installed with `validate=False` and removed again with `present=False`
to cover the skip-validation and removal branches. After the apply phase the
script gathers the `CaddyConfig` fact for the default and custom paths. The
example snapshots each host's default Caddyfile content and metadata plus the
systemd service state before planning; a cleanup deploy in `finally` removes the
custom and unvalidated files, restores a pre-existing default Caddyfile byte for
byte with its captured metadata (or removes the default Caddyfile the example
installed when none existed before), and restores the captured service state on
systemd hosts. A cleanup failure never masks the apply failure, and a cleanup
failure after a successful run exits non-zero. `--check` stops after the dry
plan and never runs cleanup.

::: caddy_config
    options:
      members: []

## Configuration validation

The fact example for `CaddyConfigValidation`: it runs `caddy validate` and
returns the verdict plus warning and error lines. The script gathers the default
Caddyfile verdict through each family's escalation tool, then gathers a
non-existent path (`/etc/caddy/reemote-missing.Caddyfile`) to show the invalid
verdict shape, and prints both results as JSON in inventory order. It is
read-only and needs no cleanup.

::: caddy_config_validation
    options:
      members: []

## Package installation

The operation example for [`caddy.packages`](../../modules/caddy.md): the
operation dispatches on the distribution family (apt on Ubuntu, dnf on RedHat)
and raises `ValueError` on any other family, so the example is guarded to the
Ubuntu and RedHat hosts with `when=is_ubuntu_or_redhat` and reports the skipped
Alpine hosts. The deploy exercises every parameter: an idempotent install (a
no-op on a provisioned host), an install with `update=True` (refreshes the
package indexes), `latest=True` (upgrades only when the manager reports a newer
candidate), removal with `present=False`, a second removal that converges as a
no-op, and a reinstall so the package is present again at the end. Because
removing the package also removes the default Caddyfile and stops the unit, the
script snapshots the default Caddyfile content/metadata and systemd service
state before planning; a cleanup deploy in `finally` ensures the package is
installed, restores the Caddyfile (or its absence), and returns the service to
its captured running/enabled state.

::: caddy_packages
    options:
      members: []

## Service state

The fact example for `CaddyServiceState`: the Caddy-specific fact delegates to
the shared systemd active-state fact after normalizing the unit name. The script
filters to systemd hosts, reports the skipped Alpine hosts, gathers the active
state of `caddy.service` and prints each host's result as JSON in inventory
order. It is read-only and needs no cleanup.

::: caddy_service_state
    options:
      members: []

## Service boot-enabled state

The fact example for `CaddyServiceEnabled`: it reads whether `caddy.service` is
enabled at boot through the shared systemd fact. Like the state example it
filters to systemd hosts, reports the skipped Alpine hosts, gathers the fact and
prints each host's result as JSON in inventory order. It is read-only and needs
no cleanup.

::: caddy_service_enabled
    options:
      members: []

## Service reconciliation

The operation example for [`caddy.service`](../../modules/caddy.md): every
request is guarded by `when=is_systemd_host` so Alpine is planned as skipped.
The deploy exercises the operation's parameters: ensure running and enabled, a
repeat request that converges as a no-op, an explicit restart
(`restarted=True`), an explicit reload (`reloaded=True`), then stop and disable
(`running=False`, `enabled=False`) and a repeat that converges. The script
snapshots each systemd host's running and enabled state before planning; a
cleanup deploy in `finally` returns the service to that captured state. `--check`
stops after the dry plan and never runs cleanup.

::: caddy_service
    options:
      members: []

## Explicit validation

The operation example for [`caddy.validate`](../../modules/caddy.md): this
stateless operation always runs the validator and fails the apply phase on
invalid syntax. The deploy validates the live default Caddyfile with the
family's escalation tool and, to exercise the `path` parameter, installs a
staged Caddyfile under `/tmp` with `files.install`, validates it by path and
removes it with `files.file` in the same deploy. A cleanup deploy in `finally`
removes the staged file if a failure interrupted the apply. `--check` stops
after the dry plan and never mutates hosts.

::: caddy_validate
    options:
      members: []

## End-to-end Ubuntu deployment

The `deploy_caddy.py` script shows the full Ubuntu flow on the hosts selected
from `--inventory`: install the repository prerequisites (`debian-keyring`,
`debian-archive-keyring`, `apt-transport-https`, `curl`), add Caddy's
Cloudsmith signing key and APT repository (importing the key stream and
repository constants from `provision_caddy.py`), install Caddy with
`caddy.packages` (passing `update=True` only when the preflight snapshot found
Caddy absent, and likewise refreshing the prerequisite index only when
prerequisites were missing), write a validated Caddyfile with
`caddy.config(reload=True)` and reconcile `caddy.service`. Every request is
guarded to the Ubuntu family and other families are reported as skipped. The
script is self-restoring: before planning it snapshots the default Caddyfile
content/metadata, the service state, whether Caddy and the prerequisite packages
were installed, and whether the Cloudsmith key and repository already existed; a
cleanup deploy in `finally` restores the config and service, removes the
repository and keyring only when they were absent before, removes the
prerequisite packages the example installed, and leaves pre-existing packages,
repository, key and Caddy itself in place. `--check` stops after the dry plan
and never runs cleanup.

::: deploy_caddy
    options:
      members: []
