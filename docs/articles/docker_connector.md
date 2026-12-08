# Using the Docker connector with Python

Reemote is a pure-Python configuration-management library. You write an ordinary Python generator that yields operations, gather typed facts from the target, and use a [preview/apply driver](https://github.com/kimjarvis/reemote/blob/main/docs/drivers.md) to compare the desired configuration with the state already there. The [SSH connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md) reaches real machines through asyncssh; the [Docker connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/docker.md) runs the same operations inside containers through the Docker or Podman CLI on your control machine. Neither needs Python or a Reemote agent on the target — only a POSIX shell and the tools used by the operations.

This article starts with the canonical two-container quickstart, introduces the real-host inventory for comparison, then keeps two named containers alive across runs to demonstrate convergence. It finishes with an equivalent Ubuntu example and a single-run alternative using the wave driver. All executable examples are printed here: there are no companion scripts under `examples/`, because these demonstrations target containers, not the real SSH hosts.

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

Unlike the throwaway-container quickstart, the second example below reuses the same named Alpine containers, so repeated runs demonstrate convergence against persistent container state. The real Ubuntu SSH inventory is introduced for comparison; these container examples do not connect to it.

## Inventory for real SSH hosts

An inventory is a list of host dictionaries, not a container-specific format. These entries describe two real Ubuntu machines from the repository's lab inventory. Save an equivalent as `inventory.json` when working with your own SSH hosts:

```json
[
  {
    "host": "ubuntu26",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.113",
      "port": 22,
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
      "port": 22,
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Replace the addresses, user and key path with your own. Verify the host fingerprints and populate `~/.ssh/known_hosts`; do not disable host-key checking to make the first connection succeed. SSH is the default when `connector` is omitted.

`host` is the name used in reports and exposed as `host.name`; it need not be a DNS name or a container name. `family` describes the target distribution, so a deploy can choose `apt`, `dnf` or `apk`. The `connection` mapping chooses the transport. Replacing an SSH connection with a Docker connection replaces the target, not just its address: Reemote does not SSH into these Ubuntu machines and then run Docker there. The container CLI runs on the control machine, using its configured daemon or Podman context.

## Inline example index

Keep the distinction between the real-host inventory above and each program's inline `INVENTORY`. None of the programs below loads `inventory.json` or changes those SSH hosts. Save the printed programs locally if you want to run them; the names in this index are not links to repository scripts.

| Example | Article concept |
| --- | --- |
| [`hello.py`](#try-the-canonical-example-first) | Two image targets, preview and lockstep apply |
| [`hello.py` with named containers](#create-the-containers-before-the-run) | The second example: persistent state across separate runs |
| [`ubuntu_hello.py`](#use-another-image) | The same two operations on Ubuntu 26.04 |
| [`container_waves.py`](#keep-an-image-identifier-with-one-wave-driver-call) | Change, then no change, inside one owned container |

## How the Docker connector chooses its workflow

The [Docker connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/docker.md) is a transport, not a package installer or an orchestrator. Install Docker or Podman on the control machine yourself. Docker needs access to a running daemon; rootless Podman can run without one. There is no Docker SDK dependency and no SSH server is needed inside the container. Even with Podman, the connector name is `"docker"`; only `docker_cmd` changes.

On first use, a single `container inspect` decides what `identifier` means. A successful inspect selects an existing container. A failed inspect makes the connector try the identifier as an image, starting it with `run -d <image> tail -f /dev/null`. The result is cached for the rest of that host object's lifetime.

| Identifier resolves to | On connection | On close |
| --- | --- | --- |
| Running container name or ID | Use it as it is | Leave it running; never commit or remove it |
| Stopped container name or ID | Start it | Leave it running; never commit or remove it |
| Image reference | Create a new container | Commit a new image, then remove the container |

The `hosts` returned by `run()` expose `host.image_id` for a successfully committed, owned container. It is `None` for an existing container, before a commit, or if the commit failed. Commits are untagged, so repeated image-based previews and applies can accumulate dangling images. Keep and tag the returned image IDs you need, and manage unwanted images explicitly with your container runtime.

A dry run still needs a container in which to read facts. It sends no mutating **deploy** commands, but can start a stopped container; in image mode it also creates, commits and removes a temporary one. In particular, the canonical program's dry run and apply are separate `run()` calls and use separate fresh containers.

The canonical section is copied unchanged from the [Alpine article](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md), including its historical Podman transcript and short `alpine:3.20` image reference. If Podman has no short-name mapping for that reference, use `docker.io/library/alpine:3.20` in both entries. Fully qualified references avoid interactive registry selection, which this non-interactive connector cannot answer.

## Create the containers before the run

For the second example, I want the next invocation to find the files the first one wrote. Create two containers yourself, before running Python:

```bash
podman run -d --name reemote-demo0 docker.io/library/alpine:3.20 tail -f /dev/null
podman run -d --name reemote-demo1 docker.io/library/alpine:3.20 tail -f /dev/null
```

`tail -f /dev/null` is the same keepalive the connector uses in image mode. Use one container per inventory host. If both entries named the same container, both hosts would drive one filesystem: `/tmp/reemote-host.txt` and the transfer spool would collide, and the lockstep demonstration would be meaningless.

Replace only `INVENTORY` in the canonical `hello.py` with this block:

```python
# Replace INVENTORY in hello.py.
INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "reemote-demo0",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "reemote-demo1",
            "docker_cmd": "podman",
        },
    },
]
```

`deploy()` and `main()` stay exactly as printed above. The `host.name` interpolation still writes `written on demo0` and `written on demo1`, now to the two separate, persistent filesystems. Run the program twice, without recreating the containers between invocations:

```bash
python hello.py
python hello.py
```

On the first invocation, both files are absent and the output matches the canonical transcript. On the second, both the preview and the apply find the wanted content:

```text
== Dry run ==
demo0: Write a greeting         [no change: content already up to date (/tmp/reemote-hello.txt)]
demo0: Record the host name     [no change: content already up to date (/tmp/reemote-host.txt)]
demo1: Write a greeting         [no change: content already up to date (/tmp/reemote-hello.txt)]
demo1: Record the host name     [no change: content already up to date (/tmp/reemote-host.txt)]

== Applied ==
demo0: Write a greeting         [no change: content already up to date (/tmp/reemote-hello.txt)]
demo1: Write a greeting         [no change: content already up to date (/tmp/reemote-hello.txt)]
demo0: Record the host name     [no change: content already up to date (/tmp/reemote-host.txt)]
demo1: Record the host name     [no change: content already up to date (/tmp/reemote-host.txt)]
```

There are no transfer or install commands in that second apply. This is content convergence: `files.install` compares the bytes represented by the text, and writes only when they differ. It applies the requested mode when writing; use `files.file` if you also need to repair mode-only or ownership-only drift.

Under the hood, a successful inspect sets `_owns_container = False` and caches the identifier as the container ID. The ownership check in `aclose()` returns before the commit/remove block. State survives across separate `run()` calls because the container is yours, not because the driver retains a connection between invocations.

When finished, remove only the two lab containers you created. This deletes their writable filesystems:

```bash
podman rm -f reemote-demo0 reemote-demo1
```

### Gotchas worth knowing

**The name must exist.** Check `podman ps -a` if the connection fails. A bare identifier that resolves to neither a container nor a usable image still takes the image fallback: the connector tries `run -d reemote-demo0 …`, and Podman may report a short-name lookup error. The resulting `HostConnectionError` includes a `hint` with a `run -d --name …` creation command. Choose the intended image, qualifying its registry as above. A removed container must be recreated. A host restart normally leaves the container present but stopped; Reemote starts it on connect. A restart policy or systemd unit is needed if you want it running automatically before Reemote connects.

**No extra connection keys.** The accepted set is closed: `connector`, `identifier`, `user`, `platform`, `docker_cmd`. Unknown keys raise `InventoryError`, including SSH keys such as `address` or `port`. `identifier` and `docker_cmd` are required non-empty strings; `user` and `platform`, when supplied, must also be non-empty strings. There is no default CLI and no auto-detection. Runtime flags for volumes, ports, capabilities or restart policies belong on your own container-creation command, not in this mapping.

**`platform` is inert for an existing container.** It becomes `run --platform`, for example `linux/amd64`, only in image mode. It neither changes an existing container nor installs cross-architecture emulation on your controller.

**`user` applies to every executed command.** It becomes `exec --user`, including on fact reads, so an unprivileged identity changes what facts can see as well as what writes can do. File transfers use the CLI's `cp` command, not `exec --user`; the transfer does not inherit an operation's escalation flag.

**No `sudo=True` in these container examples.** Stock Alpine and Ubuntu images run as root by default and do not ship `sudo`; asking for it fails with exit 127. On a real Ubuntu SSH target, requests writing root-owned state would pass `sudo=True` and the login would need permission to elevate. On Alpine SSH targets, `doas=True` is the usual choice. Neither flag elevates the local Docker or Podman CLI.

## Use another image

Changing the distribution is an inventory change for these two file operations: use the new image reference and set `family` to match. Package operations would change too — `apt` for Ubuntu, `dnf` for AlmaLinux or CentOS, and `apk` for Alpine. The supported image set is:

```bash
docker pull almalinux:10
docker pull quay.io/centos/centos:stream9
docker pull ubuntu:26.04
docker pull ubuntu:24.04
docker pull ubuntu:22.04
docker pull alpine:3.25
docker pull alpine:3.19
```

Use `family="RedHat"` for both AlmaLinux and CentOS, `family="Ubuntu"` for the three Ubuntu images, and `family="Alpine"` for Alpine. The canonical section retains Alpine 3.20 to remain identical to the original; the list above is the supported image set for this article. With Podman, replace `docker pull` with `podman pull` and qualify Docker Hub images as `docker.io/library/almalinux:10`, `docker.io/library/ubuntu:26.04`, and so on. The CentOS reference is already fully qualified. Pulling with Docker does not populate rootless Podman's separate image store.

Here is the complete canonical equivalent using `ubuntu:26.04`, spelled as a fully qualified reference. Save it as `ubuntu_hello.py`:

```python
# ubuntu_hello.py
import asyncio

from reemote import files, format_log, format_plan, op, run

INVENTORY = [
    {
        "host": "demo0",
        "family": "Ubuntu",
        "connection": {
            "connector": "docker",
            "identifier": "docker.io/library/ubuntu:26.04",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Ubuntu",
        "connection": {
            "connector": "docker",
            "identifier": "docker.io/library/ubuntu:26.04",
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

```bash
python ubuntu_hello.py
```

The output has the same plan and apply lines as the canonical Alpine example. No package installation or target-side Python is needed for these file writes. Like the first example, it starts fresh on every invocation. To keep Ubuntu state across invocations, create two named Ubuntu containers and substitute their names exactly as in the second example.

Image support does not mean a container is a booted virtual machine. Containers share the runtime host's kernel; the keepalive does not start systemd or OpenRC. File and package operations can work while service activation, firewall changes and kernel settings require an appropriate init system, capabilities or a real host. This connector does not add those facilities implicitly.

## Keep an image identifier with one wave-driver call

There is another useful shape: keep the image identifier, but put the whole sequence inside one `run_waves(INVENTORY, deploy)` call. The [wave driver](https://github.com/kimjarvis/reemote/blob/main/docs/drivers.md) plans and applies each request before pulling the next one, against the same still-open container. A later step can therefore see what an earlier step wrote.

Save this as `container_waves.py`. It writes a greeting and immediately asks for the same content again:

```python
# container_waves.py
import asyncio

from reemote import files, format_log, op, run_waves

INVENTORY = [{
    "host": "wave-demo",
    "family": "Ubuntu",
    "connection": {
        "connector": "docker",
        "identifier": "docker.io/library/ubuntu:26.04",
        "docker_cmd": "podman",
    },
}]


def deploy(host):
    for name in ("Write a greeting", "Check the same greeting"):
        yield op(
            files.install,
            name=name,
            content="Hello from reemote!\n",
            dest="/tmp/reemote-hello.txt",
            mode="0644",
        )


async def main():
    report, hosts = await run_waves(INVENTORY, deploy)
    print(format_log(report.merged()))
    print("Committed image:", hosts[0].image_id)


asyncio.run(main())
```

```bash
python container_waves.py
```

The first request reports `changed`; `Check the same greeting` reports `no change`, with no second transfer. This program applies immediately. A separate `dry=True` wave call is only a preview: it cannot demonstrate the effect of writes it did not perform, and it stops at the first barrier if the deploy contains one.

That is convergence **within** a run, not persistence between runs. Repeating the program starts pristine again and produces another untagged committed image. A bootstrap chain can use this pattern when later requests consume earlier results. Repeated `run()` calls need a named persistent container; a single `run_waves()` call can use a throwaway image.

## Test the inline examples

The focused pytest suite extracts every Python fence directly from this page. It runs the real drivers and Docker connector against an offline CLI model, checks the JSON inventory, replays container creation and cleanup, and compares the printed transcripts. It covers image lifecycle, persistent convergence, Ubuntu and the wave example without opening SSH connections, pulling images or requiring a Docker daemon. Shell setup and invocation fences are checked without executing their installation commands.

From a development checkout with the test dependencies installed:

```bash
.venv/bin/python -m pytest -q tests/test_docker_connector_article_examples.py
```

These are offline checks, not live certification of every image tag. The copied canonical transcript retains the Alpine article's earlier Podman verification.

## Implementation summary

`Host.from_inventory` selects `DockerHost` for `connector="docker"`. That subclass replaces the transport methods for connection, shell execution, upload, download and close; facts, operations, privilege handling and the drivers remain shared with SSH. A single local subprocess boundary runs argument lists through `asyncio.create_subprocess_exec`, without a local shell or Docker SDK. Commands inside the container use `exec -i … sh -c …`, without a TTY; stdin is closed so interactive commands cannot wait for input.

Connection is lazy and cached. One inspect chooses an existing container or the image workflow, and the ownership flag controls teardown. Existing containers are left running. Owned containers are committed and removed in the driver's cleanup path, including after a dry run; teardown is best-effort, a failed commit leaves `image_id` as `None`, and removal is still attempted. Do not treat a committed image after a failed deploy as a successful build.

Transfers bridge Python streams to runtime `cp` calls through temporary local files, which are cleaned up afterwards. The `scp` wording in operation logs is the shared transfer descriptor's rendering, not evidence of an SSH connection. Missing executables and failed lifecycle commands become `HostConnectionError`; failed copies and container commands preserve their exit status through Reemote's command errors. The practical boundary is small: choose a transport in the inventory, choose who owns the container lifecycle, and write the same Python deploy.

## References

### Docker and Podman background

- [Docker container run reference](https://docs.docker.com/reference/cli/docker/container/run/)
- [Docker container exec reference](https://docs.docker.com/reference/cli/docker/container/exec/)
- [Docker container commit reference](https://docs.docker.com/reference/cli/docker/container/commit/)
- [Podman run reference](https://docs.podman.io/en/latest/markdown/podman-run.1.html)
- [Podman exec reference](https://docs.podman.io/en/latest/markdown/podman-exec.1.html)

### Reemote connectors and modules

- [Docker connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/docker.md) and [SSH connector](https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md)
- [Files module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/files.md), [drivers](https://github.com/kimjarvis/reemote/blob/main/docs/drivers.md) and [barriers](https://github.com/kimjarvis/reemote/blob/main/docs/stages.md)
- [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md) and [Docker connector source](https://github.com/kimjarvis/reemote/blob/main/src/reemote/connectors/docker.py)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
