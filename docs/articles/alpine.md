# Configuring Alpine Linux with Python

## Introduction

Reemote is a pure-Python configuration-management library. Instead of describing a server in a domain-specific language, you write an ordinary Python generator that yields operations, gather typed facts from the target, and await a two-phase run that previews the work before applying it. On Alpine, that means configuring `apk` packages, OpenRC services, BusyBox-era defaults and kernel settings without installing Python on the managed machine: Reemote needs only a POSIX shell and an SSH or Docker connection.

This article introduces that workflow using Alpine 3.20. It starts with the canonical two-host Docker example, then builds an SSH inventory for real Alpine hosts and a reusable container lab with OpenRC installed. From there it configures packages, timezone and hostname state, networking, firewall rules, SSH hardening, sysctl values and scheduled jobs. It also covers OpenRC-safe service management, change-driven handlers, monitoring facts, failure handling and convergence checks, so the examples can become a practical baseline rather than a one-off demonstration.

## Alpine is not a smaller Ubuntu

Alpine uses `apk`, OpenRC, musl and BusyBox. Those are not incidental packaging details. They determine which commands exist, which configuration files matter, and how a service starts.

The most important property of this workflow is that **Reemote needs only a POSIX shell on the target**. Tools that push Python modules to the managed node need an interpreter before they can do any work; Alpine ships without Python, so such a workflow begins by installing one. Reemote executes through `sshd` or `docker exec` instead. If you want Python for your application, install it as an ordinary package — not as a prerequisite for the automation tool.

There are two other constraints worth knowing before copying commands:

- Stock `alpine` **container images do not include OpenRC**. Install `openrc` before using `openrc` operations against one.
- A container is not booted with OpenRC as PID 1. `running=None, enabled=True` manages boot membership without trying to start a daemon in an environment that cannot run it as an init service.

Both constraints are handled explicitly below rather than hidden behind a Dockerfile.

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

## Inventory for SSH connections to Alpine hosts

The Docker inventory is useful for development, but production Alpine machines normally use SSH. Reemote's inventory is a plain JSON array of dictionaries. Save this as `inventory.json`:

```json
[
  {
    "host": "alpine-edge01",
    "family": "Alpine",
    "connection": {
      "connector": "ssh",
      "address": "10.0.9.10",
      "port": 22,
      "username": "admin",
      "key_path": "~/.ssh/id_ed25519"
    },
    "tags": ["alpine", "production"]
  }
]
```

Replace the documentation address, user and key path with your own. `family` is required and lets the deploy choose `apk` rather than `apt` or `dnf`. `connector` may be omitted for SSH because SSH is the default, but spelling it out makes the distinction clear.

The public-key login must work before the deploy does:

```bash
ssh-copy-id -i ~/.ssh/id_ed25519.pub admin@10.0.9.10
ssh admin@10.0.9.10 'cat /etc/alpine-release; command -v apk; command -v rc-status'
```

Reemote uses asyncssh and checks host keys. Do not put `"known_hosts": null` in a production inventory merely to silence a first-connection failure; verify the host fingerprint and populate `~/.ssh/known_hosts` instead.

The Docker and SSH entries are interchangeable at the transport boundary. To run `configure.py` below over SSH, load `inventory.json` instead of using the Docker inventory:

```python
import json
from pathlib import Path

inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
```

On a real Alpine host, OpenRC is already installed. Add `"doas": true` to requests that write root-owned state, and install/configure `doas` with a `permit nopass` rule for the deployment account. Stock Alpine has no `sudo`. The Docker examples run as root inside the container, so they omit elevation entirely.

## Runnable examples for the inventory Alpine host

The examples live in the Reemote Git repository: <https://github.com/kimjarvis/reemote/tree/main>. Clone it after configuring your SSH inventory:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

Replace the cloned repository's `inventory.json` with the inventory you configured above, or edit its Alpine entry to match your host. The repository contains SSH variants of the scripts in this article under [`examples/articles/alpine/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/alpine/). They load that `inventory.json`, select only entries whose `family` is `Alpine`, and use `doas` for root-owned state. Mutating scripts preview by default; add `--apply` only after reviewing the plan.

| Example | Article concept |
| --- | --- |
| [`hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/hello.py) | Canonical two-operation preview/apply deploy |
| [`bootstrap.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/bootstrap.py) | `apk.update` and baseline package installation |
| [`configure.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/configure.py) | Packages, timezone, hostname, OpenRC, SSH, sysctl and cron; network/DNS are opt-in |
| [`stage_scan.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/stage_scan.py) | Install the script consumed by the cron entry |
| [`restart_ssh.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/restart_ssh.py) | Change-driven OpenRC handler |
| [`inventory_summary.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/inventory_summary.py) | Typed fact gathering and explicit connection cleanup |
| [`fallback.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/fallback.py) | Primary/fallback probes with `gather_action` |
| [`firewall.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/alpine/firewall.py) | Typed firewall rules and persistence |

Run a read-only preview from the repository root:

```bash
uv run python examples/articles/alpine/configure.py
```

`configure.py` leaves `/etc/network/interfaces` and `/etc/resolv.conf` untouched by default because replacing them can disconnect a real host. Preview those changes only after confirming that `eth0` DHCP and public Cloudflare/Google resolvers match the host:

```bash
uv run python examples/articles/alpine/configure.py --network
uv run python examples/articles/alpine/configure.py --dns
```

The flags are independent. Add `--apply` to a previewed command only when you intend to replace those files.

The firewall is separate because the current inventory Alpine VM boots a kernel without netfilter. `firewall.py` probes `iptables-save` first and exits successfully with an explanation on that host; on a netfilter-capable host, review its plan before adding `--apply`.

## Prepare an Alpine container with OpenRC

The configuration example needs OpenRC, `apk`, SSH tools and a working package index. Build that base with one small Reemote deploy. Image targets commit their final state, so the returned `hosts[0].image_id` becomes the next run's input.

Save this as `bootstrap.py`:

```python
# bootstrap.py
import asyncio

from reemote import apk, format_log, op, run


def conn(identifier):
    return [{
        "host": "alpine-lab",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": identifier,
            "docker_cmd": "podman",
        },
    }]


def bootstrap(host):
    yield op(
        apk.packages,
        name="Install OpenRC and administration tools",
        packages=("openrc", "bash", "curl", "git", "vim", "jq", "unzip", "iptables"),
        no_cache=True,
    )


async def main():
    _, report, hosts = await run(conn("alpine:3.20"), bootstrap)
    assert report is not None
    print(format_log(report, show_commands=True))
    print("BASE_IMAGE=" + hosts[0].image_id)


asyncio.run(main())
```

The last line prints the committed image ID. Keep it for the next step.

Firewall operations also need `NET_ADMIN`. A container started without that capability can install the `iptables` package but cannot read or change the kernel ruleset, even as root. Create a named lab container from the committed image before configuring it:

```bash
# Replace the image ID with the BASE_IMAGE printed by bootstrap.py.
podman run -d --name alpine-lab --hostname alpine-lab --cap-add=NET_ADMIN \
  <image-id> tail -f /dev/null
```

This is the one place the container runtime itself appears in the workflow. The connector deliberately does not invent a privileged-container option; the container lifecycle remains yours to choose. When Reemote targets an **existing** container ID or name, it starts it if necessary and leaves it running on close — it never commits or deletes it.

## The configuration deploy

Save this as `configure.py`. It covers package upgrade, baseline tools, timezone, hostname, OpenRC services, firewall persistence, network files, SSH hardening, kernel settings and cron.

```python
# configure.py
import argparse
import asyncio

from reemote import (
    DockerHost,
    apk,
    crontab,
    files,
    format_log,
    format_plan,
    iptables,
    openrc,
    op,
    run,
    server,
    sysctl,
)

INVENTORY = [{
    "host": "alpine-lab",
    "family": "Alpine",
    "connection": {
        "connector": "docker",
        "identifier": "alpine-lab",
        "docker_cmd": "podman",
    },
}]


def set_ssh_option(current, option, value):
    lines = (current or "").splitlines()
    prefix = option.lower() + " "
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            commented = stripped[1:].lstrip()
            if commented.lower().startswith(prefix):
                lines[index] = f"{option} {value}"
                break
            if commented.lower() == option.lower():
                lines[index] = f"{option} {value}"
                break
        elif stripped.lower().startswith(prefix):
            lines[index] = f"{option} {value}"
            break
    else:
        lines.append(f"{option} {value}")
    return "\n".join(lines) + "\n"


def harden_ssh(current):
    text = set_ssh_option(current, "PermitRootLogin", "no")
    text = set_ssh_option(text, "PasswordAuthentication", "no")
    return set_ssh_option(text, "MaxAuthTries", "3")


def parse_configure_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--network",
        action="store_true",
        help="replace /etc/network/interfaces with eth0 DHCP",
    )
    parser.add_argument(
        "--dns",
        action="store_true",
        help="replace /etc/resolv.conf with public resolvers on SSH hosts",
    )
    return parser.parse_args()


def build_deploy(host, *, network=False, dns=False):
    yield op(apk.update, name="Refresh apk indexes", no_cache=True)
    yield op(apk.upgrade, name="Upgrade installed packages", no_cache=True)
    yield op(
        apk.packages,
        name="Install baseline packages",
        packages=(
            "htop", "tmux", "bind-tools", "net-tools", "tcpdump", "sysstat",
            "chrony", "fail2ban", "iptables", "rsyslog", "bash-completion",
            "tzdata", "dcron", "dcron-openrc", "python3", "py3-pip", "openssh", "openssl", "ca-certificates",
            "procps-ng",
        ),
        no_cache=True,
    )

    yield op(files.install, name="Set timezone", content="UTC\n",
             dest="/etc/timezone", mode="0644")
    yield op(files.link, name="Link timezone data",
             path="/etc/localtime", target="/usr/share/zoneinfo/UTC")
    # Docker bind-mounts these two paths; a real host manages them normally.
    if not isinstance(host, DockerHost):
        yield op(files.install, name="Set persistent hostname",
                 content=host.name + "\n", dest="/etc/hostname", mode="0644")
        yield op(server.hostname, name="Set runtime hostname", hostname=host.name)

    yield op(
        files.install,
        name="Configure chrony",
        content=(
            "server 0.pool.ntp.org iburst\n"
            "server 1.pool.ntp.org iburst\n"
            "driftfile /var/lib/chrony/chrony.drift\n"
            "makestep 1.0 3\n"
            "rtcsync\n"
        ),
        dest="/etc/chrony/chrony.conf",
        mode="0644",
    )
    for service in ("sshd", "chronyd", "dcron"):
        yield op(openrc.service, name=f"Enable {service}", service=service,
                 running=None, enabled=True)
    yield op(openrc.service, name="Enable networking at boot", service="networking",
             running=None, enabled=True, runlevel="boot")

    yield op(iptables.rule, name="Accept established connections", chain="INPUT",
             jump="ACCEPT", ctstate=("ESTABLISHED", "RELATED"), append=False)
    yield op(iptables.rule, name="Accept loopback", chain="INPUT", jump="ACCEPT",
             in_interface="lo", append=False)
    for port in (22, 80, 443):
        yield op(iptables.rule, name=f"Allow TCP port {port}", chain="INPUT",
                 jump="ACCEPT", protocol="tcp", destination_port=port)
    yield op(iptables.rule, name="Allow ICMP", chain="INPUT", jump="ACCEPT",
             protocol="icmp", extras="--icmp-type any", append=False)
    yield op(iptables.rule, name="Drop other input", chain="INPUT", jump="DROP")
    yield op(iptables.rule, name="Drop forwarded traffic", chain="FORWARD",
             jump="DROP")
    yield op(iptables.save, name="Persist firewall rules",
             path="/etc/iptables/rules-save")

    if network:
        yield op(
            files.install,
            name="Configure network interfaces",
            content="auto lo\niface lo inet loopback\n\nauto eth0\niface eth0 inet dhcp\n",
            dest="/etc/network/interfaces",
            mode="0644",
        )
    if not isinstance(host, DockerHost) and dns:
        yield op(files.install, name="Configure DNS",
                 content="nameserver 1.1.1.1\nnameserver 8.8.8.8\n",
                 dest="/etc/resolv.conf", mode="0644")

    yield op(files.transform, name="Harden SSH", path="/etc/ssh/sshd_config",
             transform=harden_ssh, mode="0644")
    # Containers mount /proc/sys read-only: persist the values without applying.
    kernel_flags = ({"sysctl_set": False, "reload": False}
                    if isinstance(host, DockerHost) else {})
    yield op(sysctl.setting, name="Enable reverse path filtering",
             key="net.ipv4.conf.all.rp_filter", value=1,
             sysctl_file="/etc/sysctl.d/99-security.conf", **kernel_flags)
    yield op(sysctl.setting, name="Disable accepting redirects",
             key="net.ipv4.conf.all.accept_redirects", value=0,
             sysctl_file="/etc/sysctl.d/99-security.conf", **kernel_flags)
    yield op(sysctl.setting, name="Increase listen backlog",
             key="net.core.somaxconn", value=65535,
             sysctl_file="/etc/sysctl.d/99-security.conf", **kernel_flags)
    yield op(sysctl.setting, name="Increase file handle limit",
             key="fs.file-max", value=2097152,
             sysctl_file="/etc/sysctl.d/99-security.conf", **kernel_flags)

    yield op(crontab.crontab, name="Schedule weekly compliance scan",
             command="/usr/local/bin/compliance-scan.sh",
             cron_name="weekly-compliance", minute=0, hour=3, day_of_week=1)


def deploy(host):
    yield from build_deploy(host)


async def main():
    args = parse_configure_args()
    deploy = lambda host: build_deploy(host, network=args.network, dns=args.dns)
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    assert report is None

    _, report, _ = await run(INVENTORY, deploy)
    print("== Applied ==")
    assert report is not None
    print(format_log(report, show_commands=True))


if __name__ == "__main__":
    asyncio.run(main())
```

Before running it, install the compliance script so the cron entry has something real to execute:

```python
# stage_scan.py
import asyncio

from configure import INVENTORY
from reemote import files, op, run


def stage(host):
    yield op(
        files.install,
        name="Install compliance scan",
        content="#!/bin/sh\nprintf '%s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\"\n",
        dest="/usr/local/bin/compliance-scan.sh",
        mode="0755",
    )


asyncio.run(run(INVENTORY, stage))
```

`asyncio.run(run(...))` discards the returned tuple but still waits for completion and surfaces any exception. In application code, keep and inspect that tuple as `main()` does above.

Now run `uv run python examples/articles/alpine/configure.py`. Network interface and DNS replacement are disabled by default. Use `uv run python examples/articles/alpine/configure.py --network` only when the host should use the shown `eth0` DHCP configuration, and `uv run python examples/articles/alpine/configure.py --dns` only for an SSH host that should use the shown public resolvers. The flags can be combined. Its ordering is deliberate:

- `apk.update` and `apk.upgrade` are separate operations; passing `update=True` or `upgrade=True` to `apk.packages` would silently do nothing because those options are intentionally not part of that operation.
- Packages are installed before OpenRC service operations read their facts. The earlier bootstrap made OpenRC available during planning.
- Docker bind-mounts `/etc/hostname` and `/etc/resolv.conf`, and its default capability set forbids changing the UTS hostname. The container is created with `--hostname alpine-lab`, and the deploy skips those host-only operations. Over SSH, the same script installs the hostname files, sets the runtime hostname and replaces `/etc/resolv.conf` only when `--dns` is supplied.
- Docker mounts `/proc/sys` read-only, so the kernel requests persist their drop-in but use `sysctl_set=False, reload=False`. Over SSH they apply immediately as well.
- Each operation reads live facts. The firewall rules are typed requests, not a blind `iptables-restore`; `iptables.save` persists only when the live rules differ from the snapshot. The ICMP request uses the `extras` escape hatch for `--icmp-type any`: with this `nf_tables` backend, a bare `-p icmp` rule is saved without the `-m icmp` token that the typed protocol comparison includes. Adding the explicit type matcher accepts all ICMP types and round-trips without adding a duplicate on every run.
- The SSH edit uses `files.transform`, the root-owned counterpart of `files.edit`. The latter writes through an unprivileged transfer and cannot protect `/etc/ssh/sshd_config`.
- `set_ssh_option` replaces active directives and uncomments matching commented defaults; `harden_ssh` applies three pure, idempotent transforms. Module-level functions are required so the plan and apply phases produce identical, hashable requests.

This is a container lab, not a safe firewall prescription for your only route to a server. Review every rule, test from a second session, and keep an out-of-band recovery path. On a real host, also install the service that reloads `/etc/iptables/rules-save` at boot; persisting the file alone does not install a boot loader.

## OpenRC without systemd assumptions

`openrc.service` manages boot membership and runtime state along two explicit axes:

```python
yield op(openrc.service, name="Enable sshd", service="sshd",
         running=None, enabled=True)
yield op(openrc.service, name="Enable cron", service="dcron",
         running=None, enabled=True)
```

The first call manages `rc-update` only. Alpine's `dcron-openrc` package names the service `dcron`, not `crond`. On a real Alpine host, change `running=None` to `running=True` to start the service as well. `restarted=True` and `reloaded=True` are available, but — like systemd's corresponding verbs — they act only on a service already reported running.

## Handlers are ordinary Python

A notification-style restart becomes two runs connected by the first run's report. `changed_hosts` freezes the names of hosts whose named request actually changed; the handler deploy then closes over that immutable set.

```python
# restart_ssh.py
import asyncio

from configure import INVENTORY, harden_ssh
from reemote import DockerHost, changed_hosts, files, format_log, op, openrc, run


def harden(host):
    yield op(files.transform, name="Harden SSH", path="/etc/ssh/sshd_config",
             transform=harden_ssh, mode="0644")


def restart(host, notified):
    if host.name in notified:
        yield op(openrc.service, name="Restart sshd", service="sshd",
                 running=True, restarted=True)


async def main():
    _, report, hosts = await run(INVENTORY, harden)
    assert report is not None
    notified = changed_hosts(report, ("Harden SSH",))
    if notified:
        if isinstance(hosts[0], DockerHost):
            print("SSH configuration changed; restart skipped in Docker lab")
        else:
            _, report, _ = await run(
                INVENTORY, lambda host: restart(host, notified)
            )
            assert report is not None
            print(format_log(report, show_commands=True))
    else:
        print("SSH configuration unchanged; no restart needed")


asyncio.run(main())
```

A lambda used **outside** a yielded request is fine; a lambda stored inside an operation argument would break the determinism guard. The handler runs only on changed hosts, and an empty notification set means no service request at all. The Docker branch deliberately stops before the restart: OpenRC did not boot this container, so `rc-service` fails on its read-only cgroup tree. Over SSH, the same notification proceeds to the OpenRC restart. Reemote's convenience `restart_handler` targets **systemd**, so it is not the right factory for OpenRC.

## Monitoring, failures and scheduled automation

Host inventory reads come back as typed Reemote facts. This read-only example prints a host summary without a template file:

```python
# inventory_summary.py
import asyncio

from configure import INVENTORY
from reemote import Host, gather_fact, hardware, server


async def main():
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        names = await gather_fact(hosts, server.Hostname)
        distributions = await gather_fact(hosts, server.LinuxDistribution)
        memory = await gather_fact(hosts, hardware.Memory)
        for host in hosts:
            print(host.name, names[host.name], distributions[host.name], memory[host.name])
    finally:
        for host in hosts:
            await host.aclose()


asyncio.run(main())
```

`gather_fact` reads every host concurrently and returns a dictionary keyed by host name. `hardware.Memory` uses `vmstat`, supplied by Alpine's `procps-ng` package and installed in the baseline above. This uses the same Docker inventory as `configure.py`, so it can run locally; substitute the SSH inventory by loading `inventory.json` as shown earlier. Notice the explicit `aclose()`: unlike `run()` and `gather_action()`, the fact fan-out does not own or close the hosts you give it.

Actions cover a primary/fallback probe pattern without special control-flow directives for capturing or tolerating failures. A non-zero exit is returned as data:

```python
# fallback.py
import asyncio

from configure import INVENTORY
from reemote import Host, Shell, gather_action


async def main():
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    by_name = {host.name: host for host in hosts}
    primary = await gather_action(
        hosts, Shell, command="test -x /opt/app/primary-task.sh"
    )
    for name, result in primary.items():
        if result["exit_status"] != 0:
            fallback = await gather_action(
                [by_name[name]],
                Shell,
                command="test -x /opt/app/fallback-task.sh",
            )
            print(name, "fallback", fallback[name])
        else:
            print(name, "primary available")


asyncio.run(main())
```

This probes for executables rather than executing them; a failed probe is expected and does not abort the script. A connection failure still raises `HostConnectionError`, which is a transport failure rather than a command result. In a real workflow, run the selected task with `gather_action` and inspect its returned exit status too.

The weekly compliance job in `configure.py` uses `crontab.crontab`; the script itself is installed by `stage_scan.py`. The cron operation manages the invoking user's table and preserves unrelated entries. Because the Docker container runs as root, this is root's table.

## Test the examples, then check convergence

The scripts in this article were exercised against Alpine 3.20 with Podman. The sequence was:

```bash
uv run python examples/articles/alpine/hello.py
uv run python examples/articles/alpine/bootstrap.py
# Create alpine-lab with --cap-add=NET_ADMIN from the printed image ID.
uv run python examples/articles/alpine/stage_scan.py
uv run python examples/articles/alpine/configure.py
uv run python examples/articles/alpine/configure.py
uv run python examples/articles/alpine/restart_ssh.py
uv run python examples/articles/alpine/inventory_summary.py
uv run python examples/articles/alpine/fallback.py
```

The first configuration run reports changes. On the second, the stateful rule, package, file and OpenRC operations converge. Two changes are expected in this lab even on a converged target. `apk.update` is a stateless index refresh, so it reports a change every time. `iptables.save` compares the complete `iptables-save` output, including chain-policy packet counters; traffic can therefore make it report drift even when every rule is unchanged. The repeated run still proves that the typed rule requests converge — “the command ran” alone is not evidence of idempotence.

The SSH inventory was schema-validated with `Host.from_inventory`; the documentation address was not contacted. The repository's SSH examples were also applied against the real Alpine entry in `inventory.json`. `hello.py`, `bootstrap.py` and `configure.py` were run twice: their stateful operations reported changes on the first run and no change on the second. `apk.update` remains the expected exception because it is a stateless index refresh. `stage_scan.py` installed the cron prerequisite, and `firewall.py` probed the kernel and skipped successfully because that host has no netfilter support.

## What Reemote changes

The destination vocabulary is the point: `apk.packages` for Alpine packages, `openrc.service` instead of hoping a generic service abstraction picks the right init system, `files.install` for complete content, `files.transform` for protected edits, and `iptables.rule` plus `iptables.save` for firewall state and persistence.

What disappears is the Python bootstrap on the managed node and the callback-output parsing. What remains is a deploy you can import, unit-test, await, and inspect through `plans`, `report.entries` and structured facts. Alpine is still Alpine — you still need to understand `apk`, OpenRC and the difference between a container and a booted host — but the orchestration is now the same Python code as the rest of your system.

## References

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
