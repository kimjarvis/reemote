# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: validate logrotate configuration with a debug dry run.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Build the deploy script as a generator yielding ``logrotate.validate``
   requests. Privileged execution uses ``sudo`` on the Ubuntu and RedHat hosts
   and ``doas`` on the sudo-less Alpine host so protected drop-ins can be read.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan). The debug dry runs only read
   configuration, so no host is mutated and no cleanup pass is needed.

``logrotate.validate`` is intentionally stateless: every request yields
``logrotate -d <config_file>``, even when an identical request just ran. The
deploy first omits ``config_file`` so the operation's default
``/etc/logrotate.conf`` is exercised, then names that same file explicitly
twice: all three requests plan as changes and the apply log shows three debug
runs, with the repeat demonstrating that the operation never caches or
short-circuits. The command does not rotate logs or update state, and a syntax
error fails the apply.

This example assumes logrotate is already provisioned on every host: run the
standalone ``provision_logrotate.py --inventory inventory.json --present True``
first -- the package installs both the binary and the ``/etc/logrotate.conf``
this command reads. The module never installs its tool, so this example does
not provision it.

Run it with::

    uv run python examples/modules/logrotate/logrotate_validate.py --inventory inventory.json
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
    logrotate,
    op,
    run,
    validate_inventory,
)

# The logrotate provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_logrotate`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_logrotate import inventory_parser

CONFIG_FILE = "/etc/logrotate.conf"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Validate the default configuration and repeat it explicitly.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first request relies on ``config_file``'s default
    ``/etc/logrotate.conf``; the next two name the same path explicitly and
    repeat it, showing the operation is stateless (all three always run).
    """
    yield op(
        logrotate.validate,
        name="Validate default logrotate configuration",
        sudo=host.family != "Alpine",
        doas=host.family == "Alpine",
    )
    for label in (
        "Validate logrotate configuration",
        "Validate logrotate configuration (again, stateless)",
    ):
        yield op(
            logrotate.validate,
            name=label,
            config_file=CONFIG_FILE,
            sudo=host.family != "Alpine",
            doas=host.family == "Alpine",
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

        # --dry: prepare phase only. ``logrotate.validate`` is stateless, so
        # every plan line shows the validation command; nothing runs yet.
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
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Host-level failures are typed errors naming the host and command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
