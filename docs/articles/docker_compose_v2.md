# Deploy applications with docker compose in Python

Reemote is a pure-Python configuration-management library: ordinary generators describe operations, typed facts read host state, and a two-phase runner prepares the work before applying it. Its `docker_compose_v2` module manages Docker Compose projects, image preparation, one-off containers and readiness checks through the modern `docker compose` CLI. This article walks through the complete deployment sequence—install Docker, stage an application, start it, verify it, update it—as tested Python running against persistent Ubuntu and RedHat hosts over SSH.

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
    print(format_log(report, show_commands=True))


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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the Alpine walkthrough; here, SSH keeps the application state between runs.

## Inventory for persistent Ubuntu and RedHat hosts

Use a dedicated Ubuntu 24.04-or-newer or Enterprise Linux 9-or-newer machine with systemd, working SSH public-key login, noninteractive sudo for the deployment account, and outbound access to the distribution's package repositories, `download.docker.com`, public container registries and PyPI. Reemote needs Python 3.13+ on the controller, not on the SSH target. The application will carry its own Python inside a container; the host-local readiness check runs with the target's own `curl`, so leave that binary installed.

The repository's Ubuntu inventory host is shown below; a RedHat-family entry needs nothing more than its own `host`, `family` and `connection` values beside it. Replace the address, account and key with your own, verified host details; this private address is not a public demo service. Save the list as the repository-root `inventory.json`, or keep other entries and edit just the Ubuntu and RedHat entries.

```json
[
  {
    "host": "ubuntu",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.251",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Verify the server fingerprint and populate `~/.ssh/known_hosts` before automation. Do not copy `"known_hosts": null` from a disposable lab inventory into production. The [SSH connector](https://reemote.org/connectors/ssh/) uses host-key verification by default.

Clone the repository to obtain the complete scripts, assets and tests:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync
```

All subsequent commands run from that checkout. The shared helper selects entries whose `family` is in `SUPPORTED_FAMILIES` — `Ubuntu` and `RedHat` — and rejects a Docker connector for those entries; every other family (including the Alpine demo hosts) is dropped without being contacted. An inventory group name is not an operating-system check. Multiple selected hosts each get an independent stack and independent Redis data.

## Indexed runnable examples

The [example directory](https://github.com/kimjarvis/reemote/tree/main/examples/articles/docker_compose_v2/) contains the complete programs. Python snippets below are excerpts of their named functions, not standalone files with missing imports to reconstruct. `compose_article_common.py` supplies the inventory, argument parser, preview-first runner and shared project identity.

| Step | Script | Purpose |
| --- | --- | --- |
| 1 | [`hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/hello.py) | Repeat the greeting on persistent SSH hosts |
| 2 | [`provision_docker_compose_v2.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/provision_docker_compose_v2.py) | Install Docker CE and the Compose plugin with the docker role; start Docker |
| 3 | [`compose_stage.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_stage.py) | Stage the complete application and protected environment |
| 4 | [`inspect_stack.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/inspect_stack.py) | Validate configuration, inspect containers and hash resolved config |
| 5 | [`compose_deploy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/compose_deploy.py) | Stage, build, reconcile and verify a release |
| 6 | [`one_off.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/one_off.py) | Check Redis from a temporary application container |
| 7 | [`rolling.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/rolling.py) | Deploy one host at a time, stopping on failure |
| 8 | [`remove.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/remove.py) | Remove this project while retaining its data |
| 9 | [`deprovision_docker_compose_v2.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/docker_compose_v2/deprovision_docker_compose_v2.py) | Hand the host back: tear the stack and the Docker install down |

Every mutating script previews by default. `--apply` prints a preview and then starts a fresh prepare/apply run; it is not an interactive approval prompt or an atomic transaction. Inspection only reads and therefore has no `--apply` option.

```python
# compose_article_common.py: execute
async def execute(deploy, *, apply_changes=False, inventory=None):
    targets = INVENTORY if inventory is None else inventory
    print("Hosts:", ", ".join(entry["host"] for entry in targets))
    if not targets:
        print("No Ubuntu/RedHat hosts in the inventory; nothing to do.")
        return None
    plans, report, _ = await run(targets, deploy, dry=True)
    print(format_plan(plans))
    assert report is None
    if not apply_changes:
        print("Preview only; pass --apply to change these hosts.")
        return None
    _, report, _ = await run(targets, deploy)
    assert report is not None
    print(format_log(report, show_commands=True))
    return report
```

Start with the harmless greeting. Its second apply should have no changed operations:

```bash
uv run python examples/articles/docker_compose_v2/hello.py
uv run python examples/articles/docker_compose_v2/hello.py --apply
uv run python examples/articles/docker_compose_v2/hello.py --apply
```

## What Compose owns, and what Reemote owns

Docker's [Compose application model](https://docs.docker.com/compose/intro/compose-application-model/) describes services, networks, volumes, configs and secrets as one project. Compose builds or selects images, connects containers by service name and reconciles them on one Docker host. Reemote supplies the host inventory, package installation, file content, privilege selection and deployment order. Compose is not a cross-host scheduler.

The [Docker quickstart](https://docs.docker.com/compose/gettingstarted/) uses a Python/Redis counter. This version adds Nginx so readiness can check the complete request path, and follows a full deployment progression: prerequisites, variables, Compose files, environment configuration, deployment, health verification and release changes. The application is fully supplied with public base images; there is no pretend database migration or missing private application repository.

Ownership is the organising principle. Reemote holds the validated inventory and the family predicate that selects hosts; `apt` and `systemd` operations own the package and service state; frozen asset text goes to `files.install`; `docker_compose_v2.compose` carries explicit project identity; a host-local `server.wait_url` operation performs readiness; `service_exec` creates a temporary container for one-off commands; and each inventory entry gets one awaited deployment.

The [module reference](https://reemote.org/modules/docker_compose_v2/) groups the API into project facts, lifecycle/image operations, one-off commands and readiness polling. It does not install Docker. The available arguments are the documented Python ones — options such as `state="restarted"`, `profiles`, `env_files`, or `privileged` and `tty` on `service_exec` do not exist here, and extra keyword arguments are not a guarantee of support.

Keep the identity constant across staging, deployment, inspection and removal: directory `/opt/reemote-compose-article`, project name `reemote-compose-article`, and the ordered base/production Compose files. The scripts pass absolute target filenames so their behavior does not depend on an SSH login directory. Sequence arguments are tuples because operation requests must be hashable.

### What a changed report means after the API fix

`compose(present=False)` now checks for project presence using the request's privilege identity. It checks project-scoped service rows first and consults the project list only if needed. If the project is already absent, it emits no `down` command and reports no change.

That fix does **not** make the start path a predicted container diff. `compose(present=True)` still emits `up -d` and reports a change every time. Compose decides whether containers actually need replacing. Image preparation, one-off commands and readiness waits also report changes whenever they run. Compare container IDs and configuration, not just the Reemote changed count, when investigating recreation.

## Install Docker before planning the application

`provision_docker_compose_v2.py` runs the [Docker role](https://reemote.org/roles/docker/) at its model defaults: the vendor CE channel and package set — the deb822 `docker.sources` file with its `docker.asc` keyring on Ubuntu, the downloaded `docker-ce.repo` on RedHat — plus `docker-compose-plugin`, and `docker.socket`/`docker.service` started and enabled. Use it on a dedicated machine or one whose vendor installation the role already manages; do not replace a production Docker installation without a migration plan. It shares only its name with the modules suite's archive-pair provisioner of the same name; the two designs coexist on one host without declaring the vendor channel twice.

One RedHat condition is not a package the role can install: dockerd programs its bridge and NAT through the kernel's `xt_addrtype` module, and the EL10 altarch kernel ships no `xt_*` module at all. Every RedHat entry therefore answers one read-only `modprobe xt_addrtype` question before the role runs; a host whose kernel fails it is named with a skip line and left alone instead of receiving a package set its daemon cannot use. Ubuntu carries no such gap, so it is never probed.

```python
# provision_docker_compose_v2.py: provision_docker_compose_v2
async def provision_docker_compose_v2(inventory, *, dry=False):
    """Install Docker CE on every Ubuntu/RedHat entry by running the docker role.

    The shared prerequisite the article awaits before its Compose deploys (and
    what :mod:`inspect_stack` runs first). For every supported entry the
    capability probe (:func:`blocked_kernels`, RedHat only) runs first and a
    blocked host is set aside before any package is sent to it; the survivors
    get one ``run_waves`` pass of the role at its model defaults -- the family
    dispatch (vendor repository arm, package names, unit handling) is the
    role's, not this script's. Entries of any other family are left alone
    entirely.

    Returns ``(blocked, report)``: the mapping of every host the kernel probe
    blocked to its reason (empty when nothing was), and the ``run_waves``
    report -- ``None`` when nothing was left to install on, or, with
    ``dry=True``, the one-wave-deep preview tree. An unreachable host or a
    rejected escalation raises ``HostConnectionError``/``PrivilegeError``; a
    failed wave raises ``CommandError`` naming the host and the command. A
    failed *capability probe* raises nothing -- it is a skip.
    """
    entries = [entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES]
    blocked = await blocked_kernels(entries)
    entries = [entry for entry in entries if entry["host"] not in blocked]
    if not entries:
        return blocked, None
    vars_set = resolve_vars(DockerVars, "docker", entries)
    report, _hosts = await run_waves(entries, docker(vars_set), dry=dry)
    return blocked, report
```

```bash
uv run python examples/articles/docker_compose_v2/provision_docker_compose_v2.py
uv run python examples/articles/docker_compose_v2/provision_docker_compose_v2.py --apply
```

The role is a wave stream driven by `run_waves`, so its dry preview is honestly one wave deep: the stream parks on the `LinuxDistribution` fact barrier — the release read that freezes the repository — reads no further state and applies nothing. `--apply` runs every wave for real, and a repeated pass re-derives the barriers and changes nothing. `inspect_stack.py` awaits the same helper before its reads, so a host reprovisioned from scratch is never inspected without a daemon.

All Docker commands in this walkthrough use `sudo=True`, as do writes under `/opt`. This intentionally uses the root-owned Docker daemon and configuration. A rootless installation requires a consistent different identity for both facts and operations; changing only the mutation would inspect one daemon and operate on another. Docker access is highly privileged even when granted through a group.

## Define the application and environment overlay

The base file supplies three services. `web` builds the supplied Python application, `redis` persists the hit counter, and `proxy` forwards HTTP. No database or application port is published in the base file.

```yaml
# compose.yaml
services:
  web:
    image: reemote-compose-article-web:${APP_RELEASE:?set APP_RELEASE}
    build: ./app
    environment:
      APP_RELEASE: ${APP_RELEASE}
      APP_ENV: ${APP_ENV:?set APP_ENV}
    restart: unless-stopped
    depends_on:
      redis:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
      interval: 5s
      timeout: 3s
      retries: 12
  redis:
    image: redis:7.4-alpine
    command: ["redis-server", "--appendonly", "yes"]
    restart: unless-stopped
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 12
  proxy:
    image: nginx:1.28-alpine
    restart: unless-stopped
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
    depends_on:
      web:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1/health"]
      interval: 5s
      timeout: 3s
      retries: 12
volumes:
  redis_data:
```

Compose creates a project-scoped default network: `redis` and `web` are DNS names on that network, not public hostnames. `depends_on` with `service_healthy` gates startup; it is not ongoing dependency repair. The named volume outlives ordinary container replacement and `down` without volume removal. Persistence is not a backup: host loss still loses local data unless you maintain and test backups.

The production overlay is deliberately small:

```yaml
# compose.production.yaml
services:
  proxy:
    ports:
      - "127.0.0.1:18080:80"
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```

The word “production” names the overlay, not a claim that this demo is production-ready. It binds HTTP to the host's loopback interface and bounds proxy logs. A real deployment also needs TLS, authentication where appropriate, resource limits, log policy for all services, monitoring and backups. Overlay order matters: the base is loaded before this file, and Compose's merge rules are not equivalent to replacing arbitrary YAML lists.

The proxy configuration uses Docker's embedded DNS resolver so a recreated `web` container can acquire a new address without leaving Nginx permanently pointing at the old one:

```nginx
# nginx.conf
server {
    listen 80;
    server_name _;
    resolver 127.0.0.11 valid=5s ipv6=off;
    location / {
        set $backend http://web:8000;
        proxy_pass $backend;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

All build inputs are in [`assets/app/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/docker_compose_v2/assets/app/): a Dockerfile based on `python:3.13-slim`, `redis==5.2.1`, `.dockerignore` and `app_runtime.py`. The image runs as UID/GID 10001, and the Dockerfile copies only its requirements and application source. The project `.env` is outside the `app/` build context; `.dockerignore` additionally excludes `.env`, bytecode and cache directories.

The application uses Python's standard-library HTTP server for teaching, not production serving. `/` increments the Redis counter; `/health` checks Redis without incrementing it. Both successful responses include the configured release. Backend errors return HTTP 503 without exposing exception details. The base image tags are version-scoped, not immutable digests; pin reviewed digests and a reproducible build process for production releases.

## Stage files and protect interpolation values

`compose_stage.py` reads controller-side asset text once, before the prepare/apply replay. Its `ASSETS` tuple includes both Compose files, Nginx configuration and every build input. The deploy generator itself performs no local file reads or immediate actions.

```python
# compose_stage.py: deploy
def deploy(host, *, release="v1"):
    if release not in ("v1", "v2"):
        raise ValueError("release must be v1 or v2")
    yield op(
        files.directory,
        name="Create protected Compose project directory",
        path=PROJECT_DIRECTORY,
        user="root",
        group="root",
        mode="0750",
        sudo=True,
        when=is_docker_host,
    )
    for name, content in ASSETS:
        yield op(
            files.install,
            name=f"Stage {name}",
            content=content,
            dest=f"{PROJECT_DIRECTORY}/{name}",
            user="root",
            group="root",
            mode="0644",
            sudo=True,
            when=is_docker_host,
        )
    yield op(
        files.install,
        name="Stage protected application environment",
        content=f"APP_RELEASE={release}\nAPP_ENV=production\n",
        dest=f"{PROJECT_DIRECTORY}/.env",
        user="root",
        group="root",
        mode="0600",
        sudo=True,
        when=is_docker_host,
    )
```

```bash
uv run python examples/articles/docker_compose_v2/compose_stage.py --release v1
uv run python examples/articles/docker_compose_v2/compose_stage.py --release v1 --apply
uv run python examples/articles/docker_compose_v2/inspect_stack.py
```

This stage contains nine operations: one protected directory, seven assets and one environment file. A repeat with unchanged inputs should be entirely unchanged. `.env` supplies Compose interpolation; only values explicitly listed under a service's `environment` become container environment variables. Missing required values fail Compose configuration resolution.

The file contains no credentials—only a release label and environment name—but uses mode `0600` to establish the right ownership boundary. File mode is not secret management. Do not commit real credentials, bake them into an image, or assume container environment variables are hidden from Docker administrators. Choose a secret delivery mechanism appropriate to the application; Compose secrets are a delivery feature, not an automatic external vault.

The inspection script first awaits its sibling `provision_docker_compose_v2` helper — so a freshly reprovisioned host is never inspected without a daemon, and a kernel-blocked RedHat host gets its own skip line and is left out of every read — then runs an elevated `config --quiet` followed by `ps --all --format json`, preserving nonzero exit status. Before first deployment, no container rows is normal; invalid configuration is not. It prints raw container output and a SHA-256 of `ComposeRenderedConfig`, not the resolved YAML, which could contain sensitive interpolation values. `ComposeVersion` identifies the CLI in use.

The verified Ubuntu Compose 2.40.3 CLI emits newline-delimited JSON (NDJSON) service objects from `ps --format json`—one object per line instead of the JSON array earlier CLIs printed, and a single row appears as a single object. `ComposeProjectServices` accepts both shapes, so service-row facts and `up_check` see rows from either; an array-only parse read NDJSON as an empty list, and readiness polled that emptiness until timeout while the containers were healthy. Removal gates on those rows directly, with the `ComposeProjects` lookup kept as the fallback for a registered project that reports no rows. The inspection script preserves the raw output, and deployment readiness below checks HTTP independently. `gather_action` closes its connections; the script also closes connections opened by subsequent `gather_fact` calls in a `finally` block.

## Build, reconcile and verify the release

The complete deployment reuses staging, builds the local application image, runs Compose and waits for HTTP through Nginx:

```python
# compose_deploy.py: deploy
def deploy(host, *, release="v1"):
    yield from stage_files(host, release=release)
    yield op(
        docker_compose_v2.pull_or_build,
        name="Build the application image",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        pull=False,
        build=True,
        sudo=True,
        when=is_docker_host,
    )
    yield op(
        docker_compose_v2.compose,
        name="Reconcile the application stack",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        pull="missing",
        remove_orphans=True,
        sudo=True,
        when=is_docker_host,
    )
    yield op(
        server.wait_url,
        name="Verify the release through the reverse proxy",
        url=HEALTH_URL,
        contains=f'"release": "{release}"',
        status=(200,),
        timeout=120,
        interval=2,
        when=is_docker_host,
    )
```

```bash
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v1
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v1 --apply
uv run python examples/articles/docker_compose_v2/inspect_stack.py
```

`pull=False` prevents an attempted registry pull of the locally built application image. The later `pull="missing"` allows Compose to obtain the public Redis and Nginx images. It is not a security-update policy for existing image tags. `remove_orphans=True` applies to this dedicated project name; do not reuse that name for unrelated workloads.

The health URL is `http://127.0.0.1:18080/health` **on the remote host**, not on the controller. `server.wait_url` uses the target's curl, polls every two seconds for up to 120 seconds, and requires both HTTP 200 and the requested release marker. That tests Nginx, the application and Redis together. A wrong release must not pass just because an old process still answers HTTP. A timeout raises an error; already-applied files and containers are not automatically rolled back.

For workloads where container state is sufficient, `docker_compose_v2.up_check` can wait for selected service names to be running and optionally healthy. Every selected service needs a health check when `require_healthy=True`; a running container without one does not meet that condition. The HTTP check here verifies an application outcome rather than relying on container state alone.

Run the same deployment again, with inspection before and after:

```bash
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v1 --apply
uv run python examples/articles/docker_compose_v2/inspect_stack.py
```

Expect staging to converge, but the build, Compose reconciliation and readiness wait to report changed. Unchanged container IDs indicate reuse; changed IDs indicate recreation. In the verified Ubuntu run, both same-release repeats recreated `web` after rebuilding while Redis and Nginx kept their IDs. The image IDs also changed; the cause of that build behavior was not established. Do not interpret an unchanged source tree as a guarantee of container reuse. The offline simulator verifies the reporting contract, not Docker's actual decisions or network behavior.

## Run a one-off application command

The next step adapts the management-command pattern often used for migrations or maintenance. This application has no relational schema, so the executable example honestly does a Redis connectivity check instead:

```python
# one_off.py: deploy
def deploy(host):
    yield op(
        docker_compose_v2.service_exec,
        name="Check Redis from a one-off application container",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        service="web",
        command=(
            "python",
            "-c",
            (
                "import redis; r = redis.Redis(host='redis', socket_timeout=2, "
                "socket_connect_timeout=2); assert r.ping()"
            ),
        ),
        no_deps=True,
        sudo=True,
        when=is_docker_host,
    )
```

```bash
uv run python examples/articles/docker_compose_v2/one_off.py
uv run python examples/articles/docker_compose_v2/one_off.py --apply
```

Despite its name, `service_exec` uses `docker compose run --rm`, **not** `docker compose exec`. It creates a new container with the service configuration and removes it after completion. The tuple is explicit argv; a string command instead runs through `sh -c`. `no_deps=True` assumes the earlier deployment has already started Redis. The operation exposes only supported `docker compose run` options (`--user`, `--workdir`, `--env` and `--no-deps`); it does not expose `privileged` or `tty` because `docker compose run` has no matching flags (it offers `--no-tty` and capability flags); passing either raises `OperationError`. Configure privileged mode and TTY settings in the Compose service definition instead. A failed command fails the deployment, and even this read-only check reports changed because a one-off container was created.

For a real database migration, add an application-owned migration command with its own idempotence and compatibility guarantees. Take and restore-test backups before risky upgrades. A successful container start is not proof that a schema migration is safe to reverse.

## Update, roll back and deploy serially

The CLI fixes each invocation's release before the generator is replayed. Use the same deployment path for an update and a return to the earlier label:

```bash
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v2
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v2 --apply
uv run python examples/articles/docker_compose_v2/inspect_stack.py
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v1 --apply
```

The teaching releases use the same source under different local image tags and change `APP_RELEASE`. This demonstrates environment convergence, image selection and verification, not immutable artifact rollback. In production, retain the exact earlier image digest, configuration and compatible data state; rebuilding a tag from today's source is not a reliable rollback. Neither the named volume nor a database schema is reverted by selecting an older image.

Reemote's ordinary multi-host runner advances operations in lockstep, so a host-by-host rollout needs an explicit outer loop:

```python
# rolling.py: rollout
async def rollout(*, release="v1", apply_changes=False):
    deployment = partial(deploy, release=release)
    for entry in INVENTORY:
        await execute(deployment, inventory=[entry], apply_changes=apply_changes)
```

```bash
uv run python examples/articles/docker_compose_v2/rolling.py --release v2
uv run python examples/articles/docker_compose_v2/rolling.py --release v2 --apply
```

Each host finishes its health check before the next starts. An exception stops the loop. With only the supplied Ubuntu entry this is a single-host deployment; add verified Ubuntu SSH entries to exercise serial behavior. There is no automatic load-balancer drain/rejoin, no shared Redis cluster and no zero-downtime promise. A production rollout must coordinate those concerns explicitly.

### Hand off from CI without hiding deployment authority

A CI pipeline owns build/test/publish; the deployment run owns stage/reconcile/verify. Keep that separation of responsibilities: test the application, build and publish an immutable image, then use an approved deployment job to stage the selected digest and configuration, reconcile, and check health. Store SSH and registry credentials in the CI secret system, verify SSH host keys, restrict deployment environments and serialize competing jobs for the same project. Preview and apply are separate network reads, so a preview is not a lock against another deploy.

The runnable examples deliberately build on the target and require no registry credentials. Adopting prebuilt private images requires changing that image/build policy and arranging registry authentication under the same identity that runs Compose. No production CI workflow or automatic registry login is installed by these scripts.

## Remove the stack without removing its data

Keep staged configuration in place while removing the project:

```python
# remove.py: deploy
def deploy(host):
    yield op(
        docker_compose_v2.compose,
        name="Remove the article stack but retain its data",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        present=False,
        remove_volumes=False,
        remove_orphans=True,
        sudo=True,
        when=is_docker_host,
    )
```

```bash
uv run python examples/articles/docker_compose_v2/remove.py
uv run python examples/articles/docker_compose_v2/remove.py --apply
uv run python examples/articles/docker_compose_v2/remove.py --apply
```

The first apply removes an existing project's containers and default network. The second is unchanged under the updated presence-gated Compose API. The named Redis volume, local images and staged files remain, so deploying again can recover the counter. The gate does not independently inventory orphaned volumes or networks; “already absent” means no project presence was found, not that every resource has been purged.

Do not add volume removal or host-wide image pruning as incidental cleanup. Those actions have different data-loss and cross-project consequences and need a separate retention policy.

To bring the application back with the retained data, use the same project identity:

```bash
uv run python examples/articles/docker_compose_v2/compose_deploy.py --release v1 --apply
uv run python examples/articles/docker_compose_v2/inspect_stack.py
```

For a persistence check, record the counter and `docker volume inspect reemote-compose-article_redis_data` output on the target before removal and compare them after redeployment. `/health` does not increment the counter; requesting `/` does. Run lifecycle commands and dependent one-off jobs sequentially so they do not race over the shared `.env` and project state.

## Hand the host back

`deprovision_docker_compose_v2.py` is the teardown twin of the provisioning step: it reverses exactly the state that helper and the Compose deploys leave behind, returning a host to its pre-article state. The live sweep calls it at the directory boundary; no other example imports or awaits it. The article's own state goes first — a guarded `docker compose down` while the staged files still exist, then the project directory — and one read-only probe then asks whether the provisioning ever managed the host, so an already-clean host runs nothing. The uninstall is the same docker role in its absent direction, and what the role cannot express (the RedHat vendor `.repo` file and imported GPG key, `/etc/docker`, the image storage under `/var/lib/docker`) rides plain operations afterwards.

```python
# deprovision_docker_compose_v2.py: deprovision_docker_compose_v2
async def deprovision_docker_compose_v2(inventory):
    """Take the article stack down, then hand Docker back, Ubuntu/RedHat only.

    The mirror of ``provision_docker_compose_v2.provision_docker_compose_v2``:
    every supported entry gets the guarded ``down`` and the project-directory
    removal (both no-ops on a clean host), the role's absent pass runs only
    where the probe found the provisioning's footprint, the plain cleanup
    follows on those same hosts, and the guarded storage removal closes over
    all supported entries. Entries of any other family are never contacted.
    Same error contract as the twin: unreachable hosts and rejected
    escalations raise ``HostConnectionError``/``PrivilegeError``, a failing
    transaction or shell raises ``CommandError`` naming the host. The helper
    prints nothing -- the caller owns the output.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return
    await _run_shell(supported, STACK_DOWN_COMMAND)
    await _run_shell(supported, PROJECT_CLEANUP_COMMAND)
    managed = await managed_hosts(supported)
    if managed:
        vars_set = resolve_vars(
            DockerVars, "docker", managed, overrides=UNINSTALL_OVERRIDES
        )
        await run_waves(managed, docker(vars_set))
        await run(managed, cleanup_docker)
    await _run_shell(supported, STORAGE_CLEANUP_COMMAND)
```

```bash
uv run python examples/articles/docker_compose_v2/deprovision_docker_compose_v2.py
uv run python examples/articles/docker_compose_v2/deprovision_docker_compose_v2.py --apply
```

Without `--apply` the script only probes and prints the hosts it would touch. Removal keeps the retained Redis volume's *data* promise intact only up to the stack removal — the teardown pass deliberately deletes `/var/lib/docker` whole, image storage and volume included, exactly what a shared demo host needs back and not what a live application's backup story should assume.

## Verified Ubuntu SSH run

All eight executable examples were run successfully against the inventory's `ubuntu` host (`192.168.0.251`) on Ubuntu 24.04.5 LTS. Docker was initially absent and port 18080 was free. The supplied bootstrap installed the distro packages, yielding Docker Engine 29.1.3 and Compose 2.40.3; Docker was active and enabled. These are observations from that host, not minimum-version requirements or a compatibility matrix. The walkthrough has since moved this first step from `bootstrap.py` to the role-based `provision_docker_compose_v2.py` described above; this section stands as the historical Ubuntu record of that earlier run, and the RedHat live pass is outstanding.

| Check | Observed result |
| --- | --- |
| Repeat bootstrap | Package refresh changed; installed packages and Docker service unchanged |
| Staging | Nine operations changed on initial staging; all nine unchanged on identical repeats |
| Repeat deployment | Nine staging operations unchanged; build, reconciliation and readiness reported changed |
| Container identity | `web` recreated on both identical rebuild/deploy repeats; Redis and Nginx retained their IDs |
| Readiness and releases | All three services healthy; `v1 → v2 → v1` succeeded through Nginx |
| Negative readiness probe | Healthy HTTP with an incorrect release marker raised `WaitTimeoutError` |
| One-off command | Both Redis checks succeeded and reported changed; no temporary containers remained |
| Removal | First apply changed and removed containers/network; second apply unchanged with no command emitted |
| Persistence | The same named Redis volume survived removal/redeployment; the stored counter remained `1` and the next `/` request returned `2` |

Volume identity was checked by name, creation timestamp and mountpoint, as well as by reading the retained Redis value. After redeployment, all three containers were healthy and `/health` returned:

```text
{"status": "ok", "release": "v1", "environment": "production"}
```

The verification ended with `v1` running at the host-local `http://127.0.0.1:18080`, Docker enabled, and the original data volume retained. This records the end of that run, not a continuously monitored status. The single Ubuntu entry exercised `rolling.py`, but did not establish multi-host behavior or zero-downtime deployment; serial ordering and stop-on-failure are covered offline.

## Test the deployment contract

[`tests/articles/test_docker_compose_v2_article_examples.py`](https://github.com/kimjarvis/reemote/blob/main/tests/articles/test_docker_compose_v2_article_examples.py) imports the actual scripts and runs them against persistent `SimulatedHost` state. It covers the canonical example, SSH inventory selection on both supported families, preview-only defaults, every executable entrypoint, role-driven provisioning and its teardown mirror (install streams, convergence, the capability skip and the absent-direction reversal), asset permissions, repeated staging, release changes, readiness failure, one-off argv, serial failure handling, inspection cleanup and presence-gated removal. Canned shell responses exercise NDJSON service rows and the project-list fallback through the real fact parsers; in-memory HTTP requests test the application handler without Docker or Redis. The suite replays the documented CLI sequence through repeated deployment, removal and redeployment, checks article excerpts against Python ASTs and configuration fences against their asset files, and verifies the Zensical article navigation entry.

```bash
uv run pytest -q tests/articles/test_docker_compose_v2_article_examples.py
uv run pytest -q tests/modules/docker_compose_v2 tests/core/test_examples.py tests/core/test_fact_call_arity.py
```

These pytest checks remain offline and do not reproduce the separate live run recorded above. The simulator does not build images, run Redis, persist a real Docker volume or emulate Docker DNS. Before using a new target, follow the staged real-host sequence above, inspect configuration and container IDs, exercise both releases, and confirm that data survives removal/redeployment. The earlier Podman transcript is copied from the canonical Alpine walkthrough; it is not a live test record for this Ubuntu stack.

For failures, separate the layers: verify SSH and sudo first; check package availability and `docker compose` installation; use `inspect_stack.py` for config and container state; then examine service logs and the target-local health endpoint. A missing tool, bad image pull or unavailable Redis is not an idempotence result. Changes to the mounted Nginx configuration also require a deliberate reload or recreation of the proxy; file convergence alone does not reload an already-running process.

## Sources and further reading

- [Docker: Compose application model](https://docs.docker.com/compose/intro/compose-application-model/) and [getting started](https://docs.docker.com/compose/gettingstarted/): application resources, project identity and the Python/Redis example.
- [Dokploy: What is Docker Compose?](https://dokploy.com/blog/what-is-docker-compose): single-host Compose concepts and production considerations.
- [Reemote Compose API](https://reemote.org/modules/docker_compose_v2/), [file operations](https://reemote.org/modules/files/) and [server readiness](https://reemote.org/modules/server/): the actual Python contracts used by the examples.

## References

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)

## Implementation summary

The implementation separates host prerequisites, deterministic file staging, Compose lifecycle and application verification. Nine real-host programs share one validated Ubuntu/RedHat SSH inventory and one project identity; provisioning and teardown run through the docker role, and all mutating entrypoints preview unless explicitly given `--apply`. The supplied Python/Redis/Nginx assets make the application reproducible enough to study without private images or placeholder credentials, and pytest exercises every example offline. Live Ubuntu execution confirmed readiness, release changes, repeat-run reporting and Redis volume persistence. Repeated file deployment converges, start/build/check operations report execution even when container reuse varies, and the merged Compose fix makes repeated removal a no-op while retaining application data. Service rows parse from both JSON array and NDJSON output, so `up_check` reads Compose 2.40's `ps` rows; raw inspection and host-local HTTP remain the independent verification.
