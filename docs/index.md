# Configure servers with Python

**Reemote is a Python library for configuring servers, specifically built to support the migration of Ansible-based workflows into pure Python.**

Every deploy runs twice, first as a dry run and then as an apply, and the dry run is as clear as the apply step. Same code, same inventory, same operations — the only difference is a `dry=True` flag. The dry run gathers real facts from real hosts and reports exactly what the apply is about to do, so nothing is executed until you have read the plan.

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

## Four words to know

- An **inventory** identifies the servers and how to connect to them.
- A **fact** reads information: a hostname, installed packages or a file's contents.
- An **operation** describes a requested change, such as ensuring a file contains some text. Operations use facts to decide what work is needed.
- An **action** runs immediately, outside a deployment, and returns its result. Use actions for one-off commands or checks that do not have a suitable operation.

A **deploy** is a Python generator that yields operation requests in order, as in the example. You do not need to implement facts or operations to use the library.

## What just happened?

`run(inventory, deploy, ...)` validates the inventory and runs two phases:

1. **Prepare:** build the requests and query the current host state to produce a plan. `dry=True` stops here — but it still connects to each host and runs fact queries, so a preview needs working credentials and remote tools. It does not send the operation's upload or install commands.
2. **Apply:** build the requests again, recheck the state before each operation and execute the work that is then needed.

A plan is a preview against current state, not a simulation of every consequence of earlier operations. For example, installing a package can create a file that a later operation should remove. That removal might appear unnecessary during prepare but become necessary during apply. The requests remain the same; their change decisions can differ.

The return value is `(plans, report, hosts)`. `plans` contains the per-host preview; `report` contains the apply log, or is `None` for a dry run. The host objects represent your targets, not a complete snapshot of their files and services. `run` closes the connections it used when it finishes.

Deploy functions are deliberately **pure descriptions of work**: the same fixed inputs should produce the same requests. Keep file reads, API calls, time-dependent decisions and immediate actions outside them. The guide explains how to combine those activities with deployments safely.

The demo above is not idempotence: each `run(...)` starts from a fresh container, so the greeting file is always absent. Against a host that keeps its state — a real server, for example — a second apply of the same deploy reports:

```text
demo: Write a greeting         [no change: content already up to date (/tmp/reemote-hello.txt)]
```

This is **idempotence**: asking for the same state again does not rewrite an already-correct file. Do not assume every operation is idempotent; an explicit restart, for example, deliberately performs work again.

## Why a Python API?

Ansible is a common choice for server configuration. If you prefer to express that work in Python, reemote keeps the configuration logic in the language you already use: functions instead of a separate task language, ordinary imports instead of a special role loader, and Python data structures instead of expressions embedded in configuration files.

That is especially useful when deployment is part of an application. You can obtain an inventory from your own service, generate configuration with a Python library, share validation code with your application and await a deployment from an existing async workflow. Your editor can navigate the code, your tests can inspect the requested operations, and your application can consume structured results rather than scrape terminal output.

You still need to understand the servers you manage. Python does not make package names portable or remove the need for SSH permissions. reemote supplies a configuration API, not an automatic translation between operating systems.

## Pointing at real servers

The docker connector is how this page demos the two phases; real targets usually connect over SSH. To point the example at one, replace its connection block:

```json
[
  {
    "host": "demo",
    "family": "Ubuntu",
    "connection": {
      "address": "192.0.2.10",
      "username": "deploy",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Replace `192.0.2.10` with your server's address, `deploy` with your login account, and the key path if necessary. The address shown is a documentation placeholder, not a public test server.

`host` is a label used in results; `connection.address` is the actual SSH destination. They need not be the same. Use a different label for every server. `family` declares which OS family the target belongs to — one of `RedHat`, `Ubuntu` or `Alpine` — so your script can reach for the right module (`apt`, `dnf`, `apk`) without connecting first. JSON is just a convenient way to load a Python list of dictionaries; reemote does not read the file itself — the script above keeps its inventory inline.

That is enough inventory for a first deployment. Groups, tags, passwords, ports and other options can wait until you need them.

An SSH target needs a working login, ordinary Linux shell utilities and SCP support; reemote itself is not installed there. Before deploying, check that you can SSH into your server with the account and key you intend to use. Verify its host-key fingerprint through a trusted source and add the verified key to your known-hosts file. Keep host-key checking enabled.

**Installing from source is the recommended route for real work**, because the checkout also gives you the runnable `examples/` tree that the reference pages link to — over 400 usage examples — and lets you pin the exact revision you deploy from:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync
source .venv/bin/activate
```

`uv sync` creates `.venv`, installs reemote in editable mode and resolves its declared dependencies — `asyncssh`, `distro` and `pydantic` — so the SSH transport needs no separate install step. If you would rather not activate the environment, prefix commands with `uv run`. Inside a project of your own, use `uv add reemote` instead so it lands in your `pyproject.toml`. Check that the PyPI release you install is the version these documents describe; the source checkout is always current.

## Grow the example

To target another server, add a second inventory entry with a unique `host` label. The same deploy is used for both. Start with a small test inventory, since an apply affects every eligible target you supply.

To remove the greeting when you are finished, replace the request in `deploy` with:

```python
    yield op(
        files.file,
        name="Remove the greeting",
        path="/tmp/reemote-hello.txt",
        present=False,
    )
```

Preview and apply as before. This removes only the named regular file. For packages and services, choose operations matching the target: `apt.packages` for an APT system, `dnf.packages` for a DNF system, and `systemd.service` for systemd. Node.js projects can use [`pnpm.packages`][reemote.modules.pnpm.pnpm.packages] for global or project dependencies, [`pnpm.install`][reemote.modules.pnpm.pnpm.install] for lockfile-based installs, [`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated] to inspect registry updates, and [`pnpm.update`][reemote.modules.pnpm.pnpm.update] for a project-wide latest upgrade. Native nftables hosts can inspect structured firewall state with [`NftablesRuleset`][reemote.modules.nftables.nftables.NftablesRuleset] and manage targeted resources through the [nftables module](modules/nftables.md). Podman hosts can manage [containers][reemote.modules.podman.podman.container], [images][reemote.modules.podman.podman.image], [builds][reemote.modules.podman.podman.build], [volumes][reemote.modules.podman.podman.volume], [networks][reemote.modules.podman.podman.network], [pruning][reemote.modules.podman.podman.prune], [Compose stacks][reemote.modules.podman.podman.compose] and [container commands][reemote.modules.podman.podman.container_exec]. Docker Compose hosts can inspect [projects][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeProjects], [service state][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeProjectServices] and [rendered configuration][reemote.modules.docker_compose_v2.docker_compose_v2.ComposeRenderedConfig], then reconcile [stack lifecycle][reemote.modules.docker_compose_v2.docker_compose_v2.compose], [pull/build][reemote.modules.docker_compose_v2.docker_compose_v2.pull_or_build], [one-off service commands][reemote.modules.docker_compose_v2.docker_compose_v2.service_exec] and [readiness][reemote.modules.docker_compose_v2.docker_compose_v2.up_check]. Docker Buildx hosts can inspect [availability][reemote.modules.buildx.buildx.BuildxAvailable], [builders][reemote.modules.buildx.buildx.BuildxBuilders], [the active builder][reemote.modules.buildx.buildx.BuildxActiveBuilder] and [cache usage][reemote.modules.buildx.buildx.BuildxDiskUsage], then reconcile [builder lifecycle][reemote.modules.buildx.buildx.builder], [selection][reemote.modules.buildx.buildx.use], [pruning][reemote.modules.buildx.buildx.prune] and [image builds][reemote.modules.buildx.buildx.build]. Incus hosts can inspect [`IncusInstances`][reemote.modules.incus.incus.IncusInstances], [`IncusStoragePools`][reemote.modules.incus.incus.IncusStoragePools], [`IncusNetworks`][reemote.modules.incus.incus.IncusNetworks] and [`IncusProfiles`][reemote.modules.incus.incus.IncusProfiles], and manage them through the [incus module](modules/incus.md). CrowdSec hosts can inspect [version][reemote.modules.crowdsec.crowdsec.CrowdSecVersion], [decisions][reemote.modules.crowdsec.crowdsec.CrowdSecDecisions], [collections][reemote.modules.crowdsec.crowdsec.CrowdSecCollections], [bouncers][reemote.modules.crowdsec.crowdsec.CrowdSecBouncers], [machines][reemote.modules.crowdsec.crowdsec.CrowdSecMachines] and [Hub status][reemote.modules.crowdsec.crowdsec.CrowdSecHubStatus], then manage [decisions][reemote.modules.crowdsec.crowdsec.decision], [bouncers][reemote.modules.crowdsec.crowdsec.bouncer], [machines][reemote.modules.crowdsec.crowdsec.machine], [collections][reemote.modules.crowdsec.crowdsec.collections], [Hub upgrades][reemote.modules.crowdsec.crowdsec.hub_upgrade] and [acquisition configuration][reemote.modules.crowdsec.crowdsec.acquis_config]. Fluent Bit hosts can inspect [version][reemote.modules.fluent_bit.fluent_bit.FluentBitVersion], [configuration validity][reemote.modules.fluent_bit.fluent_bit.FluentBitConfigCheck], [compiled plugins][reemote.modules.fluent_bit.fluent_bit.FluentBitPlugins] and [buffer statistics][reemote.modules.fluent_bit.fluent_bit.FluentBitBufferStats], then manage the [package][reemote.modules.fluent_bit.fluent_bit.install], [configuration][reemote.modules.fluent_bit.fluent_bit.configure], [pipeline includes][reemote.modules.fluent_bit.fluent_bit.pipeline_include] and [service][reemote.modules.fluent_bit.fluent_bit.service]. The [guide's server example](guide.md#configure-a-small-web-server) combines packages, files and a service with the required privileges.

## Where to go next

- Read the [Guide](guide.md) for a roughly one-hour progression through inventories, useful deployments, facts, actions, composition and the execution model.
- Use **API Reference → Modules** to find facts and operations by subject. Start with [files](modules/files.md), [apt](modules/apt.md), [dnf](modules/dnf.md), [fail2ban](modules/fail2ban.md), [server](modules/server.md), [systemd](modules/systemd.md) or [zfs](modules/zfs.md). Class-style names such as `FileContents` are facts; lowercase functions such as `install` are operations. Entry types describe returned data, not additional commands to run.
- For Docker image builds, see the [Buildx module](modules/buildx.md): [`buildx.builder`][reemote.modules.buildx.buildx.builder] manages builder instances, [`buildx.build`][reemote.modules.buildx.buildx.build] runs `docker buildx build`, and [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] exposes builder status and platforms.
- For Smallstep certificate authorities, see the [step_ca module](modules/step_ca.md): inspect [`StepCaInitialized`][reemote.modules.step_ca.step_ca.StepCaInitialized] and [`StepCaConfig`][reemote.modules.step_ca.step_ca.StepCaConfig], install checksum-pinned binaries with [`step_ca.install_binaries`][reemote.modules.step_ca.step_ca.install_binaries], initialize once with [`step_ca.initialize_ca`][reemote.modules.step_ca.step_ca.initialize_ca], and reconcile the hardened systemd service with [`step_ca.configure_service`][reemote.modules.step_ca.step_ca.configure_service].
- For Linux kernel drop-in files, see the [sysctl_d module](modules/sysctl_d.md): inspect [`SysctlDropInFiles`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInFiles], [`SysctlDropInConfig`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInConfig] and [`SysctlEffective`][reemote.modules.sysctl_d.sysctl_d.SysctlEffective], manage files with [`sysctl_d.file`][reemote.modules.sysctl_d.sysctl_d.file] or [`sysctl_d.setting`][reemote.modules.sysctl_d.sysctl_d.setting], reload with [`sysctl_d.reload`][reemote.modules.sysctl_d.sysctl_d.reload], and remove unmanaged drop-ins with [`sysctl_d.prune`][reemote.modules.sysctl_d.sysctl_d.prune].
- For VPN tunnels, see the [WireGuard module](modules/wireguard.md): [`wireguard.configure_interface`][reemote.modules.wireguard.wireguard.configure_interface] manages root-owned `0600` wg-quick configuration, while [`wireguard.sync_peers`][reemote.modules.wireguard.wireguard.sync_peers] applies peer-only changes without restarting the tunnel.
- For hardware-backed PAM authentication, see the [pam-u2f module](modules/pam_u2f.md): inspect installed state, configuration, centralized credentials and service rules, then manage [installation][reemote.modules.pam_u2f.pam_u2f.install_pam_u2f], [configuration][reemote.modules.pam_u2f.pam_u2f.configure_pam_u2f], [credential synchronization][reemote.modules.pam_u2f.pam_u2f.sync_u2f_mappings] and [PAM service rules][reemote.modules.pam_u2f.pam_u2f.enable_pam_u2f_service].
- For Python code quality, see the [ruff module](modules/ruff.md): [`ruff.installed`][reemote.modules.ruff.ruff.installed] manages the executable, [`ruff.config`][reemote.modules.ruff.ruff.config] writes TOML configuration, and [`ruff.fix`][reemote.modules.ruff.ruff.fix], [`ruff.format`][reemote.modules.ruff.ruff.format] and [`ruff.check`][reemote.modules.ruff.ruff.check] apply fixes, format source, and enforce a lint gate.
- For systemd journal hosts, see the [systemd_journald module](modules/systemd_journald.md): inspect [`JournaldConfig`][reemote.modules.systemd_journald.systemd_journald.JournaldConfig], [`JournaldDiskUsage`][reemote.modules.systemd_journald.systemd_journald.JournaldDiskUsage], [`JournaldStorageMode`][reemote.modules.systemd_journald.systemd_journald.JournaldStorageMode] and [`JournaldVerifyStatus`][reemote.modules.systemd_journald.systemd_journald.JournaldVerifyStatus], then manage [`config`][reemote.modules.systemd_journald.systemd_journald.config], [`persistent`][reemote.modules.systemd_journald.systemd_journald.persistent], [`vacuum`][reemote.modules.systemd_journald.systemd_journald.vacuum], [`rotate`][reemote.modules.systemd_journald.systemd_journald.rotate] and [`flush`][reemote.modules.systemd_journald.systemd_journald.flush].
- For Ubuntu network configuration, see the [netplan module](modules/netplan.md): [`netplan.config`][reemote.modules.netplan.netplan.config] writes root-owned `0600` YAML drop-ins and validates them with `netplan generate`, [`NetplanConfig`][reemote.modules.netplan.netplan.NetplanConfig] reads the merged configuration back, and [`netplan.apply`][reemote.modules.netplan.netplan.apply] activates it — with `use_try=True` under a self-reverting rollback window.
- For log rotation, see the [logrotate module](modules/logrotate.md): inspect installed versions, parsed rules and last-rotation state, install validated drop-ins, force rotation, and manage the systemd timer.
- For classic liblxc hosts, see the [LXC module](modules/lxc.md): inspect [`LxcContainers`][reemote.modules.lxc.lxc.LxcContainers], reconcile lifecycle with [`lxc.container`][reemote.modules.lxc.lxc.container] and [`lxc.state`][reemote.modules.lxc.lxc.state], preserve raw configuration through [`lxc.config`][reemote.modules.lxc.lxc.config], run [`lxc.attach`][reemote.modules.lxc.lxc.attach], and manage [`lxc.snapshot`][reemote.modules.lxc.lxc.snapshot].
- For Proxmox VE nodes, see the [qm module](modules/qm.md): [`QemuVms`][reemote.modules.qm.qm.QemuVms] is the whole cluster's guest inventory — each record naming the node that runs it — and [`QemuLocalNode`][reemote.modules.qm.qm.QemuLocalNode] is the member this host adds up to, so an operation asked to manage a guest on another node refuses instead of re-creating or reporting it gone; inspect [`QemuVmStatus`][reemote.modules.qm.qm.QemuVmStatus], [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig], [`QemuVmSnapshots`][reemote.modules.qm.qm.QemuVmSnapshots] and [`QemuNextVmId`][reemote.modules.qm.qm.QemuNextVmId], then reconcile [existence][reemote.modules.qm.qm.vm], [clones][reemote.modules.qm.qm.clone], [power state][reemote.modules.qm.qm.state], [config keys][reemote.modules.qm.qm.config], [drives][reemote.modules.qm.qm.disk], [snapshots][reemote.modules.qm.qm.snapshot] and [rollback][reemote.modules.qm.qm.rollback] with `sudo=True`.
- Use the [Actions reference](actions.md) for immediate commands, and the [SSH](connectors/ssh.md) or [Docker/Podman](connectors/docker.md) pages for connection settings.
- To package work as reusable **roles** that read facts and reports back into their own logic, see [Stages](stages.md), [Role variables](rolevars.md) and the wave-loop driver [`run_waves`](drivers.md#wave-loop).
- The [Roles catalogue](roles/index.md) is the index of the seventy-five roles the library ships, grouped by type — web servers, databases, caches and shared storage, language runtimes and tooling, vendor repositories and platforms, base system, security and certificates, accounts, and time synchronisation. Each entry says what the role migrates, which OS family it targets, how many waves it runs and what it hands back to a composing deploy.

The guide also explains [how to read the reference and find examples](guide.md#finding-facts-operations-and-examples), so you can extend your deployment without reading the whole API first.
