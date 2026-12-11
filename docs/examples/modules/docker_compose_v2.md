# Module examples: docker_compose_v2

Scripts under `examples/modules/docker_compose_v2/` cover the four facts and four
operations of the [`docker_compose_v2`](../../modules/docker_compose_v2.md) module.
Every example reads the shared `inventory.json` in the current working directory
and validates it before any host is materialized, then filters it to the
`Ubuntu` and `RedHat` (Docker) hosts this suite supports; with no matching host
the example prints a notice and exits 0 rather than failing. Fact examples
gather over real SSH connections, close every host in `finally`, and print
results in inventory order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

These examples provision their own prerequisites: each one awaits
`provision_docker_compose_v2`, which installs the family's Docker engine and
Compose plugin — the Ubuntu archive pair, or the vendor CE set over its own dnf
channel on RedHat — and seeds the demo project under `/srv/app` only where its
files are still absent, so an operator's own project there is never replaced.
Every RedHat entry first answers the provisioner's read-only capability probe,
and a host whose kernel fails it is named with a skip line — through
`drop_blocked` — and then left alone, so no example reaches the missing binary.
The article suite's role-based
`provision_docker_compose_v2.py` installs the vendor CE set instead; the two
designs coexist.
The helper is keyed by family: `Ubuntu` takes the archive pair, `RedHat` lays
down the vendor's CE stable channel with `dnf.repo` -- under this example's own
repository id rather than the vendor's `docker-ce-stable`, which the docker
role's downloaded repo file already declares on a host that ran its demo -- and
installs the CE package set, but only after that host answers a read-only
`modprobe xt_addrtype` capability probe, the netfilter module dockerd needs to
program its NAT rules and no package installs (the EL10 altarch kernel gap the
[docker role example](../../roles/docker.md) gates on the same way). Its
`deprovision_docker_compose_v2` twin reverses the same table, repo file included.
`Alpine` has no entry in either table: its Docker needs `doas` and an OpenRC
unit, and neither demo Alpine kernel can load a module until it reboots. Every
example filters its inventory to `Ubuntu` and `RedHat`, so both arms run.
Elevated examples use `sudo=True`; remove it for rootless Docker. The pytest
suite never runs them against the network.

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
returns known projects, including stopped projects.

::: docker_compose_v2_projects
    options:
      members: []

## Project services

[`ComposeProjectServices`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeProjectServices]
returns the raw service rows for one project.

::: docker_compose_v2_project_services
    options:
      members: []

## Rendered configuration

[`ComposeRenderedConfig`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeRenderedConfig]
returns resolved YAML text after interpolation and overlay merging.

::: docker_compose_v2_rendered_config
    options:
      members: []

## Compose version

[`ComposeVersion`][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeVersion]
returns the installed Compose CLI version.

::: docker_compose_v2_version
    options:
      members: []

## Stack lifecycle

[`docker_compose_v2.compose`][reemote.modules.docker_compose_v2.docker_compose_v2.compose]
always invokes Compose; the CLI decides which services, if any, need changing.

::: docker_compose_v2_compose
    options:
      members: []

## Pull and build

[`docker_compose_v2.pull_or_build`][reemote.modules.docker_compose_v2.docker_compose_v2.pull_or_build]
always pulls first and builds second, unless either action is disabled.

::: docker_compose_v2_pull_or_build
    options:
      members: []

## One-off service commands

[`docker_compose_v2.service_exec`][reemote.modules.docker_compose_v2.docker_compose_v2.service_exec]
always runs a command in a disposable Compose service container.

::: docker_compose_v2_service_exec
    options:
      members: []

## Readiness waits

[`docker_compose_v2.up_check`][reemote.modules.docker_compose_v2.docker_compose_v2.up_check]
always polls during apply until selected services are running and healthy.

::: docker_compose_v2_up_check
    options:
      members: []
