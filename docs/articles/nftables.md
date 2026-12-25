# Firewall handling using nftables in Python

nftables is the packet-filtering framework the Linux kernel exposes through the `nf_tables` subsystem, and it is what `iptables`, `ip6tables`, `arptables` and `ebtables` have all been folded into. Its state lives in the kernel as nested objects — tables that hold chains, chains that hold rules, rules that hold expressions — and the `nft` command line is the only API: `nft add rule`, `nft delete chain`, `nft list ruleset`, `nft -f file` to load a whole policy in one kernel transaction, and `nft -j` to print the live ruleset as JSON. That JSON is what makes modern firewall automation possible without parsing column-aligned text, and that is what Reemote reads.

Reemote is a pure-Python configuration-management library. Instead of a domain-specific language, you write an ordinary Python generator that yields operations against a host, gather typed facts from the target, and await a two-phase run that previews the whole plan before it changes anything. The [nftables module](https://reemote.org/modules/nftables/) is written in that spirit: it manages tables, chains, sets, set membership and individual rules, and it can install and load a complete ruleset document — while leaving every object it does not own exactly as it found it. It needs no agent, no interpreter and no template file on the managed machine, only the `nftables` package the distribution already ships, a POSIX shell and an SSH connection.

This article builds a set of examples that carry a firewall from an empty kernel table to a stateful baseline, a per-service port policy, an interval set, a rate-limited log chain and a single reviewable ruleset document, then reads the result back and takes it down again. Every example is run against two persistent hosts — one Ubuntu, one RedHat-family — so the same sequence also demonstrates convergence.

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

Unlike the throwaway-container quickstart, the examples below reuse the same two firewall hosts, so repeated runs demonstrate convergence against persistent host state.

## How nftables filters traffic

An nftables policy is a tree of four object kinds, and the tree is the reason a firewall tool has to read state before it writes anything:

```text
table inet web {
    set docnets { type ipv4_addr; flags interval; }
    chain input {
        type filter hook input priority filter; policy accept;
        iifname "lo" accept
        ct state established,related accept
        ip saddr @docnets counter drop
    }
}
```

Six properties of that layout decide how an automation tool has to treat it.

- **Objects nest, and the container owns the contents.** A table belongs to one address family and holds chains, sets and maps; a chain holds rules. Deleting a table retires everything inside it, which is why tearing a firewall down is a shorter list than building one — and why a table name is a namespace, not a label. Two hosts can each run several unrelated frontends at once as long as each one works inside its own table.
- **Hooks and priorities order the chains, rules order themselves inside a chain.** A base chain attaches to a hook (`prerouting`, `input`, `forward`, `output`, `postrouting`, and `ingress`/`egress` for the `netdev` family) at a numeric priority; the kernel runs lower numbers first. nftables also accepts named priorities — `raw` at −300, `mangle` at −150, `dstnat` at −100, `filter` at 0, `security` at 50, `srcnat` at 100 — so a policy does not have to remember somebody else's offsets. Within a chain the statements run top to bottom and the first terminating verdict wins, so the position of a `drop` is part of its meaning.
- **Connection tracking is what makes it stateful.** `ct state new,established,related` asks the conntrack template rather than inspecting a single packet, which is how one `accept` covers an entire reply stream and how an FTP data channel can be allowed without opening a port range. Packets conntrack cannot explain are `ct state invalid`, and dropping them early is the cheapest hardening step in the book.
- **Sets are data, rules are logic.** A named set holds addresses, ports or both — with the `interval` flag a `/24` is one element instead of 256 host rules — and a rule references it as `@docnets`. Membership can be added and removed while the rule that uses it stays untouched, so a blocklist rotates without a ruleset reload and the lookup cost stays logarithmic whatever the set holds.
- **`nft` is the API, and the CLI has a machine-readable mode.** `nft list ruleset` prints the live kernel policy; `nft -j list ruleset` prints the same thing as JSON with families, tables, chains, sets, maps and rules, each rule carrying a handle, its expression list and an optional comment. `nft -c -f file` parses a document without loading it, and `nft -f file` loads one as a single atomic kernel transaction. Inside a file, `destroy table X` before the table's own declaration is the reloadable idiom: declaring a table that already exists is an error, and `flush ruleset` would take down objects the document says nothing about.
- **The distribution's own frontend is a competing author.** `nftables.service` runs `nft -f` on exactly one file — `/etc/nftables.conf` on Debian and Ubuntu, `/etc/sysconfig/nftables.conf` on the RedHat family — and the packaged Ubuntu copy begins with `flush ruleset`. `firewalld` and `ufw` write `nf_tables` objects too. A tool that manages a firewall on such a host either works inside its own tables or has to say `flush ruleset` and take responsibility for everything else on the machine.

The [nftables wiki](https://wiki.nftables.org/wiki-nftables/index.php/Main_Page) documents the command syntax, the object model and the classic server, route and NAT setups in detail; the references at the end list the introductions this article's shape follows.

## The Reemote nftables module

The [nftables module](https://reemote.org/modules/nftables/) reads the kernel's own answer and writes one object at a time. Its five facts share a single transport — `nft -j list ruleset`, tried unprivileged first because an unprivileged user sees an empty ruleset rather than an error, then elevated — and differ only in how much of that document they return: tables keyed by family and name, chains keyed by family, table and name with their type, hook, numeric priority and policy; sets and maps with their type, flags and sorted elements; rules in evaluation order with handle, comment and expression list; and one fact that returns all four groups in a single pass. Every operation asks the narrowest of them, so `nftables.rule` pays for one chain's rules and not for the fleet's entire policy.

Its six operations are one per object kind plus the whole-file case. `nftables.table` owns a table inside one family. `nftables.chain` owns a chain *and its base-chain binding*: unlike a bare `nft add chain`, a chain that exists at another priority, hook or policy is a difference, and it is reconciled by one atomic delete-and-add so the replacement window never leaves a hook unbound. `nftables.set` owns a set's definition — type, flags, timeout — with the same replace-on-mismatch rule, and `nftables.set_elements` owns membership: a batched add-and-delete transaction, or add-only unless you ask for `exclusive`. `nftables.rule` writes a statement list and matches it by an ownership comment, so editing one rule replaces it in place instead of appending a fifth copy of a chain. `nftables.ruleset` validates and loads a complete document, and it is the only nftables operation with no state to compare.

Three boundaries matter when composing it. The module does not install `nft`: pair it with [apt](https://reemote.org/modules/apt/) or [dnf](https://reemote.org/modules/dnf/), as the provisioning step below does. It does not manage [firewalld](https://reemote.org/modules/firewalld/) or [ufw](https://reemote.org/modules/ufw/), and it never issues `flush ruleset`: a request names a table, and only that table. And because a firewall decides whether you can reach the host, every mutating request is reported in the preview with the exact `nft` command it will run — read the plan before the apply, and keep `present=False` and `position` visible in the diff.

## From per-host recipes to a deploy

Firewall automation has a small set of recurring moves, whatever tool writes them. Here is where each one lands in Reemote:

| Recipe move | Reemote request |
| --- | --- |
| Install the firewall package first | `apt.packages`/`dnf.packages` in a provisioning deploy that runs before the first fact read |
| Declare a table, then a base chain with a hook | `op(nftables.table, ...)`, then `op(nftables.chain, hook="input", priority="filter", policy="accept", ...)` |
| Loop over a list of services to build rules | an ordinary `for` over a module-level tuple of `(name, port)`, one `op(nftables.rule, ...)` each |
| Keep a deny list as data, not rules | `op(nftables.set, ...)` for the definition and `op(nftables.set_elements, elements=..., exclusive=True, ...)` for membership |
| Order a rule against its siblings | `position="insert"` on the request |
| Retire one managed rule | `present=False` with the same ownership comment |
| Remove an object on some hosts only | `when=is_nftables_host` on the request |
| Render a ruleset file from a template, then reload it on change | a Python render function, `files.install(validate="nft -c -f {spool}")`, then `nftables.ruleset` on the hosts `changed_hosts` reports |
| Assert the policy is loaded | the `NftablesTables`/`NftablesChains` facts through `gather_fact`, as the inspection script does |

Two conventions carry through every example below. Arguments passed to `op()` must stay hashable, so sequences are tuples and rule bodies are plain strings; and the escalation flag belongs to the request (`sudo=True`) while the run-as user stays a property of the inventory. All six `sudo=True` flags in this article are one `sudoers` entry away from being `doas=True` on an Alpine host — the module itself does not care which elevation tool the inventory names.

## Inventory for the firewall hosts

The examples use two of the repository's real SSH hosts, one from each package family, so a single run proves the module against both. Save an equivalent inventory as `inventory.json`:

```json
[
  {
    "host": "ubuntu24",
    "family": "Ubuntu",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.251",
      "port": 22,
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    },
    "tags": ["ubuntu_host", "nftables"]
  },
  {
    "host": "web1",
    "family": "RedHat",
    "connection": {
      "connector": "ssh",
      "address": "192.168.0.101",
      "port": 22,
      "username": "supervisor",
      "key_path": "~/.ssh/id_ed25519"
    },
    "tags": ["redhat_host", "nftables"]
  }
]
```

Replace the addresses, user and key path with your own. `family` decides which package manager provisions `nft` and which hosts the `when=is_nftables_host` guard admits; the demo Alpine host is deliberately excluded, because its `virt` kernel cannot load `nf_tables` and a firewall deploy should skip such a host rather than fail on it. Every managed request writes kernel state, so the login needs passwordless sudo; verify the host key and populate `~/.ssh/known_hosts` rather than disabling host-key checking, as the [SSH connector reference](https://reemote.org/connectors/ssh/) describes.

Check what the host already runs before you start, because the tables you find are not yours to overwrite:

```bash
ssh supervisor@192.168.0.251 'nft --version; sudo nft -j list ruleset | head -20'
ssh supervisor@192.168.0.101 'nft --version; sudo nft list tables; systemctl is-active nftables'
```

## Runnable examples for the inventory hosts

Clone the repository and edit its `inventory.json`, or replace that file with the inventory above:

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
```

The scripts under [`examples/articles/nftables/`](https://github.com/kimjarvis/reemote/tree/main/examples/articles/nftables/) load that inventory, select only entries whose `family` is `Ubuntu` or `RedHat`, and use `sudo` for the kernel state. Mutating scripts preview by default and require `--apply`; the inspection script is read-only. They share one helper, [`nftables_article_common.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_article_common.py), which holds the table names, the ownership-comment prefix, the `nftables` package provisioning step and the preview/apply driver.

| Example | Article concept |
| --- | --- |
| [`nftables_hello.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_hello.py) | The canonical two operations against persistent firewall hosts |
| [`nftables_baseline.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_baseline.py) | Table, hooked chain and the four stateful baseline rules |
| [`nftables_ports.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ports.py) | One rule per service in a jumped-to chain, with ordering and retirement |
| [`nftables_sets.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_sets.py) | An interval set, its owned membership, and a rule that references it |
| [`nftables_logging.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_logging.py) | A rate-limited log chain and the jump that reaches it |
| [`nftables_ruleset.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_ruleset.py) | A rendered document, validated on install and loaded only when it changed |
| [`nftables_inspect.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_inspect.py) | Read back tables, chains, sets and rules with the five facts |
| [`nftables_cleanup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/articles/nftables/nftables_cleanup.py) | Remove every table the article creates and the installed document |

Every example names interfaces and source ranges that cannot carry your session — `lab0`, `wan0`, the RFC 5737 documentation prefixes — so the policy can be built, checked and torn down on a host you are logged into. Point a device name at a real interface only on a machine you can reach out of band.

Run a read-only preview from the repository root:

```bash
uv run python examples/articles/nftables/nftables_baseline.py
```

## Run the canonical pair on a real host

The first script is the quickstart's two `files.install` operations, kept as the article's baseline against persistent hosts: same requests, same preview-then-apply shape, SSH instead of a container, and a family guard so an unsupported host in the same inventory is skipped rather than failing.

```python
# nftables_hello.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two operations against persistent firewall hosts.

The article's baseline pair of ``files.install`` requests writes a greeting and
the host name under ``/tmp``, each guarded ``when=is_nftables_host`` so they
skip the Alpine demo host whose kernel cannot load ``nf_tables`` at all. It
runs through the shared ``execute``, which previews the plan and applies only
on ``--apply``.

Run it with::

    uv run python examples/articles/nftables/nftables_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    execute,
    is_nftables_host,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_nftables_host,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The helper's `execute` always previews first, so the same file is both the plan and the change; this is the preview against a host that has never seen the article's objects:

```text
== Preview ==
ubuntu24: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
ubuntu24: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
web1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
web1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
Preview only; pass --apply to change the hosts.
```

Provisioning runs before that preview and applies even in preview mode: `nft -j list ruleset` has to exist before any fact read can answer, and an install that is already satisfied reports no change and sends no package command.

## Write the stateful baseline

A firewall that only knows about ports will drop the reply to a connection it accepted, because the reply packet matches nothing. So the first real policy is the four rules every nftables baseline uses, and the container that holds them: one `inet` table named `reemote_lab`, an `input` base chain, and the rules in evaluation order.

```python
# nftables_baseline.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write the stateful input baseline an nftables firewall needs before anything else.

Three operations carry the whole recipe. ``nftables.table`` owns the container:
one ``inet`` table named ``reemote_lab`` that every later example in this article
adds to, so no request ever has to touch a table somebody else owns.
``nftables.chain`` owns the hook binding -- ``type filter hook input priority
filter`` -- and, unlike a bare ``nft add chain``, reports a difference when the
*binding* differs: a chain that exists at another priority is replaced in one
atomic transaction rather than left in place because the name was already taken.
``nftables.rule`` then writes the four statements themselves.

Each rule carries an ownership comment (``reemote:loopback`` and friends). That
comment is what the operation matches on, which is why editing one statement
replaces it in place instead of appending a fifth rule and leaving the old one
behind. The rule texts are deliberately the four every upstream baseline uses:
accept what the loopback interface carries, accept packets a tracked connection
has already accepted, drop what conntrack cannot explain, and let ICMP through.
The order is the order below, because the first terminating verdict wins.

Nothing here can lock the operator out: the chain policy stays ``accept``, the
only drop is for ``invalid`` packets, and the host's own ``INPUT`` path is
untouched apart from these rules. Run it with::

    uv run python examples/articles/nftables/nftables_baseline.py
    uv run python examples/articles/nftables/nftables_baseline.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    LAB_TABLE,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

# The baseline statements, in evaluation order: loopback, tracked traffic,
# untrackable traffic, then ICMP. ``ct state established,related`` is the short
# spelling of a two-value membership test; nft reads it back the same way.
BASELINE_RULES = (
    ('iifname "lo" accept', "loopback"),
    ("ct state established,related accept", "returning"),
    ("ct state invalid counter drop", "invalid"),
    ("ip protocol icmp accept", "icmp"),
)


def deploy(host):
    yield op(
        nftables.table,
        name="Create the lab table",
        table_name=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Bind the input chain",
        chain_name="input",
        table=LAB_TABLE,
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        sudo=True,
        when=is_nftables_host,
    )
    for text, tag in BASELINE_RULES:
        yield op(
            nftables.rule,
            name=f"Baseline {tag}",
            chain="input",
            table=LAB_TABLE,
            rule=text,
            comment=owned(tag),
            sudo=True,
            when=is_nftables_host,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The preview reads the live ruleset and reports each request separately, which is where a hand-edited host shows up:

```text
== Preview ==
ubuntu24: Create the lab table     [changed: table inet reemote_lab absent, will create]
ubuntu24: Bind the input chain     [changed: chain input absent, will create]
ubuntu24: Baseline loopback        [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline returning       [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline invalid         [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline icmp            [changed: rule absent or changed, will reconcile]
web1: Create the lab table     [changed: table inet reemote_lab absent, will create]
web1: Bind the input chain     [changed: chain input absent, will create]
web1: Baseline loopback        [changed: rule absent or changed, will reconcile]
web1: Baseline returning       [changed: rule absent or changed, will reconcile]
web1: Baseline invalid         [changed: rule absent or changed, will reconcile]
web1: Baseline icmp            [changed: rule absent or changed, will reconcile]
Preview only; pass --apply to change the hosts.
```

Applying creates the table with a single `nft add table`, and every chain or rule that needs more than one statement — or has to be replaced rather than appended — arrives as one `nft -f -` transaction:

```text
== Preview ==
ubuntu24: Create the lab table     [changed: table inet reemote_lab absent, will create]
ubuntu24: Bind the input chain     [changed: chain input absent, will create]
ubuntu24: Baseline loopback        [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline returning       [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline invalid         [changed: rule absent or changed, will reconcile]
ubuntu24: Baseline icmp            [changed: rule absent or changed, will reconcile]
web1: Create the lab table     [changed: table inet reemote_lab absent, will create]
web1: Bind the input chain     [changed: chain input absent, will create]
web1: Baseline loopback        [changed: rule absent or changed, will reconcile]
web1: Baseline returning       [changed: rule absent or changed, will reconcile]
web1: Baseline invalid         [changed: rule absent or changed, will reconcile]
web1: Baseline icmp            [changed: rule absent or changed, will reconcile]
== Applied ==
ubuntu24: Create the lab table     [changed: table inet reemote_lab absent, will create]
    $ sudo nft add table inet reemote_lab
web1: Create the lab table     [changed: table inet reemote_lab absent, will create]
    $ sudo nft add table inet reemote_lab
ubuntu24: Bind the input chain     [changed: chain input absent, will create]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add chain inet reemote_lab input { type filter hook input priority 0; policy accept; }'"'"' | nft -f -'
web1: Bind the input chain     [changed: chain input absent, will create]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add chain inet reemote_lab input { type filter hook input priority 0; policy accept; }'"'"' | nft -f -'
ubuntu24: Baseline loopback        [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input iifname "lo" accept comment "reemote:loopback"'"'"' | nft -f -'
web1: Baseline loopback        [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input iifname "lo" accept comment "reemote:loopback"'"'"' | nft -f -'
ubuntu24: Baseline returning       [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ct state established,related accept comment "reemote:returning"'"'"' | nft -f -'
web1: Baseline returning       [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ct state established,related accept comment "reemote:returning"'"'"' | nft -f -'
ubuntu24: Baseline invalid         [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ct state invalid counter drop comment "reemote:invalid"'"'"' | nft -f -'
web1: Baseline invalid         [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ct state invalid counter drop comment "reemote:invalid"'"'"' | nft -f -'
ubuntu24: Baseline icmp            [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ip protocol icmp accept comment "reemote:icmp"'"'"' | nft -f -'
web1: Baseline icmp            [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ip protocol icmp accept comment "reemote:icmp"'"'"' | nft -f -'
```

A second run is the interesting one. Nothing is re-issued, including the chain, whose binding is now compared rather than assumed:

```text
== Preview ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Baseline loopback        [no change: rule already present]
ubuntu24: Baseline returning       [no change: rule already present]
ubuntu24: Baseline invalid         [no change: rule already present]
ubuntu24: Baseline icmp            [no change: rule already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
web1: Bind the input chain     [no change: chain input already in requested state]
web1: Baseline loopback        [no change: rule already present]
web1: Baseline returning       [no change: rule already present]
web1: Baseline invalid         [no change: rule already present]
web1: Baseline icmp            [no change: rule already present]
== Applied ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
web1: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Baseline loopback        [no change: rule already present]
web1: Baseline loopback        [no change: rule already present]
ubuntu24: Baseline returning       [no change: rule already present]
web1: Baseline returning       [no change: rule already present]
ubuntu24: Baseline invalid         [no change: rule already present]
web1: Baseline invalid         [no change: rule already present]
ubuntu24: Baseline icmp            [no change: rule already present]
web1: Baseline icmp            [no change: rule already present]
```

`Bind the input chain` reports `chain input already in requested state` because the fact read returned `priority 0` where the request said `priority="filter"`, and the module resolves named priorities before comparing. Had the chain been bound at a different hook or policy, the same request would have replaced it atomically instead of leaving it alone because the name was taken.

## Give each service its own rule

The baseline accepts return traffic and nothing else decides a port, so the next layer is the service policy. Rather than appending rules to `input`, this example writes a hook-less chain named `services` and reaches it with one jump, then keeps a table of services as the only place a port is named.

```python
# nftables_ports.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Give every service its own rule, in the order the chain has to evaluate them.

The baseline chain accepts return traffic and nothing else decides a port, so this
example adds the service layer. Three ideas carry it.

**One custom chain, jumped to from ``input``.** ``services`` has no hook: it is an
ordinary chain, and ``input`` reaches it with ``ct state new jump services``. A
new connection is classified in one place instead of being repeated under every
port, and the jump itself is inserted at the top of ``input`` with
``position="insert"`` so it runs before the rules the baseline example appended.

**One rule per service, tagged with the service.** ``SERVICES`` is the whole
inventory of what may be reached, and each entry yields exactly one request whose
comment is ``reemote:allow-ssh``. Adding a port later is adding a tuple entry; the
run reconciles one rule and leaves the others alone. This is what replaces a
template that regenerates a firewall file and reloads it wholesale.

**A deny placed where it is seen first.** ``BLOCKS`` is inserted with
``position="insert"`` so it lands above the allows, and the last request removes
the telnet rule the fleet retired. ``present=False`` deletes the rule *this comment
owns*, whatever its current text is, and reports no change once it is gone.

Every address here is from the documentation ranges of RFC 5737, so the deny
matches no real client, and no request closes a port the operator is using. Run it
with::

    uv run python examples/articles/nftables/nftables_ports.py
    uv run python examples/articles/nftables/nftables_ports.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    LAB_TABLE,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

SERVICES = (
    ("ssh", 22),
    ("http", 80),
    ("https", 443),
)
# Documentation-prefix source ranges, so the deny below can match no real client.
BLOCKS = (("192.0.2.0/24", "docnet"),)
RETIRED = ("telnet", 23)


def deploy(host):
    yield op(
        nftables.table,
        name="Create the lab table",
        table_name=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Create the services chain",
        chain_name="services",
        table=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Route new connections to the service chain",
        chain="input",
        table=LAB_TABLE,
        rule="ct state new jump services",
        comment=owned("services"),
        position="insert",
        sudo=True,
        when=is_nftables_host,
    )
    for name, port in SERVICES:
        yield op(
            nftables.rule,
            name=f"Allow {name}",
            chain="services",
            table=LAB_TABLE,
            rule=f"tcp dport {port} ct state new accept",
            comment=owned(f"allow-{name}"),
            sudo=True,
            when=is_nftables_host,
        )
    for prefix, tag in BLOCKS:
        yield op(
            nftables.rule,
            name=f"Block {tag} before the allows",
            chain="services",
            table=LAB_TABLE,
            rule=f"ip saddr {prefix} counter drop",
            comment=owned(f"block-{tag}"),
            position="insert",
            sudo=True,
            when=is_nftables_host,
        )
    name, port = RETIRED
    yield op(
        nftables.rule,
        name=f"Retire {name}",
        chain="services",
        table=LAB_TABLE,
        rule=f"tcp dport {port} ct state new accept",
        comment=owned(f"allow-{name}"),
        present=False,
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

Three things in the log are worth reading closely: the `input` jump and the deny are `insert`ed, so they land above the rules the baseline appended; each allow is its own request with its own comment; and `Retire telnet` reports `no change: rule already absent` because there is nothing left to delete.

```text
== Preview ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Create the services chain [changed: chain services absent, will create]
ubuntu24: Route new connections to the service chain [changed: rule absent or changed, will reconcile]
ubuntu24: Allow ssh                [changed: rule absent or changed, will reconcile]
ubuntu24: Allow http               [changed: rule absent or changed, will reconcile]
ubuntu24: Allow https              [changed: rule absent or changed, will reconcile]
ubuntu24: Block docnet before the allows [changed: rule absent or changed, will reconcile]
ubuntu24: Retire telnet            [no change: rule already absent]
web1: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the services chain [changed: chain services absent, will create]
web1: Route new connections to the service chain [changed: rule absent or changed, will reconcile]
web1: Allow ssh                [changed: rule absent or changed, will reconcile]
web1: Allow http               [changed: rule absent or changed, will reconcile]
web1: Allow https              [changed: rule absent or changed, will reconcile]
web1: Block docnet before the allows [changed: rule absent or changed, will reconcile]
web1: Retire telnet            [no change: rule already absent]
== Applied ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Create the services chain [changed: chain services absent, will create]
    $ sudo nft add chain inet reemote_lab services
web1: Create the services chain [changed: chain services absent, will create]
    $ sudo nft add chain inet reemote_lab services
ubuntu24: Route new connections to the service chain [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab input ct state new jump services comment "reemote:services"'"'"' | nft -f -'
web1: Route new connections to the service chain [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab input ct state new jump services comment "reemote:services"'"'"' | nft -f -'
ubuntu24: Allow ssh                [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 22 ct state new accept comment "reemote:allow-ssh"'"'"' | nft -f -'
web1: Allow ssh                [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 22 ct state new accept comment "reemote:allow-ssh"'"'"' | nft -f -'
ubuntu24: Allow http               [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 80 ct state new accept comment "reemote:allow-http"'"'"' | nft -f -'
web1: Allow http               [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 80 ct state new accept comment "reemote:allow-http"'"'"' | nft -f -'
ubuntu24: Allow https              [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 443 ct state new accept comment "reemote:allow-https"'"'"' | nft -f -'
web1: Allow https              [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab services tcp dport 443 ct state new accept comment "reemote:allow-https"'"'"' | nft -f -'
ubuntu24: Block docnet before the allows [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab services ip saddr 192.0.2.0/24 counter drop comment "reemote:block-docnet"'"'"' | nft -f -'
web1: Block docnet before the allows [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab services ip saddr 192.0.2.0/24 counter drop comment "reemote:block-docnet"'"'"' | nft -f -'
ubuntu24: Retire telnet            [no change: rule already absent]
web1: Retire telnet            [no change: rule already absent]
```

The retired rule matters more than it looks. `present=False` matches on the ownership comment rather than the rule text, so the request removes whatever the `reemote:allow-telnet` rule currently says — which is what lets a deploy undo a policy that was edited on the host.

## Match a set instead of a rule per address

A deny list grows far faster than a rule list should. nftables keeps the two apart: a *set* holds the addresses, one *rule* references it by name, and with the `interval` flag a `/24` is a single element. This example writes both halves and the membership in between.

```python
# nftables_sets.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Match a named set instead of one rule per address, and own its membership.

A deny list grows far faster than a rule list should. nftables keeps the two apart:
a *set* holds the addresses, one *rule* references it by name, and the set can hold
ranges rather than one entry per host. This example writes both halves.

``nftables.set`` owns the definition -- ``type ipv4_addr`` with the ``interval``
flag, so a /24 is one element rather than 254 -- and it is the only nftables
operation that can *replace* an object rather than add or remove it: changing a type
or a flag is one atomic delete-and-add transaction, so no window opens in which the
set the live rule references is missing.

``nftables.set_elements`` owns the membership. ``elements`` is the wanted content and
``exclusive=True`` says nothing else may stay, so one request emits one transaction
that adds the missing prefixes and deletes the extra ones. Without ``exclusive`` the
operation only ever adds, which is the right default for a list another tool also
feeds -- an intrusion-prevention service, for instance -- and the wrong default for a
list this deploy owns outright.

The rule then holds the set by name: ``ip saddr @docnets counter drop``. Matching
``@docnets`` is a single lookup whatever the set holds, so rotating the list is a
membership change rather than a ruleset reload. Both prefixes are RFC 5737
documentation space, so the drop can never match a real client of the demo host.

Run it with::

    uv run python examples/articles/nftables/nftables_sets.py
    uv run python examples/articles/nftables/nftables_sets.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    LAB_TABLE,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

SET_NAME = "docnets"
SET_TYPE = "ipv4_addr"
SET_FLAGS = ("interval",)
# The membership this deploy owns: two documentation prefixes. ``exclusive=True``
# also drops any third prefix an operator added to the set by hand.
WANTED = ("192.0.2.0/24", "198.51.100.0/24")


def deploy(host):
    yield op(
        nftables.table,
        name="Create the lab table",
        table_name=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Bind the input chain",
        chain_name="input",
        table=LAB_TABLE,
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.set,
        name="Ensure the docnets set",
        set_name=SET_NAME,
        table=LAB_TABLE,
        set_type=SET_TYPE,
        flags=SET_FLAGS,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.set_elements,
        name="Publish the documentation prefixes",
        set_name=SET_NAME,
        table=LAB_TABLE,
        elements=WANTED,
        exclusive=True,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Drop traffic the set names",
        chain="input",
        table=LAB_TABLE,
        rule=f"ip saddr @{SET_NAME} counter drop",
        comment=owned(SET_NAME),
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

The set is created and populated in two transactions because the definition and the data change for different reasons — rotating a prefix must not rewrite the set's type — and the second of the two is a single batched add:

```text
== Preview ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Ensure the docnets set   [changed: set docnets absent, will create]
ubuntu24: Publish the documentation prefixes [changed: set docnets membership differs, will add 2 and delete 0]
ubuntu24: Drop traffic the set names [changed: rule absent or changed, will reconcile]
web1: Create the lab table     [no change: table inet reemote_lab already present]
web1: Bind the input chain     [no change: chain input already in requested state]
web1: Ensure the docnets set   [changed: set docnets absent, will create]
web1: Publish the documentation prefixes [changed: set docnets membership differs, will add 2 and delete 0]
web1: Drop traffic the set names [changed: rule absent or changed, will reconcile]
== Applied ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
web1: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Ensure the docnets set   [changed: set docnets absent, will create]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add set inet reemote_lab docnets { type ipv4_addr; flags interval; }'"'"' | nft -f -'
web1: Ensure the docnets set   [changed: set docnets absent, will create]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add set inet reemote_lab docnets { type ipv4_addr; flags interval; }'"'"' | nft -f -'
ubuntu24: Publish the documentation prefixes [changed: set docnets membership differs, will add 2 and delete 0]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add element inet reemote_lab docnets { 192.0.2.0/24, 198.51.100.0/24 }'"'"' | nft -f -'
web1: Publish the documentation prefixes [changed: set docnets membership differs, will add 2 and delete 0]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add element inet reemote_lab docnets { 192.0.2.0/24, 198.51.100.0/24 }'"'"' | nft -f -'
ubuntu24: Drop traffic the set names [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ip saddr @docnets counter drop comment "reemote:docnets"'"'"' | nft -f -'
web1: Drop traffic the set names [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input ip saddr @docnets counter drop comment "reemote:docnets"'"'"' | nft -f -'
```

Run it again after adding a third prefix to `WANTED` and the diff stays that size: one `add element` and one `delete element` in one transaction, with the rule untouched. With `exclusive=False` the same request would add the new prefix and leave the two the operator had appended by hand, which is the right behaviour for a list an intrusion-prevention service also feeds.

## Log what the chain decided

A drop that is invisible is a drop somebody else will spend an afternoon finding. nftables makes logging an ordinary statement rather than a side effect of the ruleset, and the pattern worth copying puts it in a chain of its own: `log_drop` holds a rate-limited log followed by a plain drop, and `input` reaches it with a jump on an interface.

```python
# nftables_logging.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Log what a chain decided, and keep the log lines attributable.

A drop that is invisible is a drop somebody else will spend an afternoon finding.
nftables makes logging an ordinary statement rather than a side effect, and this
example puts it in a chain of its own: ``log_drop`` holds a rate-limited log
followed by a plain drop, and ``input`` reaches it with
``iifname "lab0" jump log_drop``.

Four details make the pattern worth the extra chain.

**The prefix is the record.** ``log prefix "reemote-lab: "`` puts the name of the
owning deploy in every kernel line, so a journal full of nftables drops can be
sorted by whoever wrote them. Note that the statement carries both a log and a
counter: ``counter`` is a separate expression in nft's own read-back, which is why
``nftables.rule`` compares the whole expression list rather than a substring.

**The limit is a rule, not a log option.** ``limit rate 5/minute burst 10 packets``
costs a token bucket rather than a kernel flag, and it sits *before* the log in a
rule that has no verdict. Packets past the budget fall through to the drop below
and are still dropped -- only the log line stops. nft fills the burst in when it
reads the rule back, and the module canonicalizes both spellings, so the rule
converges on the second pass whatever the kernel echoed.

**A custom chain is evaluated only when reached.** ``log_drop`` has no hook, so it
costs nothing on the packets that never jump to it, and the jump rule is one object
the deploy owns -- retarget it at a different chain without touching the statements.

**The match is unreachable by design.** ``lab0`` is an interface this lab does not
have, so the drop below can log and drop nothing on a live host. The counters prove
the plumbing: an accepted rule reports ``packets 0 bytes 0`` and stays converged run
after run, which is the point -- an idempotence check must not need traffic.

Run it with::

    uv run python examples/articles/nftables/nftables_logging.py
    uv run python examples/articles/nftables/nftables_logging.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    LAB_TABLE,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

LOG_CHAIN = "log_drop"
LOG_PREFIX = "reemote-lab: "
# The token bucket in front of the log statement. The burst is spelled out because
# nft's own default is five packets whatever the rate says.
LOG_LIMIT = "limit rate 5/minute burst 10 packets"
# A device this lab does not have, so the log-and-drop below can never fire.
LOG_INTERFACE = "lab0"


def deploy(host):
    yield op(
        nftables.table,
        name="Create the lab table",
        table_name=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Bind the input chain",
        chain_name="input",
        table=LAB_TABLE,
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.chain,
        name="Create the log chain",
        chain_name=LOG_CHAIN,
        table=LAB_TABLE,
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Rate-limit the log line",
        chain=LOG_CHAIN,
        table=LAB_TABLE,
        rule=f'{LOG_LIMIT} log prefix "{LOG_PREFIX}" counter',
        comment=owned("log-limit"),
        position="insert",
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Drop what the log chain saw",
        chain=LOG_CHAIN,
        table=LAB_TABLE,
        rule="counter drop",
        comment=owned("log-drop"),
        sudo=True,
        when=is_nftables_host,
    )
    yield op(
        nftables.rule,
        name="Reach the log chain from input",
        chain="input",
        table=LAB_TABLE,
        rule=f'iifname "{LOG_INTERFACE}" jump {LOG_CHAIN}',
        comment=owned("log-jump"),
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

```text
== Preview ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Create the log chain     [changed: chain log_drop absent, will create]
ubuntu24: Rate-limit the log line  [changed: rule absent or changed, will reconcile]
ubuntu24: Drop what the log chain saw [changed: rule absent or changed, will reconcile]
ubuntu24: Reach the log chain from input [changed: rule absent or changed, will reconcile]
web1: Create the lab table     [no change: table inet reemote_lab already present]
web1: Bind the input chain     [no change: chain input already in requested state]
web1: Create the log chain     [changed: chain log_drop absent, will create]
web1: Rate-limit the log line  [changed: rule absent or changed, will reconcile]
web1: Drop what the log chain saw [changed: rule absent or changed, will reconcile]
web1: Reach the log chain from input [changed: rule absent or changed, will reconcile]
== Applied ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
web1: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Create the log chain     [changed: chain log_drop absent, will create]
    $ sudo nft add chain inet reemote_lab log_drop
web1: Create the log chain     [changed: chain log_drop absent, will create]
    $ sudo nft add chain inet reemote_lab log_drop
ubuntu24: Rate-limit the log line  [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab log_drop limit rate 5/minute burst 10 packets log prefix "reemote-lab: " counter comment "reemote:log-limit"'"'"' | nft -f -'
web1: Rate-limit the log line  [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'insert rule inet reemote_lab log_drop limit rate 5/minute burst 10 packets log prefix "reemote-lab: " counter comment "reemote:log-limit"'"'"' | nft -f -'
ubuntu24: Drop what the log chain saw [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab log_drop counter drop comment "reemote:log-drop"'"'"' | nft -f -'
web1: Drop what the log chain saw [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab log_drop counter drop comment "reemote:log-drop"'"'"' | nft -f -'
ubuntu24: Reach the log chain from input [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input iifname "lab0" jump log_drop comment "reemote:log-jump"'"'"' | nft -f -'
web1: Reach the log chain from input [changed: rule absent or changed, will reconcile]
    $ sudo sh -c 'printf '"'"'%s\n'"'"' '"'"'add rule inet reemote_lab input iifname "lab0" jump log_drop comment "reemote:log-jump"'"'"' | nft -f -'
```

The limit is the part that most often gets written wrong, and the reason the example splits it into two requests. `limit rate 5/minute burst 10 packets` is an expression in front of the `log`, not an option on it: packets past the budget fall through to the log-less `counter drop` below and are still dropped, only the kernel line stops. The burst is spelled out because nft fills a default in on read-back whatever the rate says, and the module canonicalizes both spellings — which is why the second pass reports no change for a rule whose text the kernel rewrote:

```bash
uv run python examples/articles/nftables/nftables_logging.py --apply
```

```text
== Applied ==
ubuntu24: Create the lab table     [no change: table inet reemote_lab already present]
web1: Create the lab table     [no change: table inet reemote_lab already present]
ubuntu24: Bind the input chain     [no change: chain input already in requested state]
web1: Bind the input chain     [no change: chain input already in requested state]
ubuntu24: Create the log chain     [no change: chain log_drop already in requested state]
web1: Create the log chain     [no change: chain log_drop already in requested state]
ubuntu24: Rate-limit the log line  [no change: rule already present]
web1: Rate-limit the log line  [no change: rule already present]
ubuntu24: Drop what the log chain saw [no change: rule already present]
web1: Drop what the log chain saw [no change: rule already present]
ubuntu24: Reach the log chain from input [no change: rule already present]
web1: Reach the log chain from input [no change: rule already present]
```

The match itself is unreachable by design: `lab0` is an interface this lab does not have, so the chain can log and drop nothing. That is what makes the sequence safe to run on a live host, and the counters prove the plumbing without needing traffic.

## Load the whole policy as one document

Targeted operations are the right tool while a firewall is being assembled. Once the policy is stable, most teams would rather keep it as a single nftables document — reviewable in one diff, loadable in one kernel transaction — and reload it only when it actually changed. That is a different shape of deploy, and it needs three pieces in order.

```python
# nftables_ruleset.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render the lab as one document, install it, and load it only when it changed.

Targeted operations are the right tool while a firewall is being assembled. Once the
policy is stable, most teams would rather keep it as a single nftables document --
reviewable in one diff, loadable in one kernel transaction -- and that is what
``nftables.ruleset`` is for.

Three pieces, in the order they have to happen.

**A renderer, not a template on the host.** ``render_ruleset`` is a plain function
returning the exact bytes of ``/etc/nftables/reemote-lab.nft`` from the module-level
tuples above it. Because the document is Python, its service list cannot drift from
the inventory: adding a port appends one number and one ``dport`` entry.

**Validate the file before it lands.** ``files.install`` with
``validate="nft -c -f {spool}"`` parses the spooled bytes as root *before* the
elevated ``cp``, so a typo aborts the write and the destination keeps the last
known-good document. Note that each table starts with ``destroy table``: inside a
file, declaring a table that already exists is an error, so a reloadable document has
to take its own tables down first. It never says ``flush ruleset`` -- that would
unload whatever the distribution's own frontend is running.

**Load only what changed.** ``ruleset`` is the one nftables operation with no state to
compare, because loading a document is always a change. So the reload rides the
two-deploy handler split: ``changed_hosts`` freezes the hosts whose copy of the file
actually moved, and the second deploy visits only those. A converged run installs
nothing and loads nothing.

Run it with::

    uv run python examples/articles/nftables/nftables_ruleset.py
    uv run python examples/articles/nftables/nftables_ruleset.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import changed_hosts, files, nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    ATOMIC_TABLE,
    NAT_TABLE,
    RULESET_PATH,
    execute,
    is_nftables_host,
    load_inventory,
    owned,
    parser,
)

DOC_PREFIXES = ("192.0.2.0/24", "198.51.100.0/24")
SERVICES = (22, 80, 443)
LOG_PREFIX = "reemote-atomic: "
# An interface none of the demo hosts has, so the jump to the log chain and the
# masquerade below stay inert until a real deployment names a real upstream device.
WAN_INTERFACE = "wan0"
INSTALL_NAME = "Install the managed ruleset"
LOAD_NAME = "Load the managed ruleset"


def render_ruleset():
    """Return the exact text this deploy installs, built from the constants above."""
    elements = ", ".join(DOC_PREFIXES)
    ports = ", ".join(str(port) for port in SERVICES)
    # One rule per line, because nft's own parser ends a statement at a newline:
    # a wrapped ``comment`` is a second statement, and ``nft -c`` rejects it.
    log_rule = f'log prefix "{LOG_PREFIX}" counter drop comment "{owned("log-drop")}"'
    nat_rule = (
        f'oifname "{WAN_INTERFACE}" masquerade comment "{owned("masquerade")}"'
    )
    input_rules = (
        f'iifname "lo" accept comment "{owned("loopback")}"',
        f'ct state established,related accept comment "{owned("returning")}"',
        f'ct state invalid counter drop comment "{owned("invalid")}"',
        f'ip saddr @docnets counter drop comment "{owned("docnets")}"',
        f'tcp dport {{ {ports} }} ct state new accept comment "{owned("services")}"',
        f'iifname "{WAN_INTERFACE}" jump log_drop comment "{owned("log-jump")}"',
    )
    lines = (
        "#!/usr/sbin/nft -f",
        "# Managed by reemote; change the deploy rather than the host.",
        "",
        f"destroy table inet {ATOMIC_TABLE}",
        f"table inet {ATOMIC_TABLE} {{",
        "    set docnets {",
        "        type ipv4_addr",
        "        flags interval",
        f"        elements = {{ {elements} }}",
        "    }",
        "",
        "    chain log_drop {",
        f"        {log_rule}",
        "    }",
        "",
        "    chain input {",
        "        type filter hook input priority filter; policy accept;",
        *(f"        {rule}" for rule in input_rules),
        "    }",
        "}",
        "",
        f"destroy table ip {NAT_TABLE}",
        f"table ip {NAT_TABLE} {{",
        "    chain postrouting {",
        "        type nat hook postrouting priority srcnat; policy accept;",
        f"        {nat_rule}",
        "    }",
        "}",
    )
    return "\n".join(lines) + "\n"


def deploy(host):
    yield op(
        files.install,
        name=INSTALL_NAME,
        content=render_ruleset(),
        dest=RULESET_PATH,
        mode="0644",
        validate="nft -c -f {spool}",
        sudo=True,
        when=is_nftables_host,
    )


def reload(host, notified):
    """Load the document on the hosts whose copy of it just changed."""
    if host.name in notified:
        yield op(
            nftables.ruleset,
            name=LOAD_NAME,
            src=RULESET_PATH,
            sudo=True,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    report = await execute(inventory, deploy, apply_changes=args.apply)
    if report is None:
        return
    notified = changed_hosts(report, (INSTALL_NAME,))
    if not notified:
        print("\nRuleset document unchanged; nothing to load.")
        return
    await execute(inventory, lambda host: reload(host, notified), apply_changes=True)


if __name__ == "__main__":
    asyncio.run(main())
```

The rendered document is what a reviewer reads, and it is Python's own output rather than a file on the host: each table opens with `destroy table` so the document can be reloaded, the set carries its elements inline, and no line says `flush ruleset`.

```text
#!/usr/sbin/nft -f
# Managed by reemote; change the deploy rather than the host.

destroy table inet reemote_atomic
table inet reemote_atomic {
    set docnets {
        type ipv4_addr
        flags interval
        elements = { 192.0.2.0/24, 198.51.100.0/24 }
    }

    chain log_drop {
        log prefix "reemote-atomic: " counter drop comment "reemote:log-drop"
    }

    chain input {
        type filter hook input priority filter; policy accept;
        iifname "lo" accept comment "reemote:loopback"
        ct state established,related accept comment "reemote:returning"
        ct state invalid counter drop comment "reemote:invalid"
        ip saddr @docnets counter drop comment "reemote:docnets"
        tcp dport { 22, 80, 443 } ct state new accept comment "reemote:services"
        iifname "wan0" jump log_drop comment "reemote:log-jump"
    }
}

destroy table ip reemote_nat
table ip reemote_nat {
    chain postrouting {
        type nat hook postrouting priority srcnat; policy accept;
        oifname "wan0" masquerade comment "reemote:masquerade"
    }
}
```

The install validates before it lands. `files.install` with `validate="nft -c -f {spool}"` parses the spooled bytes as root *before* the elevated copy, so a typo aborts the write and `/etc/nftables/reemote-lab.nft` keeps the last known-good document. The reload is a separate deploy that visits only the hosts whose copy of the file moved:

```text
== Preview ==
ubuntu24: Install the managed ruleset [changed: content /etc/nftables/reemote-lab.nft is absent, will install]
web1: Install the managed ruleset [changed: content /etc/nftables/reemote-lab.nft is absent, will install]
== Applied ==
ubuntu24: Install the managed ruleset [changed: content /etc/nftables/reemote-lab.nft is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-a8d57902060788b3/content
    $ sudo nft -c -f /tmp/reemote-install-a8d57902060788b3/content
    $ sudo sh -c 'mkdir -p /etc/nftables && cp /tmp/reemote-install-a8d57902060788b3/content /etc/nftables/reemote-lab.nft && chmod 644 /etc/nftables/reemote-lab.nft && rm -rf /tmp/reemote-install-a8d57902060788b3'
web1: Install the managed ruleset [changed: content /etc/nftables/reemote-lab.nft is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-a8d57902060788b3/content
    $ sudo nft -c -f /tmp/reemote-install-a8d57902060788b3/content
    $ sudo sh -c 'mkdir -p /etc/nftables && cp /tmp/reemote-install-a8d57902060788b3/content /etc/nftables/reemote-lab.nft && chmod 644 /etc/nftables/reemote-lab.nft && rm -rf /tmp/reemote-install-a8d57902060788b3'
== Preview ==
ubuntu24: Load the managed ruleset [changed: will atomically load the requested ruleset]
web1: Load the managed ruleset [changed: will atomically load the requested ruleset]
== Applied ==
ubuntu24: Load the managed ruleset [changed: will atomically load the requested ruleset]
    $ sudo nft -c -f /etc/nftables/reemote-lab.nft
    $ sudo nft -f /etc/nftables/reemote-lab.nft
web1: Load the managed ruleset [changed: will atomically load the requested ruleset]
    $ sudo nft -c -f /etc/nftables/reemote-lab.nft
    $ sudo nft -f /etc/nftables/reemote-lab.nft
```

`changed_hosts` is what replaces a change-driven reload. On the next run the document is identical, the install reports no change, the notified set is empty, and the load is never planned:

```text
== Preview ==
ubuntu24: Install the managed ruleset [no change: content already up to date (/etc/nftables/reemote-lab.nft)]
web1: Install the managed ruleset [no change: content already up to date (/etc/nftables/reemote-lab.nft)]
== Applied ==
ubuntu24: Install the managed ruleset [no change: content already up to date (/etc/nftables/reemote-lab.nft)]
web1: Install the managed ruleset [no change: content already up to date (/etc/nftables/reemote-lab.nft)]

Ruleset document unchanged; nothing to load.
```

That is the whole point of splitting the two. A stateless operation like `nftables.ruleset` always reports a change — loading a document *is* the change — so scheduling it beside the writes would reload the firewall on every run, including the runs that changed nothing.

## Read the live ruleset back

Every operation above starts by asking the same question — what does the kernel hold right now? — and the answer comes from facts you can also ask directly. This script gathers all four scoped facts per host in one connection, prints what it finds, and exits nonzero until the article's tables are loaded and hooked.

```python
# nftables_inspect.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read back the live ruleset with the five nftables facts, and change nothing.

Every operation in this article starts by asking the same question -- what does the
kernel hold right now? -- and the ``nftables`` module answers it with five facts that
share a single ``nft -j list ruleset`` transport:

* ``NftablesTables`` -- tables keyed by ``(family, name)``, so an ``inet`` table and an
  ``ip`` table of the same name are two entries;
* ``NftablesChains`` -- chains keyed by ``(family, table, name)``, each with its
  ``type``, ``hook``, numeric ``priority`` and ``policy``;
* ``NftablesSets`` -- named sets *and* maps, with type, flags and sorted elements;
* ``NftablesRules`` -- rules in evaluation order, each with its ``handle``, its
  ``comment`` and its expression list;
* ``NftablesRuleset`` -- the same four groups in one object, for a single pass.

The point of four scoped facts rather than one big fact is that the operations consume
them separately: ``nftables.rule`` asks for the rules of one chain,
``nftables.set_elements`` for one set. This script asks for all of them, because an
operator auditing a host wants the whole picture in one connection.

Reading is the reason these facts have a two-tier read: an unprivileged ``nft`` prints
an empty ruleset rather than complaining, so each fact falls back to an elevated
``nft -j list ruleset``. Pass ``--check`` to exit nonzero until every table this
article manages is present with its hooked chain.

Run it with::

    uv run python examples/articles/nftables/nftables_inspect.py
    uv run python examples/articles/nftables/nftables_inspect.py --check
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    Host,
    NftablesChains,
    NftablesRules,
    NftablesSets,
    NftablesTables,
    gather_fact,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    ATOMIC_TABLE,
    LAB_TABLE,
    NAT_TABLE,
    load_inventory,
    parser,
    provision,
)

# The tables the article creates, with the base chain each one is expected to hook.
MANAGED = (
    ("inet", LAB_TABLE, "input"),
    ("inet", ATOMIC_TABLE, "input"),
    ("ip", NAT_TABLE, "postrouting"),
)
VERDICTS = (
    "accept",
    "drop",
    "return",
    "queue",
    "jump",
    "goto",
    "reject",
    "masquerade",
    "redirect",
    "snat",
    "dnat",
    "tproxy",
)


def verdict_of(rule):
    """The terminating statement of a rule, the way nft would print it."""
    for expression in rule.get("expr", []):
        for verb in VERDICTS:
            if verb not in expression:
                continue
            value = expression[verb]
            if verb in ("jump", "goto") and isinstance(value, dict):
                return f"{verb} {value.get('target', '?')}"
            return verb
    return "no verdict"


def counted_by(rule):
    """The counter a rule carries, or ``None`` when it has none."""
    for expression in rule.get("expr", []):
        counter = expression.get("counter")
        if isinstance(counter, dict):
            return counter.get("packets", 0), counter.get("bytes", 0)
    return None


async def collect(hosts):
    """Gather the four scoped facts and align them per host."""
    tables = await gather_fact(hosts, NftablesTables)
    chains = await gather_fact(hosts, NftablesChains)
    sets = await gather_fact(hosts, NftablesSets)
    rules = await gather_fact(hosts, NftablesRules)
    rows = {}
    for host in hosts:
        rows[host.name] = {
            "tables": tables[host.name],
            "chains": chains[host.name],
            "sets": sets[host.name],
            "rules": rules[host.name],
        }
    return rows


def managed_are_present(row):
    """Whether every managed table is loaded and hooked as the article expects."""
    return all(
        (family, table) in row["tables"] and (family, table, chain) in row["chains"]
        for family, table, chain in MANAGED
    )


def print_host(name, row):
    print(f"== {name} ==")
    managed_tables = {(family, table) for family, table, _ in MANAGED}
    foreign = [key for key in row["tables"] if key not in managed_tables]
    print(f"tables: {len(row['tables'])} total, {len(foreign)} not managed here")
    for family, table in sorted(row["tables"]):
        tag = "managed" if (family, table) in managed_tables else "other"
        print(f"  {family} {table}  [{tag}]")
    for family, table, chain in MANAGED:
        base = row["chains"].get((family, table, chain))
        if base is None:
            print(f"  {family} {table} {chain}: missing")
            continue
        hook = base.get("hook", "no hook")
        policy = base.get("policy", "accept")
        print(
            f"  {family} {table} {chain}: type {base.get('type', 'filter')} "
            f"hook {hook} priority {base.get('priority')} policy {policy}"
        )
    print("sets:")
    for (family, table, set_name), value in sorted(row["sets"].items()):
        if (family, table) not in managed_tables:
            continue
        flags = " ".join(value["flags"]) or "none"
        print(f"  {family} {table} {set_name}: {value['set_type']} flags {flags}")
        for element in value["elements"]:
            print(f"      {element}")
    print("rules this article owns:")
    for rule in row["rules"]:
        # Only the managed tables: a foreign rule whose comment happens to start
        # with the same prefix is somebody else's business.
        if (rule["family"], rule["table"]) not in managed_tables:
            continue
        comment = rule.get("comment")
        if not isinstance(comment, str) or not comment.startswith("reemote:"):
            continue
        counter = counted_by(rule)
        tally = f" counter packets {counter[0]} bytes {counter[1]}" if counter else ""
        print(
            f"  {rule['family']} {rule['table']} {rule['chain']} "
            f"handle {rule['handle']} [{comment}] {verdict_of(rule)}{tally}"
        )


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero until every managed table is loaded and hooked",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    await provision(inventory)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for name, row in rows.items():
        print_host(name, row)

    if args.check:
        incomplete = [name for name, row in rows.items() if not managed_are_present(row)]
        if incomplete:
            print(f"incomplete on: {', '.join(incomplete)}")
            raise SystemExit(1)
        print("every managed table is loaded and hooked")
    return rows


if __name__ == "__main__":
    asyncio.run(main())
```

Run against both hosts after the sequence above, this is the real output from one of them. Note the foreign tables — the distribution's own `ip filter`, `ip nat` and a container engine's `inet` table — which the script lists and leaves alone, and the counters, which prove the log chain is wired up without any traffic having reached it. The other host reports the same three managed tables, the same two sets and the same twenty-one owned rules; only the unmanaged tables differ:

```text
== ubuntu24 ==
tables: 11 total, 8 not managed here
  inet incus  [other]
  inet lxd  [other]
  inet reemote_atomic  [managed]
  inet reemote_demo  [other]
  inet reemote_lab  [managed]
  ip filter  [other]
  ip nat  [other]
  ip raw  [other]
  ip reemote_nat  [managed]
  ip6 filter  [other]
  ip6 nat  [other]
  inet reemote_lab input: type filter hook input priority 0 policy accept
  inet reemote_atomic input: type filter hook input priority 0 policy accept
  ip reemote_nat postrouting: type nat hook postrouting priority 100 policy accept
sets:
  inet reemote_atomic docnets: ipv4_addr flags interval
      192.0.2.0/24
      198.51.100.0/24
  inet reemote_lab docnets: ipv4_addr flags interval
      192.0.2.0/24
      198.51.100.0/24
rules this article owns:
  inet reemote_lab input handle 7 [reemote:services] jump services
  inet reemote_lab input handle 2 [reemote:loopback] accept
  inet reemote_lab input handle 3 [reemote:returning] accept
  inet reemote_lab input handle 4 [reemote:invalid] drop counter packets 0 bytes 0
  inet reemote_lab input handle 5 [reemote:icmp] accept
  inet reemote_lab input handle 13 [reemote:docnets] drop counter packets 0 bytes 0
  inet reemote_lab input handle 17 [reemote:log-jump] jump log_drop
  inet reemote_lab services handle 11 [reemote:block-docnet] drop counter packets 0 bytes 0
  inet reemote_lab services handle 8 [reemote:allow-ssh] accept
  inet reemote_lab services handle 9 [reemote:allow-http] accept
  inet reemote_lab services handle 10 [reemote:allow-https] accept
  inet reemote_lab log_drop handle 15 [reemote:log-limit] no verdict counter packets 0 bytes 0
  inet reemote_lab log_drop handle 16 [reemote:log-drop] drop counter packets 0 bytes 0
  inet reemote_atomic log_drop handle 4 [reemote:log-drop] drop counter packets 0 bytes 0
  inet reemote_atomic input handle 5 [reemote:loopback] accept
  inet reemote_atomic input handle 6 [reemote:returning] accept
  inet reemote_atomic input handle 7 [reemote:invalid] drop counter packets 0 bytes 0
  inet reemote_atomic input handle 8 [reemote:docnets] drop counter packets 0 bytes 0
  inet reemote_atomic input handle 10 [reemote:services] accept
  inet reemote_atomic input handle 11 [reemote:log-jump] jump log_drop
  ip reemote_nat postrouting handle 2 [reemote:masquerade] masquerade
```

`--check` turns the same read into a gate: it exits `1` while any managed table or its base chain is missing, which makes it usable as the last step of a pipeline without changing anything:

```bash
uv run python examples/articles/nftables/nftables_inspect.py --check
```

```text
every managed table is loaded and hooked
```

Remove one table by hand and the same command ends with `incomplete on: ubuntu24, web1` and a nonzero status instead.

Three details make the read trustworthy. The facts key on `(family, table)` rather than a bare name, so an `inet` table and an `ip` table of the same name stay two objects; each rule keeps its `handle`, its `comment` and its full expression list, which is how `verdict_of` can tell `jump log_drop` from `log prefix …` and `counted_by` can find a counter that sits three expressions into the rule; and the read is two-tier, because an unprivileged `nft -j list ruleset` prints an empty ruleset instead of complaining — a fact that returned `{}` would otherwise read as "no firewall" rather than "not permitted".

## Take the firewall back down

Removing a table is the whole teardown: chains, sets and rules live inside it, so one `delete table` per managed table retires everything the examples added — including rules whose handles moved when the kernel reloaded, which is exactly the bookkeeping a rule-level tool would otherwise have to keep.

```python
# nftables_cleanup.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Take the article's firewall back down, one table at a time.

Removing a table is the whole teardown: chains, sets and rules live inside it, so one
``delete table`` per managed table retires everything the examples added -- including
the rules whose handles moved when the kernel reloaded, which is exactly the bookkeeping
``nftables.rule`` would otherwise have to do here.

The three removals are the reason the examples never shared a table with anything else:
no request in this directory can delete a table a distribution frontend owns, and no
``flush ruleset`` appears anywhere in the article. The installed document is removed
with ``files.file(present=False)``, leaving the host as it was found.

Every request is idempotent in the removal direction: an absent table or file reports
"already absent" and yields no command, so this script converges on a clean host
exactly as the create scripts converge on a configured one. Run it with::

    uv run python examples/articles/nftables/nftables_cleanup.py
    uv run python examples/articles/nftables/nftables_cleanup.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, nftables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nftables_article_common import (
    ATOMIC_TABLE,
    LAB_TABLE,
    NAT_TABLE,
    RULESET_PATH,
    execute,
    is_nftables_host,
    load_inventory,
    parser,
)

# Family and table for each object the article created, most specific first.
MANAGED_TABLES = (
    ("inet", LAB_TABLE),
    ("inet", ATOMIC_TABLE),
    ("ip", NAT_TABLE),
)


def deploy(host):
    for family, name in MANAGED_TABLES:
        yield op(
            nftables.table,
            name=f"Remove {family} {name}",
            table_name=name,
            family=family,
            present=False,
            sudo=True,
            when=is_nftables_host,
        )
    yield op(
        files.file,
        name="Remove the ruleset document",
        path=RULESET_PATH,
        present=False,
        sudo=True,
        when=is_nftables_host,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
```

```text
== Preview ==
ubuntu24: Remove inet reemote_lab  [changed: table inet reemote_lab present, will remove]
ubuntu24: Remove inet reemote_atomic [changed: table inet reemote_atomic present, will remove]
ubuntu24: Remove ip reemote_nat    [changed: table ip reemote_nat present, will remove]
ubuntu24: Remove the ruleset document [changed: /etc/nftables/reemote-lab.nft present, will remove]
web1: Remove inet reemote_lab  [changed: table inet reemote_lab present, will remove]
web1: Remove inet reemote_atomic [changed: table inet reemote_atomic present, will remove]
web1: Remove ip reemote_nat    [changed: table ip reemote_nat present, will remove]
web1: Remove the ruleset document [changed: /etc/nftables/reemote-lab.nft present, will remove]
== Applied ==
ubuntu24: Remove inet reemote_lab  [changed: table inet reemote_lab present, will remove]
    $ sudo nft delete table inet reemote_lab
web1: Remove inet reemote_lab  [changed: table inet reemote_lab present, will remove]
    $ sudo nft delete table inet reemote_lab
ubuntu24: Remove inet reemote_atomic [changed: table inet reemote_atomic present, will remove]
    $ sudo nft delete table inet reemote_atomic
web1: Remove inet reemote_atomic [changed: table inet reemote_atomic present, will remove]
    $ sudo nft delete table inet reemote_atomic
ubuntu24: Remove ip reemote_nat    [changed: table ip reemote_nat present, will remove]
    $ sudo nft delete table ip reemote_nat
web1: Remove ip reemote_nat    [changed: table ip reemote_nat present, will remove]
    $ sudo nft delete table ip reemote_nat
ubuntu24: Remove the ruleset document [changed: /etc/nftables/reemote-lab.nft present, will remove]
    $ sudo rm -f /etc/nftables/reemote-lab.nft
web1: Remove the ruleset document [changed: /etc/nftables/reemote-lab.nft present, will remove]
    $ sudo rm -f /etc/nftables/reemote-lab.nft
```

The removals are idempotent in the same direction as the creations, so a second pass sends nothing:

```text
== Preview ==
ubuntu24: Remove inet reemote_lab  [no change: table inet reemote_lab already absent]
ubuntu24: Remove inet reemote_atomic [no change: table inet reemote_atomic already absent]
ubuntu24: Remove ip reemote_nat    [no change: table ip reemote_nat already absent]
ubuntu24: Remove the ruleset document [no change: file /etc/nftables/reemote-lab.nft does not exist]
web1: Remove inet reemote_lab  [no change: table inet reemote_lab already absent]
web1: Remove inet reemote_atomic [no change: table inet reemote_atomic already absent]
web1: Remove ip reemote_nat    [no change: table ip reemote_nat already absent]
web1: Remove the ruleset document [no change: file /etc/nftables/reemote-lab.nft does not exist]
== Applied ==
ubuntu24: Remove inet reemote_lab  [no change: table inet reemote_lab already absent]
web1: Remove inet reemote_lab  [no change: table inet reemote_lab already absent]
ubuntu24: Remove inet reemote_atomic [no change: table inet reemote_atomic already absent]
web1: Remove inet reemote_atomic [no change: table inet reemote_atomic already absent]
ubuntu24: Remove ip reemote_nat    [no change: table ip reemote_nat already absent]
web1: Remove ip reemote_nat    [no change: table ip reemote_nat already absent]
ubuntu24: Remove the ruleset document [no change: file /etc/nftables/reemote-lab.nft does not exist]
web1: Remove the ruleset document [no change: file /etc/nftables/reemote-lab.nft does not exist]
```

Because the examples never shared a table with anything else, no request here can delete a table a distribution frontend owns, and the teardown leaves `nftables.service`, `firewalld` and the host's own chains exactly as they were. The installed document is removed with `files.file(present=False)`; reloading the host's packaged policy afterwards is a boot-time concern, not a teardown one.

## Test the examples, then check convergence

The focused pytest suite imports every script, validates the inventory it reads, runs each deploy twice against a persistent simulated fleet, replays the sequences above and checks that the article's Python fences match the runnable files:

```bash
uv run pytest -q tests/articles/test_nftables_article_examples.py
```

For the real hosts, preview every script first, then apply the configuration examples in this order:

<!-- initial-workflow -->

```bash
uv run python examples/articles/nftables/nftables_hello.py --apply
uv run python examples/articles/nftables/nftables_baseline.py --apply
uv run python examples/articles/nftables/nftables_ports.py --apply
uv run python examples/articles/nftables/nftables_sets.py --apply
uv run python examples/articles/nftables/nftables_logging.py --apply
uv run python examples/articles/nftables/nftables_ruleset.py --apply
uv run python examples/articles/nftables/nftables_inspect.py --check
```

Then repeat them. Every command below should report no changes and send no commands:

<!-- converged-workflow -->

```bash
uv run python examples/articles/nftables/nftables_hello.py --apply
uv run python examples/articles/nftables/nftables_baseline.py --apply
uv run python examples/articles/nftables/nftables_ports.py --apply
uv run python examples/articles/nftables/nftables_sets.py --apply
uv run python examples/articles/nftables/nftables_logging.py --apply
```

`nftables_ruleset.py` is absent from the second list for a different reason than it is absent from the first: its install half converges — the document is identical, so nothing is written — and its load half then reports `Ruleset document unchanged; nothing to load.` and never runs. The five scripts above are the ones whose every request is state-compared. Finish by removing the tables and proving the removal converges too:

```bash
uv run python examples/articles/nftables/nftables_cleanup.py --apply
uv run python examples/articles/nftables/nftables_cleanup.py --apply
uv run python examples/articles/nftables/nftables_inspect.py
```

The second `nftables_cleanup.py` pass reports `no change` for all three tables and the document, and the final inspection lists no managed rules.

## Implementation summary

Reemote's nftables support is five facts and six operations built around one disciplined comparison. The facts all read `nft -j list ruleset` — unprivileged first, elevated on refusal, since an unprivileged user is handed an empty ruleset rather than an error — and then differ only in scope: `NftablesTables` keyed by `(family, name)`, `NftablesChains` keyed by `(family, table, name)` with type, hook, numeric priority and policy, `NftablesSets` for sets and maps with type, flags and sorted elements, `NftablesRules` in evaluation order with handle, comment and expression list, and `NftablesRuleset` returning all four in one pass. Each operation asks only the fact it needs, so a single rule request costs one chain's rules rather than the whole policy.

On the write side, `nftables.table` and `nftables.chain` differ in one important way: a table is presence-only, while a chain compares its *binding*, so a chain hooked at the wrong priority is replaced inside one `delete`-and-`add` transaction instead of being left in place because the name was taken. `nftables.set` replaces on a definition mismatch for the same reason, `nftables.set_elements` batches adds and deletes into one transaction and only deletes what it owns when `exclusive=True`, and `nftables.rule` matches on the ownership comment before comparing the canonicalized expression list — which is why editing one statement replaces it in place, why a rule the kernel rewrote (`limit rate 5/minute`, `log … level warn`) does not thrash, and why a foreign rule with the same text is never touched. `nftables.ruleset` is stateless by design and always reports a change, so it belongs behind a `changed_hosts` test rather than beside the writes.

The practical result is a firewall workflow with no templates, no handlers and no ruleset-wide destruction. Rule text is a hashable string argument in an ordinary Python function, priorities may be named or numeric, the preview lists every `nft` command before one of them runs, and a second pass sends nothing at all. Sequencing lives in the deploy: yield the table, then the chain, then the rules, and Reemote runs them in that order across the fleet — with `position` and `present` available when order is part of the policy. The [module reference](https://reemote.org/modules/nftables/) lists the complete API, and the [examples index](https://reemote.org/examples/) describes the shared real-host execution contract.

## References

### Nftables background

- [nftables: Beginner's guide to traffic filtering (Linux Audit)](https://linux-audit.com/networking/nftables/nftables-beginners-guide-to-traffic-filtering/)
- [Getting started with nftables, the modern Linux firewall](https://medium.com/@yadallest/getting-started-with-nftables-the-modern-linux-firewall-86295774a1b7)
- [How to use nftables (Akamai Cloud)](https://www.akamai.com/cloud/guides/how-to-use-nftables)
- [Getting started with nftables (Red Hat Enterprise Linux 8)](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/8/html/configuring_and_managing_networking/getting-started-with-nftables_configuring-and-managing-networking)
- [nftables wiki](https://wiki.nftables.org/wiki-nftables/index.php/Main_Page)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)
