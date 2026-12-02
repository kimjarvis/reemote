# Module examples: docker_compose

Scripts under `examples/modules/docker_compose/` cover the four facts and four
operations of the [`docker_compose`](../../modules/docker_compose.md) module.
Fact examples gather over real SSH connections, close every host in `finally`,
and print results in inventory order. Operation examples build a branch-free
`deploy` generator, print a dry-run plan, then apply it and print the log.

These examples do not install or provision Docker Compose. Target only hosts
where Compose is installed, the compose files already exist under `/srv/app`,
and the inventory user can access the Docker daemon. Elevated examples use
`sudo=True`; remove it for rootless Docker. The pytest suite never runs them
against the network.

## Projects

[`ComposeProjects`][reemote.modules.docker_compose.docker_compose.ComposeProjects]
returns known projects, including stopped projects.

::: docker_compose_projects
    options:
      members: []

## Project services

[`ComposeProjectServices`][reemote.modules.docker_compose.docker_compose.ComposeProjectServices]
returns the raw service rows for one project.

::: docker_compose_project_services
    options:
      members: []

## Rendered configuration

[`ComposeRenderedConfig`][reemote.modules.docker_compose.docker_compose.ComposeRenderedConfig]
returns resolved YAML text after interpolation and overlay merging.

::: docker_compose_rendered_config
    options:
      members: []

## Compose version

[`ComposeVersion`][reemote.modules.docker_compose.docker_compose.ComposeVersion]
returns the installed Compose CLI version.

::: docker_compose_version
    options:
      members: []

## Stack lifecycle

[`docker_compose.compose`][reemote.modules.docker_compose.docker_compose.compose]
always invokes Compose; the CLI decides which services, if any, need changing.

::: docker_compose_compose
    options:
      members: []

## Pull and build

[`docker_compose.pull_or_build`][reemote.modules.docker_compose.docker_compose.pull_or_build]
always pulls first and builds second, unless either action is disabled.

::: docker_compose_pull_or_build
    options:
      members: []

## One-off service commands

[`docker_compose.service_exec`][reemote.modules.docker_compose.docker_compose.service_exec]
always runs a command in a disposable Compose service container.

::: docker_compose_service_exec
    options:
      members: []

## Readiness waits

[`docker_compose.up_check`][reemote.modules.docker_compose.docker_compose.up_check]
always polls during apply until selected services are running and healthy.

::: docker_compose_up_check
    options:
      members: []
