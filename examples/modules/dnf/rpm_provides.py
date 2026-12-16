# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``dnf.RpmProvides`` fact on real RedHat hosts.

This is a *usage* example, not part of the library. Like
``examples/modules/dnf/dnf_repo_list.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry,
   *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_redhat`` reads only
   **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. The inventory file named by
   ``--inventory`` (e.g. ``inventory.json``) holds RedHat-family hosts
   alongside hosts in other families, so the run prints its RedHat results plus
   a ``== Skipped (when guard is_redhat): ... ==`` line naming every other
   one.
4. Gather ``RpmProvides`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather``, passing ``CAPABILITIES`` as
   the fact's argument, and returns a host-name-keyed mapping -- then print
   each host's raw list of provider dicts with ``json.dumps(..., indent=2)``.

``rpm -qa`` lists real RPM names, so a distribution subpackage that was renamed
and survives only as a ``Provides:`` value looks *absent* from that listing even
though ``dnf install`` happily accepts the spec. On EPEL9 the ClamAV package set
is exactly that case: ``clamav-update`` is carried by ``clamav-freshclam`` and
``clamav-scanner-systemd`` by ``clamd``. This fact asks rpm the same question dnf
does -- ``rpm -q --whatprovides <capability>`` -- once per capability in a single
shell, so each entry names the requested ``capability``, the installed package
``name`` carrying it, and that package's ``VERSION-RELEASE``. A capability
nothing provides simply contributes no row.

It is the observation half of ``dnf.packages`` (issue #76): the operation reads
``DnfPackages`` first and asks this fact only about the requested names that
index misses, so a virtual name already satisfied by an installed provider stops
being reinstalled on every run (and stops re-firing its handler), and
``present=False`` removes the provider rather than silently no-opping.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); hosts outside the ``"RedHat"`` family are skipped by the
``when`` guard. The example assumes ``dnf`` and ``rpm`` are already present (run
``provision_dnf.py --inventory inventory.json --present True`` first -- an
explicit no-op on RedHat) and changes nothing on the host.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/dnf/rpm_provides.py --inventory inventory.json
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
    RpmProvides,
    gather_fact,
    validate_inventory,
)

# The dnf provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_dnf`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_dnf import inventory_parser

# The capabilities to resolve: EPEL9's two virtual ClamAV subpackage names
# (upstream's documented EL package list) plus a real name, which
# ``--whatprovides`` matches too, so the run shows both spellings side by side.
CAPABILITIES = ("clamav-update", "clamav-scanner-systemd", "clamav")


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ``rpm`` only
    exists on the RedHat hosts, so the guard keeps the gather off the Alpine
    and Ubuntu hosts, where the fact's command would fail.
    """
    return host.family == "RedHat"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans RpmProvides.process out with asyncio.gather, passing the same
        # capability tuple to every host, and returns a host-name-keyed
        # mapping, so both SSH round-trips overlap instead of running one host
        # at a time. process loops the capabilities through
        # ``rpm -q --whatprovides`` behind marker lines and parses each
        # provider row into a {capability, name, version} dictionary.
        rpm_provides = await gather_fact(hosts, RpmProvides, CAPABILITIES)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: dnf.RpmProvides ==")
        print(json.dumps(rpm_provides[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
