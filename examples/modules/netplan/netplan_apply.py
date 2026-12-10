# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: activate the netplan configuration with ``netplan.apply``.

The script reads and validates ``inventory.json``, awaits ``provision_netplan`` so
the ``netplan`` CLI is present on the RedHat hosts, prints each Ubuntu/RedHat host's
configured renderer (the read-only ``NetplanRenderer`` fact, gathered with
``gather_fact``), then plans and applies a single ``netplan.apply`` request
guarded by ``when=is_netplan_host`` and flagged ``sudo=True``.

``netplan.apply`` is the module's one **stateless** operation: it reads no fact,
always reports a change and always runs, because "the running stack already
matches the disk" is not cheap to observe -- ``netplan status`` is newer than the
generator and reports runtime state, not a hash of it. That is why the namespace
splits writing from applying: ``config`` never applies by itself, so a deploy
expresses the sequencing by yielding ``apply`` as its own request right after
the write, and an unchanged re-run costs one harmless re-render.

The example asks for the **rollback window** (``use_try=True``, ``timeout=30``),
which runs ``netplan try --timeout 30`` instead of ``netplan apply``: netplan
reverts the configuration unless the change is confirmed on the host (or with
``SIGUSR1``/``SIGINT`` from a second channel) within the window. Omitting
``use_try`` gives the direct apply, which is what a scripted re-activation of an
already-known-good configuration wants.

**This operation changes the running network stack.** Re-applying an unchanged
configuration is inert, but applying a *different* one -- especially an address
or default route on the interface carrying this very SSH session -- can sever the
connection. The example is therefore compile-checked and exercised by the offline
example harness rather than run against shared hosts: point ``inventory.json`` at
a throwaway machine with out-of-band console access, and read the renderer and the
dry-run plan first.

Run it with::

    uv run python examples/modules/netplan/netplan_apply.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    NetplanRenderer,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    netplan,
    op,
    run,
    validate_inventory,
)

# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import provision_netplan


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host runs netplan (the ``Ubuntu`` or ``RedHat`` family)."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Re-activate the configuration on disk, under a rollback window."""
    yield op(
        netplan.apply,
        name="Apply netplan configuration",
        use_try=True,
        timeout=30,
        sudo=True,
        when=is_netplan_host,
    )


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Read the renderer first: a NetworkManager box and a networkd box
        # behave very differently once a configuration is applied. This is an
        # operator advisory, not a deploy branch -- the generator below stays
        # branch-free, since branching a deploy on live state trips the
        # determinism guard.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_netplan_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_netplan_host): " + ", ".join(skipped) + " =="
            )

        # Ensure the generator is installed before reading the renderer.
        await provision_netplan(inventory)
        renderers = await gather_fact(hosts, NetplanRenderer)
        for host in hosts:
            print(f"== {host.name}: renderer = {renderers[host.name] or 'networkd (default)'} ==")

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
