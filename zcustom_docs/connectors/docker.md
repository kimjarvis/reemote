# The docker connector

The docker connector runs a deploy inside a **local Docker or Podman container** instead of over SSH. It is selected per inventory entry with `connection.connector`:

```python
inventory = [
    {
        "host": "build1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "docker",
        },
    },
]
```

[`Host.from_inventory`][reemote.hosts.Host.from_inventory] materializes this entry as a [`DockerHost`][reemote.connectors.docker.DockerHost] rather than a plain [`Host`][reemote.hosts.Host]. `DockerHost` overrides the transport seams (`connect`, `_run_shell`, `upload_file`, `download_file` and `aclose`), so drivers, facts, operations and privilege settings work the same against container targets and SSH targets.

## Controller prerequisites

Every call invokes the container CLI **on the control machine** (an argv list through `asyncio.create_subprocess_exec`, with no local shell and no Docker SDK dependency):

- `docker_cmd` is **required** and names the binary explicitly — there is no default and no auto-detection. Set it to `"docker"` (binary on `PATH`, with a reachable daemon — usually the local socket, or whatever `DOCKER_HOST` names).
- Set `docker_cmd` to `"podman"` to use Podman through the same connector; rootless Podman needs no daemon.

A missing binary or unreachable daemon surfaces as [`HostConnectionError`][reemote.hosts.HostConnectionError] labelled `docker`, aggregated across the inventory by [`run_prepare`][reemote.drivers.run_prepare] just like unreachable SSH hosts. Containers on a *remote* SSH host are not covered by this connector.

## Connection options

The docker `connection` mapping is a *closed* set: an unknown or SSH-only key (such as `port`) raises [`InventoryError`][reemote.hosts.InventoryError] rather than being silently ignored. All option values must be non-empty strings.

In the `Default` column, `omitted` means the key is not required and defaults to unset behavior when left out of `connection`.

| Name | Type | Description | Default |
| --- | --- | --- | --- |
| `connector` | `str` | Must be `"docker"` to select this connector in [`Host.from_inventory`][reemote.hosts.Host.from_inventory]. | `"docker"` (required to select) |
| `identifier` | `str` | Image reference to start, or existing container ID or name to attach to. | <em>required</em> |
| `docker_cmd` | `str` | CLI binary to invoke on the control machine (`"docker"` or `"podman"`); no auto-detection. | <em>required</em> |
| `user` | `str` | Identity passed as `docker exec --user` on every command, including fact gathering. When omitted, commands run as the container's default user. | `omitted` |
| `platform` | `str` | Value passed as `docker run --platform` (for example `"linux/amd64"`). Applies only when starting a new container from an image, not when attaching to an existing container. | `omitted` |

## Lifecycle

`identifier` decides which of two workflows runs:

- **Image reference** — `<cli> run -d <image> tail -f /dev/null` starts a throwaway container; the deploy executes against it; when [`run`][reemote.drivers.run] closes the host, the container is **committed into a new image** and removed. The 12-character short image ID is exposed on `image_id` on the hosts `run` returns. Teardown is best-effort so it cannot mask an in-flight run error; a failed commit leaves `image_id` as `None` and the container is still removed.
- **Existing container ID or name** — inspected, started if stopped, and **left running** on close: never committed and never removed, because the connector does not touch containers it did not create.

A bare identifier that is neither an existing container nor a startable image cannot be distinguished from an image name by syntax alone, so the image attempt still runs (keeping pulls of not-yet-local images working). When that attempt fails, the [`HostConnectionError`][reemote.hosts.HostConnectionError] message appends connector-authored `hint` guidance with the container-creation command:

```text
docker connectivity error on 1 host: beta (beta)
'beta' is neither an existing container nor an image podman could start. If it names a container you meant to attach to, create it first, for example:
    podman run -d --name beta ubuntu:24.04 tail -f /dev/null
To build from an image instead, give an image reference such as 'ubuntu:24.04'.
```

The `hint` text is built from the configured CLI and identifier and contains no scraped stderr or credentials. Identifiers carrying a tag, registry path or digest (such as `alpine:3.20`) cannot be container names, so they receive no container advice and keep the CLI's own stderr.

!!! note "Dry runs still start (and commit) a container"

    Facts are gathered for real inside the container during prepare, so a `dry=True` run of an image target starts a throwaway container — and closing an owned container always commits, leaving an image behind even when no operations changed anything.

## Execution, transfers and privilege

Commands run through `<cli> exec -i <container> sh -c <shell>` (no `-t`: the transport is non-interactive). Container-side exit codes propagate verbatim, so exit 127 still raises [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] and the apply path fails fast with [`CommandError`][reemote.hosts.CommandError]. CLI daemon-level failures (`exec` exit 125) surface as ordinary non-zero exits because the transport does not parse stderr prose to separate them.

[`files.put`][reemote.modules.files.files.put] and [`files.get`][reemote.modules.files.files.get] use `<cli> cp` through a temporary local file. Transfers are unprivileged, and a failed copy raises `CommandError` with the CLI's real exit status.

`sudo`/`su`/`doas` elevation wraps the shell text **inside** the container, so the escalation binary must exist in the image (stock Alpine has no `sudo`). The `user` connection option is orthogonal: it is the exec-level identity applied to every command, including fact gathering.

## API reference

::: reemote.connectors.docker
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - DockerHost
        - validate_docker_connection
      # DockerHost fields come from Host and are described in prose/docstring
      # above; dataclass fields and methods do not render as separate sections.
      filters:
        - "!^"
