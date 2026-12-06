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
