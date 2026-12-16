# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``rustup.RustupComponents`` fact on every family's real server.

This is a *usage* example, not part of the library. Like the sibling
``rustup_rustup_targets.py``, it reads a single **fact** directly over the
*real SSH transport* (asyncssh) instead of driving the two-phase execution
model -- the target hosts are not hard-coded: the inventory comes from the file
named by ``--inventory`` (for example ``inventory.json``):

1. Read the inventory file named by ``--inventory`` and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON
   expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry,
   *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the supplied inventory holds -- ``"Alpine"``,
   ``"Ubuntu"`` and ``"RedHat"`` -- are all supported by the provisioning
   helper. A family-only guard would be the wrong shape for this module: the
   fact command is the same ``rustup component list --installed`` everywhere, so
   the read is not per-family work but one fan-out over the whole inventory,
   and every host is connected and printed.
4. Gather ``RustupComponents`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out across
   the inventory with ``asyncio.gather``, forwards the ``"stable"`` toolchain
   argument to every host, and returns a host-name-keyed mapping -- then print
   each host's sorted list of installed component names with
   ``json.dumps(..., indent=2)``.

``RustupComponents`` runs ``rustup component list --installed`` and keeps every
non-blank row, de-duplicated and sorted -- the same shape as its
``RustupTargets`` sibling. Rows carry rustup's target-qualified component names
(``rustfmt-x86_64-unknown-linux-gnu``, ``clippy-...``) verbatim: the triple
suffix is part of a component's identity, so no normalization happens. This
gather names its ``toolchain`` -- ``gather_fact`` forwards positional
arguments to every host's ``process``, the ``FactCache.get`` rule -- so the
shell asks rustup's top-level ``+<toolchain>`` selector, placed *before* the
subcommand where rustup parses it:
``rustup +stable component list --installed``. Omitting it instead lists the
*active* toolchain, and the optional ``rustup_home`` rides along as a
``RUSTUP_HOME=<quoted> `` env prefix; both defaults suit a per-user read, and
only the toolchain is spelled out here.

The design's ``requires_command = "rustup"`` gate is deliberately dropped and
the fact command is bare: on a host without rustup it exits 127 and the gather
raises ``CommandNotFoundError`` (a ``CommandError``). A toolchain that is not
*installed* -- stable on a freshly provisioned host, as here -- is different:
rustup prints its error on stderr and exits 1, the unchecked fact read
tolerates that as empty output, and the answer is the honest ``[]`` (the
design's ``default = list``). This example assumes rustup is already
provisioned on every host: run the standalone ``provision_rustup.py --inventory
inventory.json --present True`` first. It does not provision rustup itself -- it
only imports the shared ``inventory_parser`` utility from the helper -- and it
leaves the supporting software installed. The helper installs each family's own
rustup: the ``rustup`` deb through ``apt.packages`` on Ubuntu 24.04+, upstream's
static installer placed at ``/usr/local/bin/rustup`` by an elevated ``Shell``
step on Enterprise Linux and older Ubuntu, and the ``rustup`` apk plus the
``rustup-init`` symlink that turns it into a ``rustup`` on Alpine -- so the read
runs against a real ``rustup`` on every host.

This gather is read-only and changes nothing on the hosts. Every host's
connection is closed with ``aclose`` once the facts are gathered. ``gather_fact``
and ``process`` are coroutines, so ``main`` is async and driven by
``asyncio.run``.

Run it with::

    uv run python examples/modules/rustup/rustup_rustup_components.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    RustupComponents,
    gather_fact,
    validate_inventory,
)

# The rustup provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_rustup`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_rustup import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own listing.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact
        # fans RustupComponents.process out with asyncio.gather -- forwarding
        # "stable" as the toolchain argument to every host -- and returns a
        # host-name-keyed mapping of sorted, de-duplicated component names.
        rustup_components = await gather_fact(hosts, RustupComponents, "stable")
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed command or a
        # rejected sudo credential as a typed error whose message already names
        # the host -- and a missing rustup too: the fact command is bare, so a
        # 127 exit surfaces as ``CommandNotFoundError``, a ``CommandError``
        # subclass caught here. Print that message -- no traceback -- and exit
        # non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: rustup.RustupComponents ==")
        print(json.dumps(rustup_components[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
