# Managing firewalld with Python

firewalld is a stateful Linux firewall manager: it groups interfaces and source networks into zones, describes allowed traffic through services, ports and richer rules, and keeps separate runtime and permanent configurations. Reemote is a pure-Python configuration-management library whose generators yield operations over SSH or a container connection; its [firewalld module](https://reemote.org/modules/firewalld/) reads typed facts and manages those firewall objects through `firewall-cmd`. Reemote needs no agent or Python interpreter of its own on the target, although firewalld has its own distribution-packaged dependencies. This article starts with the canonical container quickstart, then builds a persistent Ubuntu lab with zones, application services, source-limited access, forwarding, inspection and cleanup.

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); this article uses SSH for that part of the workflow.

## Inventory for real Ubuntu hosts

These examples use real machines from the repository's SSH inventory, not an implicit localhost or disposable containers. Here are two Ubuntu entries. Save an equivalent array as `inventory.json`:

```json
[
  {
    "host": "ubuntu24",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.114",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  },
  {
    "host": "ubuntu22",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.115",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Replace the addresses, login and key with your own. Verify each fingerprint and populate `~/.ssh/known_hosts`; do not turn off host-key checking to bypass a connection error. The login needs passwordless sudo for firewall and service changes. See the [SSH connector](https://reemote.org/connectors/ssh/) and [host reference](https://reemote.org/hosts/) for transport and privilege settings.

Use a dedicated, console-accessible lab with systemd, D-Bus and kernel netfilter support. Installing firewalld may start it immediately through package scripts, before an explicit service operation runs. Starting it can change reachability for every application, not just SSH. Do not enable it alongside an active UFW configuration or another independently managed firewall; reconcile those policies first. These examples never disable an existing firewall manager for you. Every script that queries the daemon converges it first, so even a preview on a fresh lab host installs the package and starts it: treat a first preview run as a firewall-affecting change and keep console access.

Reserve `reemote-dev`, `reemote-test`, the service definition `reemote-app`, and `/tmp/reemote-firewalld-article` exclusively for this tutorial. The two source networks, `192.0.2.0/24` and `198.51.100.0/24`, are documentation ranges, not the inventory's management network. Confirm that your lab does not route real clients through them. The examples do not bind a real interface, change the default zone, remove SSH, or change the `public` zone. Their rules therefore demonstrate configuration, not end-to-end reachability for the inventory's ordinary clients.

A dedicated zone is not a sandbox for a **reload**. Reload applies the host's entire permanent configuration and discards runtime-only changes, including unrelated ones. It normally preserves connection tracking, but that is not a guarantee that a new SSH connection will work. Audit both scopes, preserve the required management access permanently, keep console access, and stop if you cannot accept the global effect. Scripts that can reload require `--allow-reload` as well as `--apply`.

## Runnable examples for the inventory Ubuntu hosts

Clone the repository and configure its `inventory.json`:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync
```

The scripts under [`examples/articles/firewalld/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/firewalld/) select entries whose `family` is `Ubuntu`, reject container connections for this lab, and accept `--inventory /path/to/inventory.json`. Names and tags do not determine eligibility. An inventory with no Ubuntu entries makes no connections and reports that there is nothing to do. All mutating scripts preview by default; `--apply` authorizes changes.

Every script that runs `firewall-cmd` brings its own prerequisite to the host first: it hands the installer's `provision` pass to the shared runner, which installs the package and starts and enables the daemon before the first fact read. Both steps are idempotent, so a host that already carries firewalld sends nothing on that pass. Only the greeting script and the installer itself skip it, and the installer is where the same two waves are shown.

| Example | Article concept |
| --- | --- |
| [`firewalld_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_hello.py) | Canonical content writes on persistent SSH hosts |
| [`firewalld_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_install.py) | Install the package, then start and enable its daemon: the prerequisite pass the rows below run |
| [`firewalld_zones.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_zones.py) | Define two zones, conditionally reload, associate source networks |
| [`firewalld_rules.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_rules.py) | Named services, TCP ports, UDP ranges and explicit removal |
| [`firewalld_application.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_application.py) | A reusable service definition published into two zones |
| [`firewalld_advanced.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_advanced.py) | Rich rules, local forwarding and an ICMP block |
| [`firewalld_runtime.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_runtime.py) | A runtime-only opening and its explicit withdrawal |
| [`firewalld_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_inspect.py) | Read both configurations and check the completed baseline |
| [`firewalld_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_cleanup.py) | Withdraw lab objects without uninstalling the daemon |

Keep the shared [`firewalld_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/firewalld/firewalld_article_common.py) beside the scripts. It holds the reserved names, subnet table, inventory loader, prerequisite pass, preflight and runner. Each daemon script passes `provision` to the runner, which applies it for real before previewing. That order is not an oversight: a preview gathers its facts over SSH, so on a host with no `firewall-cmd` it is the read-only phase that fails first, with a missing-command error rather than a plan. Converging the daemon is the one pass a script makes without `--apply`, and the runner prints it as its own section. The preflight then requires a running daemon, and the rule scripts additionally require both lab zones in both scopes. Those zones stay behind `firewalld_zones.py --apply`, so a missing zone still fails before any deploy begins, rather than being mistaken for a converged empty firewall.

## Zones, services and two configurations

I find it easier to reason about a firewall by separating classification from permission. A source network or interface decides which zone receives traffic. The services, ports and rules inside that zone decide what the host accepts. Attaching a source to a zone does **not** itself allow all traffic from that source.

A service definition is a named bundle of destination ports and protocols, with optional helper settings. The built-in `http` service normally describes TCP/80; our application service will describe TCP/8080 and TCP/8443. Enabling a service in a zone opens those listeners to traffic classified into that zone; it does not install or start a web server. Conversely, starting a daemon with systemd does not publish it through the firewall.

The default zone handles traffic not otherwise classified. Common preconfigured zones include `public`, `internal`, `dmz`, `drop` and `trusted`, but their actual contents belong to the installed distribution and local configuration. Do not assume the word `public` proves SSH is allowed. A custom zone with target `default` retains firewalld's normal handling of otherwise-unmatched traffic; it is not the same as `ACCEPT`, and it is not a blanket instruction to drop every packet, including essential control traffic.

The other separation is time:

- **Runtime** is the live configuration. Runtime-only changes are lost on reload or restart.
- **Permanent** is the saved configuration used at startup and reload. A permanent-only CLI edit does not by itself update the running rules.
- **Reload** replaces runtime with permanent configuration. It is not a per-zone action and is not a harmless way to finish every task.

Zone rules primarily describe inbound traffic to the host. They are not a complete outbound policy. Inter-zone routing and host-output restrictions involve policies, routing and application requirements; the [firewalld concepts](https://firewalld.org/documentation/concepts.html) explain those boundaries. This lab is not a production gateway or a complete host-hardening policy.

## The Reemote modules

The [firewalld module](https://reemote.org/modules/firewalld/) separates object definitions from zone membership. `zone` creates or removes a permanent zone and manages its target and display text. `service` creates a permanent service definition; `zone_service` attaches a service to a zone. `port`, `source`, `interface`, `rich_rule`, `icmp_block` and `forward_port` manage individual entries. Boolean operations such as `masquerade`, `forward` and `icmp_block_inversion` manage their corresponding switches. `default_zone` changes the fallback zone immediately and persistently; it is deliberately not used in this SSH lab.

`FirewalldStatus` reports daemon state and version. `FirewalldDefaultZone` returns the fallback zone name. `FirewalldZones` returns structured zone records containing sources, interfaces, services, ports, forwarding and rich rules; its `permanent` argument selects the scope. `FirewalldServices` reads permanent service definitions. The module also exposes IP-set and policy facts. Policy inspection is not a claim that this module offers a policy-writing operation.

The supporting modules have distinct jobs. [apt](https://reemote.org/modules/apt/) installs the Ubuntu package. [systemd](https://reemote.org/modules/systemd/) starts and enables the daemon. [files](https://reemote.org/modules/files/) implements the greeting and removes its lab directory. A firewall service definition and a systemd service are different objects even though both APIs use the word `service`.

Requests are built with `op()`: `name`, `sudo=True` and `when=is_ubuntu` are request metadata; the operation supplies the domain parameters. Sequences passed to operations are tuples so arguments remain hashable. Python loops replace task loops, and a shared generator can let each application declare its own firewall requirements without a template directory or an imperative shell probe.

### Translating the task semantics

| Intent in a task-based deploy | Reemote expression | Scope and caveat |
| --- | --- | --- |
| Allow or remove a named service | `firewalld.zone_service`, `present=True` or `False` | Both runtime and permanent by default |
| Allow a port or range | `firewalld.port`, with `port="9100/tcp"` | Include the protocol in the string |
| Associate a source network | `firewalld.source` | Classifies traffic; does not imply unrestricted trust |
| Create a zone | `firewalld.zone` | Permanent definition; reload before runtime membership |
| Define application listeners | `firewalld.service`, with a tuple of ports | Permanent, additive definition; reload before publishing |
| Apply a rich rule | `firewalld.rich_rule`, with `rule=...` | Exact comparison with the daemon's printed representation |
| Temporary opening | A membership operation with `permanent=False` | Runtime-only, without a built-in expiry timer |
| Notify a reload handler | `checkpoint` followed by `changed_hosts` | Reload only the hosts whose definitions changed |
| Read state without changing it | `gather_fact` or a `fact` barrier | Typed data, not a shell-output regular expression |

Ansible's `permanent: true` plus `immediate: true` corresponds to the normal dual-scope membership operation here. Do not copy `state`, `immediate`, `offline` or `timeout` into a Reemote request: they are not the equivalent parameter schema. The membership operations do not offer a permanent-only mode, and `permanent=False` does not promise automatic expiry. Object creation is permanent-only because of firewalld's own CLI contract.

The ordinary [two-phase runner](https://reemote.org/drivers/) previews a deploy before applying it. These SSH examples use `run_waves` where a later step needs an earlier mutation to have completed. A [checkpoint](https://reemote.org/stages/) returns the actual wave report, and a `fact` barrier reads fresh state. **A wave dry run stops at the first barrier and marks later work unknown.** It never simulates a successful package installation or reload to invent a complete preview. Review the later code as well as the visible plan; `--apply` authorizes the full script.

## Start with persistent host state

The quickstart's two writes now live under the reserved greeting directory. The second invocation sees the first one's files, so it can demonstrate a genuine no-change result without touching the firewall.

<!-- example:firewalld_hello.py:start -->

```python
# firewalld_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical pair on persistent Ubuntu SSH hosts.

Two ``files.install`` requests write a greeting and the host name into
``HELLO_DIR``, each guarded ``when=is_ubuntu``. Because it touches no daemon,
this row runs ``execute`` without a ``provision`` argument, so it previews and
applies like any other canonical hello.

Run it with::

    uv run python examples/articles/firewalld/firewalld_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    HELLO_DIR,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.install, name="Write a greeting", content="Hello from reemote!\n",
             dest=f"{HELLO_DIR}/hello.txt", mode="0644", when=is_ubuntu)
    yield op(files.install, name="Record the host name", content=f"written on {host.name}\n",
             dest=f"{HELLO_DIR}/host.txt", mode="0644", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_hello.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_hello.py
uv run python examples/articles/firewalld/firewalld_hello.py --apply
uv run python examples/articles/firewalld/firewalld_hello.py --apply
```

## Install before asking the daemon questions

The installation example separates the package wave from the service wave. Its preview can run on a machine without `firewall-cmd`: it plans the package operation and stops at the checkpoint. Applying installs firewalld before asking systemd to start and enable its service. `provision` is those same two waves, and every other daemon script awaits it ahead of its own preview, so running this script first is convenient rather than required.

<!-- example:firewalld_install.py:start -->

```python
# firewalld_install.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and enable firewalld, the prerequisite every daemon row converges.

The deploy is two waves -- ``apt.packages`` for the daemon, a ``checkpoint``
once the package exists, then ``systemd.service`` to start and enable it -- all
``sudo``/``when=is_ubuntu``. Its ``provision`` coroutine is handed to every
other script's ``execute`` so the prerequisite runs (idempotently, planning
nothing on a converged host) ahead of their previews.

Run it with::

    uv run python examples/articles/firewalld/firewalld_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, checkpoint, op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    converge,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    if not is_ubuntu(host):
        return
    yield op(apt.packages, name="Install firewalld", packages=("firewalld",),
             sudo=True, when=is_ubuntu)
    yield checkpoint("Package installed; service is now available")
    yield op(systemd.service, name="Start and enable firewalld", service="firewalld",
             running=True, enabled=True, sudo=True, when=is_ubuntu)


async def provision(inventory):
    """Bring up the daemon the other scripts read, ahead of their previews.

    Each script that runs ``firewall-cmd`` passes this function to ``execute`` as
    its ``provision`` argument, so the prerequisite is visible at the call site and
    the same two waves ``main`` applies converge the host first. Both are
    idempotent: a host that already has the package and a running, enabled daemon
    plans and sends nothing, so the cost on a converged lab is two fact reads.
    """
    await converge(inventory, deploy)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_install.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_install.py
uv run python examples/articles/firewalld/firewalld_install.py --apply
```

Starting a firewall is an acknowledgement you make by running the script, and it is not a technical lockout guarantee. Check console access, the management port, existing policy and other firewall managers first. `apt.packages` does not refresh an expired package index implicitly in this example; ensure the lab has usable distribution package metadata. Because the other daemon scripts converge this prerequisite themselves, a preview on a host that lacks firewalld installs and starts it before planning anything; the greeting script is the only one that touches no daemon state. The final cleanup deliberately leaves the package installed and service enabled: deciding whether to stop a host's firewall is a separate administrative decision.

## Build the common zone layer

The common layer is a table of zone names and source networks. The script creates both definitions, waits at a checkpoint, reloads once if either changed on that host, then attaches the source networks. The runtime fact also detects a missing runtime zone after an interrupted earlier run.

<!-- example:firewalld_zones.py:start -->

```python
# firewalld_zones.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create two lab zones, reload on change, then classify documentation subnets.

``firewalld.zone`` defines the two reserved zones targeting ``default``; a
``checkpoint`` plus a ``FirewalldZones`` fact then issues ``firewalld.reload``
only when a definition changed or a zone is missing from the runtime, before
``firewalld.source`` classifies the documentation ``SOURCES`` subnets into
them. Everything is ``sudo``/``when=is_ubuntu`` and gated through
``authorize_reload``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_zones.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, fact, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    SOURCES,
    ZONES,
    authorize_reload,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, force_reload=False):
    def deploy(host):
        if not is_ubuntu(host):
            return
        names = tuple(f"Define {zone}" for zone in ZONES)
        for zone, name in zip(ZONES, names):
            yield op(firewalld.zone, name=name, zone=zone, target="default",
                     description="Reserved for the Reemote firewalld article",
                     sudo=True, when=is_ubuntu)
        report = yield checkpoint("Zone definitions written")
        runtime = yield fact(firewalld.FirewalldZones)
        if (force_reload or host.name in changed_hosts(report, names)
                or any(zone not in runtime for zone in ZONES)):
            yield op(firewalld.reload, name="Load the lab zones", sudo=True, when=is_ubuntu)
        for zone, source in zip(ZONES, SOURCES):
            yield op(firewalld.source, name=f"Classify {source}", zone=zone,
                     source=source, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_zones.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_zones.py
uv run python examples/articles/firewalld/firewalld_zones.py --apply --allow-reload
```

The shared tuples pair `reemote-dev` with `192.0.2.0/24`, and `reemote-test` with `198.51.100.0/24`. A second run leaves both definitions and memberships alone and does not reload. On a mixed fleet, a definition change on one host does not reload the others. This is the useful part of a handler: its trigger is a real reported change, not merely reaching the end of a script.

Real interface assignment is possible with `firewalld.interface`, which can move an interface from another zone. It is intentionally absent here: moving the device carrying SSH can lock you out, and NetworkManager connection profiles can also own that assignment. Do not substitute your management interface into a copied lab request without coordinating the profile, allowed services and recovery path.

## Allow services and ports, retire explicit entries

Once both zones exist at runtime, membership operations can update each scope independently. HTTP and HTTPS use named definitions. Monitoring uses a TCP port; the UDP range demonstrates the range syntax. Removal is explicit and limited to FTP and TCP/9000 inside the reserved zones.

<!-- example:firewalld_rules.py:start -->

```python
# firewalld_rules.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Allow named services and ports in the lab; remove obsolete openings.

For each ``ZONES`` entry the deploy permits the ``http``/``https`` services and
the ``9100/tcp`` and ``5000-5010/udp`` ports with ``firewalld.zone_service``
and ``firewalld.port``, then retires the obsolete ``ftp`` service and
``9000/tcp`` port via ``present=False``. All are ``sudo``/``when=is_ubuntu``
and require both zones before the shared installer converges them.

Run it with::

    uv run python examples/articles/firewalld/firewalld_rules.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import ZONES, execute, is_ubuntu, load_inventory, parser
from firewalld_install import provision


def deploy(host):
    for zone in ZONES:
        for service in ("http", "https"):
            yield op(firewalld.zone_service, name=f"Allow {service} in {zone}",
                     zone=zone, service=service, sudo=True, when=is_ubuntu)
        for port in ("9100/tcp", "5000-5010/udp"):
            yield op(firewalld.port, name=f"Allow {port} in {zone}", zone=zone,
                     port=port, sudo=True, when=is_ubuntu)
        yield op(firewalld.zone_service, name=f"Retire FTP in {zone}", zone=zone,
                 service="ftp", present=False, sudo=True, when=is_ubuntu)
        yield op(firewalld.port, name=f"Retire 9000/tcp in {zone}", zone=zone,
                 port="9000/tcp", present=False, sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_rules.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_rules.py
uv run python examples/articles/firewalld/firewalld_rules.py --apply
```

No reload follows this script: each requested entry is applied permanently and at runtime. If only the runtime scope drifted, only that scope needs a command. Unmentioned entries are preserved. Removing a port opening is not an explicit deny: a service, rich rule or other applicable policy may still permit the same traffic. Likewise, do not indiscriminately remove distribution services such as `dhcpv6-client` just because a short example does not need them.

## Let an application describe its listeners

I prefer to keep the application bundle separate from the zones that publish it. The same bundle can then be exposed to development and testing without duplicating its port list. Here the shared constants are `SERVICE = "reemote-app"` and `APP_PORTS = ("8080/tcp", "8443/tcp")`.

<!-- example:firewalld_application.py:start -->

```python
# firewalld_application.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Define an application port bundle, reload on change, publish to both zones.

``firewalld.service`` defines the ``reemote-app`` bundle exposing
``APP_PORTS``; a ``checkpoint`` plus ``changed_hosts`` then issues
``firewalld.reload`` only when the definition actually changed (or under
``--force-reload``), before ``firewalld.zone_service`` publishes it into both
``ZONES``. Everything is ``sudo``/``when=is_ubuntu`` and guarded through
``authorize_reload``, which demands ``--allow-reload`` with ``--apply``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_application.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    APP_PORTS,
    SERVICE,
    ZONES,
    authorize_reload,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, force_reload=False):
    def deploy(host):
        if not is_ubuntu(host):
            return
        yield op(firewalld.service, name="Define the application", service=SERVICE,
                 ports=APP_PORTS, short="Reemote application",
                 description="Application listeners for the firewalld article",
                 sudo=True, when=is_ubuntu)
        report = yield checkpoint("Application definition written")
        if force_reload or host.name in changed_hosts(report, ("Define the application",)):
            yield op(firewalld.reload, name="Load the application definition",
                     sudo=True, when=is_ubuntu)
        for zone in ZONES:
            yield op(firewalld.zone_service, name=f"Publish the application in {zone}",
                     zone=zone, service=SERVICE, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_application.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_application.py
uv run python examples/articles/firewalld/firewalld_application.py --apply --allow-reload
```

`firewalld.service` manages the definition through the CLI, so this bundle needs no hand-rendered XML. The checkpoint plays the role of a handler flush: reload the changed definition **before** referencing its runtime service name. `zone_service` then publishes it into each zone. No listener process is started.

Definition membership is **additive**. Deleting `8443/tcp` from `APP_PORTS` does not remove that port from an existing definition. For an incompatible bundle change, introduce a new service name, switch its zone memberships and retire the old definition after removing all references. The module does not accept every possible service-XML element as an operation keyword; use the documented schema rather than inventing a `destination` parameter.

The reload trigger records changes in the current run, not a durable transaction journal. If an apply failed after saving the definition but before reloading it, a rerun may find an unchanged permanent definition and a stale runtime copy. After inspecting both states and accepting the host-wide impact, use the explicit recovery flag:

```bash
uv run python examples/articles/firewalld/firewalld_application.py --apply --allow-reload --force-reload
```

`--force-reload` deliberately reports a change every time. It is a recovery tool, not part of the convergence loop. Zone and cleanup scripts accept the same option.

## Add a source-limited rule and local forwarding

The database rule accepts TCP/5432 only from `192.0.2.10/32` within the development zone. That claim depends on the lab not having a separate unrestricted TCP/5432 opening. A narrow accept rule does not override a broader allow elsewhere. The string is already in the canonical form expected from `firewall-cmd`:

`rule family="ipv4" source address="192.0.2.10/32" port port="5432" protocol="tcp" accept`

<!-- example:firewalld_advanced.py:start -->

```python
# firewalld_advanced.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add source-limited database access, local port forwarding and an ICMP block.

Three ``firewalld`` requests layer on the baseline zones: ``rich_rule`` accepts
5432/tcp only from the ``RICH_RULE`` source in ``ZONES[0]``, ``forward_port``
redirects 18081/tcp to 8080 on the loopback, and ``icmp_block`` drops echo-
request in ``ZONES[1]``. All are ``sudo``/``when=is_ubuntu`` and run behind the
shared installer's ``provision`` pass, which requires both zones to exist.

Run it with::

    uv run python examples/articles/firewalld/firewalld_advanced.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    RICH_RULE,
    ZONES,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def deploy(host):
    yield op(firewalld.rich_rule, name="Allow the database client", zone=ZONES[0],
             rule=RICH_RULE, sudo=True, when=is_ubuntu)
    yield op(firewalld.forward_port, name="Redirect the lab listener", zone=ZONES[0],
             port="18081", protocol="tcp", to_port="8080", to_addr="",
             sudo=True, when=is_ubuntu)
    yield op(firewalld.icmp_block, name="Block echo requests in testing",
             zone=ZONES[1], icmp_type="echo-request", sudo=True, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy,
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_advanced.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_advanced.py
uv run python examples/articles/firewalld/firewalld_advanced.py --apply
```

Reemote compares rich rules exactly as the daemon prints them. Different quoting or attribute order can prevent convergence even when two strings describe similar rules. Inspect the result, and use that canonical representation in the desired configuration. The IPv4 rule says nothing about IPv6; a dual-stack production policy must account for both families.

The forwarding operation redirects TCP/18081 to TCP/8080 **on the same host**. The explicit `to_addr=""` retains the empty `:toaddr=` field that `firewall-cmd` prints; with the module's exact membership comparison, this spelling lets repeated runs converge. It neither starts the destination listener nor forwards to another machine. Remote-address forwarding additionally needs a working route, permitted forwarding and an appropriate return path; masquerading is one way to provide source NAT when the backend cannot route replies directly. `firewalld.masquerade` does not implicitly turn this example into a complete router.

The testing zone also blocks `echo-request`. That is a targeted demonstration, not advice to block all ICMP: path-MTU discovery and IPv6 neighbour discovery depend on control traffic. ICMP-block inversion is a separate switch and changes the meaning of the list; leave it off for this example.

## Make a temporary opening explicit

This example opens TCP/18080 at runtime only. Both applying it twice and removing it twice converge. No expiry timer is implied, so the separate withdrawal command is part of the workflow.

<!-- example:firewalld_runtime.py:start -->

```python
# firewalld_runtime.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Open a runtime-only lab port, or remove it explicitly with --remove.

A single ``firewalld.port`` request manages ``TEMP_PORT`` in ``ZONES[0]`` with
``permanent=False`` so the opening lives only in the runtime, and ``--remove``
flips it to ``present=False`` to withdraw it. It is ``sudo``/``when=is_ubuntu``
and runs after the installer provisions the required zones.

Run it with::

    uv run python examples/articles/firewalld/firewalld_runtime.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    TEMP_PORT,
    ZONES,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, present=True):
    def deploy(host):
        yield op(firewalld.port, name="Manage the temporary listener", zone=ZONES[0],
                 port=TEMP_PORT, present=present, permanent=False, sudo=True, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--remove", action="store_true", help="withdraw the runtime opening")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory), build_deploy(present=not args.remove),
                         apply_changes=args.apply, provision=provision, required_zones=ZONES)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_runtime.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_runtime.py --apply
uv run python examples/articles/firewalld/firewalld_runtime.py --apply
uv run python examples/articles/firewalld/firewalld_runtime.py --remove --apply
uv run python examples/articles/firewalld/firewalld_runtime.py --remove --apply
```

Run temporary experiments after the definition-reload steps: a later reload discards them. Do not use `runtime_to_permanent` merely to preserve this one port; that saves the host's entire runtime configuration, including unrelated experiments. An explicit permanent membership request is the controlled way to make a chosen opening durable.

## Inspect both scopes, not just the default zone

The inspection script reads daemon status, the default zone, and every zone in both configurations. `--services` also enumerates permanent service definitions; it is optional because that can be noticeably slower on a daemon shipping hundreds of definitions. Fact types are read sequentially, with hosts gathered concurrently within each call. All connections are closed even when a read or check fails. The script runs the installer's `provision` pass before reading, so it reports on a host that arrived without firewalld rather than failing on a missing `firewall-cmd`.

<!-- example:firewalld_inspect.py:start -->

```python
# firewalld_inspect.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read daemon, default zone, both rule scopes and optional service definitions.

Built ``mutating=False``, ``collect`` provisions the daemon then gathers
``FirewalldStatus``, ``FirewalldDefaultZone`` and ``FirewalldZones`` for both
runtime and permanent scopes (and ``FirewalldServices`` under ``--services``),
printing the mapping as JSON. ``--check`` asserts the full configured baseline
-- zones, sources, services, ports, the rich rule, forward port and ICMP block
-- so an incomplete lab surfaces as a raised error rather than silent drift.

Run it with::

    uv run python examples/articles/firewalld/firewalld_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, firewalld, gather_fact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    APP_PORTS,
    RICH_RULE,
    SERVICE,
    SOURCES,
    ZONES,
    load_inventory,
    parser,
)
from firewalld_install import provision


async def collect(inventory, *, services=False):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        result = {
            "status": await gather_fact(hosts, firewalld.FirewalldStatus),
            "default_zone": await gather_fact(hosts, firewalld.FirewalldDefaultZone),
            "runtime": await gather_fact(hosts, firewalld.FirewalldZones),
            "permanent": await gather_fact(hosts, firewalld.FirewalldZones, permanent=True),
        }
        if services:
            result["services"] = await gather_fact(hosts, firewalld.FirewalldServices)
        return result
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def check(data):
    for name, status in data["status"].items():
        if not status["running"]:
            raise RuntimeError(f"{name}: firewalld is not running")
        for scope in ("runtime", "permanent"):
            for zone, source in zip(ZONES, SOURCES):
                record = data[scope][name].get(zone)
                if (record is None or source not in record["sources"]
                        or not {"http", "https", SERVICE} <= set(record["services"])
                        or not {"9100/tcp", "5000-5010/udp"} <= set(record["ports"])
                        or "ftp" in record["services"] or "9000/tcp" in record["ports"]):
                    raise RuntimeError(f"{name}: incomplete baseline in {scope}/{zone}")
            dev, test = (data[scope][name][zone] for zone in ZONES)
            if (RICH_RULE not in dev["rich_rules"]
                    or "port=18081:proto=tcp:toport=8080:toaddr=" not in dev["forward_ports"]
                    or "echo-request" not in test["icmp_blocks"]):
                raise RuntimeError(f"{name}: incomplete advanced rules in {scope}")
        if "services" in data:
            definition = data["services"][name].get(SERVICE)
            if definition is None or not set(APP_PORTS) <= set(definition["ports"]):
                raise RuntimeError(f"{name}: incomplete application definition")


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--services", action="store_true", help="also read all service definitions")
    cli.add_argument("--check", action="store_true", help="require the configured lab baseline")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    await provision(inventory)
    data = await collect(inventory, services=args.services)
    print(json.dumps(data, indent=2, sort_keys=True))
    if args.check:
        check(data)
    return data


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_inspect.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_inspect.py --services --check
```

`--check` verifies the baseline built by the zones, rules, application and advanced examples, and fails on missing entries or the explicitly retired openings. With `--services` it checks the application's permanent port bundle too. The optional runtime experiment is not required. The check does not reject every additional rule, prove that a process is listening, or test network reachability. Inspect unexpected broad allows and verify traffic from a client actually classified into the intended zone before treating a production migration as complete.

## Remove only what the lab owns

Cleanup checks for a lab zone used as the default, real interface bindings, unexpected source networks and direct service use by another zone before removing anything on that host. It unpublishes the service, deletes the two permanent zones and custom definition, reloads to withdraw their runtime state, then removes the greeting directory. A second pass changes nothing.

<!-- example:firewalld_cleanup.py:start -->

```python
# firewalld_cleanup.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only reserved lab objects; leave the installed daemon and policy alone.

The deploy reads the runtime and permanent ``FirewalldZones`` and the default
zone as facts, then refuses (raises) if a lab zone is the default or any zone
carries non-lab bindings or reuses ``SERVICE``. Only after those guards pass
does it unpublish ``zone_service``, remove the zones and service, conditionally
``reload``, and delete the greeting directory, all ``sudo``/``when=is_ubuntu``.

Run it with::

    uv run python examples/articles/firewalld/firewalld_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, checkpoint, fact, files, firewalld, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from firewalld_article_common import (
    HELLO_DIR,
    SERVICE,
    SOURCES,
    ZONES,
    authorize_reload,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from firewalld_install import provision


def build_deploy(*, force_reload=False):
    def deploy(host):
        if not is_ubuntu(host):
            return
        runtime = yield fact(firewalld.FirewalldZones)
        permanent = yield fact(firewalld.FirewalldZones, permanent=True)
        default = yield fact(firewalld.FirewalldDefaultZone)
        if default in ZONES:
            raise RuntimeError("refusing to remove a lab zone used as the default")
        for records in (runtime, permanent):
            for zone, record in records.items():
                if zone in ZONES:
                    if record["interfaces"] or set(record["sources"]) - set(SOURCES):
                        raise RuntimeError(f"{zone}: non-lab bindings; refusing cleanup")
                elif SERVICE in record["services"]:
                    raise RuntimeError(f"{zone}: non-lab use of {SERVICE}; refusing cleanup")
        for zone in ZONES:
            yield op(firewalld.zone_service, name=f"Unpublish {zone}", zone=zone,
                     service=SERVICE, present=False, sudo=True, when=is_ubuntu)
            yield op(firewalld.zone, name=f"Remove {zone}", zone=zone,
                     present=False, sudo=True, when=is_ubuntu)
        yield op(firewalld.service, name="Remove the application definition", service=SERVICE,
                 present=False, sudo=True, when=is_ubuntu)
        report = yield checkpoint("Lab definitions removed")
        names = (*tuple(f"Remove {zone}" for zone in ZONES), "Remove the application definition")
        if (force_reload or host.name in changed_hosts(report, names)
                or any(zone in runtime for zone in ZONES)):
            yield op(firewalld.reload, name="Withdraw the runtime lab", sudo=True, when=is_ubuntu)
        yield op(files.directory, name="Remove the greeting directory", path=HELLO_DIR,
                 present=False, when=is_ubuntu)
    return deploy


async def main(argv=None):
    cli = parser(__doc__, reloads=True)
    args = cli.parse_args(argv)
    authorize_reload(cli, args)
    return await execute(load_inventory(args.inventory),
                         build_deploy(force_reload=args.force_reload),
                         apply_changes=args.apply, provision=provision)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:firewalld_cleanup.py:end -->

```bash
uv run python examples/articles/firewalld/firewalld_cleanup.py
uv run python examples/articles/firewalld/firewalld_cleanup.py --apply --allow-reload
uv run python examples/articles/firewalld/firewalld_cleanup.py --apply --allow-reload
```

Its preview stops at the opening fact barrier, before deletion can be planned. Review the inspected bindings and the deletion code, not an imagined full dry-run plan. The checks are useful guardrails, not exhaustive dependency discovery: do not reference these reserved names from external policies or rich rules. Operations across hosts are not a transaction; a failure on one host is not an automatic rollback of another.

The cleanup does not flush the ruleset, reset the default zone, stop firewalld, uninstall packages or revert other administrators' changes. Its reload still has the global effect described earlier. If the lab's daemon was installed solely for the exercise, retire it separately using your host's original policy and console access.

## Test the examples and check convergence

The offline suite executes the canonical fence and each SSH script against persistent simulated hosts. It checks scope differences, handler ordering, family selection, read-only previews, failure paths, cleanup boundaries and the documented command sequences. It also pins the canonical text to the Alpine article and the Python fences to the runnable files:

```bash
uv run pytest -q tests/articles/test_firewalld_article_examples.py
```

Run the persistent baseline after reviewing the previews. There is no separate provisioning step to remember: the first script that speaks to the daemon installs and enables it as its own prerequisite pass:

<!-- initial-workflow -->

```bash
uv run python examples/articles/firewalld/firewalld_hello.py --apply
uv run python examples/articles/firewalld/firewalld_zones.py --apply --allow-reload
uv run python examples/articles/firewalld/firewalld_rules.py --apply
uv run python examples/articles/firewalld/firewalld_application.py --apply --allow-reload
uv run python examples/articles/firewalld/firewalld_advanced.py --apply
uv run python examples/articles/firewalld/firewalld_inspect.py --services --check
```

Repeat the same configuration commands without a forced reload:

<!-- converged-workflow -->

```bash
uv run python examples/articles/firewalld/firewalld_hello.py --apply
uv run python examples/articles/firewalld/firewalld_zones.py --apply --allow-reload
uv run python examples/articles/firewalld/firewalld_rules.py --apply
uv run python examples/articles/firewalld/firewalld_application.py --apply --allow-reload
uv run python examples/articles/firewalld/firewalld_advanced.py --apply
```

With no intervening drift, the second pass sends no mutating commands, including no reload. Fact reads and SSH connections still occur. Then run the temporary-port experiment and its removal, followed by cleanup twice. The tests exercise these same lifecycle transitions; they do not substitute for a live packet-flow test or prove that a real kernel supports every feature.

## Implementation summary

The implementation separates three responsibilities: packages and daemon lifecycle, permanent object definitions, and membership rules in each configuration scope. The shared inventory helper selects persistent Ubuntu SSH hosts, requires explicit authorization for mutations, and converges the daemon prerequisite ahead of each preview while every other change stays behind `--apply`. The zone and application generators use checkpoints and change reports to load definitions before publishing rules; ordinary membership operations update only the scopes that differ.

The result is an additive, inspectable deployment expressed in Python: a common zone layer, an application-owned port bundle, narrowly scoped rules, an explicit temporary experiment and an equally explicit retirement path. Facts provide the read-back for convergence, while the example tests protect the command order and the article-to-script contract. The deployment uses the public module API without a separate firewall abstraction. The [module reference](https://reemote.org/modules/firewalld/), [handlers](https://reemote.org/handlers/) and [barriers](https://reemote.org/stages/) describe the underlying APIs in full.

## References

### firewalld background

- [A beginner's guide to firewalld in Linux](https://www.redhat.com/en/blog/beginners-guide-firewalld)
- [An introduction to firewalld rules and scenarios](https://www.redhat.com/en/blog/firewalld-rules-and-scenarios)
- [firewalld concepts: zones, policies and configuration scopes](https://firewalld.org/documentation/concepts.html)
- [firewalld tutorial: beginners to advanced](https://ravi36.medium.com/firewalld-tutorial-beginners-to-advanced-guide-to-linux-firewall-c483b8a41ff8)
- [firewall-cmd manual](https://firewalld.org/documentation/man-pages/firewall-cmd.html)
- [Rich-language rule reference](https://firewalld.org/documentation/man-pages/firewalld.richlanguage.html)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
