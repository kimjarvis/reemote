# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: write a netplan drop-in with ``netplan.config``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that manages ``/etc/netplan/99-reemote-example.yaml``, and runs reemote's
two-phase model over real SSH. Every request carries ``when=is_netplan_host``
(the ``Ubuntu`` and ``RedHat`` families -- netplan is Ubuntu's generator and the
EPEL RPM on Enterprise Linux) and ``sudo=True`` (``/etc/netplan`` is root-owned).

``netplan.config`` holds the *whole file*: the ``content`` string is written
verbatim, so a dict or a Jinja2 template is dumped/rendered control-side and
passed in -- the base library imports no YAML or template library, and ``op()``
rejects unhashable request arguments anyway. Idempotence is a whole-file text
comparison against the ``NetplanFile`` fact, whose elevated tier can read the
``0600`` file the login user cannot see, so a re-run with unchanged content is a
genuine no-op. The write itself is the spool-and-install pair: an **unprivileged**
scp lands the text in a dest-derived ``/tmp`` directory, then an **elevated**
``sh -c`` installs it ``0600`` root:root (``mode``/``user``/``group`` override
that) and removes the spool.

The script yields the same write request twice to show idempotence across the two
phases -- the prepare phase plans both as changes (nothing is written yet), the
apply phase installs on the first and reports the second as a no-op -- then
removes the drop-in again, so the example is *self-restoring* on the shared demo
hosts. Both writes pass ``validate=False``: the default ``netplan generate`` step
would render the drop-in into ``/run``, which a later removal does not undo, so
the example stages the file without ever generating or applying it. A real deploy
should keep the default validation and follow the write with its own
``netplan.apply`` request.

**This operation writes root-owned network configuration.** It is compile-checked
and exercised by the offline example harness rather than run against shared
hosts; name your own throwaway machines in ``inventory.json`` to execute it for
real, and preview it with a dry run first.

Run it with::

    uv run python examples/modules/netplan/netplan_config.py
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
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    netplan,
    op,
    run,
    validate_inventory,
)

# The managed file and its complete desired text. A drop-in that only declares
# ``network: version: 2`` says nothing about any interface, so staging it changes
# no address, route or name server -- which is what makes the example safe to
# leave on a shared host between its two requests.
PATH = "/etc/netplan/99-reemote-example.yaml"
CONTENT = "network:\n  version: 2\n"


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
    """Write the drop-in twice -- to show idempotence -- then remove it.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the operation's own content comparison decides what changes.
    """
    yield op(
        netplan.config,
        name="Install netplan drop-in",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.config,
        name="Re-install netplan drop-in (no-op)",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.absent,
        name="Remove netplan drop-in",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Ensure the generator and /etc/netplan exist before the write/run.
        await provision_netplan(inventory)

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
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


if __name__ == "__main__":
    asyncio.run(main())
