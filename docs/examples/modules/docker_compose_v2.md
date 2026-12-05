# Module examples: docker_compose_v2

Scripts under `examples/modules/docker_compose_v2/` cover the four facts and four
operations of the [`docker_compose_v2`](../../modules/docker_compose_v2.md) module.
Every example reads the shared `inventory.json` in the current working directory
and validates it before any host is materialized, then filters it to the
`Ubuntu` (Docker) hosts this suite supports; with no matching host the example
prints a notice and exits 0 rather than failing. Fact examples gather over real
SSH connections, close every host in `finally`, and print results in inventory
order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

These examples do not install or provision Docker Compose. Target only hosts
where Compose is installed, the compose files already exist under `/srv/app`,
and the inventory user can access the Docker daemon. Elevated examples use
`sudo=True`; remove it for rootless Docker. The pytest suite never runs them
against the network.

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
