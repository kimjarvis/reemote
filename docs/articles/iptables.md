# Managing iptables with Python

iptables configures Linux kernel packet filtering and network address translation: rules decide which packets to accept, drop, log or redirect, while connection tracking lets a firewall recognise related traffic. Reemote is a pure-Python configuration-management library that previews and applies operations over SSH or a container connection; its [iptables module](https://reemote.org/modules/iptables/) reads firewall facts and manages chains, rules and saved rulesets without installing an agent or Python on the target. This article starts with the canonical container quickstart, then builds a persistent Ubuntu and RedHat lab covering service access, source restrictions, rate limiting, NAT, IPv6, snapshots and a rendered firewall configuration.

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

Unlike the throwaway-container quickstart, the migration examples below reuse the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence against persistent host state. The existing-container demonstration mentioned above belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); this article uses SSH for that part of the workflow.

## Inventory for real Ubuntu and RedHat hosts

The lab uses real machines reached over SSH. These two entries correspond to one Ubuntu and one RedHat host in the repository inventory; save an equivalent array as `inventory.json`:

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
    "host": "alma10",
    "family": "RedHat",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.111",
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

Replace the addresses, login and key path with your own. Verify the SSH fingerprints and populate `~/.ssh/known_hosts`; do not disable host-key checking to work around an unknown key. The login needs passwordless sudo for firewall reads and writes. See the [SSH connector](https://reemote.org/connectors/ssh/) and [host reference](https://reemote.org/hosts/) for connection and privilege settings.

Use console-accessible lab machines with working IPv4 and IPv6 netfilter support. A userspace package does not supply missing kernel functionality. Rule operations can require connection-tracking, comment, limit, logging and NAT extensions. A missing binary, denied privilege or unsupported kernel is a failure, not evidence of an empty firewall.

Reserve all six `RMA_*` chains listed in the shared helper and `/var/lib/reemote-iptables-article` exclusively for this lab. The examples leave the user chains **unattached**: no built-in chain jumps into them, so their rules do not filter the host's ordinary traffic. They demonstrate configuration and convergence, not a secured machine or a tested network path. The IPv4 documentation ranges `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, the IPv6 range `2001:db8::/32` and the fictional `rma-wan0`/`rma-wan1` interfaces are not your management network.

Do not attach these lab chains while running the examples. Their preflight rejects existing jumps or gotos into the reserved chains before editing them. That check is not a transaction lock: stop other firewall automation during the exercise. UFW, firewalld, Docker, Kubernetes and a native nftables ruleset may already own parts of the host firewall; these scripts neither disable those managers nor claim ownership of their rules. Whole-table replacement is a separate, explicitly confirmed workflow near the end.

## Runnable examples for the inventory Ubuntu and RedHat hosts

Clone the repository, install its dependencies, and configure its inventory:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync
```

The scripts under [`examples/articles/iptables/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/iptables/) select entries whose `family` is `Ubuntu` or `RedHat`, accept `--inventory /path/to/inventory.json`, and reject container connections for this persistent-host lab. They do not select hosts by name or inventory group. An inventory without Ubuntu or RedHat entries makes no connections. Mutating scripts preview by default; `--apply` authorizes the script's changes.

| Example | Article concept |
| --- | --- |
| [`iptables_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_hello.py) | Canonical writes on persistent SSH hosts |
| [`iptables_install.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_install.py) | Ubuntu and RedHat tooling prerequisites |
| [`iptables_baseline.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_baseline.py) | Loopback, connection tracking, invalid packets and ping |
| [`iptables_services.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_services.py) | SSH, web, database and monitoring sources; remove a stale rule |
| [`iptables_rate_limit.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rate_limit.py) | Ordered rate limiting, logging and insertion |
| [`iptables_nat.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_nat.py) | DNAT, REDIRECT, MASQUERADE, SNAT and forwarding |
| [`iptables_ipv6.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_ipv6.py) | Separate IPv6 rules and essential control traffic |
| [`iptables_snapshot.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_snapshot.py) | Save both families and detect drift |
| [`iptables_rendered.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_rendered.py) | Render, validate and optionally replace the IPv4 filter table |
| [`iptables_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_inspect.py) | Read typed facts and check saved state |
| [`iptables_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_cleanup.py) | Scoped, repeatable teardown |

Keep [`iptables_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/iptables/iptables_article_common.py) beside the scripts. It contains inventory loading, reserved names, the read-only isolation check and the shared runner. The service example also imports the baseline generator from its sibling file. No import opens a connection, so every script's `--help` works without a target.

## Tables, chains and the first terminating verdict

I find it useful to separate three questions: where is the packet going, which matches apply, and what happens when a rule matches? `INPUT` handles packets delivered to the host, `OUTPUT` locally generated packets, and `FORWARD` routed packets. The `filter` table normally decides permission. The `nat` table rewrites addresses or ports, with `PREROUTING` before routing and `POSTROUTING` after routing. There are also `mangle`, `raw` and, where supported, `security` tables for other processing stages.

Within a chain, order matters. An `ACCEPT`, `DROP` or `REJECT` verdict terminates that traversal; `LOG` records a message and continues. `DROP` is silent, whereas `REJECT` returns an error response appropriate to its target options. `RETURN`, or falling off a user chain, resumes its caller. A built-in chain's policy supplies the verdict when traversal reaches its end. User chains do not have a default policy: use explicit rules or return to the caller.

An IPv4 accept is not permission for IPv6. Conversely, a rule in a different backend or another netfilter hook may still reject traffic. On modern Ubuntu, the `iptables` executable commonly uses the nftables compatibility backend; a version fact distinguishes `nf_tables` from `legacy`. Inspect the backend before troubleshooting and do not switch alternatives as an incidental tutorial step.

Changes take effect immediately; there is no iptables daemon to restart. Saving a file and arranging a boot-time restore are separate tasks. NAT normally decides translation for the first packet of a connection, with conntrack carrying that decision thereafter; changing a rule does not necessarily change an already-tracked flow.

## The Reemote modules

The [iptables module](https://reemote.org/modules/iptables/) provides operations for chain lifecycle, built-in policies, individual rules, scoped flushing, counters, snapshots, restoration and IP sets. Its facts answer complementary questions: what chains and policies exist, what rule definitions and ordered counters are present, which backend is selected, which extensions are loaded, and whether a saved ruleset matches the live one. IPv6 uses the same operations with `version=6` and its own fact classes. The API reference documents the complete surface.

The supporting modules each have one job here. [apt](https://reemote.org/modules/apt/) and [dnf](https://reemote.org/modules/dnf/) install the Ubuntu and RedHat tooling. [files](https://reemote.org/modules/files/) writes the greeting and rendered candidate, protects the snapshot directory and removes owned files. [sysctl](https://reemote.org/modules/sysctl/) supplies the optional runtime routing switch. For a production boot loader, [systemd](https://reemote.org/modules/systemd/) can manage the distribution's persistence service separately from rule updates.

Requests use `op()`. `name`, `sudo=True` and `when=is_ubuntu_or_redhat` are [request metadata](https://reemote.org/core/), while the rule arguments describe the desired state. Tuples keep sequence arguments hashable. Ordinary Python loops replace task loops, and `yield from` composes the baseline with application rules.

| Task-based intent | Reemote spelling | Important distinction |
| --- | --- | --- |
| Present or absent rule | `present=True` or `present=False` | Match the complete rule, including its comment |
| Append or insert | `append=True`, `append=False`, or `position=1` | Position applies only to a newly added rule |
| Connection states | `ctstate=("ESTABLISHED", "RELATED")` | Tuple, not a comma-separated string |
| One port or several | `destination_port=22` or `destination_ports=(80, 443)` | Include `protocol`; ranges use the tuple form |
| Select IP family | `version=4` or `version=6` | Not `ip_version="ipv6"` |
| Set the default policy | `iptables.policy` | Built-in chains, not a user-chain attribute |
| Save after changes | `iptables.save` | Its fact-based comparison can skip an unchanged snapshot |
| Upload a complete policy | `files.install`, then validate, then `iptables.restore` | File staging is not activation |

Do not paste Ansible's `state`, `action`, `rule_num` or `ip_version` arguments into an `op()` call. Similar intent does not imply an identical parameter schema. A comment is an audit label, **not a unique replacement key**: changing a port while keeping its comment can add another rule. Remove the old full definition explicitly. Rule management ensures membership; it does not remove unexpected rules, deduplicate existing copies or repair an existing rule's position.

These examples use the [wave runner](https://reemote.org/stages/) where later work needs earlier changes to be real. A checkpoint completes the preceding operations; an action barrier runs validation after file staging. **A wave dry run stops at the first barrier and marks later work unknown.** It does not pretend a chain or file was created. Read the full script as well as the visible preview; `--apply` authorizes its later waves too. Ordinary [two-phase execution](https://reemote.org/drivers/) remains the model within each wave.

## Start with persistent host state

The quickstart's greeting and host-name writes now live in a private, root-owned directory. Directory creation is an extra setup operation; the two content writes are unchanged in purpose. Run this example twice with `--apply`: the second invocation sees the first one's files and should write nothing.

<!-- example:iptables_hello.py:start -->

```python
# iptables_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two writes on persistent Ubuntu and RedHat SSH hosts.

The pair is ``files.directory`` for the root-owned ``LAB_DIR`` (mode ``0700``)
then two ``files.install`` requests writing a greeting and the host name at
mode ``0600``, all ``sudo``/``when=is_ubuntu_or_redhat``. It calls ``execute``
with ``needs_iptables=False`` because it runs no ``iptables`` command, so no
firewall prerequisite is converged.

Run it with::

    uv run python examples/articles/iptables/iptables_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.directory, name="Create the private lab directory", path=LAB_DIR,
             user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.install, name="Write a greeting", content="Hello from reemote!\n",
             dest=f"{LAB_DIR}/hello.txt", mode="0600", sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.install, name="Record the host name", content=f"written on {host.name}\n",
             dest=f"{LAB_DIR}/host.txt", mode="0600", sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply,
                         needs_iptables=False)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_hello.py:end -->

## Install the tools before reading firewall facts

The installer needs only the package-manager facts, so it can preview on a machine without iptables: it runs `apt.packages` on Ubuntu and `dnf.packages` on RedHat with the same package set. Apply it before any firewall example. It does not install `iptables-persistent`, start a service, disable another firewall or change the selected backend. Package installation itself is a real host change, so it also requires `--apply`.

<!-- example:iptables_install.py:start -->

```python
# iptables_install.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Ubuntu and RedHat userspace tools without enabling a firewall service.

The deploy issues the same ``IPTABLES_PACKAGES`` tuple through ``apt.packages``
(guarded ``when=is_ubuntu``) and ``dnf.packages`` (guarded ``when=is_redhat``),
both ``sudo``, so each host is reached only by its own manager. It runs with
``needs_iptables=False`` and deliberately enables no firewall service, which
the other rows drive over the running tools.

Run it with::

    uv run python examples/articles/iptables/iptables_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    IPTABLES_PACKAGES,
    execute,
    is_redhat,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(apt.packages, name="Install iptables and kernel inspection tools (apt)",
             packages=IPTABLES_PACKAGES, sudo=True, when=is_ubuntu)
    yield op(dnf.packages, name="Install iptables and kernel inspection tools (dnf)",
             packages=IPTABLES_PACKAGES, sudo=True, when=is_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply,
                         needs_iptables=False)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_install.py:end -->

A stale package index may need a separately reviewed apt or dnf cache refresh. Once the binaries exist, inspection and preflight still need a compatible running kernel. Do not turn a failed privileged read into an empty-rule default merely to keep the tutorial running.

## Build the stateful baseline

The first chain is `RMA_INPUT`. The checkpoint ensures that its creation has finished before the rules are applied. Loopback is accepted, established and related traffic is accepted, invalid traffic is dropped, and echo requests are allowed. The symbolic ICMP type becomes the numeric form the firewall prints back, which lets repeated requests compare correctly.

<!-- example:iptables_baseline.py:start -->

```python
# iptables_baseline.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build a stateful IPv4 baseline in an unattached user chain.

``iptables.chain`` creates the reserved ``INPUT_CHAIN`` (with ``wait=5``), a
``checkpoint`` gates the rules behind it, then four ``iptables.rule`` requests
accept loopback and ESTABLISHED/RELATED traffic, drop INVALID packets and allow
ICMP echo-request, each tagged with an ``rma:`` comment. The chain is
deliberately never attached to the live INPUT hook, so the baseline changes no
running traffic; all requests are ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_baseline.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    INPUT_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated input chain", chain=INPUT_CHAIN,
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Input chain exists")
    yield op(iptables.rule, name="Allow loopback", chain=INPUT_CHAIN, jump="ACCEPT",
             in_interface="lo", comment="rma:loopback", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Accept return traffic", chain=INPUT_CHAIN, jump="ACCEPT",
             ctstate=("ESTABLISHED", "RELATED"), comment="rma:established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop invalid packets", chain=INPUT_CHAIN, jump="DROP",
             ctstate=("INVALID",), comment="rma:invalid", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow IPv4 ping", chain=INPUT_CHAIN, jump="ACCEPT",
             protocol="icmp", icmp_type="echo-request", comment="rma:ping",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_baseline.py:end -->

This is deliberately not a complete ICMP policy. Production networks need error reporting and path-MTU discovery as well as ping. The connection-state accept covers related errors, but the right policy depends on the traffic and topology. No operation here changes the real `INPUT` policy or attaches `RMA_INPUT` to it.

## Add services and restrict their sources

Next, reuse the baseline and add service rules. SSH is restricted to a documentation office subnet; a short loop opens the two web ports; PostgreSQL accepts three explicit application hosts before dropping other clients. Metrics accept one monitoring address. Finally, an obsolete application rule is removed by its full definition and a terminal lab DROP follows the permits.

<!-- example:iptables_services.py:start -->

```python
# iptables_services.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Extend the baseline with source-limited services and an explicit old-rule removal.

The deploy reuses ``iptables_baseline`` then a ``checkpoint``, and adds
``iptables.rule`` requests for SSH from the lab office, web 80/443, PostgreSQL
from each ``APP_SERVERS`` address plus a DROP for other clients, and metrics
from monitoring. It shows convergence in both directions by removing the
obsolete 8080 opening (``present=False``) and ending with a catch-all DROP, all
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_services.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    INPUT_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)
from iptables_baseline import deploy as baseline

APP_SERVERS = ("192.0.2.10", "192.0.2.11", "192.0.2.12")


def deploy(host):
    yield from baseline(host)
    yield checkpoint(name="Baseline rules exist")
    yield op(iptables.rule, name="Allow SSH from the lab office", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=22, source="192.0.2.0/24",
             comment="rma:ssh", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for port in (80, 443):
        yield op(iptables.rule, name=f"Allow web TCP/{port}", chain=INPUT_CHAIN, jump="ACCEPT",
                 protocol="tcp", destination_port=port, comment=f"rma:web:{port}",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for address in APP_SERVERS:
        yield op(iptables.rule, name=f"Allow PostgreSQL from {address}", chain=INPUT_CHAIN,
                 jump="ACCEPT", protocol="tcp", source=address, destination_port=5432,
                 comment=f"rma:postgres:{address}", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop other PostgreSQL clients", chain=INPUT_CHAIN,
             jump="DROP", protocol="tcp", destination_port=5432,
             comment="rma:postgres:drop", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow metrics from monitoring", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", source="198.51.100.5", destination_port=9100,
             comment="rma:metrics", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Remove the obsolete application opening", chain=INPUT_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=8080, comment="rma:old-app",
             present=False, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop unmatched lab input", chain=INPUT_CHAIN, jump="DROP",
             comment="rma:input-drop", wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_services.py:end -->

The public API also accepts `destination_ports=(80, 443)`, but these runnable examples use two single-port rules. The current module expects a protocol match extension in its comparison, whereas a multiport-only saved rule may omit `-m tcp`; that mismatch can cause duplicate additions. Separate `destination_port` rules avoid that limitation, and the tests check independently authored save-format fixtures as well as simulated replays.

Allowing a port does not install its service, and installing PostgreSQL does not open its port. The source addresses must be the addresses the target actually sees, including any upstream NAT. They are examples, not values to substitute blindly into a live management policy.

The initial order is correct on a newly reserved chain. If you later add a permit to a chain that already ends in DROP, appending it makes it unreachable. Insert the new rule before the terminal verdict, or render and replace an intentionally owned ruleset. A missing early baseline rule can also be re-added at the wrong position after manual edits: a no-change membership result is not proof of correct ordering. Inspect the ordered fact after changes.

## Rate-limit new SSH traffic and log excess packets

I keep this as an alternative SSH policy in its own chain. Appending a limiter after an unconditional SSH accept would accomplish nothing. Here, a trusted-source exception is inserted at position 1; established traffic survives, a token-bucket match accepts limited new SSH traffic, a second limit bounds logging, and an unqualified matching DROP catches excess packets.

<!-- example:iptables_rate_limit.py:start -->

```python
# iptables_rate_limit.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Demonstrate ordered SSH rate limiting and bounded logging in an isolated chain.

After creating ``RATE_CHAIN`` and a ``checkpoint``, ordered ``iptables.rule``
requests accept established sessions, limit new SSH to ``3/min`` (burst 3), LOG
excess at ``6/min`` with a bounded prefix, DROP the remainder, and insert a
trusted-source exception at ``position=1``. The isolation and comments keep the
demonstration off the live hooks; all requests are
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_rate_limit.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    RATE_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated rate-limit chain", chain=RATE_CHAIN,
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Rate-limit chain exists")
    yield op(iptables.rule, name="Preserve established sessions", chain=RATE_CHAIN,
             jump="ACCEPT", ctstate=("ESTABLISHED", "RELATED"), comment="rma:rate-established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Limit new SSH packets", chain=RATE_CHAIN, jump="ACCEPT",
             protocol="tcp", destination_port=22, ctstate=("NEW",), limit="3/min",
             limit_burst=3, comment="rma:ssh-limit", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Log excess SSH packets", chain=RATE_CHAIN, jump="LOG",
             protocol="tcp", destination_port=22, ctstate=("NEW",), limit="6/min",
             limit_burst=10, log_prefix="RMA SSH: ", log_level=6, comment="rma:ssh-log",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Drop excess SSH packets", chain=RATE_CHAIN, jump="DROP",
             protocol="tcp", destination_port=22, ctstate=("NEW",), comment="rma:ssh-excess",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Insert a trusted-source exception", chain=RATE_CHAIN,
             jump="ACCEPT", protocol="tcp", destination_port=22, source="192.0.2.50",
             position=1, comment="rma:ssh-exception", wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_rate_limit.py:end -->

The `limit` bucket is shared by packets matching that rule; it is **not per source address** and does not count authentication attempts. Even `ctstate=("NEW",)` can count retransmitted packets. This pattern is a coarse traffic control, not a replacement for SSH keys or per-client abuse detection. `LOG` is non-terminating, so the following DROP is essential; limiting the log must not limit the enforcement.

Numeric log level 6 means informational messages. The rule explicitly uses non-default bursts, making the saved representation unambiguous. The exception's position is only enforced when the rule is first inserted: an existing copy elsewhere is not moved. The separate chain still sees no packets until an operator deliberately connects it to a traffic path outside this lab.

## NAT and forwarding are separate decisions

The NAT example creates three more unattached chains. DNAT sends a fictional public address's TCP/80 traffic to an internal TCP/8080 listener. REDIRECT maps a local service port. MASQUERADE uses a dynamic uplink address, while SNAT uses an explicit fixed source address for a different subnet. The forward permission matches the **translated** destination and port, not the public ones.

<!-- example:iptables_nat.py:start -->

```python
# iptables_nat.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage NAT and forwarding rules; changing the host's routing switch is opt-in.

``build_deploy`` creates the ``PRE``/``POST`` nat and ``FORWARD`` filter
chains, a ``checkpoint``, then DNAT, REDIRECT, MASQUERADE and SNAT rules plus
forward-return/forward-http accepts, all commented ``rma:``. Only ``--enable-
forwarding`` adds a ``sysctl.setting`` for ``net.ipv4.ip_forward`` with
``persist=False``, so the host-wide runtime routing switch is an explicit opt-
in; requests are ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_nat.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op, sysctl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    FORWARD_CHAIN,
    POST_CHAIN,
    PRE_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def build_deploy(*, enable_forwarding=False):
    def deploy(host):
        for table, chain in (("nat", PRE_CHAIN), ("nat", POST_CHAIN), ("filter", FORWARD_CHAIN)):
            yield op(iptables.chain, name=f"Create {chain}", chain=chain, table=table,
                     wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield checkpoint(name="NAT lab chains exist")
        yield op(iptables.rule, name="Forward public HTTP to an internal server", table="nat",
                 chain=PRE_CHAIN, jump="DNAT", protocol="tcp", destination="203.0.113.10",
                 destination_port=80, to_destination="192.0.2.10:8080", comment="rma:dnat",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Redirect a local service port", table="nat",
                 chain=PRE_CHAIN, jump="REDIRECT", protocol="tcp", destination_port=18080,
                 to_ports=8080, comment="rma:redirect", wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Masquerade a dynamic uplink", table="nat",
                 chain=POST_CHAIN, jump="MASQUERADE", source="192.0.2.0/24",
                 out_interface="rma-wan0", comment="rma:masquerade",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Translate a fixed-address uplink", table="nat",
                 chain=POST_CHAIN, jump="SNAT", source="198.51.100.0/24",
                 out_interface="rma-wan1", to_source="203.0.113.20", comment="rma:snat",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Accept forwarded return traffic", chain=FORWARD_CHAIN,
                 jump="ACCEPT", ctstate=("ESTABLISHED", "RELATED"), comment="rma:fwd-return",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)
        yield op(iptables.rule, name="Permit the translated HTTP destination", chain=FORWARD_CHAIN,
                 jump="ACCEPT", protocol="tcp", destination="192.0.2.10", destination_port=8080,
                 ctstate=("NEW",), comment="rma:fwd-http", wait=5, sudo=True, when=is_ubuntu_or_redhat)
        if enable_forwarding:
            yield op(sysctl.setting, name="Enable IPv4 forwarding at runtime",
                     key="net.ipv4.ip_forward", value=1, persist=False,
                     sudo=True, when=is_ubuntu_or_redhat)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--enable-forwarding", action="store_true",
                     help="change the host-wide runtime routing switch; requires a gateway lab")
    args = cli.parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         build_deploy(enable_forwarding=args.enable_forwarding),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_nat.py:end -->

Neither NAT nor an ACCEPT in `FORWARD` enables routing. A working gateway needs interfaces, routes in both directions, the forwarding sysctl, appropriate filter permissions and jumps from the appropriate built-in chains. Our fictional interfaces and unattached chains deliberately provide none of that connectivity. Local REDIRECT traffic is delivered to the host and follows input filtering rather than the remote-server forwarding path.

`--enable-forwarding` adds a host-wide runtime change through `sysctl.setting`; combined with `--apply`, it sets `net.ipv4.ip_forward` to 1. Do this only on a dedicated gateway lab after recording its original value and reviewing every routed network. The example leaves persistence disabled and cleanup does not guess the old value. Changing this switch can affect kernel networking defaults; restore your approved host configuration separately. The ordinary workflow below does not enable it.

## Treat IPv6 as a separate firewall

The companion chain uses `version=6`, a documentation IPv6 SSH subnet and typed ICMPv6 matches. IPv6 needs more than echo requests: neighbour discovery, router discovery, error messages and packet-too-big notifications are operational traffic, not incidental noise.

<!-- example:iptables_ipv6.py:start -->

```python
# iptables_ipv6.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create the IPv6 companion without attaching it to the live input hook.

``iptables.chain`` builds ``IPV6_CHAIN`` at ``version=6``, a ``checkpoint``
precedes the rules, then v6 loopback and ESTABLISHED/RELATED accepts, a lab SSH
allow from ``2001:db8:1::/64``, and a loop of ``iptables.rule`` permits for the
required ICMPv6 types. Every request carries ``version=6`` and stays unattached
to the live hooks, all ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_ipv6.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    IPV6_CHAIN,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

ICMPV6_TYPES = (
    "destination-unreachable", "packet-too-big", "time-exceeded", "parameter-problem",
    "echo-request", "echo-reply", "router-solicitation", "router-advertisement",
    "neighbour-solicitation", "neighbour-advertisement",
)


def deploy(host):
    yield op(iptables.chain, name="Create the isolated IPv6 chain", chain=IPV6_CHAIN,
             version=6, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="IPv6 chain exists")
    yield op(iptables.rule, name="Allow IPv6 loopback", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, in_interface="lo", comment="rma:v6-loopback",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Accept IPv6 return traffic", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, ctstate=("ESTABLISHED", "RELATED"), comment="rma:v6-established",
             wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(iptables.rule, name="Allow lab IPv6 SSH", chain=IPV6_CHAIN, jump="ACCEPT",
             version=6, protocol="tcp", source="2001:db8:1::/64", destination_port=22,
             comment="rma:v6-ssh", wait=5, sudo=True, when=is_ubuntu_or_redhat)
    for kind in ICMPV6_TYPES:
        yield op(iptables.rule, name=f"Allow ICMPv6 {kind}", chain=IPV6_CHAIN, jump="ACCEPT",
                 version=6, protocol="ipv6-icmp", icmpv6_type=kind, comment=f"rma:v6:{kind}",
                 wait=5, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_ipv6.py:end -->

This permissive control-traffic demonstration is not a complete IPv6 hardening policy. Production rules may need interface, source and hop-limit constraints, plus DHCPv6 and multicast-listener traffic. The lab does not install a default DROP for IPv6 or imply that configuring IPv4 protects it.

## Save snapshots, then arrange reboot persistence deliberately

Runtime rules disappear unless something restores them at boot. The snapshot example saves both families under a root-owned `0700` directory. It reads the whole selected backend's live ruleset, including rules that this tutorial did not create. It does not save only the `RMA_*` chains.

<!-- example:iptables_snapshot.py:start -->

```python
# iptables_snapshot.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Save both live rulesets to private snapshots without installing a boot loader.

``files.directory`` protects ``LAB_DIR`` at mode ``0700``, a ``checkpoint``
precedes the writes, then two ``iptables.save`` requests persist the IPv4 and
IPv6 rulesets to ``SNAPSHOT4``/``SNAPSHOT6``. It deliberately installs no
persistence service so the snapshot is just a reviewable file; requests are
``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_snapshot.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    LAB_DIR,
    SNAPSHOT4,
    SNAPSHOT6,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(files.directory, name="Protect the snapshot directory", path=LAB_DIR,
             user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Snapshot directory exists")
    for version, path in ((4, SNAPSHOT4), (6, SNAPSHOT6)):
        yield op(iptables.save, name=f"Save IPv{version} rules", path=path, version=version,
                 sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_snapshot.py:end -->

The snapshot operation compares saved and live output while ignoring comment lines such as generated timestamps. With unchanged rules and stable counters, a second save is a no-op. Built-in chain counters can still affect this textual comparison; a busy real host may cause another save without a policy change. A snapshot is sensitive operational data: keep its directory private and do not publish it with application logs.

On Ubuntu, the conventional boot files are `/etc/iptables/rules.v4` and `/etc/iptables/rules.v6`, loaded by `netfilter-persistent` with the `iptables-persistent` plugins. The module's default save paths target those files, but **saving does not install or enable their loader**. On a dedicated production host, review existing boot files and package-install hooks, install the persistence package, create the directory, save an approved complete policy, and enable the distribution service. Starting that service can restore existing files immediately; it is not a harmless final step. Red Hat-style deployments commonly use `/etc/sysconfig/iptables` and a distribution-specific service instead.

This lab deliberately installs no boot loader and never overwrites those conventional files. Its snapshots prove save and drift behaviour, not reboot persistence. A successful reboot test requires console access and checks for both IP families. A change-notification handler is unnecessary merely to avoid identical saves: the save operation has its own fact gate. If you compose rule updates and saving into one deploy, put a checkpoint between them so the save sees the completed changes.

## Render a complete policy and validate before activation

For a policy owned as a whole, ordinary Python can produce the restore-format text that a template would otherwise generate. The candidate below declares only the IPv4 `filter` table, with INPUT and FORWARD defaulting to DROP, OUTPUT to ACCEPT, loopback and return traffic, ICMP, restricted SSH, web ports, monitoring and bounded logging. It is a starting point for a dedicated server, not a production drop-in: DHCP clients, VPNs, containers and application-specific traffic need their own reviewed rules.

<!-- example:iptables_rendered.py:start -->

```python
# iptables_rendered.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render and validate a replacement filter table; activation needs separate consent.

``render_rules`` builds a default-drop ``iptables-restore`` filter table,
``files.directory``/``files.install`` stage it as ``CANDIDATE`` (mode
``0600``), and an ``act(Shell)`` runs ``iptables-restore --test`` and raises if
the candidate is invalid. Only ``--activate`` issues ``iptables.restore`` to
replace the live table, and applying that further requires ``--confirm-
firewall-replacement``; all ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_rendered.py
"""

import asyncio
import ipaddress
import shlex
import sys
from pathlib import Path

from reemote import Shell, act, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    CANDIDATE,
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

VALIDATE = "sh -c " + shlex.quote(f"iptables-restore --test < {CANDIDATE}")


def render_rules(ssh_source="192.0.2.0/24", ssh_port=22):
    network = ipaddress.IPv4Network(ssh_source)
    if not 1 <= ssh_port <= 65535:
        raise ValueError("SSH port must be between 1 and 65535")
    lines = [
        "*filter", ":INPUT DROP [0:0]", ":FORWARD DROP [0:0]", ":OUTPUT ACCEPT [0:0]",
        "-A INPUT -i lo -j ACCEPT",
        "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A INPUT -m conntrack --ctstate INVALID -j DROP",
        "-A INPUT -p icmp -j ACCEPT",
        f"-A INPUT -s {network} -p tcp -m tcp --dport {ssh_port} -j ACCEPT",
    ]
    for port in (80, 443):
        lines.append(f"-A INPUT -p tcp -m tcp --dport {port} -j ACCEPT")
    lines.extend((
        "-A INPUT -s 198.51.100.5/32 -p tcp -m tcp --dport 9100 -j ACCEPT",
        '-A INPUT -m limit --limit 6/min --limit-burst 10 -j LOG --log-prefix "RMA DROP: " --log-level 6',
        "COMMIT", "",
    ))
    return "\n".join(lines)


def build_deploy(*, ssh_source="192.0.2.0/24", ssh_port=22, activate=False):
    content = render_rules(ssh_source, ssh_port)

    def deploy(host):
        yield op(files.directory, name="Protect the candidate directory", path=LAB_DIR,
                 user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
        yield op(files.install, name="Stage the candidate filter table", content=content,
                 dest=CANDIDATE, user="root", group="root", mode="0600",
                 sudo=True, when=is_ubuntu_or_redhat)
        if not is_ubuntu_or_redhat(host):
            return
        result = yield act(Shell, name="Validate without committing rules", command=VALIDATE, sudo=True)
        if result["exit_status"] != 0:
            raise RuntimeError(f"{host.name}: candidate validation failed: {result['stderr']}")
        if activate:
            yield op(iptables.restore, name="Replace the live IPv4 filter table",
                     path=CANDIDATE, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--ssh-source", help="actual IPv4 management CIDR as seen by the target")
    cli.add_argument("--ssh-port", type=int, default=22)
    cli.add_argument("--activate", action="store_true", help="replace the entire IPv4 filter table")
    cli.add_argument("--confirm-firewall-replacement", action="store_true",
                     help="confirm console access, reviewed policy and external rollback")
    args = cli.parse_args(argv)
    if args.activate and not args.ssh_source:
        cli.error("--activate requires --ssh-source; documentation addresses are not management access")
    if args.apply and args.activate and not args.confirm_firewall_replacement:
        cli.error("--activate --apply requires --confirm-firewall-replacement")
    return await execute(load_inventory(args.inventory), build_deploy(
        ssh_source=args.ssh_source or "192.0.2.0/24", ssh_port=args.ssh_port,
        activate=args.activate,
    ), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_rendered.py:end -->

By default, `--apply` **only writes and validates the candidate file**. The action barrier waits for staging, runs `iptables-restore --test` with the input redirection inside the elevated shell, and checks the returned exit status. A failed validation prevents restoration; the candidate remains available for diagnosis. Validation repeats on subsequent applies even when the file is unchanged. It checks syntax and kernel acceptance, not SSH reachability or whether the policy is appropriate.

Whole-table activation needs `--activate`, an explicit `--ssh-source` CIDR, `--apply` and `--confirm-firewall-replacement`. Set `--ssh-port` if management SSH is not on 22. Confirm the actual management source as seen by every target, restrict the inventory to a disposable console-accessible host, and arrange an independently tested rollback before using those flags. The script does not schedule rollback, and an established SSH session surviving is not proof that a new one can connect. Syntax validation is not an all-host transaction and does not undo earlier hosts if a later host fails.

Restoration replaces the table named in the candidate, removing unrelated IPv4 filter chains and rules, including the filter portion of this lab. It leaves other tables and IPv6 untouched, which can leave their behaviour inconsistent with the new filter policy. Do not combine this mode with another firewall owner. `noflush=True` is not a safe substitute for ownership: it can append duplicates. The restore gate compares a snapshot against the whole live save output, so a filter-only candidate is not guaranteed to converge when other tables exist or the backend prints a different representation. File convergence and firewall convergence are distinct claims.

The safe lab workflow uses staging and validation only. The activation branch is tested offline, not executed against shared inventory hosts.

## Inspect definitions, ordering and saved-state drift

Facts replace command-output parsing in the deploy. Inspection reports versions, chain policies, rule definitions, IPv4 rule positions and counters, NAT rules, IPv6 rules, loaded extensions and snapshot comparisons. Reads fan out across hosts one fact type at a time, and connections close even when gathering fails.

<!-- example:iptables_inspect.py:start -->

```python
# iptables_inspect.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inspect both IP families, NAT, counters, loaded extensions and snapshot drift.

Built ``mutating=False``, ``collect`` gathers the IPv4 and IPv6
version/chains/rules facts, the ordered rules, the ``nat``-table rules,
``IptablesModules`` and both persistence snapshots, then prints the mapping as
JSON. ``--check-saved`` exits non-zero when either snapshot is missing or has
drifted from the live ruleset, and the script never deploys.

Run it with::

    uv run python examples/articles/iptables/iptables_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, gather_fact, iptables

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import SNAPSHOT4, SNAPSHOT6, load_inventory, parser


async def collect(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return {
            "version4": await gather_fact(hosts, iptables.IptablesVersion),
            "version6": await gather_fact(hosts, iptables.Ip6tablesVersion),
            "chains4": await gather_fact(hosts, iptables.IptablesChains),
            "rules4": await gather_fact(hosts, iptables.IptablesRules),
            "ordered4": await gather_fact(hosts, iptables.IptablesRulesOrdered),
            "nat": await gather_fact(hosts, iptables.IptablesRules, table="nat"),
            "chains6": await gather_fact(hosts, iptables.Ip6tablesChains),
            "rules6": await gather_fact(hosts, iptables.Ip6tablesRules),
            "modules": await gather_fact(hosts, iptables.IptablesModules),
            "saved4": await gather_fact(hosts, iptables.IptablesPersistence, path=SNAPSHOT4),
            "saved6": await gather_fact(hosts, iptables.Ip6tablesPersistence, path=SNAPSHOT6),
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check-saved", action="store_true", help="fail if either snapshot differs or is missing")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    data = await collect(inventory)
    print(json.dumps(data, indent=2, sort_keys=True))
    if args.check_saved and not all(
        synced for scope in ("saved4", "saved6") for synced in data[scope].values()
    ):
        raise SystemExit("Snapshots are missing or drifted; review the live rules before saving.")
    return data


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_inspect.py:end -->

Use `--check-saved` after taking snapshots. A missing or drifted snapshot exits unsuccessfully; it does not silently save the new state. This verifies snapshot agreement, not the intended security policy. Inspect the rule order, interfaces, addresses, translation targets and both backends before concluding that an unreachable service is a firewall problem. Also check the listener and return route. Zero counters are expected in these unattached lab chains. An empty loaded-module list does not prove an extension is unavailable: some functionality may be built into the kernel or implemented by the nft backend.

## Remove only what the lab owns

Cleanup flushes only the named tutorial chains, waits for those rules to be removed, then deletes the empty chains and the reserved directory. It never flushes a whole table, changes a built-in policy or uninstalls the packages.

<!-- example:iptables_cleanup.py:start -->

```python
# iptables_cleanup.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only the reserved, unattached lab chains and the private article directory.

For every ``(version, table, chain)`` in ``CHAINS`` the deploy first issues
``iptables.flush``, a ``checkpoint`` once they are empty, then
``iptables.chain`` with ``present=False``, and finally ``files.directory``
removes the private ``LAB_DIR``. It targets only the article's reserved chains
and is ``sudo``/``when=is_ubuntu_or_redhat``, so a live policy is never
touched.

Run it with::

    uv run python examples/articles/iptables/iptables_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import checkpoint, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    CHAINS,
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    for version, table, chain in CHAINS:
        yield op(iptables.flush, name=f"Empty {chain}", chain=chain, table=table,
                 version=version, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield checkpoint(name="Lab chains are empty")
    for version, table, chain in CHAINS:
        yield op(iptables.chain, name=f"Remove {chain}", chain=chain, table=table,
                 version=version, present=False, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    yield op(files.directory, name="Remove the private lab directory", path=LAB_DIR,
             present=False, sudo=True, when=is_ubuntu_or_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

<!-- example:iptables_cleanup.py:end -->

The isolation preflight refuses cleanup if another rule references a lab chain. Resolve that relationship deliberately before retrying; do not broaden the flush. This cleanup is for the ordinary unattached-chain lab, **not rollback for an activated replacement firewall**. It also removes the private snapshots, so keep any needed recovery copy elsewhere before running it. The optional runtime forwarding change is not undone.

## Test every example and demonstrate convergence

The focused suite executes the canonical fence and each SSH script offline through the real drivers and a persistent simulated fleet. It checks preview safety, source and ordering semantics, repeat application, snapshot drift, explicit activation authorization, validation failure, cleanup, connection closure and equality between the article's Python fences and runnable files. The simulation does not prove kernel-extension support or packet delivery on your hosts.

```bash
uv run pytest -q tests/articles/test_iptables_article_examples.py
```

For real hosts, inspect each script and preview it without `--apply` first. Install the tools before previewing firewall-dependent scripts. After that review, the ordinary lab sequence is:

<!-- initial-workflow -->
```bash
uv run python examples/articles/iptables/iptables_hello.py --apply
uv run python examples/articles/iptables/iptables_install.py --apply
uv run python examples/articles/iptables/iptables_baseline.py --apply
uv run python examples/articles/iptables/iptables_services.py --apply
uv run python examples/articles/iptables/iptables_rate_limit.py --apply
uv run python examples/articles/iptables/iptables_nat.py --apply
uv run python examples/articles/iptables/iptables_ipv6.py --apply
uv run python examples/articles/iptables/iptables_rendered.py --apply
uv run python examples/articles/iptables/iptables_snapshot.py --apply
uv run python examples/articles/iptables/iptables_inspect.py --check-saved
```

Repeat the same sequence against the same hosts, without cleanup between passes. Unchanged files, chain existence and rule membership should cause no mutating commands. Candidate validation still runs, and snapshot comparison retains the counter caveat above. Unexpected repeated additions need investigation: compare the full definition with the backend's printed representation before accepting duplicate rules as normal.

Finish by cleaning up twice and inspecting what remains:

```bash
uv run python examples/articles/iptables/iptables_cleanup.py --apply
uv run python examples/articles/iptables/iptables_cleanup.py --apply
uv run python examples/articles/iptables/iptables_inspect.py
```

The second cleanup should be a no-op. Unrelated rules and policies should remain unchanged, and the deleted snapshots should now report unsynchronised. Configuration tests do not replace traffic tests from allowed and denied sources on an intentionally activated, isolated network.

## Implementation summary

The implementation separates membership, ordering, activation and persistence. Typed facts drive the rule and chain operations; a repeated request needs no mutation when its full definition already exists. Checkpoints make dependency boundaries explicit, and the shared preflight protects the unattached-chain lab from accidental use as an active policy. The examples compose service rules with normal Python, keep IPv4 and IPv6 distinct, and show that NAT, forwarding and filter permission are different responsibilities.

For whole-policy management, a Python renderer supplies deterministic text to the files module, a checked action validates the staged candidate, and a separately authorized restore replaces its named table. Snapshot saving and boot-time loading remain separate decisions. The result is a preview-first workflow with offline regression coverage and runnable SSH counterparts for every example, while host-wide changes remain visible and deliberate. The [iptables API reference](https://reemote.org/modules/iptables/) and [examples guide](https://reemote.org/examples/) provide the wider module and execution contracts.

## References

### iptables background

- [Introduction to iptables](https://www.baeldung.com/linux/iptables-intro)
- [Sysadmin tools: How to use iptables](https://www.redhat.com/en/blog/iptables)
- [Linux firewalls: iptables and firewalld](https://opensource.com/article/18/9/linux-iptables-firewalld)
- [iptables manual](https://man7.org/linux/man-pages/man8/iptables.8.html)
- [iptables extensions manual](https://man7.org/linux/man-pages/man8/iptables-extensions.8.html)
- [iptables-restore manual](https://man7.org/linux/man-pages/man8/iptables-restore.8.html)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
