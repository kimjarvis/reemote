# docker_compose_v2 module

The `docker_compose_v2` module reads Docker Compose project inventory and manages
Compose stacks, image pulls/builds, one-off service commands and readiness waits.
It requires Docker Compose v2; legacy Compose v1 does not support the JSON and
lifecycle command grammar used here. It complements the general Docker
connector and the `podman` module; it does not
install Docker or author systemd units. Stage compose and environment files with
the [`files`](files.md) module first.

## Facts

::: reemote.modules.docker_compose_v2.docker_compose_v2
    options:
      show_root_heading: false
      members:
        - ComposeProjects
        - ComposeProjectServices
        - ComposeRenderedConfig
        - ComposeVersion

`ComposeProjects` returns raw rows from `docker compose ls --all --format json`,
including stopped projects. `ComposeProjectServices` returns raw `ps` rows for a
project, including service names, state and health. Both preserve fields added by
future Compose releases and accept either output shape Compose has shipped for
`--format json` (the JSON array `ls` emits, and the newline-delimited JSON rows
`ps` emits since Compose 2.40); empty or malformed output still reads as an
empty list.

`ComposeRenderedConfig` returns the resolved YAML text produced by interpolation
and overlay merging, or `None` for empty output. It deliberately returns text
rather than a mapping so PyYAML is not a runtime dependency; callers can hash or
compare the text directly. `ComposeVersion` accepts both Compose v2 and legacy
v1 version output, although the remaining module APIs require v2.

Project-scoped facts and operations share the same `project_directory`, ordered
`files` and optional `project_name` identity. A relative `files` name is read
from `project_directory`, not from the SSH login directory: Compose resolves
`-f` against the invoking process's working directory, so the module rebases a
relative name onto the project before rendering the command, and an absolute
name passes through untouched. Pass the request's `sudo`, `su` or
`doas` flag when the fact must inspect the same Docker identity as an elevated
mutation. Elevated and unprivileged facts use separate simulated stores.
Every fact has a deep-copying `SimulatedHost` seam for offline tests.

## Operations

::: reemote.modules.docker_compose_v2.docker_compose_v2
    options:
      show_root_heading: false
      members:
        - compose
        - pull_or_build
        - service_exec
        - up_check

`compose` always runs `up -d` for `present=True`; Compose itself decides which
services need changing. With `present=False`, it reads project and service state
at the request's privilege level and runs `down` only when the project is present.
A repeated removal is a no-op. The operation supports overlay files, project
naming, pull policy, builds, forced recreation, orphan removal and volume removal.

`pull_or_build` is a stateless helper that yields `pull` and then `build`, with
either action independently disabled. `service_exec` is also stateless and runs
`compose run --rm`; a string command is passed through `sh -c`, while a tuple is
passed as explicit argv. Container environment values use `env_vars`, leaving
the request-level `env` meta-parameter available for Compose interpolation.
`docker compose run` has no `--privileged` or `--tty` flags, so `service_exec`
exposes neither and raises `OperationError` when either option is passed;
privileged mode and TTY settings belong in the service definition.

`up_check` always yields a wait. During apply it polls service rows until all
selected services are running and, when requested, healthy. It reads no
plan-time facts, preserving deterministic requests, and raises `WaitTimeoutError`
at the deadline.

Bringing a project up, pulling/building, one-off commands and readiness waits
report a change on every run; removing an already-absent project does not.
A changed `up` report means Compose reconciliation ran, not necessarily that a
container was recreated. The removal gate does not inventory leftover volumes
or networks independently, so it is not a general-purpose resource cleanup.
Use `sudo=True` only when the inventory user cannot access Docker; rootless
Docker must run under the inventory user's own identity.
