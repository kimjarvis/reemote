# Managing Podman and Quadlet with Python

Podman builds, pulls and runs OCI container images, providing familiar Docker-style commands without requiring a central daemon for local container management. It can replace Docker for many single-host workloads, including running existing images as an unprivileged user, although API, networking and Compose compatibility need checking for each application. Reemote is a pure-Python configuration-management library: its podman module manages images, containers, networks and volumes through the target's CLI, while its quadlet module manages the declarative files that Podman translates into systemd services. Together they turn an interactive container experiment into a repeatable, supervised deployment over SSH.

## Try the canonical example first

Install Python 3.13 or newer and Docker or Podman. The connector requires you to name the CLI explicitly; there is no default.

```bash
uv venv .venv
source .venv/bin/activate
uv pip install reemote
```

Save this as `hello.py`. It is the canonical example configured for Podman. The offline pytest suite simulates the connector, and the example was also verified live with Podman. Change both `docker_cmd` values to `"docker"` if that is your local CLI.

```python
# hello.py
import asyncio

from reemote import files, format_log, format_plan, op, run

INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
]


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
    )


async def main():
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    assert report is None

    _, report, _ = await run(INVENTORY, deploy)
    print("\n== Applied ==")
    assert report is not None
    print(format_log(report))


asyncio.run(main())
```

Run it with `python hello.py`. The dry run connects to both containers and reads real state, but sends no mutating deploy commands inside them. The connector may still create, commit, and remove its temporary containers. The apply then advances through the two operations in lockstep: both hosts finish writing the greeting before either starts recording its name.

Verified output from Podman is shown below. The dry-run plan is host-major, while the apply log is step-major: both `Write a greeting` entries appear before either `Record the host name` entry.

```text
== Dry run ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]

== Applied ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
```

An image identifier creates a throwaway container for each host. On close, Reemote commits it to a new image and removes the container. That makes every run start fresh; idempotence is demonstrated later against an **existing** container instead.

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); this article uses SSH for that part of the workflow.

## Inventory for persistent Ubuntu hosts

The rest of this article targets real machines with systemd, not containers pretending to be booted hosts. These are two Ubuntu machines in the example lab. Save a separate `podman-inventory.json` at the repository root, adapting the addresses, login and key to machines you administer:

```json
[
  {
    "host": "ubuntu26",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.113",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  },
  {
    "host": "ubuntu24",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.114",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Use a non-root SSH login. Verify host fingerprints and populate `~/.ssh/known_hosts`; do not disable host-key verification with `known_hosts: null`. Package installation and the explicit lingering change require suitable non-interactive sudo authorization. All Podman commands and user-manager operations run as the SSH login, without sudo. The same account must own the images, source files and services throughout the workflow.

For the complete lab, choose hosts with Podman 4.4 or newer including its Quadlet generator, cgroup v2, a functioning systemd user manager, and working rootless containers. Package versions vary by Ubuntu release: a family label alone does not guarantee these capabilities. The scripts check the generator, cgroup version, rootless engine and user-manager connection; they do not upgrade an old distribution to make it compatible. A host that fails one of those checks is reported as skipped and left out of that run, so a single unsupported release does not decide the outcome for the releases that do support it; the run only fails outright when no host in the inventory is eligible.

Rootless operation also needs valid subordinate UID/GID allocations in `/etc/subuid` and `/etc/subgid`, the `newuidmap`/`newgidmap` helpers, and supported storage and networking. Arrange these through your host's account and security policy. A successful engine-info probe is not proof that every container will start. If a freshly installed user D-Bus package needs a new login session, reconnect before continuing; do not work around a missing user bus by running rootless operations under sudo.

Reserve names beginning `reemote-podman-article`, the directory `~/.local/share/reemote-podman-article`, and loopback ports 18080 and 18081 for this lab. These names are the ownership boundary for cleanup. Do not reuse them for unrelated workloads. The examples neither open firewall ports nor expose the web servers on the external interfaces.

## Runnable examples for the inventory hosts

Clone the [Reemote repository](https://github.com/kimjarvis/reemote/tree/main) and run the commands from its root:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync --group dev
```

The complete SSH programs are in [`examples/articles/podman/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/podman/). The deployment excerpts below omit imports and CLI plumbing; run the linked files, not the excerpts in isolation. Every indexed program is exercised by [`test_podman_article_examples.py`](https://github.com/kimjarvis/reemote/blob/main/tests/test_podman_article_examples.py).

| Example | Purpose |
| --- | --- |
| [`podman_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_hello.py) | Repeat the canonical file writes on persistent SSH hosts |
| [`podman_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_install.py) | Install distribution Podman and rootless prerequisites |
| [`podman_resources.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_resources.py) | Cache an image; create a named network and volume |
| [`podman_container.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_container.py) | Run a loopback-only web container |
| [`podman_build.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_build.py) | Stage a Containerfile and build a versioned site image |
| [`podman_linger.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_linger.py) | Explicitly allow the login's services to survive logout |
| [`podman_quadlet.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_quadlet.py) | Generate, validate and run a rootless systemd service |
| [`podman_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_inspect.py) | Read engine and service facts; optionally check HTTP |
| [`podman_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_cleanup.py) | Remove only the lab's workloads, retaining volumes by default |

The shared [`podman_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/podman/podman_article_common.py) loads and validates inventory, selects `family == "Ubuntu"`, and rejects container connectors for selected entries. Without `--inventory`, it uses the repository's `inventory.json`; the commands here explicitly select the smaller inventory above. An empty selection exits without connecting.

Mutating programs preview by default and require `--apply` to write. They use `run_waves`: operations run in order across hosts, and checkpoints, facts and actions separate dependent stages. A dry wave stops at its first barrier and reports subsequent work as unknown. It does not execute a build, validation action or service start to manufacture a more complete preview. Preflight still connects and reads real host state.

Start with the persistent counterpart of the canonical example:

```bash
uv run python examples/articles/podman/podman_hello.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_hello.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_hello.py --inventory podman-inventory.json --apply
```

It writes `hello.txt` and a host-specific `host.txt` beneath the reserved workspace. Unlike the throwaway-container example, the second apply finds those files unchanged. No Podman installation is needed for this first SSH check.

## Podman: familiar containers, a different ownership model

Images contain the filesystem and metadata used to create containers. A container adds writable runtime state; a named volume separates persistent data from that disposable container. Networks connect containers without publishing every internal port. Pods group containers that share selected namespaces, useful when an application has tightly coupled components.

Much of the Docker command vocabulary carries over: building an image, pulling a registry reference, listing containers and publishing a port all have Podman equivalents. Existing OCI images do not need conversion merely because the engine changes. That does not make replacing a binary name a complete migration: check mounts, networking, API clients, privileges and lifecycle assumptions. Both Docker and Podman support rootless configurations; the distinction here is using Podman's local daemonless CLI and systemd integration.

Rootless Podman runs under the login account and uses user namespaces. Container root is not unrestricted host root, although a container can still access data and capabilities deliberately granted to it. Rootful and rootless storage are separate: running a command with sudo may report an entirely different collection of images and containers. Reemote's fact-backed Podman operations forward their privilege flags to both reads and writes so those identities agree.

The quickstart's `docker` connector and the [podman module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/podman.md) serve different purposes. The connector executes Reemote operations *inside* a container through the chosen CLI. The module in this article executes `podman` *on the SSH host* to manage its containers. No Docker socket, Podman API service or Python installation on the managed host is needed for this CLI workflow.

### Main facts and operations

Podman facts preserve the CLI's JSON structure, so keys can vary across engine versions. Inspection facts return the first inspected object, or `None` when no object is reported. Do not assume that every missing or inaccessible resource is distinguishable from an empty inventory without checking the surrounding command results.

| Fact | What it reads |
| --- | --- |
| `PodmanSystemInfo` | Engine, host, security, storage and version information |
| `PodmanPs` | Containers, including stopped containers |
| `PodmanContainerInspect` | Detailed configuration and state for one container |
| `PodmanImages`, `PodmanImageInspect` | Image inventory and detailed image metadata |
| `PodmanNetworks`, `PodmanVolumes` | Named network and volume inventories |
| `PodmanPods` | Pod inventory; this module does not provide a pod lifecycle operation |
| `PodmanQuadlets` | The engine's Quadlet inventory on versions providing that CLI command |

The examples use the broadly available facts. They do not unconditionally call `PodmanQuadlets` on older distribution engines; Quadlet source discovery through the separate module is sufficient for this lab.

| Operation | Reconciliation boundary |
| --- | --- |
| `image` | Pull or remove an image; an existing digest or non-`latest` tag can be a no-op |
| `container` | Create/remove a named container and reconcile its running state |
| `build` | Build a target-side context; skip if every requested tag already exists |
| `network`, `volume` | Create/remove named resources; existing options are not reconciled |
| `compose` | Invoke `podman compose` with the chosen action and files |
| `container_exec` | Execute a command inside an existing container |
| `prune` | Run engine-wide resource cleanup, potentially including unused volumes |

`compose`, `container_exec` and `prune` issue commands on every apply. They are not used as no-op convergence examples here. Compose also needs a compatible external provider and supported features; the wrapper is not a promise of complete Docker Compose parity. Authentication is provisioned separately: there are no Podman login/logout operations, and credentials should not be embedded in logged operation arguments.

## Install the engine, then provision resources

`podman_install.py` requests `podman`, `uidmap`, `dbus-user-session` and `curl` from the host's configured APT repositories. Package presence converges; this is not an OS upgrade, repository setup or automatic subordinate-ID allocator. Repository metadata must already be usable.

```python
# podman_install.py: deploy
def deploy(host, context):
    yield op(
        apt.packages,
        name="Install rootless container prerequisites",
        packages=PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )
```

Preview and apply the installer before programs that require a working engine:

```bash
uv run python examples/articles/podman/podman_install.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_install.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_inspect.py --inventory podman-inventory.json
```

Next, `podman_resources.py` pulls `docker.io/library/nginx:1.28-alpine`, creates `reemote-podman-article-net`, and creates `reemote-podman-article-data`. Fully qualified image names avoid interactive short-name registry resolution. The tuple arguments keep operation requests hashable.

```python
# podman_resources.py: deploy
def deploy(host, context):
    yield op(
        podman.image,
        name="Cache the tagged nginx image",
        image=BASE_IMAGE,
        when=is_ubuntu,
    )
    yield op(
        podman.network,
        name="Create the application network",
        network=NETWORK,
        labels=(f"purpose={PREFIX}",),
        when=is_ubuntu,
    )
    yield op(
        podman.volume,
        name="Create persistent application data",
        volume=VOLUME,
        labels=(f"purpose={PREFIX}",),
        when=is_ubuntu,
    )
```

```bash
uv run python examples/articles/podman/podman_resources.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_resources.py --inventory podman-inventory.json --apply
```

An existing non-`latest` tag is deliberately cached. A tag can still move in the registry: use an immutable digest for controlled releases. Untagged/`latest` references refresh, and `force=True` forces a pull. Updating the cached image does not replace an already-created container. Likewise, changing a network's options or a volume's driver requires an explicit migration; presence alone is not configuration convergence.

## Run a rootless web container

`podman_container.py` composes the resource deploy, checkpoints it, then creates and starts `reemote-podman-article-cli`. Its published port is 18080 on host loopback, not port 80 on every interface. The internal port can remain 80 without lowering the host's unprivileged-port restriction.

```python
# podman_container.py: deploy
def deploy(host, context):
    yield from resources(host, context)
    yield checkpoint(name="Image, network and volume are ready")
    yield op(
        podman.container,
        name="Run the rootless web container",
        container=CONTAINER,
        image=BASE_IMAGE,
        ports=("127.0.0.1:18080:80",),
        networks=(NETWORK,),
        volumes=(f"{VOLUME}:/usr/share/nginx/html",),
        env_vars=("TZ=UTC",),
        start=True,
        when=is_ubuntu,
    )
```

```bash
uv run python examples/articles/podman/podman_container.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_container.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_container.py --inventory podman-inventory.json --apply
```

A fresh named volume is initialized from the image's document-root contents and then retains its own data. Removing the container does not remove the volume; reusing it does not refresh its contents from a newer image. This is why persistent-data migration and image deployment are separate decisions.

The operation supports environment files, labels, mounts, resource limits and command overrides as well as the options shown. Its current convergence boundary is existence and running state: editing ports, image or environment in Python does **not** recreate an existing container. `force=True` recreates it on every apply and can interrupt traffic. Use a deliberate replacement step or the following service-oriented workflow for configuration changes. This direct CLI example has no boot-persistence policy.

## Build a versioned application image

The build example replaces the default page with a tiny HTML page saying “Rootless with Reemote”. It stages two files, `Containerfile` and `index.html`, under the reserved workspace. The Containerfile uses the same nginx base image and copies the page into its document root.

`podman.build` checks whether the requested tags exist; it does not hash the context. The script therefore calculates `BUILD_ID` as the first 16 hexadecimal characters of SHA-256 over its `INPUTS` tuple and uses `localhost/reemote-podman-article:<BUILD_ID>` as `BUILT_IMAGE`. Changing either staged input produces a new tag. The complete script contains this calculation alongside the inputs.

```python
# podman_build.py: deploy
def deploy(host, context):
    path = f"{context['lab']}/build"
    yield op(
        files.directory,
        name="Create the build context",
        path=path,
        mode="0700",
        when=is_ubuntu,
    )
    for filename, content in INPUTS:
        yield op(
            files.install,
            name=f"Stage {filename}",
            content=content,
            dest=f"{path}/{filename}",
            mode="0644",
            when=is_ubuntu,
        )
    yield checkpoint(name="Build inputs are on the target")
    yield op(
        podman.build,
        name="Build the versioned site image",
        path=path,
        tags=(BUILT_IMAGE,),
        when=is_ubuntu,
    )
```

```bash
uv run python examples/articles/podman/podman_build.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_build.py --inventory podman-inventory.json --apply
```

This demonstrates repeatable build selection, not a hermetic build system. The input hash does not capture new content behind a mutable base tag, extra files manually placed in the reserved context, or changes in the builder. Pin the base digest and control the context for production reproducibility. Existing images remain cached after cleanup, including older application tags.

## Quadlet: let systemd own the lifecycle

Quadlet is a Podman-supplied systemd generator. Instead of maintaining a hand-written `ExecStart=podman run ...` service, write an INI-like `.container` definition. At manager reload or boot, the generator turns it into a normal service with Podman lifecycle commands and dependencies. systemd can then supervise it, apply restart policy, order startup and collect journal output.

Rootful sources normally live under `/etc/containers/systemd`. This article uses `$XDG_CONFIG_HOME/containers/systemd`, falling back to `~/.config/containers/systemd`, for the login's rootless sources. User sources need `systemctl --user`; sudo would select a different identity and usually the wrong manager. Quadlet needs systemd and cgroup v2, and its supported keys and source types depend on the installed Podman version.

The [quadlet module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/quadlet.md) handles that declarative layer:

| Fact or operation | Purpose |
| --- | --- |
| `QuadletGeneratorPath` | Locate the installed generator, or report its absence |
| `QuadletUnits` | List source filenames, types and modification times in a directory |
| `QuadletGeneratedUnits` | Read generated units' load, active and unit-file states; supports `user_mode=True` |
| `QuadletLint` | Gather diagnostics from the generator; its current API has no rootless user-mode switch |
| `UserLingerEnabled` | Read whether a login's user manager may persist without an active login |
| `directory` | Reconcile the source directory and its permissions |
| `unit` | Render ordered section/key tuples, install changed content or remove a named source; optionally reload the manager |
| `validate` | Run the generator; the current operation is not a rootless-scoped validator |
| `service` | Start/stop generated services idempotently; restart/reload explicitly |
| `prune` | Remove source files not listed in `keep_units` within the chosen directory |

Reemote accepts `.container`, `.network`, `.volume`, `.pod`, `.kube`, `.image` and `.build` sources. Acceptance by Reemote is not proof that an older target generator supports every type or directive. `QuadletLint` may need elevation when scanning rootful paths. Also, `validate(path=...)` does not restrict the generator's actual search to that path. For this rootless lab, the example runs the discovered generator with `--user --dryrun`, checks its exit status and verifies that the expected service appears in the output.

Generated services are not ordinary installable unit files: **do not use `systemctl enable` on them**. Put `WantedBy=default.target` in the source's `[Install]` section and let the generator create the dependency. Although `quadlet.service` exposes an `enabled` argument, these examples pass `enabled=None` so it does not issue enable/disable commands.

### Make logout and boot behavior explicit

Lingering keeps the user manager available after logout and starts it at boot. It changes policy for the account, not just for one container. `podman_linger.py` makes that choice separately, reading `UserLingerEnabled` before invoking the checked privileged action:

```python
# podman_linger.py: deploy
def deploy(host, context):
    if not is_ubuntu(host):
        return
    enabled = yield fact(
        quadlet.UserLingerEnabled, context["user"], name="Read lingering policy"
    )
    if not enabled:
        result = yield act(
            Shell,
            name="Enable lingering for the login account",
            command=f"loginctl enable-linger {shlex.quote(context['user'])}",
            sudo=True,
        )
        checked(result, host.name, "enabling linger failed")
```

```bash
uv run python examples/articles/podman/podman_linger.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_linger.py --inventory podman-inventory.json --apply
```

The preview stops at the fact barrier; the apply checks the fact and changes policy only when needed. Cleanup deliberately leaves lingering enabled because disabling it could disrupt unrelated user services. Record the account's original policy separately if you need to restore it after the lab.

### Generate a container with network and volume dependencies

`podman_quadlet.py` builds the application image, then writes three sources with ordered tuples:

- `reemote-podman-article.network` sets `[Network] NetworkName=reemote-podman-article-quadlet-net`.
- `reemote-podman-article.volume` sets `[Volume] VolumeName=reemote-podman-article-quadlet-cache`.
- `reemote-podman-article.container` references those source filenames, uses `BUILT_IMAGE`, names the container `reemote-podman-article-web`, and publishes `127.0.0.1:18081:80`.

The volume mounts at `/var/cache/nginx`, leaving the baked-in document root visible. The source sets `Environment=TZ=UTC`, `LogDriver=journald`, `[Service] Restart=on-failure`, `TimeoutStartSec=300`, and `[Install] WantedBy=default.target`. Referencing the `.network` and `.volume` files lets the generator express service dependencies. This is separate from the direct CLI container on port 18080; two controllers never manage the same container.

```python
# podman_quadlet.py: deploy
def deploy(host, context, *, restart=False):
    if not is_ubuntu(host):
        return
    yield from build_image(host, context)
    yield checkpoint(name="The site image exists")
    yield op(
        quadlet.directory,
        name="Create the user Quadlet directory",
        path=context["source"],
        mode="0755",
        when=is_ubuntu,
    )
    for filename, sections in SOURCES:
        yield op(
            quadlet.unit,
            name=f"Write {filename}",
            filename=filename,
            sections=sections,
            path=context["source"],
            user_mode=True,
            daemon_reload=False,
            when=is_ubuntu,
        )
    changes = yield checkpoint(name="All Quadlet sources are staged")
    result = yield act(
        Shell, name="Validate the user generator", command=validation_command(context)
    )
    generated = checked(result, host.name, "Quadlet validation failed")
    if SERVICE not in generated:
        raise RuntimeError(f"{host.name}: generator did not produce {SERVICE}")
    result = yield act(Shell, name="Reload the user manager", command=RELOAD)
    checked(result, host.name, "user daemon-reload failed")
    yield op(
        quadlet.service,
        name="Reconcile the generated web service",
        unit=SERVICE,
        state="restarted"
        if restart or any(entry.changed for entry in changes.log)
        else "started",
        user_mode=True,
        enabled=None,
        when=is_ubuntu,
    )
```

```bash
uv run python examples/articles/podman/podman_quadlet.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_quadlet.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_quadlet.py --inventory podman-inventory.json --apply
```

The source operations suppress automatic reload until every file is staged. Validation precedes the checked user-manager reload, which precedes service reconciliation. A source change selects a restart; unchanged sources select “started”, so an already-active service is left running. Reloading systemd alone does not replace a running container. Existing named networks and volumes also retain their original configuration; changing those definitions may require stopping dependants and explicitly migrating resources.

Validation and manager reload intentionally run on every apply, even when file, image and service operations converge. This is not a claim of zero commands on a second run. The generator scans the normal user search paths, so unrelated invalid sources may also cause a failure. Sources have already been written when validation runs: this ordering prevents activation by this script on failure but is not a transactional rollback or protection from an independent manager reload.

After an interrupted apply, disk sources may be current while an older service remains active. Once the error is corrected, force a checked restart with:

```bash
uv run python examples/articles/podman/podman_quadlet.py --inventory podman-inventory.json --apply --restart
```

The flag deliberately restarts on every invocation that includes it; omit it for normal convergence checks. Investigate generator errors, user-manager availability and the generated service's journal before retrying. A longer systemd startup timeout is not a substitute for resolving a failed pull or a bad mount.

## Inspect the engine and verify the application

`podman_inspect.py` reads `PodmanSystemInfo`, `PodmanPs`, image/network/volume/pod inventories and detailed container/image inspection. When a generator is installed it also reads source inventory, the generated service state and lingering policy. Results are printed as JSON keyed by inventory host. It does not write state and closes its connections even on failure.

```bash
uv run python examples/articles/podman/podman_inspect.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_inspect.py --inventory podman-inventory.json --check
```

Use `--check` after deploying both web examples. It requires the generated service to be active and performs bounded, retried HTTP requests from each SSH host to its own loopback ports. Port 18080 must return the default nginx welcome page; port 18081 must return the built page. Checking application content catches failures that a running process alone cannot prove absent. These endpoints are not reachable directly from a remote browser because they bind only to loopback.

Podman can also expose a socket-activated API with a Docker-compatible endpoint. That is useful for tools that require an API rather than a CLI, but is deliberately outside this deployment: Reemote does not need it here. A rootless socket normally lives below `$XDG_RUNTIME_DIR/podman/`; access grants control of that user's containers and potentially execution as that user. Do not expose it as an unauthenticated TCP service or casually mount it into application containers.

## Repeated runs and scoped cleanup

After reviewing each preview, the complete sequence on the selected hosts is:

```bash
uv run python examples/articles/podman/podman_hello.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_install.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_resources.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_container.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_build.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_linger.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_quadlet.py --inventory podman-inventory.json --apply
uv run python examples/articles/podman/podman_inspect.py --inventory podman-inventory.json --check
```

Repeat the sequence to check convergence against persistent state. The tagged image, installed files, named resources and running containers should not be recreated. Lingering is fact-gated. Quadlet's validation and manager reload still execute, but an unchanged healthy service should not restart. Boot persistence is a separate property: verify it after a controlled reboot in your own maintenance window, not by treating a successful second apply as reboot evidence.

Cleanup stops the generated web, volume and network services before removing their three source files. It then removes the two reserved containers, removes the two reserved networks, and deletes the reserved workspace. It uses explicit generated names ending `-volume.service` and `-network.service` for those helper units. It does not prune the user's shared source directory or the engine's global inventory.

```bash
uv run python examples/articles/podman/podman_cleanup.py --inventory podman-inventory.json
uv run python examples/articles/podman/podman_cleanup.py --inventory podman-inventory.json --apply
```

Both named volumes are retained by default, along with images, installed packages and lingering. Only if the lab data is disposable, opt into irreversible removal of its two volumes:

```bash
uv run python examples/articles/podman/podman_cleanup.py --inventory podman-inventory.json --delete-data
uv run python examples/articles/podman/podman_cleanup.py --inventory podman-inventory.json --apply --delete-data
```

Do not use `podman.prune` as a substitute on a shared account. Similarly, `quadlet.prune` deletes every source not in its keep list, not just files this article created. The explicit cleanup can be rerun and preserves unrelated resources. On a host without a Quadlet generator it skips generated-service work and still cleans up the direct CLI example.

## Test the examples without connecting

The pytest suite runs the canonical code fence and every SSH example through Reemote's real drivers with persistent simulated hosts. It checks the verbatim quickstart, excerpt/script agreement, inventory selection, CLI help, preview safety, repeat applies, privilege scope, build inputs, rootless source content, validation ordering, restart decisions, inspection errors and cleanup boundaries. It also checks that failures close connections and that unsupported host families do not mutate state.

```bash
uv run pytest -q tests/test_podman_article_examples.py tests/modules/podman tests/modules/quadlet
uv run ruff check examples/articles/podman tests/test_podman_article_examples.py
```

Generator and HTTP responses are explicit offline fixtures; the simulator does not run systemd, nginx or an OCI runtime. Those tests prove orchestration and failure handling, not compatibility with every distribution package, real image availability, subordinate-ID setup or startup after reboot. Use the real-host `--check` workflow for application verification after applying to your own inventory.

## Implementation summary

The implementation separates three responsibilities: persistent SSH inventory selects the machines and login identity; the Podman module manages engine resources; the Quadlet module installs source definitions and reconciles their generated services. Small Python generators compose these pieces, with barriers where later work depends on files, images or facts produced earlier.

The resulting lab progresses from two file writes to a rootless CLI container, a versioned image and a systemd-supervised web service with network and volume dependencies. Preview-first entry points, checked validation, explicit lingering, change-driven restarts, HTTP inspection and name-scoped cleanup make the operational boundaries visible. Tests cover every executable example, while the article distinguishes no-op convergence from commands that intentionally repeat and from properties that require real-host verification.

## References

### Podman and Quadlet background

- [Container fundamentals with Podman](https://developers.redhat.com/articles/2026/11/18/getting-started-with-containers-using-podman)
- [Rootless container concepts](https://anooptube.in/blog/podman-rootless-containers/)
- [Rootless containers and systemd Quadlet](https://yurtbay.dev/blog/podman-6-rootless-container-systemd-quadlet/en/)
- [Quadlet and systemd deployment](https://perlod.com/tutorials/podman-quadlet-systemd-guide/)
- [Rootless service lifecycle](https://mustafaerbay.com.tr/en/blog/tutorials/podman-quadlet-ile-systemd-altinda-rootless-container/)
- [Podman 6.1 Quadlet reference](https://docs.podman.io/en/v6.1.0/markdown/podman-quadlet-basic-usage.7.html)
- [Rootless API activation with systemd](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/10/deploy-enabling_the_podman_api_using_systemd_in_rootless_mode)
- [Podman API service and security](https://docs.podman.io/en/v6.1.0/markdown/podman-system-service.1.html)
- [Reemote Podman module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/podman.md)
- [Reemote Quadlet module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/quadlet.md)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
