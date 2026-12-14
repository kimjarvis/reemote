# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Upgrade every installed uv tool with ``uv tool upgrade --all``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects ``SimulatedHost`` via ``run``'s
``host_factory`` and never touches the network -- this example uses the *default*
factory (``Host.from_inventory``); each ``Host`` lazily opens an asyncssh
connection and ``run`` closes it when the deploy finishes.

``uv.tools_upgrade_all`` is reemote's port of pyinfra's
``uv.tools_upgrade_all``: it runs ``uv tool upgrade --all`` to bring every
installed tool to its latest version. The operation is deliberately *stateless*
and *non-idempotent* -- like pyinfra's -- so it reads no fact, always reports a
change and always yields its one command; uv itself decides per tool whether an
upgrade exists. Because it never compares state, the plan shows the request as a
change and the apply phase sends it on every run -- there is no second no-op
request here, unlike the sibling ``uv.packages``/``uv.tools`` examples. The
optional ``extra_args`` (a single free-form string) rides unquoted onto the end
of the command; it is left off here.

Upgrading writes to uv's own per-user tool directory, so the request is
unprivileged on every family -- no ``sudo`` (``doas=True`` would only be needed
for a root-owned tool directory).

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- because ``uv tool upgrade --all`` is the same command everywhere and needs no
tool state to compare against. A host with no installed tool is not an error
either: real uv prints "Nothing to upgrade" and exits 0 (verified live on the
Alpine and Enterprise Linux demo hosts), so the unguarded run still converges.

The upgrade is inherently stateful and has no inverse: it upgrades previously
installed tools and cannot restore their prior versions, so the example does not
undo this change.

This example assumes uv is already provisioned on every host: run the standalone
``provision_uv.py`` with ``--inventory inventory.json --present True`` first.
The module drops pyinfra's
``requires_command`` gating, so a host without uv would fail the bare
``uv tool upgrade --all`` with ``CommandNotFoundError``. This example does not
provision uv itself.

Run it with::

    uv run python examples/modules/uv/uv_tools_upgrade_all.py --inventory inventory.json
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
    op,
    run,
    uv,
    validate_inventory,
)

# The uv provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_uv`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_uv import inventory_parser


def deploy(host: Host) -> Generator[OperationRequest]:
    """Upgrade every installed uv tool -- once.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. ``uv.tools_upgrade_all`` is stateless, so a single request is the
    whole deploy; unlike the idempotent ``uv.tools``/``uv.packages`` examples it
    is sent in the apply phase whatever the host already holds. Upgrading writes
    to uv's own tool directory, so the request needs no elevation.
    """
    yield op(
        uv.tools_upgrade_all,
        name="Upgrade all uv tools",
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. The stateless operation still plans as a
        # change (it never reads a fact to compare against); nothing is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
