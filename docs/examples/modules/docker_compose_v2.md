# Module examples: docker_compose_v2

Scripts under `examples/modules/docker_compose_v2/` show the four facts and four
operations of the [`docker_compose_v2`](../../modules/docker_compose_v2.md)
module against real hosts. All three reemote families are supported — `Ubuntu`,
`RedHat` and `Alpine` — and every script picks its escalation tool from the
host's static family: `sudo` on Ubuntu and RedHat and passwordless `doas` on
Alpine. The module drives `docker compose` (v2) and deliberately installs
neither Docker nor the Compose CLI plugin, so the examples share one standalone
provisioning program.

`provision_docker_compose_v2.py` is the prerequisite and teardown program; it is
not rendered as an example. It takes a required `--inventory` / `-i` path (help
`inventory file`, no default) and a required `--present` / `-p` boolean (`True`
provisions, `False` uninstalls and restores):

```bash
uv run python examples/modules/docker_compose_v2/provision_docker_compose_v2.py --inventory inventory.json --present True
uv run python examples/modules/docker_compose_v2/provision_docker_compose_v2.py --inventory inventory.json --present False
```

`--present True` installs the Docker engine, the Compose v2 CLI plugin and the
Buildx plugin that `docker compose build` needs, per family — `docker.io`,
`docker-compose-v2` and `docker-buildx` with `apt.packages` on Ubuntu; the
vendor CE set (`docker-ce`, `docker-ce-cli`, `containerd.io`,
`docker-compose-plugin`, `docker-buildx-plugin`) over a `dnf.repo` channel on
RedHat; and `docker` plus `docker-cli-compose` and `docker-cli-buildx` with
`apk.packages` on Alpine — and starts and enables the Docker daemon with the
family's init system (`systemd.service` on Ubuntu and RedHat; on Alpine
`openrc.service` starts after a minimal `/etc/docker/daemon.json` disables
iptables and the bridge and selects the `vfs` storage driver, because the demo
Alpine kernels carry no overlay or netfilter modules, so the seeded services use
host networking). It also seeds the demo Compose project under `/srv/app` that
the examples document as pre-existing: `compose.yaml` with the `web`
(`python:3.12-alpine`, mounting `./manage.py`) and `worker` (`alpine:3.20`)
services, both host networked with healthchecks; the `compose.prod.yaml`
production overlay; the `compose.build.yaml` build overlay whose `builder`
service builds from `Dockerfile.demo`; and the `manage.py` migration stub. It
writes a demo file only where it is still absent, so an operator's own project
is never replaced. Before writing the Alpine config it snapshots any
pre-existing `/etc/docker/daemon.json`, and it records whether `/var/lib/docker`
and `/srv/app` already existed. `--present False` takes the demo project down
while its files still exist, removes only the seeded files (and `/srv/app` only
when the helper created it and it is left empty), reverses the packages,
repository file and daemon, restores a pre-existing Alpine daemon config (or
removes the helper-written one), removes `/var/lib/docker` only when it did not
exist before provisioning, and resets failed unit state. Every operation request
is fact-gated, with snapshot files written once per provisioning cycle and
removed on deprovision, so a second run in either direction is a no-op, and
hosts of any other family are skipped with a visible reason.

The example scripts assume Docker and Compose v2 are already present: they never
provision or uninstall the supporting software, and only import utility
functions such as `inventory_parser` and `privilege_kwargs` from the helper.
Each reads the inventory file named by `--inventory` (for example
`inventory.json`), validates it up front with `validate_inventory`, and prints
results in inventory order. Fact examples gather over real SSH connections,
close every host in `finally`, and make no host changes. Operation examples
build a branch-free `deploy` generator, plan a dry run first and then apply it,
take `--check` to stop after the plan, and undo their own changes in a `finally`
restore pass: bringing the demo project down with its volumes and removing the
locally built `app-builder` image plus any pulled demo base images that were
absent before the example ran. A cleanup failure does not mask the apply error
and exits non-zero only when the apply succeeded. The pytest suite never runs
these scripts against the network.

Compose file names are read relative to `project_directory`, not to the
directory the SSH command starts in. `files=("compose.yaml",
"compose.prod.yaml")` beside `project_directory="/srv/app"` reaches
`/srv/app/compose.yaml`, because Compose itself resolves `-f` against the
invoking process's working directory -- the login home on a target. Passing the
bare names without that rebasing opened `/home/supervisor/compose.yaml` instead,
which is what issue #121's cluster D recorded and it failed on every Ubuntu
host, not only the one the abort named.

## Projects

[`ComposeProjects`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeProjects]
returns known projects, including stopped projects. The example gathers the
default listing and a second listing with a custom `compose_command` prefix.

::: docker_compose_v2_projects
    options:
      members: []

## Project services

[`ComposeProjectServices`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeProjectServices]
returns the raw service rows for one project. The example gathers the discovered
project files and an explicit base-plus-production-plus-build overlay set with a
custom `compose_command`.

::: docker_compose_v2_project_services
    options:
      members: []

## Rendered configuration

[`ComposeRenderedConfig`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeRenderedConfig]
returns resolved YAML text after interpolation and overlay merging. The example
renders the discovered project files and the base plus production overlay set
with a custom `compose_command`.

::: docker_compose_v2_rendered_config
    options:
      members: []

## Compose version

[`ComposeVersion`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeVersion]
returns the installed Compose CLI version. The example queries the default
command and a custom `compose_command` prefix.

::: docker_compose_v2_version
    options:
      members: []

## Stack lifecycle

[`docker_compose_v2.compose`][reemote.modules.docker_compose_v2.docker_compose_v2.compose]
always invokes Compose; the CLI decides which services, if any, need changing.
The example covers the full lifecycle: an up over all three overlays with
`pull="missing"`, `build=True`, `force_recreate=True` and orphan removal; two
redeploys of the base plus production overlays with `pull="never"` and
`remove_orphans=False`, then `pull="always"` and `remove_orphans=True`; a down
with `present=False` and `remove_volumes=True`; and a repeated down with a
custom `compose_command` showing idempotent removal.

::: docker_compose_v2_compose
    options:
      members: []

## Pull and build

[`docker_compose_v2.pull_or_build`][reemote.modules.docker_compose_v2.docker_compose_v2.pull_or_build]
always pulls first and builds second, unless either action is disabled. The
example runs a pull-only request over the base plus production overlays, a
build-only request over all three overlays (building the `builder` service from
`Dockerfile.demo`), and a combined pull-and-build request with a custom
`compose_command`.

::: docker_compose_v2_pull_or_build
    options:
      members: []

## One-off service commands

[`docker_compose_v2.service_exec`][reemote.modules.docker_compose_v2.docker_compose_v2.service_exec]
always runs a command in a disposable Compose service container. The example
runs an explicit argv migration command with `workdir` and container `env_vars`,
a `sh -c` string command with `user`, `workdir`, `no_deps=False` and a custom
`compose_command`, and a minimal discovered-project request using the remaining
defaults.

::: docker_compose_v2_service_exec
    options:
      members: []

## Readiness waits

[`docker_compose_v2.up_check`][reemote.modules.docker_compose_v2.docker_compose_v2.up_check]
always polls during apply until selected services are running and healthy. The
example deploys the base plus production stack, waits for the named `web` and
`worker` services with `require_healthy=True` and custom `timeout`/`interval`,
then waits for all reported services with `require_healthy=False` over all
three overlays with a custom `compose_command`.

::: docker_compose_v2_up_check
    options:
      members: []
